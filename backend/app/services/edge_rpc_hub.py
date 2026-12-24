"""云端中心平台 ↔ 客户 Mac mini 轻节点实时 WSS RPC 路由中心。

核心设计：
- 每个出海客户在自己的 Mac mini 上运行独立的 CLIProxy（绑定该客户自己的 Google One 账号）与浏览器自动化；
- 客户 Mac mini 无需公网 IP，主动与云端建立加密 WSS 长连接（/api/edge/ws）；
- 当云端任意工作台（图文视频 / 单品视频 / 剧情短剧 / 智能剪辑 / Skill Agent）发起 CLIProxy 文本/生图或
  Google Flow 生视频请求时，通过本 Hub 毫秒级路由到该客户专属的在线 Mac mini 执行，彻底消除多客户排队与串号风控。
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import os
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from fastapi import WebSocket

logger = logging.getLogger(__name__)

# 当前请求 / 后台 Worker 任务上下文绑定的目标客户 ID 与调用角色
EDGE_TARGET_CLIENT_ID: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "edge_target_client_id", default=None
)
EDGE_CALLER_ROLE: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "edge_caller_role", default=None
)


class EdgeRPCError(RuntimeError):
    """边端 WSS RPC 调用失败（节点离线、超时或客户机本地执行异常）。"""


@dataclass
class ConnectedEdgeSession:
    client_id: int
    machine_id: str
    websocket: WebSocket
    connected_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    last_pong_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    capabilities: list[str] = field(default_factory=list)
    gflow_status: dict[str, Any] | None = None


class EdgeRPCHub:
    """进程内异步 WebSocket RPC 路由表（支持多客户严格隔离与请求-响应 Future 匹配）。"""

    def __init__(self) -> None:
        # client_id -> {machine_id: ConnectedEdgeSession}
        self._sessions: dict[int, dict[str, ConnectedEdgeSession]] = {}
        # req_id -> Future[dict[str, Any]]
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        # req_id -> machine_id（断连时快速 fail 对应在途请求）
        self._pending_owner: dict[str, str] = {}
        # (machine_id, action) -> monotonic 冷却到期时间（节点本机 gflow 未登录 / UI 漂移 / 超时等节点级故障时临时避让）
        self._node_cooldown: dict[tuple[str, str], float] = {}
        # (machine_id, action) -> 最近一次节点级故障摘要（便于管理端观测）
        self._node_last_error: dict[tuple[str, str], str] = {}
        # machine_id -> 单节点 gflow 串行锁与上次完成时间（云端统一节流 + 多机自动均衡，避免 0 间隔连发触发异常活动限流）
        self._node_gflow_locks: dict[str, asyncio.Lock] = {}
        self._node_gflow_inflight: dict[str, int] = {}
        self._node_last_gflow_end: dict[str, float] = {}
        self.gflow_min_interval_sec: float = float(os.getenv("EDGE_GFLOW_PACE_SEC", "20.0"))

    def register(
        self,
        client_id: int,
        machine_id: str,
        websocket: WebSocket,
        capabilities: list[str] | None = None,
    ) -> ConnectedEdgeSession:
        cid = int(client_id)
        session = ConnectedEdgeSession(
            client_id=cid,
            machine_id=machine_id,
            websocket=websocket,
            capabilities=list(capabilities or ["cliproxy_http", "render_video", "store_publish"]),
        )
        self._sessions.setdefault(cid, {})[machine_id] = session
        logger.info("Edge WSS 节点已上线: client_id=%s machine_id=%s", cid, machine_id)
        return session

    def unregister(self, client_id: int, machine_id: str, websocket: WebSocket | None = None) -> None:
        cid = int(client_id)
        bucket = self._sessions.get(cid)
        if bucket:
            cur = bucket.get(machine_id)
            if cur is not None and (websocket is None or cur.websocket is websocket):
                bucket.pop(machine_id, None)
            if not bucket:
                self._sessions.pop(cid, None)
        # 快速唤醒并失败该节点所有未完成的在途 RPC
        stale_ids = [rid for rid, mid in list(self._pending_owner.items()) if mid == machine_id]
        for rid in stale_ids:
            self._pending_owner.pop(rid, None)
            fut = self._pending.pop(rid, None)
            if fut and not fut.done():
                fut.set_exception(EdgeRPCError(f"客户 Mac mini 节点 {machine_id} 连接已断开"))
        logger.info("Edge WSS 节点已下线: client_id=%s machine_id=%s", cid, machine_id)

    def touch(self, client_id: int, machine_id: str) -> None:
        sess = (self._sessions.get(int(client_id)) or {}).get(machine_id)
        if sess:
            sess.last_pong_at = datetime.now(UTC)

    def resolve_session(
        self,
        client_id: int | None = None,
        caller_role: str | None = None,
    ) -> ConnectedEdgeSession | None:
        """按严格多租户隔离规则解析目标在线 Mac mini 节点：
        - 指定 client_id 时：仅返回该 client_id 名下在线节点，绝不跨客户串单；
        - 未指定 client_id 且调用者为 admin / worker（未绑定客户的历史商品）时：若存在唯一或在线节点则复用。
        """
        eff_cid = client_id if client_id is not None else EDGE_TARGET_CLIENT_ID.get()
        eff_role = caller_role if caller_role is not None else EDGE_CALLER_ROLE.get()

        if eff_cid is not None:
            bucket = self._sessions.get(int(eff_cid)) or {}
            if not bucket:
                return None
            # 优先返回最近活跃的节点
            return max(bucket.values(), key=lambda s: s.last_pong_at)

        # 未显式归属 client_id 时，仅允许 admin 或后台未归属商品 worker 使用默认在线节点
        if eff_role in ("admin", "worker", None):
            all_sessions = [s for bucket in self._sessions.values() for s in bucket.values()]
            if not all_sessions:
                return None
            return max(all_sessions, key=lambda s: s.last_pong_at)
        return None

    def _eligible_sessions(
        self,
        client_id: int | None = None,
        caller_role: str | None = None,
    ) -> list[ConnectedEdgeSession]:
        eff_cid = client_id if client_id is not None else EDGE_TARGET_CLIENT_ID.get()
        eff_role = caller_role if caller_role is not None else EDGE_CALLER_ROLE.get()
        if eff_cid is not None:
            return list((self._sessions.get(int(eff_cid)) or {}).values())
        if eff_role in ("admin", "worker", None):
            return [s for bucket in self._sessions.values() for s in bucket.values()]
        return []

    def ordered_candidates(
        self,
        action: str,
        client_id: int | None = None,
        caller_role: str | None = None,
    ) -> list[ConnectedEdgeSession]:
        """按「未处于故障冷却 → 当前排队最少 → 距上次 gflow 调用最久 → 最近活跃」排序（多节点自动负载均衡）。"""
        now = time.monotonic()
        sessions = self._eligible_sessions(client_id=client_id, caller_role=caller_role)
        is_gflow = action.startswith("gflow_")

        def _key(s: ConnectedEdgeSession) -> tuple[int, int, int, float, float]:
            cooled = self._node_cooldown.get((s.machine_id, action), 0.0) > now
            auth_bad = is_gflow and isinstance(s.gflow_status, dict) and (s.gflow_status.get("auth_ok") is False)
            inflight = self._node_gflow_inflight.get(s.machine_id, 0) if is_gflow else 0
            last_end = self._node_last_gflow_end.get(s.machine_id, 0.0) if is_gflow else 0.0
            return (1 if cooled else 0, 1 if auth_bad else 0, inflight, last_end, -s.last_pong_at.timestamp())

        return sorted(sessions, key=_key)

    def mark_node_failure(self, machine_id: str, action: str, reason: str, cooldown_sec: float = 900.0) -> None:
        self._node_cooldown[(machine_id, action)] = time.monotonic() + max(30.0, cooldown_sec)
        self._node_last_error[(machine_id, action)] = reason[:300]
        logger.warning("Edge 节点 %s 执行 %s 发生节点级故障，冷却 %ds 内优先避让: %s", machine_id, action, int(cooldown_sec), reason[:200])

    def clear_node_failure(self, machine_id: str, action: str) -> None:
        self._node_cooldown.pop((machine_id, action), None)
        self._node_last_error.pop((machine_id, action), None)

    @staticmethod
    def is_node_specific_error(msg: str) -> bool:
        """判断是否为「换一台 Mac mini 就可能成功」的节点级故障（登录/配置/UI 漂移/连接/超时/积分）。"""
        low = (msg or "").lower()
        keys = (
            "gflow_auth_error", "auth login", "no profile", "no-profile", "not authenticated",
            "session expired", "securityerror", "preread_flow_cookies", "uiselectordrift",
            "ui-selector-drift", "selector drift", "未安装 gflow", "连接已断开", "超时",
            "timeout", "gflow_quota_error", "insufficient credits", "out of credits", "积分",
            "登录", "wafrejectionerror", "waf-rejection", "public_error_unusual_activity", "unusual_activity",
        )
        return any(k in low for k in keys)

    async def call_edge_failover(
        self,
        action: str,
        payload: dict[str, Any],
        *,
        client_id: int | None = None,
        caller_role: str | None = None,
        timeout_sec: float = 150.0,
        max_nodes: int = 3,
    ) -> dict[str, Any]:
        """
        多节点自动故障转移调用（用于 Google Flow 生图/生视频）：
        - 优先选择未处于故障冷却期的最近活跃节点；
        - 若节点返回未登录 / No Profile / UI 漂移 / 连接断开 / 超时 / 积分不足等节点级故障，
          标记冷却并自动切换到同租户（或未归属任务可用）的下一台在线 Mac mini 重试。
        """
        candidates = self.ordered_candidates(action, client_id=client_id, caller_role=caller_role)
        if not candidates:
            raise EdgeRPCError("当前客户无在线 Mac mini 轻节点（请确认客户 Mac mini 客户端已启动并连上云端）")

        errors: list[str] = []
        is_gflow_video = action == "gflow_generate_video"
        for sess in candidates[: max(1, max_nodes)]:
            mid = sess.machine_id
            try:
                if is_gflow_video:
                    lock = self._node_gflow_locks.setdefault(mid, asyncio.Lock())
                    self._node_gflow_inflight[mid] = self._node_gflow_inflight.get(mid, 0) + 1
                    try:
                        async with lock:
                            gap = self.gflow_min_interval_sec - (time.monotonic() - self._node_last_gflow_end.get(mid, 0.0))
                            if gap > 0 and self._node_last_gflow_end.get(mid, 0.0) > 0:
                                logger.info("Edge 节点 %s 生视频平滑节流冷却 %.1fs，避免连续高频触发风控", mid[-8:], gap)
                                await asyncio.sleep(gap)
                            res = await self._call_session(sess, action, payload, timeout_sec=timeout_sec)
                            self._node_last_gflow_end[mid] = time.monotonic()
                    finally:
                        self._node_gflow_inflight[mid] = max(0, self._node_gflow_inflight.get(mid, 1) - 1)
                else:
                    res = await self._call_session(sess, action, payload, timeout_sec=timeout_sec)
            except EdgeRPCError as exc:
                msg = str(exc)
                errors.append(f"[{mid[-8:]}] {msg[:260]}")
                if self.is_node_specific_error(msg):
                    cd = 300.0 if "unusual_activity" in msg.lower() or "waf" in msg.lower() else 900.0
                    self.mark_node_failure(mid, action, msg, cooldown_sec=cd)
                    continue
                raise EdgeRPCError(" | ".join(errors)) from exc
            err_kind = str(res.get("error_kind") or "")
            if err_kind in ("auth", "quota", "waf"):
                msg = str(res.get("error") or err_kind)
                errors.append(f"[{mid[-8:]}] {msg[:260]}")
                cd = 300.0 if err_kind == "waf" else 900.0
                self.mark_node_failure(mid, action, msg, cooldown_sec=cd)
                continue
            self.clear_node_failure(sess.machine_id, action)
            if len(errors) > 0:
                logger.info("Edge %s 已自动故障转移至节点 %s 执行成功", action, sess.machine_id)
            return res
        raise EdgeRPCError("所有在线 Mac mini 节点均执行失败 -> " + " | ".join(errors))

    def node_health_summary(self) -> list[dict[str, Any]]:
        now = time.monotonic()
        return [
            {
                "machine_id": mid,
                "action": act,
                "cooldown_left_sec": int(until - now),
                "last_error": self._node_last_error.get((mid, act), ""),
            }
            for (mid, act), until in self._node_cooldown.items()
            if until > now
        ]

    def has_online_session(self, client_id: int | None = None, caller_role: str | None = None) -> bool:
        return self.resolve_session(client_id=client_id, caller_role=caller_role) is not None

    def update_gflow_status(self, client_id: int, machine_id: str, status: dict[str, Any]) -> None:
        sess = (self._sessions.get(int(client_id)) or {}).get(machine_id)
        if not sess or not isinstance(status, dict):
            return
        sess.gflow_status = dict(status)
        if status.get("auth_ok") is True:
            self.clear_node_failure(machine_id, "gflow_generate_video")
            self.clear_node_failure(machine_id, "gflow_generate_image")

    def resolve_machine_session(
        self,
        machine_id: str | None = None,
        *,
        client_id: int | None = None,
        caller_role: str | None = None,
    ) -> ConnectedEdgeSession | None:
        sessions = self._eligible_sessions(client_id=client_id, caller_role=caller_role)
        if not sessions:
            return None
        if machine_id:
            for s in sessions:
                if s.machine_id == machine_id:
                    return s
            return None
        return max(sessions, key=lambda s: s.last_pong_at)

    async def call_machine(
        self,
        action: str,
        payload: dict[str, Any],
        *,
        machine_id: str | None = None,
        client_id: int | None = None,
        caller_role: str | None = None,
        timeout_sec: float = 180.0,
    ) -> tuple[ConnectedEdgeSession, dict[str, Any]]:
        session = self.resolve_machine_session(machine_id=machine_id, client_id=client_id, caller_role=caller_role)
        if session is None:
            raise EdgeRPCError("当前客户无在线本地轻节点（请先启动本地轻助手并完成配对）")
        data = await self._call_session(session, action, payload, timeout_sec=timeout_sec)
        if action in ("gflow_auth_status", "gflow_auth_login", "gflow_auth_renew", "gflow_auth_use", "gflow_auth_logout"):
            if isinstance(data, dict) and "installed" in data:
                self.update_gflow_status(session.client_id, session.machine_id, data)
        return session, data

    def list_online_summary(self, client_id: int | None = None) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for cid, bucket in self._sessions.items():
            if client_id is not None and int(cid) != int(client_id):
                continue
            for sess in bucket.values():
                rows.append(
                    {
                        "client_id": sess.client_id,
                        "machine_id": sess.machine_id,
                        "capabilities": sess.capabilities,
                        "connected_at": sess.connected_at.isoformat(),
                        "last_pong_at": sess.last_pong_at.isoformat(),
                        "gflow_status": sess.gflow_status,
                    }
                )
        return rows

    def handle_incoming_message(self, client_id: int, machine_id: str, msg: dict[str, Any]) -> None:
        msg_type = str(msg.get("type") or "")
        if msg_type == "ping":
            self.touch(client_id, machine_id)
            return
        if msg_type == "gflow_status_report":
            self.touch(client_id, machine_id)
            st = msg.get("status")
            if isinstance(st, dict):
                self.update_gflow_status(client_id, machine_id, st)
            return
        if msg_type == "rpc_response":
            self.touch(client_id, machine_id)
            req_id = str(msg.get("req_id") or "")
            self._pending_owner.pop(req_id, None)
            fut = self._pending.pop(req_id, None)
            if fut and not fut.done():
                if msg.get("ok"):
                    fut.set_result(msg.get("data") if isinstance(msg.get("data"), dict) else {"result": msg.get("data")})
                else:
                    fut.set_exception(EdgeRPCError(str(msg.get("error") or "客户 Mac mini 执行失败")))

    async def call_edge(
        self,
        action: str,
        payload: dict[str, Any],
        *,
        client_id: int | None = None,
        caller_role: str | None = None,
        timeout_sec: float = 150.0,
    ) -> dict[str, Any]:
        session = self.resolve_session(client_id=client_id, caller_role=caller_role)
        if session is None:
            raise EdgeRPCError("当前客户无在线 Mac mini 轻节点（请确认客户 Mac mini 客户端已启动并连上云端）")
        return await self._call_session(session, action, payload, timeout_sec=timeout_sec)

    async def _call_session(
        self,
        session: ConnectedEdgeSession,
        action: str,
        payload: dict[str, Any],
        *,
        timeout_sec: float = 150.0,
    ) -> dict[str, Any]:
        req_id = f"rpc-{uuid.uuid4().hex[:16]}"
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending[req_id] = fut
        self._pending_owner[req_id] = session.machine_id

        try:
            await session.websocket.send_json(
                {
                    "type": "rpc_request",
                    "req_id": req_id,
                    "action": action,
                    "payload": payload,
                }
            )
            return await asyncio.wait_for(fut, timeout=timeout_sec)
        except asyncio.TimeoutError as exc:
            self._pending.pop(req_id, None)
            self._pending_owner.pop(req_id, None)
            raise EdgeRPCError(f"客户 Mac mini ({session.machine_id}) 执行 {action} 超时（>{int(timeout_sec)}s）") from exc
        except Exception:
            self._pending.pop(req_id, None)
            self._pending_owner.pop(req_id, None)
            raise

    def reset_for_tests(self) -> None:
        self._sessions.clear()
        for fut in self._pending.values():
            if not fut.done():
                fut.cancel()
        self._pending.clear()
        self._pending_owner.clear()
        self._node_cooldown.clear()
        self._node_last_error.clear()
        self._node_gflow_locks.clear()
        self._node_gflow_inflight.clear()
        self._node_last_gflow_end.clear()
        self.gflow_min_interval_sec = 0.0


edge_rpc_hub = EdgeRPCHub()
