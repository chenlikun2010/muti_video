"""TDD：验证 CLIProxy 优先文生图/图生图适配层（gemini-3.1-flash-image & gpt-image-2）。"""

from __future__ import annotations

import base64
import io
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from PIL import Image

from app.core.config import get_settings


def _fake_jpeg_bytes(color=(230, 210, 190)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (128, 192), color).save(buf, format="JPEG")
    return buf.getvalue()


def _fake_png_bytes(color=(190, 220, 240)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", (128, 192), (*color, 255)).save(buf, format="PNG")
    return buf.getvalue()


@pytest.mark.asyncio
async def test_cliproxy_gemini_chat_completions_i2i_and_gpt_image_2_edits(tmp_path: Path, monkeypatch):
    """TDD 1: 验证 gemini-3.1-flash-image 走 /chat/completions 解析 images[]，gpt-image-2 走 /images/edits & /images/generations。"""
    monkeypatch.setenv("CLIPROXY_API_BASE", "http://127.0.0.1:8317/v1")
    monkeypatch.setenv("CLIPROXY_API_KEY", "kane2026")
    monkeypatch.setenv("CLIPROXY_IMAGE_MODEL", "gemini-3.1-flash-image")
    monkeypatch.setenv("CLIPROXY_FALLBACK_IMAGE_MODEL", "gpt-image-2")
    monkeypatch.setenv("PREFER_CLIPROXY_IMAGE", "true")
    get_settings.cache_clear()

    from app.services.cliproxy_provider import CLIProxyImageProvider

    ref_img = tmp_path / "product.jpg"
    ref_img.write_bytes(_fake_jpeg_bytes())

    out_jpg_b64 = base64.b64encode(_fake_jpeg_bytes((250, 240, 230))).decode()
    out_png_b64 = base64.b64encode(_fake_png_bytes((200, 230, 250))).decode()

    calls: list[tuple[str, str]] = []

    async def _mock_post(self, url, **kwargs):
        calls.append((url, kwargs.get("headers", {}).get("Authorization", "")))
        if url.endswith("/chat/completions"):
            body = kwargs["json"]
            assert body["model"] == "gemini-3.1-flash-image"
            parts = body["messages"][0]["content"]
            assert any(p.get("type") == "image_url" for p in parts), "图生图必须携带参考图 image_url"
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "images": [
                                    {
                                        "type": "image_url",
                                        "image_url": {"url": f"data:image/jpeg;base64,{out_jpg_b64}"},
                                    }
                                ],
                            }
                        }
                    ]
                },
            )
        if url.endswith("/images/edits"):
            assert kwargs["data"]["model"] == "gpt-image-2"
            assert kwargs["data"]["size"] == "1024x1536"
            assert len(kwargs["files"]) == 1
            return httpx.Response(200, json={"data": [{"b64_json": out_png_b64}]})
        if url.endswith("/images/generations"):
            assert kwargs["json"]["model"] == "gpt-image-2"
            assert kwargs["json"]["size"] == "1536x1024"
            return httpx.Response(200, json={"data": [{"b64_json": out_png_b64}]})
        raise AssertionError(f"Unexpected URL: {url}")

    provider = CLIProxyImageProvider()
    with patch.object(httpx.AsyncClient, "post", new=_mock_post):
        # 1) gemini-3.1-flash-image 图生图
        img1, model1 = await provider.generate_image(
            prompt="Cream minimal product photo",
            ref_image_paths=[ref_img],
            aspect_ratio="9:16",
            model_override="gemini-3.1-flash-image",
        )
        assert model1 == "gemini-3.1-flash-image"
        assert img1[:2] == b"\xff\xd8"  # valid JPEG

        # 2) gpt-image-2 图生图（/images/edits）
        img2, model2 = await provider.generate_image(
            prompt="Luxury studio product photo",
            ref_image_paths=[ref_img],
            aspect_ratio="9:16",
            model_override="gpt-image-2",
        )
        assert model2 == "gpt-image-2"
        assert img2[:2] == b"\xff\xd8"  # PNG auto-normalized to JPEG

        # 3) gpt-image-2 纯文生图（无参考图 -> /images/generations）
        img3, model3 = await provider.generate_image(
            prompt="Pure text-to-image banner",
            ref_image_paths=[],
            aspect_ratio="16:9",
            model_override="gpt-image-2",
        )
        assert model3 == "gpt-image-2"
        assert img3[:2] == b"\xff\xd8"

    assert all(auth == "Bearer kane2026" for _, auth in calls)
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_genai_provider_prefers_cliproxy_when_enabled_and_allows_explicit_override(tmp_path: Path, monkeypatch):
    """TDD 2: 当 PREFER_CLIPROXY_IMAGE=true 时，GenAIProvider.generate_keyframe 优先走 CLIProxy；显式选 cliproxy_gpt 时优先用 gpt-image-2。"""
    monkeypatch.setenv("MOCK_AI_MODE", "false")
    monkeypatch.setenv("PREFER_CLIPROXY_IMAGE", "true")
    monkeypatch.setenv("CLIPROXY_API_BASE", "http://127.0.0.1:8317/v1")
    monkeypatch.setenv("CLIPROXY_API_KEY", "kane2026")
    monkeypatch.setenv("CLIPROXY_IMAGE_MODEL", "gemini-3.1-flash-image")
    monkeypatch.setenv("CLIPROXY_FALLBACK_IMAGE_MODEL", "gpt-image-2")
    get_settings.cache_clear()

    from app.services.cliproxy_provider import CLIProxyImageProvider
    from app.services.genai_provider import GenAIProvider

    ref_img = tmp_path / "prod.jpg"
    ref_img.write_bytes(_fake_jpeg_bytes())

    fake_bytes = _fake_jpeg_bytes((245, 235, 225))
    gp = GenAIProvider()

    with patch.object(
        CLIProxyImageProvider,
        "generate_image",
        new=AsyncMock(side_effect=[(fake_bytes, "gemini-3.1-flash-image"), (fake_bytes, "gpt-image-2")]),
    ) as mock_cli, patch.object(gp, "_generate_keyframe_gemini", new=AsyncMock()) as mock_direct_gemini:
        # auto 默认优先走 CLIProxy (gemini-3.1-flash-image)
        b1, meta1 = await gp.generate_keyframe(
            prompt="Product cover",
            ref_image_paths=[ref_img],
            aspect_ratio="9:16",
            resolution="720p",
            image_provider_override="auto",
        )
        assert b1 == fake_bytes
        assert meta1.model_id == "cliproxy:gemini-3.1-flash-image"
        assert mock_direct_gemini.await_count == 0

        # 显式指定 cliproxy_gpt 走 gpt-image-2
        b2, meta2 = await gp.generate_keyframe(
            prompt="Product detail",
            ref_image_paths=[ref_img],
            aspect_ratio="9:16",
            resolution="720p",
            image_provider_override="cliproxy_gpt",
        )
        assert b2 == fake_bytes
        assert meta2.model_id == "cliproxy:gpt-image-2"
        assert mock_cli.await_args_list[1].kwargs["model_override"] == "gpt-image-2"

    get_settings.cache_clear()
