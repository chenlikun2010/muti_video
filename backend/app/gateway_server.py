"""己方云端统一 API 代理网关与 Mac mini 硬件授权中心（仅部署在己方云服务器）。

核心能力：
1. 接收各客户 Mac mini 的 Apple 硬件指纹 + Ed25519 License 心跳（POST /api/gateway/heartbeat），
   校验签名与吊销状态后签发短期 HMAC-SHA256 访问 Token（默认 30 分钟有效）；
2. 统一托管真实上游 API Key（CLIProxy / OpenAI / Gemini / MiniMax），客户 Mac mini 硬盘零明文上游 Key；
3. 按客户 Mac mini 维度实时统计 API 调用额度与月度配额熔断（超额返回 429）；
4. 支持己方管理员一键远程吊销（POST /api/gateway/admin/revoke）或续费恢复，被吊销机器立即失去代理调用权限。

启动命令（己方云服务器）：
  uvicorn app.gateway_server:app --app-dir backend --host 0.0.0.0 --port 8400
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.core.config import get_settings
from app.services.license_guard import verify_license_dict

logger = logging.getLogger(__name__)


def _now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


class GatewayStateStore:
    """持久化存储各客户 Mac mini 授权、配额与远程吊销状态（带异步锁与原子写）。"""

    def __init__(self, state_path: Path) -> None:
        self.state_path = state_path
        self._lock = asyncio.Lock()
        self._state: dict[str, Any] = {"devices": {}}
        self._load()

    def _load(self) -> None:
        if self.state_path.exists():
            try:
                data = json.loads(self.state_path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("devices"), dict):
                    self._state = data
            except Exception as exc:
                logger.warning("读取网关状态文件失败，初始化空状态: %s", exc)

    def _save(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.state_path)

    async def upsert_device(self, machine_id: str, fields: dict[str, Any]) -> dict[str, Any]:
        async with self._lock:
            devices = self._state.setdefault("devices", {})
            cur = dict(devices.get(machine_id) or {})
            cur.setdefault("machine_id", machine_id)
            cur.setdefault("status", "active")
            cur.setdefault("quota_limit", 5000)
            cur.setdefault("quota_used", 0)
            cur.setdefault("created_at", _now_iso())
            cur.update(fields)
            cur["updated_at"] = _now_iso()
            devices[machine_id] = cur
            self._save()
            return dict(cur)

    async def get_device(self, machine_id: str) -> dict[str, Any] | None:
        async with self._lock:
            row = (self._state.get("devices") or {}).get(machine_id)
            return dict(row) if isinstance(row, dict) else None

    async def list_devices(self) -> list[dict[str, Any]]:
        async with self._lock:
            return [dict(v) for v in (self._state.get("devices") or {}).values()]

    async def consume_quota(self, machine_id: str, units: int = 1) -> tuple[bool, int, str]:
        async with self._lock:
            devices = self._state.setdefault("devices", {})
            dev = devices.get(machine_id)
            if not dev:
                return False, 0, "设备未注册，请先发送合法心跳"
            if dev.get("status") != "active":
                return False, 0, f"设备已被远程停用 ({dev.get('revoked_reason') or dev.get('status')})"
            limit = int(dev.get("quota_limit") or 0)
            used = int(dev.get("quota_used") or 0)
            if limit > 0 and used + units > limit:
                return False, max(0, limit - used), f"本月代理配额已耗尽 ({used}/{limit})"
            dev["quota_used"] = used + units
            dev["last_api_call_at"] = _now_iso()
            self._save()
            rem = max(0, limit - dev["quota_used"]) if limit > 0 else 999999
            return True, rem, "OK"


class HeartbeatRequest(BaseModel):
    machine_id: str
    hw_model: str = ""
    license: dict[str, Any]


class AdminRegisterDeviceRequest(BaseModel):
    machine_id: str
    client_id: str
    client_name: str = ""
    quota_limit: int = Field(default=5000, ge=0)
    status: str = Field(default="active", pattern="^(active|revoked|suspended)$")


class AdminRevokeRequest(BaseModel):
    machine_id: str
    reason: str = "服务已到期或管理员主动停用"


def _issue_short_token(signing_secret: str, machine_id: str, client_id: str, ttl_sec: int) -> str:
    exp = int((datetime.now(UTC) + timedelta(seconds=max(60, ttl_sec))).timestamp())
    payload = {"m": machine_id, "c": client_id, "exp": exp}
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    p_b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = hmac.new(signing_secret.encode("utf-8"), p_b64.encode("ascii"), hashlib.sha256).digest()
    s_b64 = base64.urlsafe_b64encode(sig).decode("ascii").rstrip("=")
    return f"gw.{p_b64}.{s_b64}"


def _verify_short_token(signing_secret: str, token: str) -> dict[str, Any]:
    parts = (token or "").strip().split(".")
    if len(parts) != 3 or parts[0] != "gw":
        raise HTTPException(status_code=401, detail="无效的网关短期 Token 格式")
    _, p_b64, s_b64 = parts
    expected_sig = hmac.new(signing_secret.encode("utf-8"), p_b64.encode("ascii"), hashlib.sha256).digest()
    expected_b64 = base64.urlsafe_b64encode(expected_sig).decode("ascii").rstrip("=")
    if not hmac.compare_digest(expected_b64, s_b64):
        raise HTTPException(status_code=401, detail="网关短期 Token 签名校验失败")
    pad = "=" * ((4 - len(p_b64) % 4) % 4)
    try:
        payload = json.loads(base64.urlsafe_b64decode(p_b64 + pad).decode("utf-8"))
    except Exception as exc:
        raise HTTPException(status_code=401, detail=f"网关 Token 载荷损坏: {exc}") from exc
    if int(payload.get("exp") or 0) <= int(datetime.now(UTC).timestamp()):
        raise HTTPException(status_code=401, detail="网关短期 Token 已过期，请重新心跳刷新")
    return payload


def create_gateway_app(
    *,
    state_file: Path | None = None,
    upstream_transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    settings = get_settings()
    store = GatewayStateStore(state_file or Path(settings.gateway_state_file))
    signing_secret = (settings.gateway_signing_secret or "").strip() or secrets.token_hex(32)

    gw_app = FastAPI(
        title="AI 视频工厂 · 云端统一 API 代理网关与授权中心",
        description="集中托管上游 AI 模型密钥，签发 Mac mini 硬件指纹短期 Token，支持配额管控与远程一键吊销",
        version="1.0.0",
    )

    def _require_admin(x_gateway_admin_secret: str | None) -> None:
        cfg_secret = (get_settings().gateway_admin_secret or "").strip()
        if not cfg_secret:
            raise HTTPException(status_code=503, detail="网关未配置 GATEWAY_ADMIN_SECRET，禁止调用管理接口")
        if not hmac.compare_digest(cfg_secret, (x_gateway_admin_secret or "").strip()):
            raise HTTPException(status_code=401, detail="管理员密钥校验失败")

    def _extract_bearer(authorization: str | None) -> str:
        raw = (authorization or "").strip()
        if raw.lower().startswith("bearer "):
            return raw[7:].strip()
        raise HTTPException(status_code=401, detail="缺少 Authorization: Bearer <short_lived_token>")

    @gw_app.get("/health")
    async def gateway_health():
        return {"status": "ok", "service": "cloud_api_gateway"}

    @gw_app.post("/api/gateway/heartbeat")
    async def device_heartbeat(req: HeartbeatRequest):
        cur_settings = get_settings()
        pub_key = (cur_settings.license_public_key_b64 or "").strip()
        v_res = verify_license_dict(req.license, pub_key, req.machine_id)
        if not v_res.valid:
            raise HTTPException(status_code=403, detail=f"License 校验失败 ({v_res.code}): {v_res.reason}")

        existing = await store.get_device(req.machine_id)
        if existing and existing.get("status") in ("revoked", "suspended"):
            return Response(
                status_code=403,
                media_type="application/json",
                content=json.dumps(
                    {
                        "status": existing["status"],
                        "message": existing.get("revoked_reason") or "该设备授权已被远程吊销",
                    },
                    ensure_ascii=False,
                ),
            )

        payload = v_res.payload
        dev = await store.upsert_device(
            req.machine_id,
            {
                "client_id": str(payload.get("client_id") or "unknown"),
                "client_name": str(payload.get("client_name") or ""),
                "license_id": str(payload.get("license_id") or ""),
                "hw_model": req.hw_model,
                "expires_at": payload.get("expires_at"),
                "last_heartbeat_at": _now_iso(),
            },
        )
        ttl = max(60, int(cur_settings.gateway_token_ttl_sec or 1800))
        token = _issue_short_token(signing_secret, req.machine_id, dev["client_id"], ttl)
        limit = int(dev.get("quota_limit") or 0)
        used = int(dev.get("quota_used") or 0)
        remaining = max(0, limit - used) if limit > 0 else 999999
        return {
            "status": "active",
            "message": "硬件指纹与授权校验通过",
            "short_lived_token": token,
            "token_ttl_sec": ttl,
            "quota_remaining": remaining,
        }

    @gw_app.post("/api/gateway/admin/devices")
    async def admin_register_device(
        req: AdminRegisterDeviceRequest,
        x_gateway_admin_secret: str | None = Header(default=None),
    ):
        _require_admin(x_gateway_admin_secret)
        return await store.upsert_device(
            req.machine_id,
            {
                "client_id": req.client_id,
                "client_name": req.client_name,
                "quota_limit": req.quota_limit,
                "status": req.status,
                "revoked_reason": "",
            },
        )

    @gw_app.post("/api/gateway/admin/revoke")
    async def admin_revoke_device(
        req: AdminRevokeRequest,
        x_gateway_admin_secret: str | None = Header(default=None),
    ):
        _require_admin(x_gateway_admin_secret)
        return await store.upsert_device(
            req.machine_id,
            {"status": "revoked", "revoked_reason": req.reason, "revoked_at": _now_iso()},
        )

    @gw_app.post("/api/gateway/admin/restore")
    async def admin_restore_device(
        req: AdminRevokeRequest,
        x_gateway_admin_secret: str | None = Header(default=None),
    ):
        _require_admin(x_gateway_admin_secret)
        return await store.upsert_device(
            req.machine_id,
            {"status": "active", "revoked_reason": "", "restored_at": _now_iso()},
        )

    @gw_app.get("/api/gateway/admin/devices")
    async def admin_list_devices(x_gateway_admin_secret: str | None = Header(default=None)):
        _require_admin(x_gateway_admin_secret)
        devs = await store.list_devices()
        return {"total": len(devs), "devices": devs}

    async def _proxy_request(
        request: Request,
        target_base: str,
        target_path: str,
        upstream_api_key: str,
        authorization: str | None,
    ) -> Response:
        token = _extract_bearer(authorization)
        claims = _verify_short_token(signing_secret, token)
        machine_id = str(claims["m"])
        ok, _rem, msg = await store.consume_quota(machine_id, units=1)
        if not ok:
            status_code = 429 if "配额" in msg else 403
            raise HTTPException(status_code=status_code, detail=msg)

        if not target_base.strip():
            raise HTTPException(status_code=503, detail="云端代理网关未配置目标上游地址")
        url = f"{target_base.rstrip('/')}/{target_path.lstrip('/')}"
        if request.url.query:
            url = f"{url}?{request.url.query}"

        raw_body = await request.body()
        fwd_headers = {
            "Authorization": f"Bearer {upstream_api_key}",
            "Content-Type": request.headers.get("content-type", "application/json"),
        }
        client_kwargs: dict[str, Any] = {"timeout": 120.0}
        if upstream_transport is not None:
            client_kwargs["transport"] = upstream_transport
        async with httpx.AsyncClient(**client_kwargs) as client:
            up_resp = await client.request(
                method=request.method,
                url=url,
                headers=fwd_headers,
                content=raw_body,
            )
        return Response(
            content=up_resp.content,
            status_code=up_resp.status_code,
            media_type=up_resp.headers.get("content-type", "application/json"),
        )

    @gw_app.api_route("/v1/{subpath:path}", methods=["GET", "POST"])
    async def proxy_cliproxy_v1(
        subpath: str,
        request: Request,
        authorization: str | None = Header(default=None),
    ):
        """统一代理 OpenAI / CLIProxy 兼容协议（剧本/生图/多模态），由云端注入真实 CLIPROXY_API_KEY。"""
        cur = get_settings()
        return await _proxy_request(
            request=request,
            target_base=cur.cliproxy_api_base,
            target_path=subpath,
            upstream_api_key=cur.cliproxy_api_key,
            authorization=authorization,
        )

    @gw_app.api_route("/minimax/{subpath:path}", methods=["GET", "POST"])
    async def proxy_minimax(
        subpath: str,
        request: Request,
        authorization: str | None = Header(default=None),
    ):
        """统一代理 MiniMax 海螺 API（图片/视频/语音/配乐），由云端注入真实 MINIMAX_API_KEY。"""
        cur = get_settings()
        return await _proxy_request(
            request=request,
            target_base=cur.minimax_api_base,
            target_path=subpath,
            upstream_api_key=cur.minimax_api_key,
            authorization=authorization,
        )

    return gw_app


app = create_gateway_app()
