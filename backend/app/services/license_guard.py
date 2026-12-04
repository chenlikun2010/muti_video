"""Apple Silicon 硬件指纹采集、Ed25519 非对称 License 校验与云端心跳守卫。

安全设计目标（面向客户 Mac mini 物理托管场景）：
1. 防整盘克隆/换机白嫖：绑定 macOS `IOPlatformUUID` + `IOPlatformSerialNumber` + `hw.model` 生成唯一硬件指纹 `machine_id`；
2. 防篡改到期时间/模块权限：License 由己方云端 Ed25519 私钥签名，Mac mini 仅内置公钥验签；
3. 支持云端一键远程吊销与短期 Token 续期：后台协程定时向云端代理网关发送心跳，换取内存态短期 API Token（零明文上游 API Key 落盘）；
4. 体面只读熔断：当 `LICENSE_ENFORCEMENT_MODE=enforced` 且授权失效/被吊销/超离线宽限期时，拦截新建 AI 任务与渲染接口（HTTP 402），
   但保留历史成片查看与导出（GET /api/tasks、/media/*、/health），兼顾产权保护与商业体面。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import platform
import re
import subprocess
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from app.core.config import get_settings

logger = logging.getLogger(__name__)

_IOPLATFORM_UUID_RE = re.compile(r'"IOPlatformUUID"\s*=\s*"([^"]+)"')
_IOPLATFORM_SERIAL_RE = re.compile(r'"IOPlatformSerialNumber"\s*=\s*"([^"]+)"')


@dataclass
class HardwareFingerprint:
    machine_id: str
    os_name: str
    arch: str
    hw_model: str
    platform_uuid_hash: str
    serial_hash: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "machine_id": self.machine_id,
            "os_name": self.os_name,
            "arch": self.arch,
            "hw_model": self.hw_model,
            "platform_uuid_hash": self.platform_uuid_hash,
            "serial_hash": self.serial_hash,
        }


def _run_cmd_text(cmd: list[str], timeout: float = 3.0) -> str:
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        return (res.stdout or "").strip() if res.returncode == 0 else ""
    except Exception:
        return ""


def collect_apple_hardware_fingerprint() -> HardwareFingerprint:
    """采集 Apple Silicon / macOS 主板级不可篡改硬件指纹（非 macOS 环境平滑回退到主机节点指纹）。"""
    os_name = platform.system() or "Unknown"
    arch = platform.machine() or "unknown"
    hw_model = ""
    raw_uuid = ""
    raw_serial = ""

    if os_name == "Darwin":
        ioreg_out = _run_cmd_text(["/usr/sbin/ioreg", "-rd1", "-c", "IOPlatformExpertDevice"])
        if not ioreg_out:
            ioreg_out = _run_cmd_text(["ioreg", "-rd1", "-c", "IOPlatformExpertDevice"])
        m_uuid = _IOPLATFORM_UUID_RE.search(ioreg_out)
        m_ser = _IOPLATFORM_SERIAL_RE.search(ioreg_out)
        raw_uuid = m_uuid.group(1).strip() if m_uuid else ""
        raw_serial = m_ser.group(1).strip() if m_ser else ""
        hw_model = _run_cmd_text(["/usr/sbin/sysctl", "-n", "hw.model"]) or _run_cmd_text(["sysctl", "-n", "hw.model"])

    if not raw_uuid:
        # 非 macOS 或受限测试环境回退
        raw_uuid = f"{platform.node()}-{os_name}-{arch}"
    if not raw_serial:
        raw_serial = raw_uuid

    uuid_hash = hashlib.sha256(raw_uuid.encode("utf-8")).hexdigest()[:16]
    serial_hash = hashlib.sha256(raw_serial.encode("utf-8")).hexdigest()[:16]
    combined = f"aivf-hw-v1|{os_name}|{arch}|{hw_model}|{raw_uuid}|{raw_serial}"
    digest = hashlib.sha256(combined.encode("utf-8")).hexdigest()[:32]
    prefix = "mac" if os_name == "Darwin" else "node"
    return HardwareFingerprint(
        machine_id=f"{prefix}-{digest}",
        os_name=os_name,
        arch=arch,
        hw_model=hw_model or arch,
        platform_uuid_hash=uuid_hash,
        serial_hash=serial_hash,
    )


def generate_ed25519_keypair() -> tuple[str, str]:
    """生成 Ed25519 非对称密钥对，返回 (private_key_b64, public_key_b64)。"""
    priv = Ed25519PrivateKey.generate()
    pub = priv.public_key()
    priv_raw = priv.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
    pub_raw = pub.public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return base64.b64encode(priv_raw).decode("ascii"), base64.b64encode(pub_raw).decode("ascii")


def _canonical_json_bytes(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sign_license_payload(private_key_b64: str, payload: dict[str, Any]) -> dict[str, Any]:
    """使用己方云端 Ed25519 私钥对 License 载荷签名，返回完整可落盘的 license.lic 字典。"""
    priv_bytes = base64.b64decode(private_key_b64.strip())
    priv = Ed25519PrivateKey.from_private_bytes(priv_bytes)
    canonical = _canonical_json_bytes(payload)
    sig = priv.sign(canonical)
    return {
        "version": 1,
        "alg": "Ed25519",
        "payload": payload,
        "signature": base64.b64encode(sig).decode("ascii"),
    }


def parse_iso_utc(ts: str | None) -> datetime | None:
    if not ts:
        return None
    raw = ts.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    except ValueError:
        return None


@dataclass
class LicenseVerifyResult:
    valid: bool
    reason: str
    code: str
    payload: dict[str, Any] = field(default_factory=dict)


def verify_license_dict(
    lic_obj: dict[str, Any],
    public_key_b64: str,
    expected_machine_id: str,
    now_utc: datetime | None = None,
) -> LicenseVerifyResult:
    """严格校验 Ed25519 签名、硬件指纹绑定、生效/过期时间。"""
    if not isinstance(lic_obj, dict) or not isinstance(lic_obj.get("payload"), dict):
        return LicenseVerifyResult(False, "License 文件格式无效", "INVALID_FORMAT")
    if not public_key_b64.strip():
        return LicenseVerifyResult(False, "未配置 License 公钥 (LICENSE_PUBLIC_KEY_B64)", "MISSING_PUBLIC_KEY")

    sig_b64 = str(lic_obj.get("signature") or "").strip()
    if not sig_b64:
        return LicenseVerifyResult(False, "License 缺少数字签名", "MISSING_SIGNATURE")

    payload = dict(lic_obj["payload"])
    try:
        pub = Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key_b64.strip()))
        sig = base64.b64decode(sig_b64)
        pub.verify(sig, _canonical_json_bytes(payload))
    except (InvalidSignature, Exception):
        return LicenseVerifyResult(False, "License Ed25519 数字签名校验失败（文件可能已被篡改）", "INVALID_SIGNATURE")

    bound_machine = str(payload.get("machine_id") or "").strip()
    if bound_machine != expected_machine_id:
        return LicenseVerifyResult(
            False,
            f"硬件指纹不匹配（禁止跨机克隆运行）：授权绑定={bound_machine[:16]}...，当前设备={expected_machine_id[:16]}...",
            "MACHINE_MISMATCH",
            payload=payload,
        )

    now = now_utc or datetime.now(UTC)
    exp = parse_iso_utc(str(payload.get("expires_at") or ""))
    if exp is None:
        return LicenseVerifyResult(False, "License 缺少有效的 expires_at 到期时间", "INVALID_EXPIRY", payload=payload)
    if now >= exp:
        return LicenseVerifyResult(False, f"授权已于 {exp.isoformat()} 过期，请联系服务商续期", "EXPIRED", payload=payload)

    nbf = parse_iso_utc(str(payload.get("issued_at") or ""))
    if nbf is not None and now + timedelta(minutes=5) < nbf:
        return LicenseVerifyResult(False, "系统时钟异常早于授权签发时间", "CLOCK_SKEW", payload=payload)

    return LicenseVerifyResult(True, "授权校验通过", "OK", payload=payload)


def verify_license_file(
    license_path: Path,
    public_key_b64: str,
    expected_machine_id: str,
    now_utc: datetime | None = None,
) -> LicenseVerifyResult:
    if not license_path.exists():
        return LicenseVerifyResult(False, f"未找到授权文件: {license_path.name}", "MISSING_LICENSE_FILE")
    try:
        data = json.loads(license_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return LicenseVerifyResult(False, f"授权文件无法解析为 JSON: {exc}", "CORRUPTED_LICENSE_FILE")
    return verify_license_dict(data, public_key_b64, expected_machine_id, now_utc=now_utc)


class LicenseGuardManager:
    """运行期授权状态与云端心跳管理器（单例）。"""

    def __init__(self) -> None:
        self._fp: HardwareFingerprint | None = None
        self._last_verify: LicenseVerifyResult | None = None
        self._last_heartbeat_ok_at: datetime | None = None
        self._remote_status: str = "unknown"  # unknown / active / revoked / expired
        self._remote_message: str = ""
        self._short_lived_token: str = ""
        self._token_expires_at: datetime | None = None
        self._quota_remaining: int | None = None
        self._task: asyncio.Task[None] | None = None

    @property
    def fingerprint(self) -> HardwareFingerprint:
        if self._fp is None:
            self._fp = collect_apple_hardware_fingerprint()
        return self._fp

    def reset_for_tests(self) -> None:
        self._last_verify = None
        self._last_heartbeat_ok_at = None
        self._remote_status = "unknown"
        self._remote_message = ""
        self._short_lived_token = ""
        self._token_expires_at = None
        self._quota_remaining = None

    @property
    def active_gateway_token(self) -> str:
        if not self._short_lived_token:
            return ""
        if self._token_expires_at and datetime.now(UTC) >= self._token_expires_at:
            return ""
        return self._short_lived_token

    def check_local_license(self, now_utc: datetime | None = None) -> LicenseVerifyResult:
        settings = get_settings()
        res = verify_license_file(
            license_path=Path(settings.license_file_path),
            public_key_b64=settings.license_public_key_b64,
            expected_machine_id=self.fingerprint.machine_id,
            now_utc=now_utc,
        )
        self._last_verify = res
        return res

    def is_creation_allowed(self, now_utc: datetime | None = None) -> tuple[bool, str, str]:
        """判断当前设备是否允许创建/执行新的 AI 视频生成任务。"""
        settings = get_settings()
        mode = (settings.license_enforcement_mode or "disabled").strip().lower()
        if mode != "enforced":
            return True, "开发模式（未开启强制授权拦截）", "DEV_BYPASS"

        now = now_utc or datetime.now(UTC)
        local_res = self.check_local_license(now_utc=now)
        if not local_res.valid:
            return False, local_res.reason, local_res.code

        if self._remote_status in ("revoked", "suspended"):
            return False, self._remote_message or "云端已远程吊销本设备授权，请联系服务商处理", "REMOTE_REVOKED"
        if self._remote_status == "expired":
            return False, self._remote_message or "云端授权已到期，请续费后恢复创作", "REMOTE_EXPIRED"

        # 若配置了云端心跳地址，校验离线宽限期（默认 72h）
        if (settings.license_heartbeat_url or "").strip():
            grace_hours = max(1, int(settings.license_offline_grace_hours or 72))
            if self._last_heartbeat_ok_at is not None:
                if now - self._last_heartbeat_ok_at > timedelta(hours=grace_hours):
                    return (
                        False,
                        f"已超过云端离线宽限期（{grace_hours} 小时未连通授权心跳），请恢复网络后重试",
                        "OFFLINE_GRACE_EXCEEDED",
                    )
        return True, "授权有效", "OK"

    async def send_heartbeat(self, http_client: httpx.AsyncClient | None = None) -> dict[str, Any]:
        """向己方云端代理网关发送硬件指纹心跳，校验吊销状态并刷新内存态短期 API Token。"""
        settings = get_settings()
        hb_url = (settings.license_heartbeat_url or "").strip()
        local_res = self.check_local_license()
        if not hb_url:
            return {"sent": False, "reason": "未配置 LICENSE_HEARTBEAT_URL", "local_valid": local_res.valid}
        if not local_res.valid:
            return {"sent": False, "reason": local_res.reason, "code": local_res.code, "local_valid": False}

        lic_raw = json.loads(Path(settings.license_file_path).read_text(encoding="utf-8"))
        body = {
            "machine_id": self.fingerprint.machine_id,
            "hw_model": self.fingerprint.hw_model,
            "license": lic_raw,
        }
        own_client = http_client is None
        client = http_client or httpx.AsyncClient(timeout=15.0)
        try:
            resp = await client.post(hb_url, json=body)
            data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
            if resp.status_code == 200 and data.get("status") == "active":
                self._remote_status = "active"
                self._remote_message = str(data.get("message") or "云端心跳正常")
                self._last_heartbeat_ok_at = datetime.now(UTC)
                self._short_lived_token = str(data.get("short_lived_token") or "")
                ttl = int(data.get("token_ttl_sec") or 1800)
                self._token_expires_at = datetime.now(UTC) + timedelta(seconds=max(60, ttl))
                self._quota_remaining = data.get("quota_remaining")
                # 仅在内存环境变量中动态刷新短期代理凭证（严禁写入 .env 硬盘文件）
                if self._short_lived_token:
                    os.environ["CLIPROXY_API_KEY"] = self._short_lived_token
                    os.environ["MINIMAX_API_KEY"] = self._short_lived_token
                return {"sent": True, "status": "active", "quota_remaining": self._quota_remaining}

            st = str(data.get("status") or ("revoked" if resp.status_code == 403 else "error"))
            self._remote_status = st
            self._remote_message = str(data.get("detail") or data.get("message") or f"HTTP {resp.status_code}")
            if st in ("revoked", "expired", "suspended"):
                self._short_lived_token = ""
                self._token_expires_at = None
            return {"sent": True, "status": st, "message": self._remote_message}
        except Exception as exc:
            logger.warning("云端 License 心跳连接异常（处于离线宽限期内可继续运行）: %s", exc)
            return {"sent": False, "status": "unreachable", "message": str(exc)[:200]}
        finally:
            if own_client:
                await client.aclose()

    async def start_background_loop(self) -> None:
        settings = get_settings()
        if not (settings.license_heartbeat_url or "").strip():
            return
        if self._task and not self._task.done():
            return

        async def _loop():
            interval = max(30, int(settings.license_heartbeat_interval_sec or 900))
            while True:
                try:
                    await self.send_heartbeat()
                except Exception as exc:
                    logger.warning("License 心跳后台循环异常: %s", exc)
                await asyncio.sleep(interval)

        self._task = asyncio.create_task(_loop(), name="license-heartbeat-loop")

    async def stop_background_loop(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None

    def status_snapshot(self) -> dict[str, Any]:
        settings = get_settings()
        allowed, reason, code = self.is_creation_allowed()
        payload = (self._last_verify.payload if self._last_verify else {}) or {}
        return {
            "enforcement_mode": settings.license_enforcement_mode,
            "creation_allowed": allowed,
            "code": code,
            "reason": reason,
            "fingerprint": self.fingerprint.to_dict(),
            "license_id": payload.get("license_id"),
            "client_id": payload.get("client_id"),
            "client_name": payload.get("client_name"),
            "expires_at": payload.get("expires_at"),
            "max_stores": payload.get("max_stores"),
            "enabled_modules": payload.get("enabled_modules") or [],
            "remote_status": self._remote_status,
            "last_heartbeat_ok_at": (
                self._last_heartbeat_ok_at.isoformat().replace("+00:00", "Z")
                if self._last_heartbeat_ok_at
                else None
            ),
            "gateway_token_active": bool(self.active_gateway_token),
            "quota_remaining": self._quota_remaining,
        }


license_guard = LicenseGuardManager()

# 仅在 enforced 模式且授权失效时拦截的写/生成路由前缀（GET 历史查询与 /media/* 导出始终放行）
_PROTECTED_MUTATION_PREFIXES = (
    "/api/tasks",
    "/api/batches",
    "/api/drama/tasks",
    "/api/smart-edit/jobs",
    "/api/agent/",
    "/a2a",
)


class LicenseEnforcementMiddleware(BaseHTTPMiddleware):
    """体面熔断中间件：授权失效时拦截新建/渲染类 POST/PATCH，保留只读查看与历史成片下载。"""

    async def dispatch(self, request: Request, call_next):
        if request.method.upper() in ("POST", "PUT", "PATCH"):
            path = request.url.path or ""
            if any(path.startswith(p) for p in _PROTECTED_MUTATION_PREFIXES):
                allowed, reason, code = license_guard.is_creation_allowed()
                if not allowed:
                    return JSONResponse(
                        status_code=402,
                        content={
                            "detail": f"设备授权未通过或已停用（{code}）：{reason}。您仍可正常查看和下载已生成的历史视频。",
                            "license_code": code,
                            "machine_id": license_guard.fingerprint.machine_id,
                        },
                    )
        return await call_next(request)
