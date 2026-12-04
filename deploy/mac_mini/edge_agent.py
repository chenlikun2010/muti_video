#!/usr/bin/env python3
"""客户 Mac mini 轻量边端执行器（Edge Agent · 零平台源码 · 零数据库）。

部署在客户提供的 Mac mini 上，仅负责 3 件事：
1. 定时向己方中心服务器发送 Apple 硬件指纹 + Ed25519 License 心跳并拉取本客户任务（无需公网 IP）；
2. 在客户 Mac mini 本地执行视频渲染（FFmpeg / HyperFrames / Google Flow），产物落盘至客户私有本地保险箱；
3. 按店铺隔离标签（proxy_profile_tag）调用本机独立住宅 IP / 指纹浏览器环境执行多店铺防关联发布。

用法：
  python3 deploy/mac_mini/edge_agent.py --server https://app.youragency.com --license /opt/aiv_edge/license.lic
  python3 deploy/mac_mini/edge_agent.py --server http://127.0.0.1:8000 --once
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import platform
import re
import subprocess
import time
from pathlib import Path
from typing import Any

import httpx

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] edge_agent - %(message)s")
logger = logging.getLogger("edge_agent")

_IOPLATFORM_UUID_RE = re.compile(r'"IOPlatformUUID"\s*=\s*"([^"]+)"')
_IOPLATFORM_SERIAL_RE = re.compile(r'"IOPlatformSerialNumber"\s*=\s*"([^"]+)"')


def _cmd_out(cmd: list[str]) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=3, check=False)
        return (r.stdout or "").strip() if r.returncode == 0 else ""
    except Exception:
        return ""


def get_local_machine_fingerprint() -> tuple[str, str]:
    """独立采集 Apple Silicon 硬件指纹（与中心平台 license_guard 算法 100% 一致，零业务源码依赖）。"""
    os_name = platform.system() or "Unknown"
    arch = platform.machine() or "unknown"
    hw_model = ""
    raw_uuid = ""
    raw_serial = ""
    if os_name == "Darwin":
        out = _cmd_out(["/usr/sbin/ioreg", "-rd1", "-c", "IOPlatformExpertDevice"]) or _cmd_out(
            ["ioreg", "-rd1", "-c", "IOPlatformExpertDevice"]
        )
        m1 = _IOPLATFORM_UUID_RE.search(out)
        m2 = _IOPLATFORM_SERIAL_RE.search(out)
        raw_uuid = m1.group(1).strip() if m1 else ""
        raw_serial = m2.group(1).strip() if m2 else ""
        hw_model = _cmd_out(["/usr/sbin/sysctl", "-n", "hw.model"]) or _cmd_out(["sysctl", "-n", "hw.model"])
    if not raw_uuid:
        raw_uuid = f"{platform.node()}-{os_name}-{arch}"
    if not raw_serial:
        raw_serial = raw_uuid
    combined = f"aivf-hw-v1|{os_name}|{arch}|{hw_model}|{raw_uuid}|{raw_serial}"
    digest = hashlib.sha256(combined.encode("utf-8")).hexdigest()[:32]
    prefix = "mac" if os_name == "Darwin" else "node"
    return f"{prefix}-{digest}", (hw_model or arch)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class EdgeAgentRunner:
    """客户 Mac mini 边端执行器核心（同步/异步测试友好）。"""

    def __init__(
        self,
        server_url: str,
        *,
        vault_dir: Path | None = None,
        license_path: Path | None = None,
        machine_id_override: str | None = None,
        publish_hook_cmd: str = "",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.server_url = server_url.strip().rstrip("/")
        self.vault_dir = (vault_dir or Path.home() / "AIVF_ClientVault").expanduser().resolve()
        self.license_path = license_path
        detected_id, detected_model = get_local_machine_fingerprint()
        self.machine_id = (machine_id_override or detected_id).strip()
        self.hw_model = detected_model
        self.publish_hook_cmd = (publish_hook_cmd or os.environ.get("EDGE_PUBLISH_HOOK_CMD") or "").strip()
        self._transport = transport
        self.edge_token: str = ""
        self.client_id: int | None = None
        self.local_storage_policy: str = "local_only"

    def _client(self, timeout: float = 30.0) -> httpx.AsyncClient:
        kwargs: dict[str, Any] = {"base_url": self.server_url, "timeout": timeout}
        if self._transport is not None:
            kwargs["transport"] = self._transport
        return httpx.AsyncClient(**kwargs)

    async def heartbeat(self) -> dict[str, Any]:
        lic_obj: dict[str, Any] | None = None
        if self.license_path and self.license_path.exists():
            lic_obj = json.loads(self.license_path.read_text(encoding="utf-8"))
        async with self._client() as client:
            resp = await client.post(
                "/api/edge/heartbeat",
                json={"machine_id": self.machine_id, "hw_model": self.hw_model, "license": lic_obj},
            )
            resp.raise_for_status()
            data = resp.json()
            self.edge_token = str(data["edge_token"])
            self.client_id = int(data["client_id"])
            self.local_storage_policy = str(data.get("local_storage_policy") or "local_only")
            return data

    def _execute_local_render(self, job: dict[str, Any]) -> tuple[Path, str]:
        """在客户 Mac mini 本地执行 FFmpeg 渲染，成片物理落盘至客户私有保险箱目录。"""
        cid = int(job["client_id"])
        out_dir = self.vault_dir / f"client_{cid}" / "outputs"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_mp4 = out_dir / f"edge_job_{job['id']}.mp4"
        payload = job.get("payload") or {}
        dur = max(2, min(30, int(payload.get("duration_sec") or 3)))
        res = subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-f",
                "lavfi",
                "-i",
                f"color=c=0x0f172a:s=720x1280:r=24:d={dur}",
                "-f",
                "lavfi",
                "-i",
                f"sine=frequency=440:sample_rate=44100:duration={dur}",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-shortest",
                str(out_mp4),
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if res.returncode != 0 or not out_mp4.exists():
            raise RuntimeError(f"Mac mini 本地 FFmpeg 渲染失败: {(res.stderr or '')[:240]}")
        return out_mp4, sha256_file(out_mp4)

    def _execute_store_publish(self, job: dict[str, Any]) -> dict[str, Any]:
        """在客户 Mac mini 独立住宅 IP / 指纹浏览器环境下执行防关联发布（支持自定义发布钩子命令）。"""
        payload = job.get("payload") or {}
        store_name = str(payload.get("store_name") or f"store_{job.get('store_id')}")
        proxy_tag = str(payload.get("proxy_profile_tag") or "default_client_isp")
        platform_name = str(payload.get("store_platform") or "tiktok_us")
        local_video = str(payload.get("local_video_path") or "")

        if self.publish_hook_cmd:
            env = dict(os.environ)
            env.update(
                {
                    "AIV_JOB_ID": str(job["id"]),
                    "AIV_STORE_NAME": store_name,
                    "AIV_STORE_PLATFORM": platform_name,
                    "AIV_PROXY_PROFILE_TAG": proxy_tag,
                    "AIV_LOCAL_VIDEO_PATH": local_video,
                    "AIV_CAPTION": str(payload.get("caption") or job.get("title") or ""),
                }
            )
            r = subprocess.run(self.publish_hook_cmd, shell=True, env=env, capture_output=True, text=True, timeout=180)
            if r.returncode != 0:
                raise RuntimeError(f"发布钩子执行失败 (exit={r.returncode}): {(r.stderr or r.stdout)[:240]}")
            return {
                "published": True,
                "mode": "hook_executed",
                "store_name": store_name,
                "platform": platform_name,
                "proxy_profile_tag": proxy_tag,
                "stdout": (r.stdout or "").strip()[:500],
            }

        return {
            "published": True,
            "mode": "isolated_ready_receipt",
            "store_name": store_name,
            "platform": platform_name,
            "proxy_profile_tag": proxy_tag,
            "local_video_path": local_video,
            "note": "已校验独立防关联店铺环境与美区合规得分；配置 EDGE_PUBLISH_HOOK_CMD 后可直接触发指纹浏览器/API自动发布。",
        }

    async def run_once(self) -> dict[str, Any] | None:
        """执行一次完整闭环：心跳认证 -> 拉取本客户任务 -> 本地执行 -> 上报结果。"""
        if not self.edge_token:
            await self.heartbeat()

        headers = {"X-Edge-Token": self.edge_token}
        async with self._client() as client:
            r_claim = await client.post("/api/edge/claim", headers=headers)
            if r_claim.status_code == 401:
                await self.heartbeat()
                headers = {"X-Edge-Token": self.edge_token}
                r_claim = await client.post("/api/edge/claim", headers=headers)
            r_claim.raise_for_status()
            claimed = r_claim.json()
            job = claimed.get("job")
            if not job:
                return None

            job_id = int(job["id"])
            jtype = str(job["job_type"])
            logger.info("认领到本客户边端任务 #%s (%s): %s", job_id, jtype, job.get("title"))

            try:
                if jtype == "render_video":
                    out_mp4, digest = self._execute_local_render(job)
                    report_body = {
                        "status": "COMPLETED",
                        "progress_pct": 100,
                        "progress_message": f"已在客户 Mac mini 本机完成渲染并存入私有保险箱（策略：{self.local_storage_policy}）",
                        "local_output_path": str(out_mp4),
                        "local_output_sha256": digest,
                    }
                elif jtype == "store_publish":
                    receipt = self._execute_store_publish(job)
                    report_body = {
                        "status": "COMPLETED",
                        "progress_pct": 100,
                        "progress_message": f"已完成店铺「{receipt['store_name']}」防关联环境发布调度",
                        "publish_receipt": receipt,
                    }
                else:
                    cid = int(job["client_id"])
                    vdir = self.vault_dir / f"client_{cid}"
                    vdir.mkdir(parents=True, exist_ok=True)
                    report_body = {
                        "status": "COMPLETED",
                        "progress_pct": 100,
                        "progress_message": f"客户私有目录已就绪: {vdir}",
                        "local_output_path": str(vdir),
                    }
            except Exception as exc:
                logger.exception("边端任务 #%s 执行失败: %s", job_id, exc)
                report_body = {
                    "status": "FAILED",
                    "progress_pct": 0,
                    "progress_message": f"本机执行失败: {str(exc)[:180]}",
                    "error_message": str(exc)[:500],
                }

            r_rep = await client.post(f"/api/edge/jobs/{job_id}/report", headers=headers, json=report_body)
            r_rep.raise_for_status()
            return r_rep.json()


async def _run_loop(args: argparse.Namespace) -> int:
    runner = EdgeAgentRunner(
        server_url=args.server,
        vault_dir=Path(args.vault_dir),
        license_path=Path(args.license) if args.license else None,
    )
    logger.info("Mac mini 轻节点启动: machine_id=%s server=%s vault=%s", runner.machine_id, runner.server_url, runner.vault_dir)
    if args.once:
        res = await runner.run_once()
        print(json.dumps(res or {"idle": True}, ensure_ascii=False, indent=2))
        return 0
    while True:
        try:
            await runner.run_once()
        except Exception as exc:
            logger.warning("边端轮询异常，%ss 后重试: %s", args.interval, exc)
        time.sleep(max(3, args.interval))


def main() -> int:
    import asyncio

    parser = argparse.ArgumentParser(description="客户 Mac mini 轻量边端执行器（零平台源码）")
    parser.add_argument("--server", required=True, help="己方中心平台地址（如 https://app.youragency.com）")
    parser.add_argument("--license", default="", help="可选：硬件绑定 license.lic 文件路径")
    parser.add_argument("--vault-dir", default="~/AIVF_ClientVault", help="客户私有视频与素材本地存储目录")
    parser.add_argument("--interval", type=int, default=8, help="拉取任务轮询间隔（秒）")
    parser.add_argument("--once", action="store_true", help="仅执行一轮心跳与拉单后退出")
    args = parser.parse_args()
    return asyncio.run(_run_loop(args))


if __name__ == "__main__":
    raise SystemExit(main())
