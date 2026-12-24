"""TDD：验证客户端自助配对 + Web 一键唤起本机 Google Flow 登录/切换/续期/登出 + 严格多租户隔离。"""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image

from app.api.routes_edge import reset_pairing_codes_for_tests
from app.core.config import get_settings
from app.services import gflow_provider
from app.services.edge_rpc_hub import EDGE_CALLER_ROLE, EDGE_TARGET_CLIENT_ID, edge_rpc_hub
from app.services.gflow_provider import GFlowProvider, get_gflow_status_cached

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR / "deploy" / "mac_mini"))
from edge_agent import EdgeAgentRunner  # noqa: E402


def _create_stateful_fake_gflow(script_path: Path, state_file: Path, log_file: Path) -> Path:
    """构造带状态持久化的假 gflow-cli，模拟 auth list/status/login/use/renew/logout、credits 与 video i2v。"""
    script = f"""#!/usr/bin/env python3
import sys, json
from pathlib import Path

STATE_FILE = Path({str(state_file)!r})
LOG_FILE = Path({str(log_file)!r})

def load_state():
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return {{"profiles": {{}}, "default": ""}}

def save_state(st):
    STATE_FILE.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")

args = sys.argv[1:]
LOG_FILE.open("a", encoding="utf-8").write(" ".join(args) + "\\n")
st = load_state()

def get_opt(flag, default=""):
    for i, a in enumerate(args):
        if a == flag and i + 1 < len(args):
            return args[i + 1]
    return default

if args[:2] == ["auth", "list"]:
    out = []
    for name, info in st["profiles"].items():
        out.append({{
            "name": name,
            "google_account": info.get("account", f"{{name}}@gmail.com"),
            "is_default": name == st.get("default"),
            "cookies_present": True,
            "last_used_at": "2026-12-24T01:00:00+00:00",
        }})
    print(json.dumps(out))
    sys.exit(0)

if args[:2] == ["auth", "status"]:
    prof = get_opt("--profile") or st.get("default")
    info = st["profiles"].get(prof)
    if info and info.get("valid", True):
        print(f"profile {{prof}}: authenticated")
        sys.exit(0)
    print("not authenticated", file=sys.stderr)
    sys.exit(1)

if args[:2] == ["auth", "login"]:
    prof = get_opt("--profile") or "default"
    acc = get_opt("--account") or f"{{prof}}@gmail.com"
    credits = 1280 if prof == "client_main" else 640
    st["profiles"][prof] = {{"account": acc, "valid": True, "credits": credits}}
    if not st.get("default"):
        st["default"] = prof
    save_state(st)
    print(f"Signed in to Google Flow as {{acc}} (profile={{prof}})")
    sys.exit(0)

if args[:2] == ["auth", "use"]:
    prof = args[2] if len(args) > 2 else ""
    if prof not in st["profiles"]:
        print(f"unknown profile {{prof}}", file=sys.stderr)
        sys.exit(1)
    st["default"] = prof
    save_state(st)
    print(f"Default profile set to {{prof}}")
    sys.exit(0)

if args[:2] == ["auth", "renew"]:
    for info in st["profiles"].values():
        info["valid"] = True
    save_state(st)
    print(json.dumps({{"renewed": list(st["profiles"].keys())}}))
    sys.exit(0)

if args[:2] == ["auth", "logout"]:
    prof = get_opt("--profile") or (args[2] if len(args) > 2 else st.get("default"))
    st["profiles"].pop(prof, None)
    if st.get("default") == prof:
        st["default"] = next(iter(st["profiles"].keys()), "")
    save_state(st)
    print(f"Logged out {{prof}}")
    sys.exit(0)

if args[:2] == ["credits", "list"]:
    out = [
        {{"profile": name, "credits": info.get("credits", 0)}}
        for name, info in st["profiles"].items()
    ]
    print(json.dumps(out))
    sys.exit(0)

if args[:2] == ["credits", "user"]:
    prof = get_opt("--profile") or st.get("default")
    info = st["profiles"].get(prof, {{}})
    print(json.dumps({{"profile": prof, "credits": info.get("credits", 0)}}))
    sys.exit(0)

if args[:3] == ["data", "list", "projects"]:
    print(json.dumps({{"project_id": "proj-local-client-123"}}))
    sys.exit(0)

if args[:2] == ["video", "i2v"]:
    prof = st.get("default")
    if not prof or not st["profiles"].get(prof, {{}}).get("valid"):
        print("ERROR: not authenticated", file=sys.stderr)
        sys.exit(2)
    out_file = get_opt("--out-file")
    Path(out_file).write_bytes(b"\\x00\\x00\\x00\\x18ftypmp42LOCAL_CLIENT_GFLOW_VIDEO")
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
async def test_client_self_pairing_and_local_gflow_login_lifecycle(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'gflow_login.sqlite3'}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(tmp_path / "cloud_storage"))
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")
    monkeypatch.setenv("AUTH_ENFORCEMENT_MODE", "required")
    monkeypatch.setenv("DEFAULT_ADMIN_USERNAME", "admin")
    monkeypatch.setenv("DEFAULT_ADMIN_PASSWORD", "admin123")
    monkeypatch.setattr(gflow_provider, "resolve_gflow_bin", lambda: None)
    gflow_provider._STATUS_CACHE = None

    from app.core.database import get_session_factory, init_db, reset_engine
    from app.main import create_app
    from app.services.auth_service import seed_default_admin_user

    get_settings.cache_clear()
    reset_engine()
    edge_rpc_hub.reset_for_tests()
    reset_pairing_codes_for_tests()
    await init_db()
    async with get_session_factory()() as db:
        await seed_default_admin_user(db)

    app = create_app(start_worker=False)
    transport = ASGITransport(app=app)

    state_file = tmp_path / "gflow_state.json"
    log_file = tmp_path / "gflow_cmd.log"
    fake_gflow = _create_stateful_fake_gflow(tmp_path / "fake_gflow.py", state_file, log_file)
    first_frame = tmp_path / "frame.jpg"
    Image.new("RGB", (180, 320), color=(90, 140, 220)).save(first_frame, format="JPEG")

    try:
        async with AsyncClient(transport=transport, base_url="http://cloud.test") as client:
            # 管理员登录并创建客户 A / 客户 B 及其专属子账号
            adm_tok = (
                await client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
            ).json()["access_token"]
            adm_hdrs = {"Authorization": f"Bearer {adm_tok}"}

            cid_a = (await client.post("/api/clients", headers=adm_hdrs, json={"name": "出海客户A"})).json()["id"]
            cid_b = (await client.post("/api/clients", headers=adm_hdrs, json={"name": "出海客户B"})).json()["id"]

            r_ua = await client.post(
                "/api/auth/users",
                headers=adm_hdrs,
                json={"username": "client_a", "password": "password123", "display_name": "客户A运营", "role": "client_user", "client_id": cid_a},
            )
            assert r_ua.status_code == 200
            r_ub = await client.post(
                "/api/auth/users",
                headers=adm_hdrs,
                json={"username": "client_b", "password": "password123", "display_name": "客户B运营", "role": "client_user", "client_id": cid_b},
            )
            assert r_ub.status_code == 200

            tok_a = (await client.post("/api/auth/login", json={"username": "client_a", "password": "password123"})).json()["access_token"]
            tok_b = (await client.post("/api/auth/login", json={"username": "client_b", "password": "password123"})).json()["access_token"]
            hdrs_a = {"Authorization": f"Bearer {tok_a}"}
            hdrs_b = {"Authorization": f"Bearer {tok_b}"}

            # 1) 客户 A 生成 6 位配对码，本地轻助手自助配对绑定
            r_pair = await client.post("/api/edge/pair/create", headers=hdrs_a, json={})
            assert r_pair.status_code == 200
            pair_data = r_pair.json()
            assert len(pair_data["pair_code"]) == 6
            assert pair_data["client_id"] == cid_a
            assert "--pair-code" in pair_data["cli_command"]

            mac_a = "mac-local-client-a-888"
            runner_a = EdgeAgentRunner(
                "http://cloud.test",
                vault_dir=tmp_path / "vault_a",
                machine_id_override=mac_a,
                gflow_bin=str(fake_gflow),
                transport=transport,
            )
            paired = await runner_a.pair_with_server(pair_data["pair_code"], node_name="客户A的MacBook")
            assert paired["status"] == "paired"
            assert paired["client_id"] == cid_a
            assert runner_a.edge_token.startswith("edge.")
            assert (tmp_path / "vault_a" / ".edge_agent_config.json").exists()

            # 配对码一次性使用，重复提交必须失败，且 edge_agent 给出可读中文报错
            with pytest.raises(RuntimeError, match="配对码无效或已过期"):
                await runner_a.pair_with_server(pair_data["pair_code"])

            # 1.5) 模拟后端重启（重建 FastAPI 实例与清理配置缓存）：已落盘的配对码依然有效
            r_pair2 = await client.post("/api/edge/pair/create", headers=hdrs_a, json={})
            assert r_pair2.status_code == 200
            code_after_restart = r_pair2.json()["pair_code"]
            app_restarted = create_app(start_worker=False)
            runner_a2 = EdgeAgentRunner(
                "http://cloud.test",
                vault_dir=tmp_path / "vault_a2",
                machine_id_override="mac-local-client-a-restarted",
                gflow_bin=str(fake_gflow),
                transport=ASGITransport(app=app_restarted),
            )
            paired2 = await runner_a2.pair_with_server(code_after_restart, node_name="重启后配对设备")
            assert paired2["status"] == "paired"
            assert paired2["client_id"] == cid_a

            # 2) 建立 WSS 会话，初始未登录 -> 真实探活应为 installed=True, auth_ok=False
            edge_rpc_hub.register(cid_a, mac_a, _LoopbackEdgeWebSocket(cid_a, mac_a, runner_a))  # type: ignore[arg-type]
            r_st0 = await client.get("/api/edge/gflow/status?refresh=true", headers=hdrs_a)
            assert r_st0.status_code == 200
            st0 = r_st0.json()
            assert st0["online"] is True
            assert st0["installed"] is True
            assert st0["auth_ok"] is False

            # get_gflow_status_cached() 也应反映真实未登录状态
            tok_cid = EDGE_TARGET_CLIENT_ID.set(cid_a)
            tok_role = EDGE_CALLER_ROLE.set("client_user")
            try:
                cached0 = get_gflow_status_cached()
                assert cached0["installed"] is True
                assert cached0["auth_ok"] is False
            finally:
                EDGE_TARGET_CLIENT_ID.reset(tok_cid)
                EDGE_CALLER_ROLE.reset(tok_role)

            # 3) Web 端触发一键登录 Google Flow（拉起本机 Chrome）
            r_login = await client.post(
                "/api/edge/gflow/login",
                headers=hdrs_a,
                json={"profile": "client_main", "browser": "chrome"},
            )
            assert r_login.status_code == 200
            login_res = r_login.json()
            assert login_res["login_ok"] is True
            assert login_res["auth_ok"] is True
            assert login_res["active_profile"] == "client_main"
            assert login_res["credits"] == 1280

            # 登录完成后，使用客户本地 Google Flow 成功生成视频
            tok_cid = EDGE_TARGET_CLIENT_ID.set(cid_a)
            tok_role = EDGE_CALLER_ROLE.set("client_user")
            try:
                cached1 = get_gflow_status_cached()
                assert cached1["auth_ok"] is True
                assert cached1["credits"] == 1280

                out_mp4 = tmp_path / "gen_local.mp4"
                used_model = await GFlowProvider().generate_video(
                    first_frame_path=first_frame,
                    last_frame_path=None,
                    prompt="Product hero turntable shot",
                    duration_sec=5,
                    aspect_ratio="9:16",
                    output_video_path=out_mp4,
                )
                assert used_model
                assert b"LOCAL_CLIENT_GFLOW_VIDEO" in out_mp4.read_bytes()
            finally:
                EDGE_TARGET_CLIENT_ID.reset(tok_cid)
                EDGE_CALLER_ROLE.reset(tok_role)

            # 4) 添加第二个账号、切换默认账号、无头续期、退出账号
            r_login2 = await client.post(
                "/api/edge/gflow/login",
                headers=hdrs_a,
                json={"profile": "backup_acc", "browser": "chrome", "set_default": True},
            )
            assert r_login2.status_code == 200
            assert r_login2.json()["active_profile"] == "backup_acc"

            r_use = await client.post(
                "/api/edge/gflow/use-profile",
                headers=hdrs_a,
                json={"profile": "client_main"},
            )
            assert r_use.status_code == 200
            assert r_use.json()["active_profile"] == "client_main"

            r_renew = await client.post("/api/edge/gflow/renew", headers=hdrs_a, json={})
            assert r_renew.status_code == 200
            assert r_renew.json()["renew_ok"] is True

            r_logout = await client.post(
                "/api/edge/gflow/logout",
                headers=hdrs_a,
                json={"profile": "backup_acc"},
            )
            assert r_logout.status_code == 200
            assert len(r_logout.json()["profiles"]) == 1

            # 5) 严格多租户隔离：客户 B 无法看到或操控客户 A 的本地节点
            r_st_b = await client.get("/api/edge/gflow/status", headers=hdrs_b)
            assert r_st_b.status_code == 200
            assert r_st_b.json()["online"] is False

            r_cross_login = await client.post(
                "/api/edge/gflow/login",
                headers=hdrs_b,
                json={"client_id": cid_a, "profile": "steal"},
            )
            assert r_cross_login.status_code == 403

            r_cross_pair = await client.post(
                "/api/edge/pair/create",
                headers=hdrs_b,
                json={"client_id": cid_a},
            )
            assert r_cross_pair.status_code == 403
    finally:
        edge_rpc_hub.reset_for_tests()
        reset_pairing_codes_for_tests()
        gflow_provider._STATUS_CACHE = None
        reset_engine()
        get_settings.cache_clear()


def test_ws_connect_kwargs_compat_for_old_and_new_websockets():
    def old_connect(uri, *, ssl=None, max_size=None, ping_interval=None, ping_timeout=None, **kwargs):
        return None

    def new_connect(uri, *, proxy=True, ssl=None, max_size=None, ping_interval=None, ping_timeout=None):
        return None

    old_kw = EdgeAgentRunner._build_ws_connect_kwargs(old_connect, None)
    new_kw = EdgeAgentRunner._build_ws_connect_kwargs(new_connect, None)
    assert "proxy" not in old_kw
    assert new_kw.get("proxy") is None


def test_build_gflow_env_strips_socks_all_proxy_when_http_proxy_present(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:10808")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:10808")
    monkeypatch.setenv("ALL_PROXY", "socks5://127.0.0.1:10808")
    monkeypatch.setenv("all_proxy", "socks5h://127.0.0.1:10808")
    env = EdgeAgentRunner._build_gflow_env()
    assert env.get("HTTP_PROXY") == "http://127.0.0.1:10808"
    assert "ALL_PROXY" not in env
    assert "all_proxy" not in env


