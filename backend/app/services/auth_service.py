"""统一登录认证与多客户权限隔离服务（PBKDF2-HMAC-SHA256 + 无状态 HMAC-SHA256 Token）。

设计目标：
- 用户只在本系统登录一次，即可操作全部视频工作台与 WeKnora 无头客户知识库（绝不跳转到 WeKnora 页面反复登录）；
- 管理员（role="admin"）可管理所有出海客户、店铺、知识库与账号；
- 客户账号（role="client_user", client_id=X）仅能查看和操作归属于自己 client_id 的数据与共享美区风控库，严禁越权跨客户访问。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import Depends, Header, HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.middleware.base import BaseHTTPMiddleware

from app.core.config import get_settings
from app.core.database import get_db, get_session_factory
from app.models.entities import EdgeNode, UserAccount
from app.services.edge_rpc_hub import EDGE_CALLER_ROLE, EDGE_TARGET_CLIENT_ID

_PBKDF2_ITERS = 120_000


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), _PBKDF2_ITERS)
    return f"pbkdf2_sha256${_PBKDF2_ITERS}${salt}${base64.b64encode(dk).decode('ascii')}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        alg, iters_s, salt, dk_b64 = stored_hash.split("$", 3)
        if alg != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), int(iters_s))
        expected = base64.b64decode(dk_b64)
        return hmac.compare_digest(dk, expected)
    except Exception:
        return False


def create_access_token(user: UserAccount) -> str:
    settings = get_settings()
    exp = int((datetime.now(UTC) + timedelta(hours=max(1, int(settings.auth_token_ttl_hours or 24)))).timestamp())
    payload = {
        "uid": user.id,
        "u": user.username,
        "role": user.role,
        "cid": user.client_id,
        "exp": exp,
    }
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    p_b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = hmac.new(settings.auth_jwt_secret.encode("utf-8"), p_b64.encode("ascii"), hashlib.sha256).digest()
    s_b64 = base64.urlsafe_b64encode(sig).decode("ascii").rstrip("=")
    return f"aiv.{p_b64}.{s_b64}"


def decode_access_token(token: str) -> dict[str, Any]:
    settings = get_settings()
    parts = (token or "").strip().split(".")
    if len(parts) != 3 or parts[0] != "aiv":
        raise HTTPException(status_code=401, detail="无效的登录令牌，请重新登录")
    _, p_b64, s_b64 = parts
    expected_sig = hmac.new(settings.auth_jwt_secret.encode("utf-8"), p_b64.encode("ascii"), hashlib.sha256).digest()
    expected_b64 = base64.urlsafe_b64encode(expected_sig).decode("ascii").rstrip("=")
    if not hmac.compare_digest(expected_b64, s_b64):
        raise HTTPException(status_code=401, detail="登录令牌签名无效")
    pad = "=" * ((4 - len(p_b64) % 4) % 4)
    try:
        payload = json.loads(base64.urlsafe_b64decode(p_b64 + pad).decode("utf-8"))
    except Exception as exc:
        raise HTTPException(status_code=401, detail=f"登录令牌损坏: {exc}") from exc
    if int(payload.get("exp") or 0) <= int(datetime.now(UTC).timestamp()):
        raise HTTPException(status_code=401, detail="登录会话已过期，请重新登录")
    return payload


async def seed_default_admin_user(db: AsyncSession) -> None:
    """首次启动时自动创建默认管理员账号（仅当 aiv_users 为空时幂等创建）。"""
    cnt = await db.scalar(select(func.count(UserAccount.id)))
    if int(cnt or 0) > 0:
        return
    settings = get_settings()
    admin = UserAccount(
        username=(settings.default_admin_username or "admin").strip(),
        display_name="系统超级管理员",
        password_hash=hash_password(settings.default_admin_password or "admin123"),
        role="admin",
        client_id=None,
        is_active=True,
    )
    db.add(admin)
    await db.commit()


def serialize_user(user: UserAccount) -> dict[str, Any]:
    return {
        "id": user.id,
        "username": user.username,
        "display_name": user.display_name or user.username,
        "role": user.role,
        "client_id": user.client_id,
        "is_active": user.is_active,
        "last_login_at": user.last_login_at.isoformat() if user.last_login_at else None,
    }


async def check_client_edge_nodes_revoked(db: AsyncSession, user: UserAccount) -> str | None:
    """账号 + Mac mini 轻节点联动熔断检查：
    若该客户账号已绑定 Mac mini 边端节点，且名下全部节点均已被云端吊销（revoked），则返回熔断原因。
    """
    if user.role != "client_user" or user.client_id is None:
        return None
    nodes = (
        await db.scalars(select(EdgeNode).where(EdgeNode.client_id == int(user.client_id)))
    ).all()
    if not nodes:
        return None
    if all(n.status == "revoked" for n in nodes):
        reason = next((n.revoked_reason for n in nodes if n.revoked_reason), "管理员已吊销授权")
        return f"该客户绑定的 Mac mini 节点已被云端吊销（{reason}），访问已熔断，请联系管理员恢复授权"
    return None


async def resolve_authenticated_user(
    authorization: str | None,
    db: AsyncSession,
    *,
    enforce_required: bool = True,
) -> UserAccount | None:
    """解析 Bearer Token 并验证账号可用性与 Mac mini 节点联动熔断状态。"""
    settings = get_settings()
    raw = (authorization or "").strip()
    token = raw[7:].strip() if raw.lower().startswith("bearer ") else ""
    if not token:
        if enforce_required and (settings.auth_enforcement_mode or "required").strip().lower() == "required":
            raise HTTPException(status_code=401, detail="请先通过云端账号登录鉴权后再使用系统")
        return None
    claims = decode_access_token(token)
    user = await db.scalar(select(UserAccount).where(UserAccount.id == int(claims["uid"]), UserAccount.is_active.is_(True)))
    if not user:
        raise HTTPException(status_code=401, detail="账号不存在或已停用，请联系管理员")
    revoked_msg = await check_client_edge_nodes_revoked(db, user)
    if revoked_msg:
        raise HTTPException(status_code=403, detail=revoked_msg)
    return user


async def get_optional_current_user(
    authorization: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
) -> UserAccount | None:
    """解析当前登录用户；若处于 required 强制登录模式且未传合法 Token 则返回 401。"""
    return await resolve_authenticated_user(authorization, db, enforce_required=True)


async def require_admin_user(
    user: UserAccount | None = Depends(get_optional_current_user),
) -> UserAccount | None:
    """管理员权限校验：若已登录但为 client_user 则拒绝；未登录时仅在 optional 开发模式下放行。"""
    if user is not None and user.role != "admin":
        raise HTTPException(status_code=403, detail="仅管理员可执行该操作")
    return user


def assert_client_access(user: UserAccount | None, target_client_id: int) -> None:
    """强制多租户隔离：client_user 绝对禁止访问其他客户的数据与知识库。"""
    if user is not None and user.role != "admin":
        if user.client_id is None or int(user.client_id) != int(target_client_id):
            raise HTTPException(status_code=403, detail="无权访问其他出海客户的数据与知识库")


# 云端全局鉴权白名单（无需用户 Bearer Token；其中边端接口走独立 Ed25519 + 硬件指纹 edge.* 令牌）
_AUTH_EXEMPT_EXACT_PATHS = {
    "/health",
    "/docs",
    "/openapi.json",
    "/redoc",
    "/api/auth/login",
    "/api/auth/me",
    "/api/license/status",
    "/api/edge/heartbeat",
    "/api/edge/pair/claim",
    "/api/edge/claim",
    "/api/edge/artifacts",
    "/api/edge/ws",
    "/api/a2a/tools-schema",
    "/api/a2a/tasks",
}


def _is_auth_exempt_path(path: str) -> bool:
    if path in _AUTH_EXEMPT_EXACT_PATHS:
        return True
    if not path.startswith("/api/"):
        return True
    # 边端节点回传结果接口（/api/edge/jobs/{id}/report）走独立 edge.* 硬件指纹令牌
    if path.startswith("/api/edge/jobs/") and path.endswith("/report"):
        return True
    return False


class CloudAuthEnforcementMiddleware(BaseHTTPMiddleware):
    """全局云端登录鉴权与账号/节点联动熔断中间件。

    当 AUTH_ENFORCEMENT_MODE=required 时，拦截所有未登录、Token 过期、账号已停用、
    或名下绑定 Mac mini 节点已被全部吊销的 /api/* 请求，确保用户在 Mac mini 上
    必须先通过云端 API 登录鉴权后才可进入系统使用。
    """

    async def dispatch(self, request, call_next):
        if request.method.upper() == "OPTIONS":
            return await call_next(request)
        settings = get_settings()
        if (settings.auth_enforcement_mode or "required").strip().lower() != "required":
            return await call_next(request)
        if _is_auth_exempt_path(request.url.path):
            return await call_next(request)

        auth_header = request.headers.get("authorization")
        factory = get_session_factory()
        tok_cid = None
        tok_role = None
        try:
            async with factory() as db:
                user = await resolve_authenticated_user(auth_header, db, enforce_required=True)
            request.state.current_user_id = user.id if user else None
            request.state.current_user_role = user.role if user else None
            request.state.current_user_client_id = user.client_id if user else None
            tok_cid = EDGE_TARGET_CLIENT_ID.set(user.client_id if user else None)
            tok_role = EDGE_CALLER_ROLE.set(user.role if user else None)
        except HTTPException as exc:
            code = "CLIENT_NODES_REVOKED" if exc.status_code == 403 else "AUTH_REQUIRED"
            return JSONResponse(
                status_code=exc.status_code,
                content={"detail": exc.detail, "code": code},
            )
        try:
            return await call_next(request)
        finally:
            if tok_cid is not None:
                EDGE_TARGET_CLIENT_ID.reset(tok_cid)
            if tok_role is not None:
                EDGE_CALLER_ROLE.reset(tok_role)
