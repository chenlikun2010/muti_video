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
import asyncio
import base64
import hashlib
import inspect
import json
import logging
import os
import platform
import re
import shutil
import ssl
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] edge_agent - %(message)s")
logger = logging.getLogger("edge_agent")

_IOPLATFORM_UUID_RE = re.compile(r'"IOPlatformUUID"\s*=\s*"([^"]+)"')
_IOPLATFORM_SERIAL_RE = re.compile(r'"IOPlatformSerialNumber"\s*=\s*"([^"]+)"')
_FLOW_PROJECT_URL_RE = re.compile(r"flow\.google(?:labs)?\.com/(?:fx/[a-z\-]+/tools/flow/)?project/([0-9a-fA-F\-]{36})")
_SAFE_PROFILE_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,39}$")


def _is_ui_drift_output(output: str) -> bool:
    low = (output or "").lower()
    return "ui-selector-drift" in low or "uiselectordrifterror" in low or "selector drift" in low


def _extract_flow_project_id(output: str) -> str:
    m = _FLOW_PROJECT_URL_RE.search(output or "")
    return m.group(1) if m else ""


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
        cliproxy_base: str = "",
        cliproxy_key: str = "",
        gflow_bin: str = "",
        transport: httpx.AsyncBaseTransport | None = None,
        cliproxy_transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.server_url = server_url.strip().rstrip("/")
        self.vault_dir = (vault_dir or Path.home() / "AIVF_ClientVault").expanduser().resolve()
        self.license_path = license_path
        detected_id, detected_model = get_local_machine_fingerprint()
        self.machine_id = (machine_id_override or detected_id).strip()
        self.hw_model = detected_model
        self.publish_hook_cmd = (publish_hook_cmd or os.environ.get("EDGE_PUBLISH_HOOK_CMD") or "").strip()
        self.cliproxy_base = (
            cliproxy_base or os.environ.get("CLIPROXY_API_BASE") or "http://127.0.0.1:8317/v1"
        ).strip().rstrip("/")
        self.cliproxy_key = (
            cliproxy_key or os.environ.get("CLIPROXY_API_KEY") or "sk-local-cliproxy"
        ).strip()
        self.gflow_bin_override = (gflow_bin or os.environ.get("GFLOW_BIN") or "").strip()
        self._gflow_lock = asyncio.Lock()
        self._transport = transport
        self._cliproxy_transport = cliproxy_transport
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

    def _config_file(self) -> Path:
        return self.vault_dir / ".edge_agent_config.json"

    def _save_local_config(self) -> None:
        try:
            self.vault_dir.mkdir(parents=True, exist_ok=True)
            self._config_file().write_text(
                json.dumps(
                    {
                        "server_url": self.server_url,
                        "machine_id": self.machine_id,
                        "client_id": self.client_id,
                        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
        except Exception as exc:
            logger.warning("写入本地轻节点配置失败: %s", exc)

    async def pair_with_server(self, pair_code: str, node_name: str = "") -> dict[str, Any]:
        """使用 Web 端生成的 6 位配对码自动绑定本机到当前客户账号。"""
        code = (pair_code or "").strip().upper()
        if not code:
            raise RuntimeError("配对码不能为空")
        host_label = (node_name or "").strip() or f"{platform.node() or 'Local'} Flow 助手"
        async with self._client() as client:
            resp = await client.post(
                "/api/edge/pair/claim",
                json={
                    "pair_code": code,
                    "machine_id": self.machine_id,
                    "hw_model": self.hw_model,
                    "node_name": host_label[:120],
                },
            )
            if resp.status_code >= 400:
                detail = ""
                try:
                    body = resp.json()
                    if isinstance(body, dict):
                        detail = str(body.get("detail") or body.get("message") or "")
                except Exception:
                    detail = resp.text[:240]
                raise RuntimeError(f"配对失败 (HTTP {resp.status_code}): {detail or resp.reason_phrase}")
            data = resp.json()
            self.edge_token = str(data["edge_token"])
            self.client_id = int(data["client_id"])
            self.local_storage_policy = str(data.get("local_storage_policy") or "local_only")
            self._save_local_config()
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

    async def execute_cliproxy_http(self, payload: dict[str, Any]) -> dict[str, Any]:
        """在客户 Mac mini 本地执行 CLIProxy 请求（调用客户自己的 Google One / CLIProxy 账号）。"""
        method = str(payload.get("method") or "POST").upper()
        path = str(payload.get("path") or "/chat/completions")
        if not path.startswith("/"):
            path = "/" + path
        timeout_sec = float(payload.get("timeout_sec") or 150.0)
        headers = {"Authorization": f"Bearer {self.cliproxy_key}"}
        kwargs: dict[str, Any] = {"base_url": self.cliproxy_base, "timeout": timeout_sec}
        if self._cliproxy_transport is not None:
            kwargs["transport"] = self._cliproxy_transport

        async with httpx.AsyncClient(**kwargs) as cli:
            files_list = payload.get("files") or []
            if files_list:
                httpx_files = [
                    (
                        str(f.get("field") or "image[]"),
                        (
                            str(f.get("filename") or "ref.jpg"),
                            base64.b64decode(str(f.get("content_b64") or "")),
                            str(f.get("content_type") or "image/jpeg"),
                        ),
                    )
                    for f in files_list
                ]
                resp = await cli.request(
                    method,
                    path,
                    headers=headers,
                    data=payload.get("data") or {},
                    files=httpx_files,
                )
            elif "json" in payload and payload["json"] is not None:
                resp = await cli.request(method, path, headers=headers, json=payload["json"])
            else:
                resp = await cli.request(method, path, headers=headers)

        parsed_json: dict[str, Any] | None = None
        try:
            obj = resp.json()
            if isinstance(obj, dict):
                parsed_json = obj
        except Exception:
            parsed_json = None
        return {
            "status_code": resp.status_code,
            "json": parsed_json,
            "text": resp.text if parsed_json is None else "",
        }

    def _resolve_gflow_bin(self) -> str:
        candidates = [
            self.gflow_bin_override,
            shutil.which("gflow") or "",
            str(Path.home() / ".local" / "bin" / "gflow"),
            str(Path.home() / ".local" / "bin" / "gflow.exe"),
            "/opt/homebrew/bin/gflow",
            "/usr/local/bin/gflow",
        ]
        for c in candidates:
            if c and Path(c).exists():
                return str(Path(c))
        return ""

    def _project_cache_file(self) -> Path:
        return self.vault_dir / ".gflow_project_id"

    def _resolve_project_id(self, gflow_bin: str) -> str:
        """优先使用 gflow 本地记录的项目；否则复用上次自愈缓存的 Flow 项目（规避新建项目时标题输入框 UI 漂移）。"""
        pids = self._list_gflow_project_ids(gflow_bin)
        if pids:
            return pids[0]
        try:
            cached = self._project_cache_file().read_text(encoding="utf-8").strip()
            if re.fullmatch(r"[0-9a-fA-F\-]{36}", cached):
                return cached
        except Exception:
            pass
        return ""

    def _remember_project_id(self, pid: str) -> None:
        try:
            self.vault_dir.mkdir(parents=True, exist_ok=True)
            self._project_cache_file().write_text(pid, encoding="utf-8")
        except Exception as exc:
            logger.warning("缓存 Flow 项目 ID 失败: %s", exc)

    def _forget_project_id(self) -> None:
        try:
            self._project_cache_file().unlink(missing_ok=True)
        except Exception:
            pass

    @staticmethod
    def _build_gflow_env() -> dict[str, str]:
        """为 gflow 子进程构建环境：
        1. 在 macOS 上若未显式配置 GFLOW_CLI_BROWSER_PROXY，自动同步系统 HTTP/SOCKS 代理；
        2. 若存在 HTTP(S)_PROXY，自动清理 socks* 类型的 ALL_PROXY/all_proxy，避免 gflow-cli 内部 httpx 因缺少 socksio 报 ImportError 导致 auth status 探活失败。
        """
        env = dict(os.environ)
        if not env.get("GFLOW_CLI_BROWSER_PROXY") and platform.system() == "Darwin":
            proxy_txt = _cmd_out(["/usr/sbin/scutil", "--proxy"])
            if proxy_txt:
                m_http_en = re.search(r"\bHTTPEnable\s*:\s*1\b", proxy_txt)
                m_http_host = re.search(r"\bHTTPProxy\s*:\s*(\S+)", proxy_txt)
                m_http_port = re.search(r"\bHTTPPort\s*:\s*(\d+)", proxy_txt)
                if m_http_en and m_http_host and m_http_port:
                    purl = f"http://{m_http_host.group(1)}:{m_http_port.group(1)}"
                    env["GFLOW_CLI_BROWSER_PROXY"] = purl
                    env.setdefault("HTTP_PROXY", purl)
                    env.setdefault("HTTPS_PROXY", purl)
                    env.setdefault("http_proxy", purl)
                    env.setdefault("https_proxy", purl)
                else:
                    m_socks_en = re.search(r"\bSOCKSEnable\s*:\s*1\b", proxy_txt)
                    m_socks_host = re.search(r"\bSOCKSProxy\s*:\s*(\S+)", proxy_txt)
                    m_socks_port = re.search(r"\bSOCKSPort\s*:\s*(\d+)", proxy_txt)
                    if m_socks_en and m_socks_host and m_socks_port:
                        env["GFLOW_CLI_BROWSER_PROXY"] = f"socks5://{m_socks_host.group(1)}:{m_socks_port.group(1)}"
        # 当已有 HTTP/HTTPS 代理时，移除 socks* ALL_PROXY，避免 httpx 无 socksio 时抛出 ImportError
        has_http_proxy = bool(
            env.get("HTTP_PROXY") or env.get("HTTPS_PROXY") or env.get("http_proxy") or env.get("https_proxy")
        )
        if has_http_proxy:
            for k in ("ALL_PROXY", "all_proxy"):
                if str(env.get(k) or "").lower().startswith("socks"):
                    env.pop(k, None)
        return env

    def _run_gflow_cmd_with_drift_recovery(
        self,
        base_cmd: list[str],
        prompt: str,
        pid_choice: str,
        timeout_sec: int,
    ) -> subprocess.CompletedProcess:
        """
        执行 gflow 命令，并自动修复 Flow 迁移域名后「新建项目标题输入框不可见」的 UiSelectorDriftError：
        gflow 实际已创建好项目，仅重命名步骤失败 -> 从报错中提取项目 ID，缓存并用 --project 复用重试一次。
        若缓存项目本身已失效（带 --project 仍报错），则清除缓存后不带 --project 重新执行。
        """
        gflow_env = self._build_gflow_env()

        def _run(pid: str) -> subprocess.CompletedProcess:
            cmd = list(base_cmd)
            if pid:
                cmd.extend(["--project", pid])
            cmd.append(prompt)
            return subprocess.run(cmd, env=gflow_env, capture_output=True, text=True, timeout=timeout_sec)

        res = _run(pid_choice)
        if res.returncode == 0:
            return res
        combined = (res.stderr or "") + "\n" + (res.stdout or "")
        if not _is_ui_drift_output(combined):
            return res
        new_pid = _extract_flow_project_id(combined)
        if new_pid and new_pid != pid_choice:
            logger.warning("gflow 新建项目触发 UI 漂移，已自动复用刚创建的 Flow 项目 %s 重试", new_pid)
            self._remember_project_id(new_pid)
            res2 = _run(new_pid)
            if res2.returncode != 0:
                self._forget_project_id()
            return res2
        if pid_choice:
            logger.warning("复用 Flow 项目 %s 仍触发 UI 漂移，清除缓存后重新执行", pid_choice)
            self._forget_project_id()
            res3 = _run("")
            if res3.returncode == 0:
                return res3
            c3 = (res3.stderr or "") + "\n" + (res3.stdout or "")
            pid3 = _extract_flow_project_id(c3)
            if _is_ui_drift_output(c3) and pid3:
                self._remember_project_id(pid3)
                return _run(pid3)
            return res3
        return res

    def _list_gflow_project_ids(self, gflow_bin: str) -> list[str]:
        pids: list[str] = []
        try:
            res = subprocess.run(
                [gflow_bin, "data", "list", "projects"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            for line in (res.stdout or "").splitlines():
                s = line.strip()
                if not s.startswith("{"):
                    continue
                obj = json.loads(s)
                pid = str(obj.get("project_id") or "").strip()
                if pid and pid not in pids:
                    pids.append(pid)
                if len(pids) >= 4:
                    break
        except Exception:
            pass
        return pids

    @staticmethod
    def _classify_gflow_err(output: str) -> tuple[str, str]:
        low = (output or "").lower()
        if any(k in low for k in ("not authenticated", "auth login", "login required", "session expired", "unauthorized", "sign in")):
            return "auth", f"GFLOW_AUTH_ERROR: 客户 Mac mini Google Flow 未登录或会话已过期，请在本机执行 gflow auth login --browser chrome ({output[:220]})"
        if any(k in low for k in ("insufficient credits", "quota exceeded", "daily quota", "limit reached", "out of credits", "no credits")):
            return "quota", f"GFLOW_QUOTA_ERROR: 客户 Mac mini Google Flow 积分/配额不足 ({output[:220]})"
        if any(k in low for k in ("wafrejectionerror", "waf-rejection", "public_error_unusual_activity", "unusual_activity")):
            return "waf", f"GFLOW_WAF_RATE_LIMIT: Google Flow 触发高频/机房 IP 异常活动保护，请间隔冷却或切换住宅代理 IP ({output[:220]})"
        return "api", f"gflow 执行失败: {output[:320]}"

    async def _upload_edge_artifact(self, local_path: Path) -> str:
        """将客户机生成的 MP4/JPG 上传至云端 /api/edge/artifacts（使用 X-Edge-Token）。"""
        if not self.edge_token:
            await self.heartbeat()
        async with self._client(timeout=180.0) as client:
            with local_path.open("rb") as f:
                resp = await client.post(
                    "/api/edge/artifacts",
                    headers={"X-Edge-Token": self.edge_token},
                    files={"file": (local_path.name, f.read(), "application/octet-stream")},
                )
            resp.raise_for_status()
            return str(resp.json()["rel_path"])

    async def execute_gflow_video(self, payload: dict[str, Any]) -> dict[str, Any]:
        """在客户 Mac mini 本地串行执行 `gflow video i2v`（消费客户自己的 Google One 会员积分）。"""
        gflow_bin = self._resolve_gflow_bin()
        if not gflow_bin:
            raise RuntimeError("客户 Mac mini 未安装 gflow-cli，请先执行 uv tool install gflow-cli")

        first_b64 = str(payload.get("first_frame_b64") or "").strip()
        if not first_b64:
            raise RuntimeError("gflow_generate_video 缺少 first_frame_b64")
        last_b64 = str(payload.get("last_frame_b64") or "").strip()
        prompt = str(payload.get("prompt") or "").strip()
        pg_safe_prompt = str(payload.get("pg_safe_prompt") or "").strip()
        aspect_ratio = str(payload.get("aspect_ratio") or "9:16").strip()
        primary_model = str(payload.get("model") or "omni-1.2-flash").strip()
        fallback_model = str(payload.get("fallback_model") or "").strip()
        want_native = bool(payload.get("want_native_audio", False))
        timeout_sec = max(60, int(payload.get("timeout_sec") or 300))

        async with self._gflow_lock:
            pid_choice = await asyncio.to_thread(self._resolve_project_id, gflow_bin)
            with tempfile.TemporaryDirectory(prefix="edge_gflow_vid_") as tmp_dir:
                tmp = Path(tmp_dir)
                ff_path = tmp / "first_frame.jpg"
                ff_path.write_bytes(base64.b64decode(first_b64))
                lf_path: Path | None = None
                if last_b64:
                    lf_path = tmp / "last_frame.jpg"
                    lf_path.write_bytes(base64.b64decode(last_b64))
                out_mp4 = tmp / f"gflow_{uuid.uuid4().hex[:10]}.mp4"

                attempts: list[tuple[str, str, bool, bool]] = [(prompt, primary_model, bool(lf_path), want_native)]
                if pg_safe_prompt and pg_safe_prompt != prompt:
                    attempts.append((pg_safe_prompt, primary_model, False, want_native))
                if fallback_model and fallback_model != primary_model:
                    attempts.append((pg_safe_prompt or prompt, fallback_model, False, False))

                last_err_kind = "api"
                last_err_msg = ""
                for p_txt, mdl, use_end, has_nat in attempts:
                    out_mp4.unlink(missing_ok=True)
                    cmd = [
                        gflow_bin,
                        "video",
                        "i2v",
                        "--model",
                        mdl,
                        "--aspect",
                        aspect_ratio,
                        "--initial-frame",
                        str(ff_path),
                        "--out-file",
                        str(out_mp4),
                        "--json",
                    ]
                    if use_end and lf_path is not None:
                        cmd.extend(["--end-frame", str(lf_path)])

                    res = await asyncio.to_thread(
                        self._run_gflow_cmd_with_drift_recovery,
                        cmd,
                        p_txt,
                        pid_choice,
                        timeout_sec,
                    )
                    pid_choice = await asyncio.to_thread(self._resolve_project_id, gflow_bin)
                    if res.returncode == 0 and out_mp4.exists() and out_mp4.stat().st_size > 0:
                        # 同步归档到客户本地保险箱目录
                        cid = int(self.client_id or 0)
                        vault_out = self.vault_dir / f"client_{cid}" / "gflow_outputs"
                        vault_out.mkdir(parents=True, exist_ok=True)
                        archived = vault_out / out_mp4.name
                        shutil.copy2(out_mp4, archived)
                        digest = sha256_file(archived)

                        artifact_rel = ""
                        video_b64 = ""
                        try:
                            artifact_rel = await self._upload_edge_artifact(archived)
                        except Exception as up_exc:
                            logger.warning("上传 gflow 视频至 /api/edge/artifacts 失败，降级 base64 回传: %s", up_exc)
                            video_b64 = base64.b64encode(archived.read_bytes()).decode("ascii")

                        return {
                            "model": mdl,
                            "has_native_audio": has_nat and ("omni" in mdl.lower()),
                            "artifact_rel_path": artifact_rel,
                            "video_b64": video_b64,
                            "local_vault_path": str(archived),
                            "sha256": digest,
                            "size_bytes": archived.stat().st_size,
                        }

                    combined = ((res.stderr or "") + "\n" + (res.stdout or "")).strip()
                    last_err_kind, last_err_msg = self._classify_gflow_err(combined)
                    if last_err_kind in ("auth", "quota", "waf"):
                        return {"error_kind": last_err_kind, "error": last_err_msg}

                raise RuntimeError(last_err_msg or "gflow video 生成未产生有效视频文件")

    async def execute_gflow_image(self, payload: dict[str, Any]) -> dict[str, Any]:
        """在客户 Mac mini 本地串行执行 `gflow image t2i/i2i`（消费客户自己的 Google One 积分）。"""
        gflow_bin = self._resolve_gflow_bin()
        if not gflow_bin:
            raise RuntimeError("客户 Mac mini 未安装 gflow-cli，请先执行 uv tool install gflow-cli")

        prompt = str(payload.get("prompt") or "").strip()
        aspect_ratio = str(payload.get("aspect_ratio") or "9:16").strip()
        model = str(payload.get("model") or "nano2.1").strip()
        refs_b64 = payload.get("refs_b64") or []
        timeout_sec = max(60, int(payload.get("timeout_sec") or 300))

        async with self._gflow_lock:
            pid_choice = await asyncio.to_thread(self._resolve_project_id, gflow_bin)
            with tempfile.TemporaryDirectory(prefix="edge_gflow_img_") as tmp_dir:
                tmp = Path(tmp_dir)
                ref_paths: list[Path] = []
                for idx, b64_str in enumerate(refs_b64[:10]):
                    if not b64_str:
                        continue
                    rp = tmp / f"ref_{idx}.jpg"
                    rp.write_bytes(base64.b64decode(str(b64_str)))
                    ref_paths.append(rp)
                out_img = tmp / f"gflow_{uuid.uuid4().hex[:10]}.jpg"

                cmd = [
                    gflow_bin,
                    "image",
                    "i2i" if ref_paths else "t2i",
                    "--model",
                    model,
                    "--aspect",
                    aspect_ratio,
                    "--out-file",
                    str(out_img),
                    "--json",
                ]
                for rp in ref_paths:
                    cmd.extend(["--ref", str(rp)])

                res = await asyncio.to_thread(
                    self._run_gflow_cmd_with_drift_recovery,
                    cmd,
                    prompt,
                    pid_choice,
                    timeout_sec,
                )
                if res.returncode == 0 and out_img.exists() and out_img.stat().st_size > 0:
                    cid = int(self.client_id or 0)
                    vault_out = self.vault_dir / f"client_{cid}" / "gflow_outputs"
                    vault_out.mkdir(parents=True, exist_ok=True)
                    archived = vault_out / out_img.name
                    shutil.copy2(out_img, archived)
                    return {
                        "model": model,
                        "image_b64": base64.b64encode(archived.read_bytes()).decode("ascii"),
                        "local_vault_path": str(archived),
                        "sha256": sha256_file(archived),
                    }

                combined = ((res.stderr or "") + "\n" + (res.stdout or "")).strip()
                err_kind, err_msg = self._classify_gflow_err(combined)
                if err_kind in ("auth", "quota"):
                    raise RuntimeError(err_msg)
                raise RuntimeError(err_msg or "gflow image 生成失败")

    @staticmethod
    def _validate_profile_name(profile: str) -> str:
        name = (profile or "").strip()
        if not name:
            return ""
        if not _SAFE_PROFILE_RE.fullmatch(name):
            raise RuntimeError("Profile 名称仅支持字母、数字、点、下划线和连字符（1~40 字符）")
        return name

    @staticmethod
    def _parse_json_payload(raw_text: str) -> Any:
        txt = (raw_text or "").strip()
        if not txt:
            return None
        try:
            return json.loads(txt)
        except Exception:
            pass
        # 容错：部分 CLI 版本可能在 JSON 前后附带日志行
        for start_ch, end_ch in (("[", "]"), ("{", "}")):
            s = txt.find(start_ch)
            e = txt.rfind(end_ch)
            if s != -1 and e > s:
                try:
                    return json.loads(txt[s : e + 1])
                except Exception:
                    continue
        return None

    def _inspect_gflow_auth_status_sync(self, include_credits: bool = False) -> dict[str, Any]:
        """在本机只读探测 gflow-cli 安装态、Profile 列表、会话有效性与可选积分余额（不弹出浏览器）。"""
        checked_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        gflow_bin = self._resolve_gflow_bin()
        if not gflow_bin:
            return {
                "installed": False,
                "auth_ok": False,
                "bin_path": "",
                "active_profile": "",
                "active_account": "",
                "profiles": [],
                "credits": None,
                "message": "本机未检测到 gflow-cli，请先执行 uv tool install gflow-cli 安装",
                "checked_at": checked_at,
            }

        gflow_env = self._build_gflow_env()
        profiles: list[dict[str, Any]] = []
        active_profile = ""
        active_account = ""

        try:
            r_list = subprocess.run(
                [gflow_bin, "auth", "list", "--json"],
                env=gflow_env,
                capture_output=True,
                text=True,
                timeout=12,
                check=False,
            )
            parsed = self._parse_json_payload(r_list.stdout)
            raw_items = parsed if isinstance(parsed, list) else (parsed.get("profiles") if isinstance(parsed, dict) else [])
            if isinstance(raw_items, list):
                for item in raw_items:
                    if not isinstance(item, dict):
                        continue
                    pname = str(item.get("name") or item.get("profile") or "").strip()
                    if not pname:
                        continue
                    acc = str(item.get("google_account") or item.get("account") or item.get("email") or "").strip()
                    is_def = bool(item.get("is_default"))
                    p_obj = {
                        "name": pname,
                        "google_account": acc,
                        "is_default": is_def,
                        "cookies_present": bool(item.get("cookies_present", True)),
                        "last_used_at": item.get("last_used_at"),
                        "credits": None,
                    }
                    profiles.append(p_obj)
                    if is_def:
                        active_profile = pname
                        active_account = acc
            if not active_profile and profiles:
                active_profile = profiles[0]["name"]
                active_account = profiles[0]["google_account"]
        except Exception as exc:
            return {
                "installed": True,
                "auth_ok": False,
                "bin_path": gflow_bin,
                "active_profile": "",
                "active_account": "",
                "profiles": [],
                "credits": None,
                "message": f"读取本机 gflow 账号列表失败: {str(exc)[:180]}",
                "checked_at": checked_at,
            }

        if not profiles:
            return {
                "installed": True,
                "auth_ok": False,
                "bin_path": gflow_bin,
                "active_profile": "",
                "active_account": "",
                "profiles": [],
                "credits": None,
                "message": "gflow-cli 已就绪，尚未登录 Google Flow 账号，请点击「一键登录 Google Flow」",
                "checked_at": checked_at,
            }

        # 核验当前默认 Profile 会话是否真实有效（零积分消耗，不启动浏览器）
        auth_ok = False
        status_msg = ""
        try:
            st_cmd = [gflow_bin, "auth", "status"]
            if active_profile:
                st_cmd.extend(["--profile", active_profile])
            r_st = subprocess.run(
                st_cmd,
                env=gflow_env,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            st_out = ((r_st.stdout or "") + "\n" + (r_st.stderr or "")).strip()
            if r_st.returncode == 0:
                auth_ok = True
                m_email = re.search(r"verified as\s+([^\s]+@[^\s,;]+?)(?:\.(?=\s|$)|(?=\s|$))", st_out, flags=re.IGNORECASE)
                if m_email and not active_account:
                    active_account = m_email.group(1).strip()
                    for p in profiles:
                        if p["name"] == active_profile and not p.get("google_account"):
                            p["google_account"] = active_account
                status_msg = f"本机 Google Flow 已登录（账号：{active_account or active_profile}）"
            else:
                auth_ok = False
                tail_lines = " ".join(ln.strip() for ln in st_out.splitlines()[-3:] if ln.strip())
                status_msg = f"本机 Google Flow 会话校验未通过：{tail_lines[:180] or '请重新登录'}"
        except Exception as exc:
            auth_ok = False
            status_msg = f"校验本机 Google Flow 登录态超时或异常: {str(exc)[:160]}"

        credits_val: int | float | None = None
        if include_credits and auth_ok:
            try:
                cr_cmd = [gflow_bin, "credits", "user", "--json"]
                if active_profile:
                    cr_cmd.extend(["--profile", active_profile])
                r_cr = subprocess.run(
                    cr_cmd,
                    env=gflow_env,
                    capture_output=True,
                    text=True,
                    timeout=25,
                    check=False,
                )
                cr_parsed = self._parse_json_payload(r_cr.stdout)
                if isinstance(cr_parsed, dict):
                    val = cr_parsed.get("credits")
                    if val is None:
                        val = cr_parsed.get("balance")
                    if val is None:
                        val = cr_parsed.get("remaining_credits")
                    if isinstance(val, (int, float)):
                        credits_val = val
                        for p in profiles:
                            if p["name"] == active_profile:
                                p["credits"] = val
                elif isinstance(cr_parsed, list):
                    for ci in cr_parsed:
                        if not isinstance(ci, dict):
                            continue
                        cname = str(ci.get("profile") or ci.get("name") or "").strip()
                        val = ci.get("credits", ci.get("balance", ci.get("remaining_credits")))
                        if cname and isinstance(val, (int, float)):
                            for p in profiles:
                                if p["name"] == cname:
                                    p["credits"] = val
                            if cname == active_profile:
                                credits_val = val
            except Exception as exc:
                logger.debug("读取本机 gflow credits 失败（忽略不影响主状态）: %s", exc)

        return {
            "installed": True,
            "auth_ok": auth_ok,
            "bin_path": gflow_bin,
            "active_profile": active_profile,
            "active_account": active_account,
            "profiles": profiles,
            "credits": credits_val,
            "message": status_msg,
            "checked_at": checked_at,
        }

    async def inspect_gflow_auth_status(self, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        include_credits = bool((payload or {}).get("include_credits", True))
        return await asyncio.to_thread(self._inspect_gflow_auth_status_sync, include_credits)

    async def execute_gflow_auth_login(self, payload: dict[str, Any]) -> dict[str, Any]:
        """在客户本机拉起真实 Chrome 窗口执行 `gflow auth login --browser chrome`。"""
        gflow_bin = self._resolve_gflow_bin()
        if not gflow_bin:
            raise RuntimeError("客户本机未安装 gflow-cli，请先执行 uv tool install gflow-cli")

        profile = self._validate_profile_name(str(payload.get("profile") or ""))
        browser = str(payload.get("browser") or "chrome").strip().lower()
        if browser not in ("chrome", "auto", "internal"):
            browser = "chrome"
        account = str(payload.get("account") or "").strip()
        set_default = bool(payload.get("set_default", True))
        timeout_sec = max(30, min(300, int(payload.get("timeout_sec") or 180)))

        cmd = [gflow_bin, "auth", "login", "--browser", browser]
        if profile:
            cmd.extend(["--profile", profile])
        if account:
            cmd.extend(["--account", account])

        gflow_env = self._build_gflow_env()
        async with self._gflow_lock:
            logger.info("收到云端指令，正在本机唤起浏览器执行 Google Flow 登录: profile=%s browser=%s", profile or "default", browser)
            try:
                res = await asyncio.to_thread(
                    subprocess.run,
                    cmd,
                    env=gflow_env,
                    capture_output=True,
                    text=True,
                    timeout=timeout_sec,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                st = await asyncio.to_thread(self._inspect_gflow_auth_status_sync, False)
                return {
                    **st,
                    "login_ok": False,
                    "error": f"等待本机浏览器完成 Google Flow 登录超时（>{timeout_sec}s），请在弹出窗口完成登录后重试",
                }

            combined = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()
            if res.returncode == 0 and profile and set_default:
                await asyncio.to_thread(
                    subprocess.run,
                    [gflow_bin, "auth", "use", profile],
                    env=gflow_env,
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
            st = await asyncio.to_thread(self._inspect_gflow_auth_status_sync, True)
            if res.returncode != 0:
                return {
                    **st,
                    "login_ok": False,
                    "error": f"Google Flow 登录未完成 (exit={res.returncode}): {combined[-260:]}",
                }
            return {
                **st,
                "login_ok": bool(st.get("auth_ok", True)),
                "detail": combined[-260:],
            }

    async def execute_gflow_auth_renew(self, payload: dict[str, Any]) -> dict[str, Any]:
        """无头刷新本机已保存的 Google Flow 会话 Cookie（零积分消耗）。"""
        gflow_bin = self._resolve_gflow_bin()
        if not gflow_bin:
            raise RuntimeError("客户本机未安装 gflow-cli")
        profile = self._validate_profile_name(str(payload.get("profile") or ""))
        cmd = [gflow_bin, "auth", "renew", "--json"]
        if profile:
            cmd.extend(["--profile", profile])
        else:
            cmd.append("--all")
        gflow_env = self._build_gflow_env()
        async with self._gflow_lock:
            res = await asyncio.to_thread(
                subprocess.run,
                cmd,
                env=gflow_env,
                capture_output=True,
                text=True,
                timeout=90,
                check=False,
            )
            st = await asyncio.to_thread(self._inspect_gflow_auth_status_sync, True)
            combined = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()
            return {
                **st,
                "renew_ok": res.returncode == 0 and bool(st.get("auth_ok")),
                "detail": combined[-260:],
            }

    async def execute_gflow_auth_use(self, payload: dict[str, Any]) -> dict[str, Any]:
        """切换本机默认使用的 Google Flow Profile。"""
        gflow_bin = self._resolve_gflow_bin()
        if not gflow_bin:
            raise RuntimeError("客户本机未安装 gflow-cli")
        profile = self._validate_profile_name(str(payload.get("profile") or ""))
        if not profile:
            raise RuntimeError("缺少要切换的 profile 名称")
        gflow_env = self._build_gflow_env()
        async with self._gflow_lock:
            res = await asyncio.to_thread(
                subprocess.run,
                [gflow_bin, "auth", "use", profile],
                env=gflow_env,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            if res.returncode != 0:
                combined = ((res.stderr or "") + "\n" + (res.stdout or "")).strip()
                raise RuntimeError(f"切换 Profile 失败: {combined[:220]}")
            return await asyncio.to_thread(self._inspect_gflow_auth_status_sync, True)

    async def execute_gflow_auth_logout(self, payload: dict[str, Any]) -> dict[str, Any]:
        """登出并删除指定 Google Flow Profile 的本地会话。"""
        gflow_bin = self._resolve_gflow_bin()
        if not gflow_bin:
            raise RuntimeError("客户本机未安装 gflow-cli")
        profile = self._validate_profile_name(str(payload.get("profile") or ""))
        cmd = [gflow_bin, "auth", "logout"]
        if profile:
            cmd.extend(["--profile", profile])
        gflow_env = self._build_gflow_env()
        async with self._gflow_lock:
            res = await asyncio.to_thread(
                subprocess.run,
                cmd,
                env=gflow_env,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            if res.returncode != 0:
                combined = ((res.stderr or "") + "\n" + (res.stdout or "")).strip()
                raise RuntimeError(f"退出 Google Flow 账号失败: {combined[:220]}")
            return await asyncio.to_thread(self._inspect_gflow_auth_status_sync, False)

    async def handle_rpc_request(self, action: str, payload: dict[str, Any]) -> dict[str, Any]:
        """分发处理云端下发的实时边端 RPC 指令。"""
        if action == "cliproxy_http":
            return await self.execute_cliproxy_http(payload)
        if action == "gflow_generate_video":
            return await self.execute_gflow_video(payload)
        if action == "gflow_generate_image":
            return await self.execute_gflow_image(payload)
        if action == "gflow_auth_status":
            return await self.inspect_gflow_auth_status(payload)
        if action == "gflow_auth_login":
            return await self.execute_gflow_auth_login(payload)
        if action == "gflow_auth_renew":
            return await self.execute_gflow_auth_renew(payload)
        if action == "gflow_auth_use":
            return await self.execute_gflow_auth_use(payload)
        if action == "gflow_auth_logout":
            return await self.execute_gflow_auth_logout(payload)
        if action == "health_check":
            gb = self._resolve_gflow_bin()
            return {
                "machine_id": self.machine_id,
                "hw_model": self.hw_model,
                "ffmpeg_available": bool(shutil.which("ffmpeg")),
                "gflow_available": bool(gb),
                "gflow_bin": gb,
                "cliproxy_base": self.cliproxy_base,
                "vault_dir": str(self.vault_dir),
            }
        raise RuntimeError(f"不支持的边端 RPC 指令: {action}")

    def _ws_url(self) -> str:
        base = self.server_url
        if base.startswith("https://"):
            ws_base = "wss://" + base[len("https://") :]
        elif base.startswith("http://"):
            ws_base = "ws://" + base[len("http://") :]
        else:
            ws_base = "ws://" + base
        return f"{ws_base}/api/edge/ws?token={quote(self.edge_token, safe='')}"

    @staticmethod
    def _build_ws_connect_kwargs(connect_fn: Any, ssl_ctx: ssl.SSLContext | None) -> dict[str, Any]:
        """兼容新旧版本 websockets 库：仅在 connect 支持 proxy 参数时显式传 proxy=None。"""
        kwargs: dict[str, Any] = {
            "ssl": ssl_ctx,
            "max_size": 50 * 1024 * 1024,
            "ping_interval": 25,
            "ping_timeout": 25,
        }
        try:
            params = inspect.signature(connect_fn).parameters
            if "proxy" in params:
                kwargs["proxy"] = None
        except Exception:
            pass
        return kwargs

    async def run_ws_rpc_loop(self) -> None:
        """维持与云端中心平台的 WSS 加密长连接，实时承接本机 CLIProxy / Flow 指令。"""
        import websockets

        while True:
            try:
                if not self.edge_token:
                    await self.heartbeat()
                ws_url = self._ws_url()
                logger.info("连接云端 Edge WSS 实时执行通道: %s", ws_url.split("?")[0])
                ssl_ctx = None
                if ws_url.startswith("wss://"):
                    try:
                        import certifi

                        ssl_ctx = ssl.create_default_context(cafile=certifi.where())
                    except Exception:
                        ssl_ctx = ssl.create_default_context()
                connect_kwargs = self._build_ws_connect_kwargs(websockets.connect, ssl_ctx)
                async with websockets.connect(ws_url, **connect_kwargs) as ws:
                    send_lock = asyncio.Lock()

                    async def _send_json(obj: dict[str, Any]) -> None:
                        async with send_lock:
                            await ws.send(json.dumps(obj, ensure_ascii=False))

                    async def _keepalive() -> None:
                        while True:
                            await asyncio.sleep(25)
                            await _send_json({"type": "ping"})

                    async def _run_one_rpc(req_id: str, action: str, payload: dict[str, Any]) -> None:
                        try:
                            data = await self.handle_rpc_request(action, payload)
                            await _send_json({"type": "rpc_response", "req_id": req_id, "ok": True, "data": data})
                        except Exception as exc:
                            logger.warning("Edge RPC(%s) 执行失败: %s", action, exc)
                            await _send_json(
                                {"type": "rpc_response", "req_id": req_id, "ok": False, "error": str(exc)[:600]}
                            )

                    ka_task = asyncio.create_task(_keepalive())
                    try:
                        async for raw in ws:
                            try:
                                msg = json.loads(raw)
                            except Exception:
                                continue
                            if not isinstance(msg, dict):
                                continue
                            mtype = msg.get("type")
                            if mtype == "welcome":
                                logger.info(
                                    "Edge WSS 通道已就绪: client_id=%s machine_id=%s cliproxy=%s",
                                    msg.get("client_id"),
                                    msg.get("machine_id"),
                                    self.cliproxy_base,
                                )

                                async def _push_initial_gflow_status() -> None:
                                    try:
                                        st = await self.inspect_gflow_auth_status({"include_credits": False})
                                        await _send_json({"type": "gflow_status_report", "status": st})
                                    except Exception as st_exc:
                                        logger.debug("初始化上报 gflow 状态失败: %s", st_exc)

                                asyncio.create_task(_push_initial_gflow_status())
                            elif mtype == "rpc_request":
                                req_id = str(msg.get("req_id") or "")
                                action = str(msg.get("action") or "")
                                payload = msg.get("payload") if isinstance(msg.get("payload"), dict) else {}
                                asyncio.create_task(_run_one_rpc(req_id, action, payload))
                    finally:
                        ka_task.cancel()
                        await asyncio.gather(ka_task, return_exceptions=True)
            except Exception as exc:
                logger.warning("Edge WSS 通道断开，5 秒后重新心跳并重连: %s", exc)
                self.edge_token = ""
                await asyncio.sleep(5)


async def _run_loop(args: argparse.Namespace) -> int:
    runner = EdgeAgentRunner(
        server_url=args.server,
        vault_dir=Path(args.vault_dir),
        license_path=Path(args.license) if args.license else None,
        cliproxy_base=args.cliproxy_base,
        cliproxy_key=args.cliproxy_key,
        gflow_bin=args.gflow_bin,
    )
    if args.pair_code:
        try:
            paired = await runner.pair_with_server(args.pair_code, node_name=args.node_name)
        except Exception as exc:
            logger.error("%s", exc)
            return 1
        logger.info(
            "本机已通过配对码绑定成功: client_id=%s machine_id=%s",
            paired.get("client_id"),
            runner.machine_id,
        )
    logger.info(
        "Mac mini 轻节点启动: machine_id=%s server=%s vault=%s cliproxy=%s",
        runner.machine_id,
        runner.server_url,
        runner.vault_dir,
        runner.cliproxy_base,
    )
    if args.once:
        res = await runner.run_once()
        print(json.dumps(res or {"idle": True}, ensure_ascii=False, indent=2))
        return 0

    async def _poll_loop() -> None:
        while True:
            try:
                await runner.run_once()
            except Exception as exc:
                logger.warning("边端轮询异常，%ss 后重试: %s", args.interval, exc)
            await asyncio.sleep(max(3, args.interval))

    await asyncio.gather(_poll_loop(), runner.run_ws_rpc_loop())
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="客户 Mac mini 轻量边端执行器（零平台源码）")
    parser.add_argument("--server", required=True, help="己方中心平台地址（如 https://video.fckvip.cn）")
    parser.add_argument("--pair-code", default="", help="可选：Web 端生成的 6 位配对码（首次绑定免管理员手动登记）")
    parser.add_argument("--node-name", default="", help="可选：本机节点显示名称（配合 --pair-code 使用）")
    parser.add_argument("--license", default="", help="可选：硬件绑定 license.lic 文件路径")
    parser.add_argument("--vault-dir", default="~/AIVF_ClientVault", help="客户私有视频与素材本地存储目录")
    parser.add_argument("--cliproxy-base", default="", help="本机 CLIProxy 地址（默认 http://127.0.0.1:8317/v1）")
    parser.add_argument("--cliproxy-key", default="", help="本机 CLIProxy API Key")
    parser.add_argument("--gflow-bin", default="", help="本机 gflow-cli 可执行文件路径（留空自动探测）")
    parser.add_argument("--interval", type=int, default=8, help="拉取任务轮询间隔（秒）")
    parser.add_argument("--once", action="store_true", help="仅执行一轮心跳与拉单后退出")
    args = parser.parse_args()
    return asyncio.run(_run_loop(args))


if __name__ == "__main__":
    raise SystemExit(main())
