import asyncio
import logging
import socket
import uuid
from datetime import UTC, datetime, timedelta
from sqlalchemy import and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_session_factory
from app.models.entities import BatchJob, Product, VideoTask
from app.services.edge_rpc_hub import EDGE_CALLER_ROLE, EDGE_TARGET_CLIENT_ID
from app.services.pipeline import execute_task_step

logger = logging.getLogger(__name__)


class MySQLTaskWorker:
    """
    零 Redis / 零 RabbitMQ 轻量持久化任务调度器：
    利用用户自有 MySQL 8.0+ 的 `FOR UPDATE SKIP LOCKED` 实现多协程并发安全抢占，
    并内置死锁超时回收（>10 分钟自动解锁重试）。
    """

    def __init__(self) -> None:
        self.settings = get_settings()
        self.worker_id = f"{socket.gethostname()}-{uuid.uuid4().hex[:6]}"
        self._stop_event = asyncio.Event()
        self._tasks: list[asyncio.Task] = []

    async def start(self) -> None:
        self._stop_event.clear()
        # 进程启动时立即回收上一次进程重启遗留的孤儿锁（包括 SCRIPTING 阶段）
        try:
            async with get_session_factory()() as boot_db:
                await boot_db.execute(
                    update(VideoTask)
                    .where(
                        VideoTask.locked_at.is_not(None),
                        VideoTask.status.in_(["SCRIPTING", "CASTING_GEN", "KEYFRAME_GEN", "VIDEO_GEN", "POST_PROCESS"]),
                    )
                    .values(locked_by=None, locked_at=None)
                )
                await boot_db.commit()
        except Exception as exc:
            logger.warning("启动清理遗留任务锁异常（忽略继续）: %s", exc)
        concurrency = max(1, self.settings.worker_concurrency)
        for i in range(concurrency):
            t = asyncio.create_task(self._loop(f"{self.worker_id}-w{i}"), name=f"video-worker-{i}")
            self._tasks.append(t)
        logger.info("MySQL 异步视频调度 Worker 已启动（并发数=%s）", concurrency)

    async def stop(self) -> None:
        self._stop_event.set()
        for t in self._tasks:
            t.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

    async def _release_stale_locks(self, db: AsyncSession) -> None:
        # Google Flow 慢网串行渲染单任务可能耗时 12~25 分钟；配合运行期 45s 心跳续期，仅回收真正断连超过 45 分钟的死锁任务，彻底杜绝并发抢锁重复打开浏览器死循环！
        cutoff = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=45)
        stmt = (
            update(VideoTask)
            .where(
                VideoTask.locked_at.is_not(None),
                VideoTask.locked_at < cutoff,
                VideoTask.status.in_(["SCRIPTING", "CASTING_GEN", "KEYFRAME_GEN", "VIDEO_GEN", "POST_PROCESS"]),
            )
            .values(locked_by=None, locked_at=None)
        )
        await db.execute(stmt)
        await db.commit()

    async def _heartbeat_task_lock(self, task_id: int, slot_id: str) -> None:
        """在长耗时 Google Flow 生成期间每 45 秒续期一次任务锁，防止被其他 Worker 误判超时重复抢占。"""
        factory = get_session_factory()
        try:
            while not self._stop_event.is_set():
                await asyncio.sleep(45.0)
                try:
                    async with factory() as hb_db:
                        await hb_db.execute(
                            update(VideoTask)
                            .where(VideoTask.id == task_id, VideoTask.locked_by == slot_id)
                            .values(locked_at=datetime.now(UTC).replace(tzinfo=None))
                        )
                        await hb_db.commit()
                except Exception as hb_exc:
                    logger.debug("Worker 锁心跳续期忽略瞬时异常 (task=%s): %s", task_id, hb_exc)
        except asyncio.CancelledError:
            return

    async def claim_next_task(self, db: AsyncSession, slot_id: str) -> int | None:
        """抢占下一条待执行任务（PENDING、卡点放行后的 KEYFRAME_GEN / VIDEO_GEN 或重新总装 POST_PROCESS）。"""
        paused_batch_subq = select(BatchJob.id).where(BatchJob.status == "PAUSED_BUDGET")

        stmt = (
            select(VideoTask)
            .where(
                VideoTask.status.in_(["PENDING", "SCRIPTING", "CASTING_GEN", "KEYFRAME_GEN", "VIDEO_GEN", "POST_PROCESS"]),
                VideoTask.locked_at.is_(None),
                or_(
                    VideoTask.batch_job_id.is_(None),
                    VideoTask.batch_job_id.not_in(paused_batch_subq),
                ),
            )
            .order_by(VideoTask.priority.asc(), VideoTask.created_at.asc())
            .limit(1)
        )

        dialect = db.bind.dialect.name if db.bind else "mysql"
        if dialect == "mysql":
            stmt = stmt.with_for_update(skip_locked=True)

        task = await db.scalar(stmt)
        if not task:
            return None

        if task.status == "PENDING":
            task.status = "SCRIPTING"
        task.locked_by = slot_id
        task.locked_at = datetime.now(UTC).replace(tzinfo=None)
        await db.commit()
        return task.id

    async def _loop(self, slot_id: str) -> None:
        factory = get_session_factory()
        poll = max(0.5, self.settings.worker_poll_interval_sec)
        tick = 0
        while not self._stop_event.is_set():
            try:
                async with factory() as db:
                    if tick % 30 == 0:
                        await self._release_stale_locks(db)
                    task_id = await self.claim_next_task(db, slot_id)
                tick += 1

                if task_id is not None:
                    hb_task = asyncio.create_task(
                        self._heartbeat_task_lock(task_id, slot_id),
                        name=f"hb-task-{task_id}",
                    )
                    try:
                        async with factory() as exec_db:
                            t_row = await exec_db.scalar(select(VideoTask).where(VideoTask.id == task_id))
                            task_client_id: int | None = None
                            if t_row and t_row.product_id:
                                p_row = await exec_db.scalar(select(Product).where(Product.id == t_row.product_id))
                                if p_row and p_row.client_id is not None:
                                    task_client_id = int(p_row.client_id)
                            tok_cid = EDGE_TARGET_CLIENT_ID.set(task_client_id)
                            tok_role = EDGE_CALLER_ROLE.set("worker")
                            try:
                                await execute_task_step(exec_db, task_id)
                            finally:
                                EDGE_TARGET_CLIENT_ID.reset(tok_cid)
                                EDGE_CALLER_ROLE.reset(tok_role)
                    finally:
                        hb_task.cancel()
                        await asyncio.gather(hb_task, return_exceptions=True)
                    try:
                        from app.services.a2a_service import notify_a2a_task_webhook_if_needed

                        async with factory() as notify_db:
                            await notify_a2a_task_webhook_if_needed(notify_db, task_id)
                    except Exception as notify_exc:
                        logger.warning("A2A Webhook 推送检查异常 (task=%s): %s", task_id, notify_exc)
                else:
                    await asyncio.sleep(poll)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.warning("Worker %s 轮询异常（将在 %.1fs 后重试）: %s", slot_id, poll * 2, exc)
                await asyncio.sleep(poll * 2)


worker_instance = MySQLTaskWorker()
