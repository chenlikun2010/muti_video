"""TDD：验证 Phase 1「云端中心平台 → WSS 实时边端 RPC → 客户 Mac mini 本机 CLIProxy」多租户隔离路由闭环。"""

from __future__ import annotations

import base64
import io
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from PIL import Image
from starlette.testclient import TestClient

from app.core.config import get_settings
from app.services.cliproxy_provider import CLIProxyAPIError, CLIProxyImageProvider
from app.services.edge_rpc_hub import EDGE_CALLER_ROLE, EDGE_TARGET_CLIENT_ID, edge_rpc_hub

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR / "deploy" / "mac_mini"))
from edge_agent import EdgeAgentRunner  # noqa: E402


def _make_tiny_jpeg_b64(color: tuple[int, int, int]) -> str:
    buf = io.BytesIO()
    Image.new("RGB", (64, 96), color=color).save(buf, format="JPEG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


class _LoopbackEdgeWebSocket:
    """将云端 edge_rpc_hub.send_json 直接投递到客户 Mac mini EdgeAgentRunner.handle_rpc_request 的测试桩。"""

    def __init__(self, client_id: int, machine_id: str, runner: EdgeAgentRunner) -> None:
        self.client_id = client_id
        self.machine_id = machine_id
        self.runner = runner

    async def send_json(self, message: dict[str, Any]) -> None:
        assert message["type"] == "rpc_request"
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
async def test_cliproxy_text_and_image_route_strictly_to_client_mac_mini(tmp_path: Path, monkeypatch):
    # 云端故意不配置 CLIPROXY_API_BASE，证明完全经由客户 Mac mini 本机 CLIProxy 完成！
    monkeypatch.setenv("CLIPROXY_API_BASE", "")
    monkeypatch.setenv("CLIPROXY_API_KEY", "")
    get_settings.cache_clear()
    edge_rpc_hub.reset_for_tests()

    calls_a: list[str] = []
    calls_b: list[str] = []
    img_a_b64 = _make_tiny_jpeg_b64((20, 120, 220))
    img_b_b64 = _make_tiny_jpeg_b64((220, 60, 40))

    def _mock_local_cliproxy_a(request: httpx.Request) -> httpx.Response:
        calls_a.append(request.url.path)
        if request.url.path.endswith("/chat/completions"):
            body = request.read().decode("utf-8")
            if "gemini-3.1-flash-image" in body:
                return httpx.Response(
                    200,
                    json={
                        "choices": [
                            {
                                "message": {
                                    "images": [
                                        {"image_url": {"url": f"data:image/jpeg;base64,{img_a_b64}"}}
                                    ]
                                }
                            }
                        ]
                    },
                )
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": "FROM_CLIENT_A_GOOGLE_ONE_ACCOUNT"}}],
                    "usage": {"prompt_tokens": 12, "completion_tokens": 8},
                },
            )
        return httpx.Response(404, json={"error": "not found"})

    def _mock_local_cliproxy_b(request: httpx.Request) -> httpx.Response:
        calls_b.append(request.url.path)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "FROM_CLIENT_B_GOOGLE_ONE_ACCOUNT"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            },
        )

    runner_a = EdgeAgentRunner(
        "https://video.fckvip.cn",
        vault_dir=tmp_path / "vault_a",
        machine_id_override="mac-client-a",
        cliproxy_base="http://127.0.0.1:8317/v1",
        cliproxy_key="sk-client-a-local",
        cliproxy_transport=httpx.MockTransport(_mock_local_cliproxy_a),
    )
    runner_b = EdgeAgentRunner(
        "https://video.fckvip.cn",
        vault_dir=tmp_path / "vault_b",
        machine_id_override="mac-client-b",
        cliproxy_base="http://127.0.0.1:8317/v1",
        cliproxy_key="sk-client-b-local",
        cliproxy_transport=httpx.MockTransport(_mock_local_cliproxy_b),
    )

    edge_rpc_hub.register(101, "mac-client-a", _LoopbackEdgeWebSocket(101, "mac-client-a", runner_a))  # type: ignore[arg-type]
    edge_rpc_hub.register(202, "mac-client-b", _LoopbackEdgeWebSocket(202, "mac-client-b", runner_b))  # type: ignore[arg-type]

    try:
        # 1) 客户 A 请求文本与生图 -> 精准命中客户 A 的 Mac mini，绝不串到客户 B
        tok_cid = EDGE_TARGET_CLIENT_ID.set(101)
        tok_role = EDGE_CALLER_ROLE.set("client_user")
        try:
            provider = CLIProxyImageProvider()
            assert provider.is_configured is True

            text, model, in_t, out_t = await provider.generate_text("写一段汽车泡沫清洁剂英文脚本")
            assert text == "FROM_CLIENT_A_GOOGLE_ONE_ACCOUNT"
            assert in_t == 12 and out_t == 8

            img_bytes, img_model = await provider.generate_image("Car foam cleaner bottle", [], aspect_ratio="9:16")
            assert len(img_bytes) > 100
            assert img_model == "gemini-3.1-flash-image"
            assert len(calls_a) == 2
            assert len(calls_b) == 0
        finally:
            EDGE_TARGET_CLIENT_ID.reset(tok_cid)
            EDGE_CALLER_ROLE.reset(tok_role)

        # 2) 客户 B 请求 -> 精准命中客户 B 的 Mac mini
        tok_cid = EDGE_TARGET_CLIENT_ID.set(202)
        tok_role = EDGE_CALLER_ROLE.set("client_user")
        try:
            text_b, _, _, _ = await CLIProxyImageProvider().generate_text("test B")
            assert text_b == "FROM_CLIENT_B_GOOGLE_ONE_ACCOUNT"
            assert len(calls_b) == 1
        finally:
            EDGE_TARGET_CLIENT_ID.reset(tok_cid)
            EDGE_CALLER_ROLE.reset(tok_role)

        # 3) 无在线 Mac mini 的客户 C -> 严格隔离拒绝，绝不借用客户 A 或 B 的节点！
        tok_cid = EDGE_TARGET_CLIENT_ID.set(303)
        tok_role = EDGE_CALLER_ROLE.set("client_user")
        try:
            with pytest.raises(CLIProxyAPIError):
                await CLIProxyImageProvider().generate_text("test C")
        finally:
            EDGE_TARGET_CLIENT_ID.reset(tok_cid)
            EDGE_CALLER_ROLE.reset(tok_role)
    finally:
        edge_rpc_hub.reset_for_tests()
        get_settings.cache_clear()


def test_edge_websocket_handshake_auth_and_ping_pong(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'ws_edge.sqlite3'}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(tmp_path / "storage"))
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")
    monkeypatch.setenv("AUTH_ENFORCEMENT_MODE", "required")
    monkeypatch.setenv("DEFAULT_ADMIN_USERNAME", "admin")
    monkeypatch.setenv("DEFAULT_ADMIN_PASSWORD", "admin123")

    from app.core.database import reset_engine
    from app.main import create_app

    get_settings.cache_clear()
    reset_engine()
    edge_rpc_hub.reset_for_tests()

    app = create_app(start_worker=False)
    try:
        with TestClient(app) as tc:
            # 1) 管理员登录 -> 建客户 -> 绑定 Mac mini 节点 -> 获取 edge_token
            adm_tok = tc.post("/api/auth/login", json={"username": "admin", "password": "admin123"}).json()[
                "access_token"
            ]
            hdrs = {"Authorization": f"Bearer {adm_tok}"}
            cid = tc.post("/api/clients", headers=hdrs, json={"name": "WSS测试客户"}).json()["id"]
            mac_id = "mac-ws-test-0001"
            tc.post(
                "/api/edge/nodes/register",
                headers=hdrs,
                json={"machine_id": mac_id, "client_id": cid, "node_name": "WSS-Mac"},
            )
            hb = tc.post("/api/edge/heartbeat", json={"machine_id": mac_id, "hw_model": "Mac16,1"})
            assert hb.status_code == 200
            edge_token = hb.json()["edge_token"]

            # 2) 非法 token 拒绝连接
            with pytest.raises(Exception):
                with tc.websocket_connect("/api/edge/ws?token=invalid"):
                    pass

            # 3) 合法 edge_token 建连成功，支持 welcome + ping/pong，且 /api/edge/rpc-status 显示在线
            with tc.websocket_connect(f"/api/edge/ws?token={edge_token}") as ws:
                welcome = ws.receive_json()
                assert welcome["type"] == "welcome"
                assert welcome["client_id"] == cid
                assert welcome["machine_id"] == mac_id

                ws.send_json({"type": "ping"})
                pong = ws.receive_json()
                assert pong["type"] == "pong"

                st = tc.get("/api/edge/rpc-status", headers=hdrs)
                assert st.status_code == 200
                assert st.json()["online_count"] == 1
                assert st.json()["sessions"][0]["machine_id"] == mac_id

            # 断连后自动清理
            st_after = tc.get("/api/edge/rpc-status", headers=hdrs)
            assert st_after.json()["online_count"] == 0
    finally:
        edge_rpc_hub.reset_for_tests()
        reset_engine()
        get_settings.cache_clear()
