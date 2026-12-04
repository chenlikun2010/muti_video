from decimal import Decimal
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.config import get_settings
from app.models.entities import BatchJob
from app.schemas.dto import CostEstimateOut


# 2026 Google Gemini API 公开单价基准（USD）
NANO_BANANA_STANDARD_USD = {
    "720p": 0.034,   # 对应 1K 关键帧
    "1080p": 0.0504, # 对应 2K 关键帧
    "4k": 0.113,     # 对应 4K 关键帧
}

OMNI_FLASH_PER_SEC_STANDARD_USD = {
    "720p": 0.070,
    "1080p": 0.105,
    "4k": 0.210,
}

SCRIPT_BASE_USD = 0.0025


def tier_multiplier(billing_tier: str) -> float:
    """Batch/Flex 异步通道享受 50% 折扣。"""
    return 0.5 if billing_tier == "batch" else 1.0


def keyframe_unit_cost_usd(resolution: str, billing_tier: str) -> float:
    base = NANO_BANANA_STANDARD_USD.get(resolution, 0.034)
    return round(base * tier_multiplier(billing_tier), 6)


def video_clip_cost_usd(duration_sec: int, resolution: str, billing_tier: str) -> float:
    per_sec = OMNI_FLASH_PER_SEC_STANDARD_USD.get(resolution, 0.070)
    return round(per_sec * duration_sec * tier_multiplier(billing_tier), 6)


def estimate_cost(
    render_strategy: str = "hybrid",
    resolution: str = "720p",
    billing_tier: str = "batch",
    shot_count: int = 3,
    ai_video_seconds: int | None = None,
    task_count: int = 1,
) -> CostEstimateOut:
    """
    精准计算电商视频预估成本：
    - hybrid（极速省钱混剪档）：默认 1 个 5 秒 AI 动态主镜（需首尾 2 帧）+ 其余静态运镜镜头（各 1 帧，3~4 秒）
    - all_ai（全 AI 动态档）：全部分镜由 Omni Flash 生成，且启用连续首尾帧复用（N 个镜头仅需 N+1 张关键帧）
    """
    settings = get_settings()
    rate = settings.usd_to_cny_rate

    if render_strategy in ("slideshow_only", "hyperframes_ecom"):
        # 图文轮播 / 单品 HyperFrames 100% 锁品动效档：0 AI 视频模型费用，仅按镜数生成 N 张多图锁品实拍图 + HyperFrames/FFmpeg 渲染与质检
        ai_sec = 0
        per_card_sec = 4 if render_strategy == "hyperframes_ecom" else 3
        static_sec = max(6, shot_count * per_card_sec)
        images_per_task = shot_count
    elif render_strategy == "hybrid":
        ai_sec = ai_video_seconds if ai_video_seconds is not None else 5
        static_shots = max(0, shot_count - 1)
        static_sec = static_shots * 3 + (1 if static_shots >= 2 else 0)
        # 1 个 AI 镜头用 2 张首尾帧 + 静态镜头各 1 张高清商品图（若启用复用则更少，这里按保守略高估算）
        images_per_task = (2 if ai_sec > 0 else 0) + static_shots
    else:
        ai_sec = ai_video_seconds if ai_video_seconds is not None else shot_count * 5
        static_sec = 0
        # 启用连续镜头首尾复用：N 镜 = N + 1 张关键帧
        images_per_task = shot_count + 1

    img_cost = images_per_task * keyframe_unit_cost_usd(resolution, billing_tier)
    vid_cost = video_clip_cost_usd(ai_sec, resolution, billing_tier)
    script_cost = SCRIPT_BASE_USD * tier_multiplier(billing_tier)

    per_task_usd = round(img_cost + vid_cost + script_cost, 4)
    per_task_cny = round(per_task_usd * rate, 2)
    total_usd = round(per_task_usd * task_count, 4)
    total_cny = round(total_usd * rate, 2)

    tier_label = (
        "Batch 半价异步通道（省 50%）"
        if billing_tier == "batch"
        else "Standard 实时通道（快速出片）"
    )
    return CostEstimateOut(
        task_count=task_count,
        images_per_task=images_per_task,
        ai_video_seconds_per_task=ai_sec,
        static_seconds_per_task=static_sec,
        total_duration_per_task=ai_sec + static_sec,
        keyframe_cost_usd=round(img_cost, 4),
        video_cost_usd=round(vid_cost, 4),
        script_cost_usd=round(script_cost, 4),
        per_task_usd=per_task_usd,
        per_task_cny=per_task_cny,
        total_usd=total_usd,
        total_cny=total_cny,
        tier_label=tier_label,
    )


async def check_and_trip_budget_cap(
    db: AsyncSession, batch_job_id: int | None, upcoming_cost_usd: float
) -> bool:
    """
    预算熔断检查：返回 True 表示允许继续扣费；返回 False 表示超出预算并已熔断批次。
    """
    if not batch_job_id:
        return True
    batch = await db.scalar(select(BatchJob).where(BatchJob.id == batch_job_id))
    if not batch or batch.budget_cap_usd <= 0:
        return True
    projected = Decimal(str(batch.actual_cost_usd)) + Decimal(str(upcoming_cost_usd))
    if projected > batch.budget_cap_usd:
        batch.status = "PAUSED_BUDGET"
        await db.commit()
        return False
    return True
