"""中心平台 ↔ 客户 Mac mini 轻量边端节点调度 API。

架构职责：
- 平台本体（Next.js + FastAPI + MySQL + 核心 Prompt/美区风控库）统一部署在己方云服务器；
- 客户 Mac mini 仅运行轻量级 Edge Agent（无平台源码、无数据库），通过本模块接口：
  1) 凭 Apple 硬件指纹 + Ed25519 License 发送心跳（POST /api/edge/heartbeat）换取短期边端 Token；
  2) 主动拉取仅归属自己 client_id 的任务（POST /api/edge/claim），绝不跨客户领单，也无需公网 IP；
  3) 在本机完成本地视频渲染（FFmpeg/HyperFrames/Google Flow）、多店铺防关联发布（静态住宅 IP/指纹环境）
     与私有成片本地存储（local_only 仅上报路径与 SHA-256，物理不出客户 Mac mini）；
  4) 支持管理员在中心平台一键吊销任意 Mac mini 轻节点。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, Header, HTTPException, Query, Request, UploadFile, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db, get_session_factory
from app.models.entities import ClientProfile, ClientStore, EdgeJob, EdgeNode, UserAccount
from app.services.auth_service import (
    assert_client_access,
    get_optional_current_user,
    require_admin_user,
)
from app.services.edge_rpc_hub import EdgeRPCError, edge_rpc_hub
from app.services.license_guard import verify_license_dict
from app.services.us_tiktok_compliance import run_us_tiktok_compliance_preflight

router = APIRouter(prefix="/api/edge", tags=["中心平台 ↔ 客户 Mac mini 轻节点调度"])

# 6 位短期自助配对码持久化存储（落盘至 storage_root/.edge_pairing_codes.json，后端重启或多 Worker 不丢失）
_PAIRING_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def _pairing_store_path() -> Path:
    root = get_settings().storage_root
    root.mkdir(parents=True, exist_ok=True)
    return root / ".edge_pairing_codes.json"


def _load_pair_codes() -> dict[str, dict[str, Any]]:
    path = _pairing_store_path()
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return {}
    except Exception:
        return {}
    now = datetime.now(UTC)
    active: dict[str, dict[str, Any]] = {}
    for code, item in raw.items():
        if not isinstance(item, dict):
            continue
        try:
            exp = datetime.fromisoformat(str(item.get("expires_at") or ""))
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=UTC)
            if exp > now:
                active[str(code).upper()] = item
        except Exception:
            continue
    return active


def _save_pair_codes(codes: dict[str, dict[str, Any]]) -> None:
    path = _pairing_store_path()
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(codes, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def reset_pairing_codes_for_tests() -> None:
    try:
        _pairing_store_path().unlink(missing_ok=True)
    except Exception:
        pass


def _issue_edge_token(machine_id: str, client_id: int, ttl_sec: int = 1800) -> str:
    secret = (get_settings().gateway_signing_secret or get_settings().auth_jwt_secret).strip()
    exp = int((datetime.now(UTC) + timedelta(seconds=max(60, ttl_sec))).timestamp())
    payload = {"m": machine_id, "cid": client_id, "exp": exp}
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    p_b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = hmac.new(secret.encode("utf-8"), p_b64.encode("ascii"), hashlib.sha256).digest()
    s_b64 = base64.urlsafe_b64encode(sig).decode("ascii").rstrip("=")
    return f"edge.{p_b64}.{s_b64}"


def _verify_edge_token(token: str) -> dict[str, Any]:
    secret = (get_settings().gateway_signing_secret or get_settings().auth_jwt_secret).strip()
    parts = (token or "").strip().split(".")
    if len(parts) != 3 or parts[0] != "edge":
        raise HTTPException(status_code=401, detail="无效的边端节点 Token")
    _, p_b64, s_b64 = parts
    expected = base64.urlsafe_b64encode(
        hmac.new(secret.encode("utf-8"), p_b64.encode("ascii"), hashlib.sha256).digest()
    ).decode("ascii").rstrip("=")
    if not hmac.compare_digest(expected, s_b64):
        raise HTTPException(status_code=401, detail="边端节点 Token 签名无效")
    pad = "=" * ((4 - len(p_b64) % 4) % 4)
    claims = json.loads(base64.urlsafe_b64decode(p_b64 + pad).decode("utf-8"))
    if int(claims.get("exp") or 0) <= int(datetime.now(UTC).timestamp()):
        raise HTTPException(status_code=401, detail="边端节点 Token 已过期，请重新心跳")
    return claims


async def _require_active_edge_node(
    x_edge_token: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
) -> EdgeNode:
    if not x_edge_token:
        raise HTTPException(status_code=401, detail="缺少 X-Edge-Token 请求头")
    claims = _verify_edge_token(x_edge_token)
    node = await db.scalar(select(EdgeNode).where(EdgeNode.machine_id == str(claims["m"])))
    if not node:
        raise HTTPException(status_code=403, detail="边端节点未注册")
    if node.status == "revoked":
        raise HTTPException(status_code=403, detail=f"该 Mac mini 节点已被远程吊销：{node.revoked_reason or '已停用'}")
    return node


class RegisterEdgeNodeRequest(BaseModel):
    machine_id: str = Field(..., min_length=6, max_length=96)
    client_id: int
    node_name: str = Field(default="客户 Mac mini 轻节点", max_length=128)
    local_storage_policy: str = Field(default="local_only", pattern="^(local_only|sync_preview)$")
    capabilities: list[str] = Field(default_factory=lambda: ["render_video", "store_publish", "local_vault"])
    vault_root_hint: str = Field(default="~/AIVF_ClientVault", max_length=255)


class EdgeHeartbeatRequest(BaseModel):
    machine_id: str
    hw_model: str = ""
    license: dict[str, Any] | None = None


class CreateEdgeJobRequest(BaseModel):
    client_id: int
    job_type: str = Field(default="render_video", pattern="^(render_video|store_publish|local_vault_archive)$")
    title: str = Field(..., min_length=1, max_length=255)
    video_task_id: int | None = None
    store_id: int | None = None
    payload: dict[str, Any] = Field(default_factory=dict)


class ReportEdgeJobRequest(BaseModel):
    status: str = Field(..., pattern="^(RUNNING|COMPLETED|FAILED)$")
    progress_pct: int = Field(default=50, ge=0, le=100)
    progress_message: str = Field(default="")
    local_output_path: str | None = None
    local_output_sha256: str | None = None
    preview_video_url: str | None = None
    publish_receipt: dict[str, Any] = Field(default_factory=dict)
    error_message: str | None = None


class RevokeNodeRequest(BaseModel):
    reason: str = Field(default="管理员远程停用该 Mac mini 节点", max_length=255)


class CreatePairCodeRequest(BaseModel):
    client_id: int | None = None
    local_storage_policy: str = Field(default="local_only", pattern="^(local_only|sync_preview)$")


class ClaimPairCodeRequest(BaseModel):
    pair_code: str = Field(..., min_length=4, max_length=16)
    machine_id: str = Field(..., min_length=6, max_length=96)
    hw_model: str = Field(default="", max_length=64)
    node_name: str = Field(default="客户本地 Google Flow 助手", max_length=128)


class EdgeGFlowLoginRequest(BaseModel):
    client_id: int | None = None
    machine_id: str | None = None
    profile: str = Field(default="", max_length=40)
    browser: str = Field(default="chrome", pattern="^(chrome|auto|internal)$")
    account: str = Field(default="", max_length=160)
    set_default: bool = True
    timeout_sec: int = Field(default=180, ge=30, le=300)


class EdgeGFlowProfileActionRequest(BaseModel):
    client_id: int | None = None
    machine_id: str | None = None
    profile: str = Field(default="", max_length=40)


def _serialize_node(n: EdgeNode) -> dict[str, Any]:
    return {
        "id": n.id,
        "machine_id": n.machine_id,
        "client_id": n.client_id,
        "node_name": n.node_name,
        "hw_model": n.hw_model,
        "status": n.status,
        "revoked_reason": n.revoked_reason,
        "capabilities": n.capabilities_json or [],
        "local_storage_policy": n.local_storage_policy,
        "vault_root_hint": n.vault_root_hint,
        "last_heartbeat_at": n.last_heartbeat_at.isoformat() if n.last_heartbeat_at else None,
        "created_at": n.created_at.isoformat() if n.created_at else None,
    }


def _serialize_job(j: EdgeJob) -> dict[str, Any]:
    return {
        "id": j.id,
        "client_id": j.client_id,
        "node_machine_id": j.node_machine_id,
        "job_type": j.job_type,
        "video_task_id": j.video_task_id,
        "store_id": j.store_id,
        "title": j.title,
        "payload": j.payload_json or {},
        "status": j.status,
        "progress_pct": j.progress_pct,
        "progress_message": j.progress_message,
        "local_output_path": j.local_output_path,
        "local_output_sha256": j.local_output_sha256,
        "preview_video_url": j.preview_video_url,
        "publish_receipt": j.publish_receipt_json or {},
        "error_message": j.error_message,
        "created_at": j.created_at.isoformat() if j.created_at else None,
        "updated_at": j.updated_at.isoformat() if j.updated_at else None,
    }


@router.get("/nodes")
async def list_edge_nodes(
    client_id: int | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
    user: UserAccount | None = Depends(get_optional_current_user),
):
    stmt = select(EdgeNode).order_by(EdgeNode.id.desc())
    if user is not None and user.role != "admin":
        if user.client_id is None:
            return []
        stmt = stmt.where(EdgeNode.client_id == user.client_id)
    elif client_id is not None:
        stmt = stmt.where(EdgeNode.client_id == client_id)
    rows = (await db.scalars(stmt)).all()
    return [_serialize_node(r) for r in rows]


@router.post("/nodes/register")
async def register_edge_node(
    payload: RegisterEdgeNodeRequest,
    db: AsyncSession = Depends(get_db),
    _admin: UserAccount | None = Depends(require_admin_user),
):
    """管理员将客户提供的 Mac mini 硬件指纹绑定到指定客户档案。"""
    cli = await db.scalar(select(ClientProfile).where(ClientProfile.id == payload.client_id))
    if not cli:
        raise HTTPException(status_code=404, detail="目标客户不存在")
    node = await db.scalar(select(EdgeNode).where(EdgeNode.machine_id == payload.machine_id.strip()))
    if node:
        node.client_id = payload.client_id
        node.node_name = payload.node_name.strip()
        node.local_storage_policy = payload.local_storage_policy
        node.capabilities_json = payload.capabilities
        node.vault_root_hint = payload.vault_root_hint.strip()
        if node.status == "revoked":
            node.status = "offline"
            node.revoked_reason = ""
    else:
        node = EdgeNode(
            machine_id=payload.machine_id.strip(),
            client_id=payload.client_id,
            node_name=payload.node_name.strip(),
            local_storage_policy=payload.local_storage_policy,
            capabilities_json=payload.capabilities,
            vault_root_hint=payload.vault_root_hint.strip(),
            status="offline",
        )
        db.add(node)
    await db.commit()
    await db.refresh(node)
    return _serialize_node(node)


@router.post("/nodes/{machine_id}/revoke")
async def revoke_edge_node(
    machine_id: str,
    payload: RevokeNodeRequest,
    db: AsyncSession = Depends(get_db),
    _admin: UserAccount | None = Depends(require_admin_user),
):
    node = await db.scalar(select(EdgeNode).where(EdgeNode.machine_id == machine_id))
    if not node:
        raise HTTPException(status_code=404, detail="边端节点不存在")
    node.status = "revoked"
    node.revoked_reason = payload.reason.strip()
    await db.commit()
    await db.refresh(node)
    return _serialize_node(node)


@router.post("/nodes/{machine_id}/restore")
async def restore_edge_node(
    machine_id: str,
    db: AsyncSession = Depends(get_db),
    _admin: UserAccount | None = Depends(require_admin_user),
):
    node = await db.scalar(select(EdgeNode).where(EdgeNode.machine_id == machine_id))
    if not node:
        raise HTTPException(status_code=404, detail="边端节点不存在")
    node.status = "offline"
    node.revoked_reason = ""
    await db.commit()
    await db.refresh(node)
    return _serialize_node(node)


@router.post("/heartbeat")
async def edge_node_heartbeat(
    req: EdgeHeartbeatRequest,
    db: AsyncSession = Depends(get_db),
):
    """客户 Mac mini 轻节点心跳认证：校验硬件指纹注册状态与可选 Ed25519 License，签发短期边端 Token。"""
    node = await db.scalar(select(EdgeNode).where(EdgeNode.machine_id == req.machine_id.strip()))
    if not node:
        raise HTTPException(status_code=403, detail="该 Mac mini 尚未在中心平台登记绑定")
    if node.status == "revoked":
        raise HTTPException(status_code=403, detail=f"该 Mac mini 已被中心平台远程吊销：{node.revoked_reason}")

    pub_key = (get_settings().license_public_key_b64 or "").strip()
    if pub_key:
        if not req.license:
            raise HTTPException(status_code=403, detail="中心平台已开启 Ed25519 校验，请携带 license.lic 载荷")
        vres = verify_license_dict(req.license, pub_key, req.machine_id.strip())
        if not vres.valid:
            raise HTTPException(status_code=403, detail=f"License 验签失败 ({vres.code}): {vres.reason}")

    node.status = "online"
    if req.hw_model:
        node.hw_model = req.hw_model[:64]
    node.last_heartbeat_at = datetime.now(UTC).replace(tzinfo=None)
    await db.commit()
    await db.refresh(node)

    ttl = max(60, int(get_settings().gateway_token_ttl_sec or 1800))
    return {
        "status": "online",
        "edge_token": _issue_edge_token(node.machine_id, node.client_id, ttl_sec=ttl),
        "token_ttl_sec": ttl,
        "client_id": node.client_id,
        "local_storage_policy": node.local_storage_policy,
        "vault_root_hint": node.vault_root_hint,
    }


@router.get("/jobs")
async def list_edge_jobs(
    client_id: int | None = Query(default=None),
    limit: int = Query(default=40, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    user: UserAccount | None = Depends(get_optional_current_user),
):
    stmt = select(EdgeJob).order_by(EdgeJob.id.desc()).limit(limit)
    if user is not None and user.role != "admin":
        if user.client_id is None:
            return []
        stmt = stmt.where(EdgeJob.client_id == user.client_id)
    elif client_id is not None:
        stmt = stmt.where(EdgeJob.client_id == client_id)
    rows = (await db.scalars(stmt)).all()
    return [_serialize_job(r) for r in rows]


@router.post("/jobs")
async def create_edge_job(
    payload: CreateEdgeJobRequest,
    db: AsyncSession = Depends(get_db),
    user: UserAccount | None = Depends(get_optional_current_user),
):
    """下发边端执行任务到客户专属 Mac mini 队列（发布类任务强制执行美区合规门禁 + 店铺日发上限检查）。"""
    assert_client_access(user, payload.client_id)
    cli = await db.scalar(select(ClientProfile).where(ClientProfile.id == payload.client_id))
    if not cli:
        raise HTTPException(status_code=404, detail="客户不存在")

    job_payload = dict(payload.payload or {})

    # 需求 2：多店铺防关联发布任务 -> 强制美区合规预检 + 每日发布上限控制（防 CHR 扣分）
    if payload.job_type == "store_publish":
        if not payload.store_id:
            raise HTTPException(status_code=400, detail="多店铺发布任务必须指定 store_id（防关联隔离）")
        store = await db.scalar(
            select(ClientStore).where(ClientStore.id == payload.store_id, ClientStore.client_id == payload.client_id)
        )
        if not store:
            raise HTTPException(status_code=404, detail="指定店铺不存在或不属于该客户")

        day_start = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)
        today_cnt = await db.scalar(
            select(func.count(EdgeJob.id)).where(
                EdgeJob.store_id == store.id,
                EdgeJob.job_type == "store_publish",
                EdgeJob.status != "CANCELED",
                EdgeJob.created_at >= day_start,
            )
        )
        if int(today_cnt or 0) >= int(store.daily_post_limit or 3):
            raise HTTPException(
                status_code=429,
                detail=f"店铺「{store.store_name}」今日已达防风控发布上限（{today_cnt}/{store.daily_post_limit} 条/日，防止触发美区 CHR 限流）",
            )

        caption = str(job_payload.get("caption") or payload.title or "")
        pf = run_us_tiktok_compliance_preflight(
            text=caption,
            product_name=str(job_payload.get("product_name") or ""),
            product_category=cli.product_category,
            client_rules=cli.compliance_rules_json or {},
        )
        if not pf["passed"]:
            raise HTTPException(
                status_code=422,
                detail={
                    "message": "发布文案未通过美区 TikTok 合规预检，已拦截禁止下发至店铺发布",
                    "compliance": pf,
                },
            )

        job_payload["store_name"] = store.store_name
        job_payload["store_platform"] = store.platform
        job_payload["proxy_profile_tag"] = store.proxy_profile_tag
        job_payload["compliance_score"] = pf["score"]

    job = EdgeJob(
        client_id=payload.client_id,
        job_type=payload.job_type,
        video_task_id=payload.video_task_id,
        store_id=payload.store_id,
        title=payload.title.strip(),
        payload_json=job_payload,
        status="PENDING",
        progress_pct=0,
        progress_message="已进入该客户专属 Mac mini 边端队列，等待轻节点拉取...",
    )
    db.add(job)
    await db.commit()
    await db.refresh(job)
    return _serialize_job(job)


@router.post("/artifacts")
async def upload_edge_artifact(
    file: UploadFile = File(...),
    node: EdgeNode = Depends(_require_active_edge_node),
):
    """客户 Mac mini 轻节点上传本机生成的临时产物（如 Google Flow MP4/JPG），供云端继续后续剪辑/配音总装。"""
    import uuid
    from pathlib import Path

    settings = get_settings()
    raw_name = (file.filename or "artifact.bin").strip()
    ext = Path(raw_name).suffix.lower()
    if ext not in (".mp4", ".mov", ".webm", ".jpg", ".jpeg", ".png", ".webp", ".mp3", ".wav"):
        ext = ".bin"
    rel_dir = Path("edge_artifacts") / f"client_{int(node.client_id)}"
    target_dir = settings.storage_root / rel_dir
    target_dir.mkdir(parents=True, exist_ok=True)
    artifact_id = f"ea_{uuid.uuid4().hex[:16]}"
    target_path = target_dir / f"{artifact_id}{ext}"

    hasher = hashlib.sha256()
    total_bytes = 0
    with target_path.open("wb") as out_f:
        while True:
            chunk = await file.read(1024 * 1024)
            if not chunk:
                break
            out_f.write(chunk)
            hasher.update(chunk)
            total_bytes += len(chunk)

    if total_bytes <= 0:
        target_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail="上传的边端产物文件为空")

    rel_path = (rel_dir / f"{artifact_id}{ext}").as_posix()
    return {
        "artifact_id": artifact_id,
        "rel_path": rel_path,
        "size_bytes": total_bytes,
        "sha256": hasher.hexdigest(),
    }


@router.get("/rpc-status")
async def get_edge_rpc_status(
    client_id: int | None = Query(default=None),
    user: UserAccount | None = Depends(get_optional_current_user),
):
    """查询当前通过 WSS 长连接在线、可承接实时 CLIProxy / Google Flow 路由的 Mac mini 节点。"""
    eff_cid = client_id
    if user is not None and user.role != "admin":
        eff_cid = user.client_id
    sessions = edge_rpc_hub.list_online_summary(client_id=eff_cid)
    return {"online_count": len(sessions), "sessions": sessions}


@router.websocket("/ws")
async def edge_node_websocket(websocket: WebSocket):
    """客户 Mac mini 轻节点实时 WSS RPC 长连接通道（凭 heartbeat 签发的 edge.* 令牌鉴权）。"""
    token = (websocket.query_params.get("token") or websocket.headers.get("x-edge-token") or "").strip()
    if not token:
        await websocket.close(code=4401, reason="缺少边端令牌")
        return
    try:
        claims = _verify_edge_token(token)
        machine_id = str(claims["m"])
    except HTTPException as exc:
        await websocket.close(code=4401, reason=str(exc.detail or "边端令牌无效"))
        return

    factory = get_session_factory()
    async with factory() as db:
        node = await db.scalar(select(EdgeNode).where(EdgeNode.machine_id == machine_id))
        if not node or node.status == "revoked":
            await websocket.close(code=4403, reason="节点未注册或已被吊销")
            return
        client_id = int(node.client_id)
        caps = list(node.capabilities_json or [])
        node.status = "online"
        node.last_heartbeat_at = datetime.now(UTC).replace(tzinfo=None)
        await db.commit()

    await websocket.accept()
    edge_rpc_hub.register(client_id=client_id, machine_id=machine_id, websocket=websocket, capabilities=caps)
    try:
        await websocket.send_json({"type": "welcome", "client_id": client_id, "machine_id": machine_id})
        while True:
            raw_msg = await websocket.receive_json()
            if not isinstance(raw_msg, dict):
                continue
            if raw_msg.get("type") == "ping":
                edge_rpc_hub.touch(client_id, machine_id)
                async with factory() as hb_db:
                    n = await hb_db.scalar(select(EdgeNode).where(EdgeNode.machine_id == machine_id))
                    if not n or n.status == "revoked":
                        await websocket.close(code=4403, reason="节点已被云端吊销")
                        return
                    n.status = "online"
                    n.last_heartbeat_at = datetime.now(UTC).replace(tzinfo=None)
                    await hb_db.commit()
                await websocket.send_json({"type": "pong"})
                continue
            edge_rpc_hub.handle_incoming_message(client_id, machine_id, raw_msg)
    except WebSocketDisconnect:
        pass
    finally:
        edge_rpc_hub.unregister(client_id=client_id, machine_id=machine_id, websocket=websocket)


@router.post("/claim")
async def claim_next_edge_job(
    node: EdgeNode = Depends(_require_active_edge_node),
    db: AsyncSession = Depends(get_db),
):
    """客户 Mac mini 轻节点主动拉取 1 条仅归属于自己 client_id 的待执行任务（严格多租户隔离）。"""
    node.status = "online"
    node.last_heartbeat_at = datetime.now(UTC).replace(tzinfo=None)

    job = await db.scalar(
        select(EdgeJob)
        .where(EdgeJob.client_id == node.client_id, EdgeJob.status == "PENDING")
        .order_by(EdgeJob.id.asc())
        .limit(1)
    )
    if not job:
        await db.commit()
        return {"job": None, "local_storage_policy": node.local_storage_policy}

    job.status = "CLAIMED"
    job.node_machine_id = node.machine_id
    job.progress_pct = 10
    job.progress_message = f"已被客户 Mac mini 节点 ({node.node_name}) 认领，开始本地执行..."
    await db.commit()
    await db.refresh(job)
    return {
        "job": _serialize_job(job),
        "local_storage_policy": node.local_storage_policy,
        "vault_root_hint": node.vault_root_hint,
    }


@router.post("/jobs/{job_id}/report")
async def report_edge_job_progress(
    job_id: int,
    req: ReportEdgeJobRequest,
    node: EdgeNode = Depends(_require_active_edge_node),
    db: AsyncSession = Depends(get_db),
):
    """客户 Mac mini 轻节点回传执行进度、本地保险箱路径/SHA-256 或多店铺发布回执。"""
    job = await db.scalar(select(EdgeJob).where(EdgeJob.id == job_id, EdgeJob.client_id == node.client_id))
    if not job:
        raise HTTPException(status_code=404, detail="任务不存在或不属于当前 Mac mini 绑定客户")

    job.status = req.status
    job.progress_pct = 100 if req.status == "COMPLETED" else req.progress_pct
    if req.progress_message:
        job.progress_message = req.progress_message[:255]
    if req.local_output_path is not None:
        job.local_output_path = req.local_output_path[:512]
    if req.local_output_sha256 is not None:
        job.local_output_sha256 = req.local_output_sha256[:64]
    # 严格遵守客户存储策略：local_only 模式下不保存公网成片 URL，仅留本机路径与哈希存证
    if req.preview_video_url is not None and node.local_storage_policy == "sync_preview":
        job.preview_video_url = req.preview_video_url[:512]
    if req.publish_receipt:
        job.publish_receipt_json = req.publish_receipt
    if req.error_message is not None:
        job.error_message = req.error_message[:1000]

    await db.commit()
    await db.refresh(job)
    return _serialize_job(job)


async def _resolve_effective_client_id(
    requested_client_id: int | None,
    user: UserAccount | None,
    db: AsyncSession,
) -> tuple[int | None, str]:
    """按严格多租户隔离解析当前请求允许访问的 client_id 与调用角色。"""
    if user is not None:
        if user.role != "admin":
            if user.client_id is None:
                raise HTTPException(status_code=403, detail="当前账号尚未绑定客户档案")
            if requested_client_id is not None and int(requested_client_id) != int(user.client_id):
                raise HTTPException(status_code=403, detail="无权操作其他客户的本地节点")
            return int(user.client_id), user.role
        # 管理员可指定 client_id；未指定时为 None（可访问自身或默认在线节点）
        if requested_client_id is not None:
            return int(requested_client_id), "admin"
        return None, "admin"

    # 未开启强制登录的本地单机/测试模式
    if requested_client_id is not None:
        return int(requested_client_id), "admin"
    first_cid = await db.scalar(select(ClientProfile.id).order_by(ClientProfile.id.asc()).limit(1))
    return (int(first_cid) if first_cid is not None else None), "admin"


@router.post("/pair/create")
async def create_edge_pair_code(
    payload: CreatePairCodeRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: UserAccount | None = Depends(get_optional_current_user),
):
    """为当前客户生成 6 位短期配对码，客户本机运行轻助手即可自助绑定（免管理员手填硬件指纹）。"""
    codes = _load_pair_codes()
    eff_cid, role = await _resolve_effective_client_id(payload.client_id, user, db)
    if eff_cid is None:
        first_cid = await db.scalar(select(ClientProfile.id).order_by(ClientProfile.id.asc()).limit(1))
        if first_cid is None:
            raise HTTPException(status_code=400, detail="请先在「客户与产品」中创建一个客户档案后再生成配对码")
        eff_cid = int(first_cid)

    cli = await db.scalar(select(ClientProfile).where(ClientProfile.id == eff_cid))
    if not cli:
        raise HTTPException(status_code=404, detail="目标客户不存在")

    code = ""
    for _ in range(10):
        cand = "".join(secrets.choice(_PAIRING_ALPHABET) for _ in range(6))
        if cand not in codes:
            code = cand
            break
    if not code:
        raise HTTPException(status_code=500, detail="生成配对码失败，请重试")

    expires_at = datetime.now(UTC) + timedelta(seconds=300)
    codes[code] = {
        "client_id": eff_cid,
        "created_by": user.username if user else role,
        "local_storage_policy": payload.local_storage_policy,
        "expires_at": expires_at.isoformat(),
    }
    _save_pair_codes(codes)
    base_url = str(request.base_url).rstrip("/")
    return {
        "pair_code": code,
        "client_id": eff_cid,
        "client_name": cli.name,
        "expires_in_sec": 300,
        "expires_at": expires_at.isoformat(),
        "cli_command": f"python3 deploy/mac_mini/edge_agent.py --server {base_url} --pair-code {code}",
    }


@router.post("/pair/claim")
async def claim_edge_pair_code(
    payload: ClaimPairCodeRequest,
    db: AsyncSession = Depends(get_db),
):
    """客户本地轻助手提交 6 位配对码与本机硬件指纹，自动完成 EdgeNode 绑定并签发短期 edge_token。"""
    codes = _load_pair_codes()
    code = payload.pair_code.strip().upper()
    entry = codes.pop(code, None)
    if not entry:
        raise HTTPException(status_code=400, detail="配对码无效或已过期，请在网页端重新生成")
    _save_pair_codes(codes)

    client_id = int(entry["client_id"])
    machine_id = payload.machine_id.strip()
    storage_policy = str(entry.get("local_storage_policy") or "local_only")
    now_naive = datetime.now(UTC).replace(tzinfo=None)

    node = await db.scalar(select(EdgeNode).where(EdgeNode.machine_id == machine_id))
    if node:
        if node.status == "revoked":
            raise HTTPException(status_code=403, detail=f"该设备已被管理员吊销：{node.revoked_reason or '已停用'}")
        node.client_id = client_id
        node.node_name = payload.node_name.strip() or node.node_name
        if payload.hw_model:
            node.hw_model = payload.hw_model.strip()[:64]
        node.local_storage_policy = storage_policy
        node.status = "online"
        node.last_heartbeat_at = now_naive
    else:
        node = EdgeNode(
            machine_id=machine_id,
            client_id=client_id,
            node_name=payload.node_name.strip() or "客户本地 Google Flow 助手",
            hw_model=payload.hw_model.strip()[:64],
            local_storage_policy=storage_policy,
            capabilities_json=["gflow_video", "gflow_image", "gflow_auth", "cliproxy_http", "render_video"],
            vault_root_hint="~/AIVF_ClientVault",
            status="online",
            last_heartbeat_at=now_naive,
        )
        db.add(node)

    await db.commit()
    await db.refresh(node)

    ttl = max(60, int(get_settings().gateway_token_ttl_sec or 1800))
    return {
        "status": "paired",
        "edge_token": _issue_edge_token(node.machine_id, node.client_id, ttl_sec=ttl),
        "token_ttl_sec": ttl,
        "client_id": node.client_id,
        "machine_id": node.machine_id,
        "node_name": node.node_name,
        "local_storage_policy": node.local_storage_policy,
    }


@router.get("/gflow/status")
async def get_edge_gflow_status(
    client_id: int | None = Query(default=None),
    machine_id: str | None = Query(default=None),
    refresh: bool = Query(default=False),
    include_credits: bool = Query(default=False),
    db: AsyncSession = Depends(get_db),
    user: UserAccount | None = Depends(get_optional_current_user),
):
    """查询当前客户在线本地节点的 Google Flow 登录状态、账号列表与剩余积分。"""
    eff_cid, role = await _resolve_effective_client_id(client_id, user, db)
    sessions = edge_rpc_hub.list_online_summary(client_id=eff_cid)
    if machine_id:
        sessions = [s for s in sessions if s["machine_id"] == machine_id]

    if not sessions:
        return {
            "online": False,
            "online_count": 0,
            "installed": False,
            "auth_ok": False,
            "active_machine_id": "",
            "active_profile": "",
            "active_account": "",
            "credits": None,
            "profiles": [],
            "message": "尚未连接本地 Google Flow 轻助手，请先点击「连接本地电脑」获取配对码",
            "nodes": [],
        }

    # 若指定刷新、请求查积分或首节点尚无缓存，则主动通过 WSS 实时探测一次
    target_mid = machine_id or sessions[0]["machine_id"]
    target_summary = next((s for s in sessions if s["machine_id"] == target_mid), sessions[0])
    if refresh or include_credits or target_summary.get("gflow_status") is None:
        prev_st = target_summary.get("gflow_status") if isinstance(target_summary.get("gflow_status"), dict) else None
        try:
            _, live_st = await edge_rpc_hub.call_machine(
                "gflow_auth_status",
                {"include_credits": include_credits},
                machine_id=target_mid,
                client_id=eff_cid,
                caller_role=role,
                timeout_sec=60.0 if include_credits else 35.0,
            )
            target_summary["gflow_status"] = live_st
        except EdgeRPCError as exc:
            if prev_st is not None:
                # 探活/查积分偶发超时时保留上次已确认状态，不把已登录误判为待登录
                kept = dict(prev_st)
                kept["message"] = f"{prev_st.get('message') or '本地轻助手在线'}（本次实时探测超时：{str(exc)[:100]}）"
                target_summary["gflow_status"] = kept
            else:
                target_summary["gflow_status"] = {
                    "installed": False,
                    "auth_ok": False,
                    "message": str(exc),
                    "profiles": [],
                }

    # 聚合展示优先取已登录节点，否则取目标节点
    chosen = next(
        (s for s in sessions if isinstance(s.get("gflow_status"), dict) and s["gflow_status"].get("auth_ok")),
        target_summary,
    )
    st = chosen.get("gflow_status") if isinstance(chosen.get("gflow_status"), dict) else {}
    return {
        "online": True,
        "online_count": len(sessions),
        "installed": bool(st.get("installed", False)),
        "auth_ok": bool(st.get("auth_ok", False)),
        "active_machine_id": chosen["machine_id"],
        "active_profile": str(st.get("active_profile") or ""),
        "active_account": str(st.get("active_account") or ""),
        "credits": st.get("credits"),
        "profiles": st.get("profiles") or [],
        "message": str(st.get("message") or "本地轻助手已在线"),
        "checked_at": st.get("checked_at"),
        "nodes": sessions,
    }


@router.post("/gflow/login")
async def trigger_edge_gflow_login(
    payload: EdgeGFlowLoginRequest,
    db: AsyncSession = Depends(get_db),
    user: UserAccount | None = Depends(get_optional_current_user),
):
    """通过 WSS 向客户在线本地轻助手下发登录指令，在本机弹出真实 Chrome 完成 Google Flow 登录。"""
    eff_cid, role = await _resolve_effective_client_id(payload.client_id, user, db)
    try:
        sess, res = await edge_rpc_hub.call_machine(
            "gflow_auth_login",
            {
                "profile": payload.profile.strip(),
                "browser": payload.browser,
                "account": payload.account.strip(),
                "set_default": payload.set_default,
                "timeout_sec": payload.timeout_sec,
            },
            machine_id=payload.machine_id,
            client_id=eff_cid,
            caller_role=role,
            timeout_sec=float(payload.timeout_sec) + 25.0,
        )
    except EdgeRPCError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    return {
        "machine_id": sess.machine_id,
        "client_id": sess.client_id,
        **res,
    }


@router.post("/gflow/renew")
async def trigger_edge_gflow_renew(
    payload: EdgeGFlowProfileActionRequest,
    db: AsyncSession = Depends(get_db),
    user: UserAccount | None = Depends(get_optional_current_user),
):
    """通过 WSS 无头刷新客户本机 Google Flow 会话（零积分消耗）。"""
    eff_cid, role = await _resolve_effective_client_id(payload.client_id, user, db)
    try:
        sess, res = await edge_rpc_hub.call_machine(
            "gflow_auth_renew",
            {"profile": payload.profile.strip()},
            machine_id=payload.machine_id,
            client_id=eff_cid,
            caller_role=role,
            timeout_sec=110.0,
        )
    except EdgeRPCError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {"machine_id": sess.machine_id, "client_id": sess.client_id, **res}


@router.post("/gflow/use-profile")
async def switch_edge_gflow_profile(
    payload: EdgeGFlowProfileActionRequest,
    db: AsyncSession = Depends(get_db),
    user: UserAccount | None = Depends(get_optional_current_user),
):
    """切换客户本机默认使用的 Google Flow Profile。"""
    if not payload.profile.strip():
        raise HTTPException(status_code=400, detail="请指定要切换的账号 Profile 名称")
    eff_cid, role = await _resolve_effective_client_id(payload.client_id, user, db)
    try:
        sess, res = await edge_rpc_hub.call_machine(
            "gflow_auth_use",
            {"profile": payload.profile.strip()},
            machine_id=payload.machine_id,
            client_id=eff_cid,
            caller_role=role,
            timeout_sec=35.0,
        )
    except EdgeRPCError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {"machine_id": sess.machine_id, "client_id": sess.client_id, **res}


@router.post("/gflow/logout")
async def logout_edge_gflow_profile(
    payload: EdgeGFlowProfileActionRequest,
    db: AsyncSession = Depends(get_db),
    user: UserAccount | None = Depends(get_optional_current_user),
):
    """退出客户本机指定的 Google Flow 账号会话。"""
    eff_cid, role = await _resolve_effective_client_id(payload.client_id, user, db)
    try:
        sess, res = await edge_rpc_hub.call_machine(
            "gflow_auth_logout",
            {"profile": payload.profile.strip()},
            machine_id=payload.machine_id,
            client_id=eff_cid,
            caller_role=role,
            timeout_sec=35.0,
        )
    except EdgeRPCError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {"machine_id": sess.machine_id, "client_id": sess.client_id, **res}
