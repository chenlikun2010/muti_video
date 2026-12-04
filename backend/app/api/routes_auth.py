"""统一登录与多客户账号管理 API。"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db
from app.models.entities import ClientProfile, UserAccount
from app.services.auth_service import (
    check_client_edge_nodes_revoked,
    create_access_token,
    hash_password,
    require_admin_user,
    resolve_authenticated_user,
    serialize_user,
    verify_password,
)

router = APIRouter(prefix="/api/auth", tags=["统一登录与多租户账号"])


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=64)
    password: str = Field(..., min_length=1, max_length=128)


class UserCreateRequest(BaseModel):
    username: str = Field(..., min_length=2, max_length=64)
    password: str = Field(..., min_length=6, max_length=128)
    display_name: str = Field(default="", max_length=128)
    role: str = Field(default="client_user", pattern="^(admin|client_user)$")
    client_id: int | None = None


class UserStatusUpdateRequest(BaseModel):
    is_active: bool


@router.post("/login")
async def login(payload: LoginRequest, db: AsyncSession = Depends(get_db)):
    user = await db.scalar(select(UserAccount).where(UserAccount.username == payload.username.strip()))
    if not user or not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    if not user.is_active:
        raise HTTPException(status_code=403, detail="该账号已被管理员停用，无法登录")
    revoked_msg = await check_client_edge_nodes_revoked(db, user)
    if revoked_msg:
        raise HTTPException(status_code=403, detail=revoked_msg)
    user.last_login_at = datetime.now(UTC).replace(tzinfo=None)
    await db.commit()
    await db.refresh(user)
    token = create_access_token(user)
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": serialize_user(user),
    }


@router.get("/me")
async def get_me(
    authorization: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
):
    settings = get_settings()
    try:
        user = await resolve_authenticated_user(authorization, db, enforce_required=False)
    except HTTPException as exc:
        return {
            "authenticated": False,
            "auth_enforcement_mode": settings.auth_enforcement_mode,
            "user": None,
            "revoked_reason": str(exc.detail or "登录会话已失效，请重新登录"),
        }
    return {
        "authenticated": user is not None,
        "auth_enforcement_mode": settings.auth_enforcement_mode,
        "user": serialize_user(user) if user is not None else None,
        "revoked_reason": "",
    }


@router.get("/users")
async def list_users(
    _admin: UserAccount | None = Depends(require_admin_user),
    db: AsyncSession = Depends(get_db),
):
    rows = (await db.scalars(select(UserAccount).order_by(UserAccount.id.asc()))).all()
    return [serialize_user(r) for r in rows]


@router.post("/users")
async def create_user(
    payload: UserCreateRequest,
    _admin: UserAccount | None = Depends(require_admin_user),
    db: AsyncSession = Depends(get_db),
):
    uname = payload.username.strip()
    exists = await db.scalar(select(UserAccount).where(UserAccount.username == uname))
    if exists:
        raise HTTPException(status_code=409, detail=f"用户名已存在: {uname}")
    if payload.role == "client_user" and payload.client_id is not None:
        cli = await db.scalar(select(ClientProfile).where(ClientProfile.id == payload.client_id))
        if not cli:
            raise HTTPException(status_code=404, detail=f"关联客户 #{payload.client_id} 不存在")
    user = UserAccount(
        username=uname,
        display_name=(payload.display_name or uname).strip(),
        password_hash=hash_password(payload.password),
        role=payload.role,
        client_id=payload.client_id if payload.role == "client_user" else None,
        is_active=True,
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)
    return serialize_user(user)


@router.post("/users/{user_id}/status")
async def update_user_status(
    user_id: int,
    payload: UserStatusUpdateRequest,
    admin: UserAccount | None = Depends(require_admin_user),
    db: AsyncSession = Depends(get_db),
):
    target = await db.scalar(select(UserAccount).where(UserAccount.id == user_id))
    if not target:
        raise HTTPException(status_code=404, detail="账号不存在")
    if admin is not None and int(admin.id) == int(target.id) and not payload.is_active:
        raise HTTPException(status_code=400, detail="不能停用当前正在使用的管理员账号")
    target.is_active = bool(payload.is_active)
    await db.commit()
    await db.refresh(target)
    return serialize_user(target)
