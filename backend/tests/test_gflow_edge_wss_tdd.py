"""TDD：验证「国内阿里云服务端（无本地 gflow）→ WSS 边端 RPC → 客户 Mac mini 本机 gflow-cli」全链路闭环。"""

from __future__ import annotations

import io
import os
import stat
import sys
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image

from app.core.config import get_settings
from app.services import gflow_provider
from app.services.edge_rpc_hub import EDGE_CALLER_ROLE, EDGE_TARGET_CLIENT_ID, edge_rpc_hub
from app.services.gflow_provider import (
    GFlowAPIError,
    GFlowAuthError,
    GFlowQuotaError,
    GFlowProvider,
    get_gflow_status_cached,
)

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR / "deploy" / "mac_mini"))
from edge_agent import EdgeAgentRunner  # noqa: E402


def _create_fake_gflow_cli(script_path: Path, mode_file: Path, log_file: Path) -> Path:
    """构造可切换成功/登录过期/积分不足三种模式的客户机本地假 gflow-cli 可执行脚本。"""
    tiny_jpg = io.BytesIO()
    Image.new("RGB", (90, 160), color=(40, 150, 230)).save(tiny_jpg, format="JPEG")
    jpg_hex = tiny_jpg.getvalue().hex()

    script = f"""#!/usr/bin/env python3
import sys, json
from pathlib import Path

args = sys.argv[1:]
Path({str(log_file)!r}).open("a", encoding="utf-8").write(" ".join(args) + "\\n")

if args[:3] == ["data", "list", "projects"]:
    print(json.dumps({{"project_id": "proj-client-a-999"}}))
    sys.exit(0)

mode = Path({str(mode_file)!r}).read_text(encoding="utf-8").strip() if Path({str(mode_file)!r}).exists() else "ok"
if mode == "auth_err":
    print("ERROR: not authenticated, please run gflow auth login --browser chrome", file=sys.stderr)
    sys.exit(2)
if mode == "quota_err":
    print("ERROR: insufficient credits on this Google One account", file=sys.stderr)
    sys.exit(3)

out_file = ""
for i, a in enumerate(args):
    if a == "--out-file" and i + 1 < len(args):
        out_file = args[i + 1]

if args[:2] == ["video", "i2v"]:
    assert out_file, "missing --out-file"
    Path(out_file).write_bytes(b"\\x00\\x00\\x00\\x18ftypmp42FAKE_GFLOW_MP4_DATA_FROM_CLIENT_MAC_MINI")
    print(json.dumps({{"ok": True, "file": out_file}}))
    sys.exit(0)

if args[:2] == ["image", "i2i"] or args[:2] == ["image", "t2i"]:
    assert out_file, "missing --out-file"
    Path(out_file).write_bytes(bytes.fromhex({jpg_hex!r}))
    print(json.dumps({{"ok": True, "file": out_file}}))
    sys.exit(0)

sys.exit(1)
"""
    script_path.write_text(script, encoding="utf-8")
    os.chmod(script_path, os.stat(script_path).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return script_path


class _LoopbackEdgeWebSocket:
    def __init__(self, client_id: int, machine_id: str, runner: EdgeAgentRunner) -> None:
        self.client_id = client_id
        self.machine_id = machine_id
        self.runner = runner

    async def send_json(self, message: dict[str, Any]) -> None:
        req_id = message["req_id"]
        try:
            data = await self.runner.handle_rpc_request(message["action"], message["payload"])
            edge_rpc_hub.handle_incoming_message(
                self.client_id,
                self.machine_id,
                {"type": "rpc_response", "req_id": req_id, "ok": True, "data": data},
            )
        except Exception as exc:
            edge_rpc_hub.handle_incoming_message(
                self.client_id,
                self.machine_id,
                {"type": "rpc_response", "req_id": req_id, "ok": False, "error": str(exc)},
            )


@pytest.mark.asyncio
async def test_gflow_video_and_image_route_via_edge_wss_and_artifact_upload(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'gflow_edge.sqlite3'}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(tmp_path / "cloud_storage"))
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")
    monkeypatch.setenv("AUTH_ENFORCEMENT_MODE", "required")
    monkeypatch.setenv("DEFAULT_ADMIN_USERNAME", "admin")
    monkeypatch.setenv("DEFAULT_ADMIN_PASSWORD", "admin123")

    # 模拟国内阿里云服务器：云端本机没有任何 gflow 可执行文件！
    monkeypatch.setattr(gflow_provider, "resolve_gflow_bin", lambda: None)
    gflow_provider._STATUS_CACHE = None

    from app.core.database import get_session_factory, init_db, reset_engine
    from app.main import create_app
    from app.services.auth_service import seed_default_admin_user

    get_settings.cache_clear()
    reset_engine()
    edge_rpc_hub.reset_for_tests()
    await init_db()
    async with get_session_factory()() as db:
        await seed_default_admin_user(db)

    app = create_app(start_worker=False)
    transport = ASGITransport(app=app)

    mode_file = tmp_path / "gflow_mode.txt"
    mode_file.write_text("ok", encoding="utf-8")
    log_file = tmp_path / "gflow_invocations.log"
    fake_gflow = _create_fake_gflow_cli(tmp_path / "fake_gflow.py", mode_file, log_file)

    # 准备首帧商品实拍图
    first_frame = tmp_path / "first_frame.jpg"
    Image.new("RGB", (180, 320), color=(200, 180, 160)).save(first_frame, format="JPEG")

    try:
        async with AsyncClient(transport=transport, base_url="http://cloud.test") as client:
            adm_tok = (
                await client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
            ).json()["access_token"]
            hdrs = {"Authorization": f"Bearer {adm_tok}"}

            # 1) 创建客户 A 与客户 B，仅为客户 A 绑定一台在线 Mac mini
            cid_a = (await client.post("/api/clients", headers=hdrs, json={"name": "客户A"})).json()["id"]
            cid_b = (await client.post("/api/clients", headers=hdrs, json={"name": "客户B"})).json()["id"]
            mac_a = "mac-gflow-client-a-001"
            await client.post(
                "/api/edge/nodes/register",
                headers=hdrs,
                json={"machine_id": mac_a, "client_id": cid_a, "node_name": "ClientA-MacMini"},
            )

            runner_a = EdgeAgentRunner(
                "http://cloud.test",
                vault_dir=tmp_path / "client_a_vault",
                machine_id_override=mac_a,
                gflow_bin=str(fake_gflow),
                transport=transport,
            )
            await runner_a.heartbeat()
            edge_rpc_hub.register(cid_a, mac_a, _LoopbackEdgeWebSocket(cid_a, mac_a, runner_a))  # type: ignore[arg-type]

            # 2) 客户 A 上下文：状态探测、Google Flow 生视频（含大文件 HTTP 上传）、生图全部打通！
            tok_cid = EDGE_TARGET_CLIENT_ID.set(cid_a)
            tok_role = EDGE_CALLER_ROLE.set("client_user")
            try:
                st = get_gflow_status_cached()
                assert st["installed"] is True and st["auth_ok"] is True
                assert st["bin_path"] == "edge_wss_mac_mini"

                out_mp4 = tmp_path / "cloud_out_video.mp4"
                provider = GFlowProvider()
                used_model = await provider.generate_video(
                    first_frame_path=first_frame,
                    last_frame_path=None,
                    prompt="Car interior foam cleaner spraying onto dashboard",
                    duration_sec=5,
                    aspect_ratio="9:16",
                    output_video_path=out_mp4,
                    prefer_native_audio=True,
                    spoken_line="Watch how fast this foam lifts grease!",
                    language="en",
                )
                assert used_model == "omni-1.2-flash"
                assert provider.last_clip_has_native_audio is True
                assert out_mp4.exists()
                assert b"FAKE_GFLOW_MP4_DATA_FROM_CLIENT_MAC_MINI" in out_mp4.read_bytes()
                # 确认客户本地保险箱也已归档
                archived_videos = list((tmp_path / "client_a_vault" / f"client_{cid_a}" / "gflow_outputs").glob("*.mp4"))
                assert len(archived_videos) == 1
                # 确认复用了客户自己的 project_id
                assert "--project proj-client-a-999" in log_file.read_text(encoding="utf-8")

                # Google Flow 生图（带参考图 i2i）
                img_bytes, img_model = await provider.generate_image(
                    prompt="Clean car leather seat close-up",
                    ref_image_paths=[first_frame],
                    aspect_ratio="9:16",
                )
                assert img_model == "nano2.1"
                assert len(img_bytes) > 100

                # 3) 错误精准分级：登录过期 -> GFlowAuthError；积分不足 -> GFlowQuotaError
                mode_file.write_text("auth_err", encoding="utf-8")
                with pytest.raises(GFlowAuthError):
                    await provider.generate_video(
                        first_frame_path=first_frame,
                        last_frame_path=None,
                        prompt="test auth err",
                        duration_sec=5,
                        aspect_ratio="9:16",
                        output_video_path=tmp_path / "fail_auth.mp4",
                    )

                mode_file.write_text("quota_err", encoding="utf-8")
                with pytest.raises(GFlowQuotaError):
                    await provider.generate_video(
                        first_frame_path=first_frame,
                        last_frame_path=None,
                        prompt="test quota err",
                        duration_sec=5,
                        aspect_ratio="9:16",
                        output_video_path=tmp_path / "fail_quota.mp4",
                    )
            finally:
                EDGE_TARGET_CLIENT_ID.reset(tok_cid)
                EDGE_CALLER_ROLE.reset(tok_role)

            # 4) 严格多租户隔离：无在线 Mac mini 的客户 B 绝不能借用客户 A 的 Google Flow！
            mode_file.write_text("ok", encoding="utf-8")
            tok_cid_b = EDGE_TARGET_CLIENT_ID.set(cid_b)
            tok_role_b = EDGE_CALLER_ROLE.set("client_user")
            try:
                with pytest.raises(GFlowAPIError):
                    await GFlowProvider().generate_video(
                        first_frame_path=first_frame,
                        last_frame_path=None,
                        prompt="client B must fail",
                        duration_sec=5,
                        aspect_ratio="9:16",
                        output_video_path=tmp_path / "client_b.mp4",
                    )
            finally:
                EDGE_TARGET_CLIENT_ID.reset(tok_cid_b)
                EDGE_CALLER_ROLE.reset(tok_role_b)
    finally:
        edge_rpc_hub.reset_for_tests()
        gflow_provider._STATUS_CACHE = None
        reset_engine()
        get_settings.cache_clear()
