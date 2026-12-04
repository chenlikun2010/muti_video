"""Mac mini 硬件指纹与授权心跳状态 API。"""

from __future__ import annotations

from fastapi import APIRouter

from app.services.license_guard import license_guard

router = APIRouter(prefix="/api/license", tags=["设备硬件指纹与 License 授权守卫"])


@router.get("/fingerprint")
async def get_device_fingerprint():
    """返回当前 Mac mini 的 Apple Silicon 硬件指纹，用于向服务商申请绑定 license.lic。"""
    return license_guard.fingerprint.to_dict()


@router.get("/status")
async def get_license_status():
    """返回当前设备授权校验结果、到期时间、云端心跳状态与短期网关 Token 状态。"""
    return license_guard.status_snapshot()


@router.post("/heartbeat")
async def trigger_license_heartbeat():
    """手动触发一次云端授权心跳与短期 API Token 刷新。"""
    hb = await license_guard.send_heartbeat()
    return {
        "heartbeat": hb,
        "status": license_guard.status_snapshot(),
    }
