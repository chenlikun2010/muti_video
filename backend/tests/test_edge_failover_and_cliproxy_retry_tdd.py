from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from app.services.cliproxy_provider import (
    CLIProxyAPIError,
    CLIProxyImageProvider,
    _MODEL_COOLDOWN_UNTIL,
)
from app.services.edge_rpc_hub import EdgeRPCError, EdgeRPCHub


class _DummyWS:
    def __init__(self, handler):
        self._handler = handler

    async def send_json(self, obj):
        await self._handler(obj)


@pytest.mark.asyncio
async def test_edge_rpc_hub_failover_skips_unauthenticated_or_drifted_node():
    hub = EdgeRPCHub()

    async def ws1_handler(obj):
        hub.handle_incoming_message(
            1,
            "mac-node-broken",
            {
                "type": "rpc_response",
                "req_id": obj["req_id"],
                "ok": False,
                "error": "GFLOW_AUTH_ERROR: No Profile Found",
            },
        )

    async def ws2_handler(obj):
        hub.handle_incoming_message(
            2,
            "mac-node-healthy",
            {
                "type": "rpc_response",
                "req_id": obj["req_id"],
                "ok": True,
                "data": {"model": "omni-1.2-flash", "artifact_rel_path": "edge/ok.mp4"},
            },
        )

    s1 = hub.register(1, "mac-node-broken", _DummyWS(ws1_handler))
    s2 = hub.register(2, "mac-node-healthy", _DummyWS(ws2_handler))
    # 让 broken 节点先成为最近活跃节点，验证首次命中失败后自动切换到 healthy
    hub.touch(1, "mac-node-broken")

    res = await hub.call_edge_failover("gflow_generate_video", {"prompt": "hi"}, caller_role="admin")
    assert res["artifact_rel_path"] == "edge/ok.mp4"
    # 冷却期内再次调用应直接优先命中 healthy 节点
    cands = hub.ordered_candidates("gflow_generate_video", caller_role="admin")
    assert cands[0].machine_id == s2.machine_id
    assert cands[1].machine_id == s1.machine_id


@pytest.mark.asyncio
async def test_cliproxy_image_provider_retries_last_candidate_on_transient_504():
    p = CLIProxyImageProvider()
    p.api_base = "http://127.0.0.1:8317/v1"
    p.api_key = "test"
    p.primary_model = "gemini-3.1-flash-image"
    p.fallback_model = "gpt-image-2"

    calls: list[str] = []
    fake_jpg = b"\xff\xd8\xff\xe0" + b"0" * 512

    async def fake_chat(client, model, prompt, refs, aspect):
        calls.append(model)
        raise CLIProxyAPIError("CLIProxy chat/completions(gemini-3.1-flash-image) HTTP 503: No capacity available")

    async def fake_openai(client, model, prompt, refs, aspect):
        calls.append(model)
        if calls.count(model) == 1:
            raise CLIProxyAPIError("CLIProxy images(gpt-image-2) HTTP 504: Gateway Timeout")
        return fake_jpg

    try:
        with (
            patch.object(p, "_call_chat_image_model", side_effect=fake_chat),
            patch.object(p, "_call_openai_image_model", side_effect=fake_openai),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            img, used_model = await p.generate_image("test prompt", ref_image_paths=[])
            assert used_model == "gpt-image-2"
            assert img == fake_jpg
            assert calls == ["gemini-3.1-flash-image", "gpt-image-2", "gpt-image-2"]
    finally:
        _MODEL_COOLDOWN_UNTIL.clear()
