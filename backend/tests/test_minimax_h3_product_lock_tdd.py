import base64
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from PIL import Image

from app.core.config import get_settings


def _make_jpg(path: Path, color: tuple[int, int, int]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (400, 400), color).save(path, format="JPEG", quality=90)
    return path


@pytest.mark.asyncio
async def test_minimax_product_mode_uses_h3_images_edits_with_all_product_refs(tmp_path: Path, monkeypatch):
    """TDD 1: 单品电商模式 (prompt_mode='product') 必须调用 MiniMax-H3-Image /v1/images/edits 并传入全部上传商品参考图。"""
    from app.services.minimax_provider import MiniMaxProvider

    monkeypatch.setenv("MINIMAX_API_KEY", "sk-cp-test-h3")
    monkeypatch.setenv("MINIMAX_API_BASE", "https://api.minimaxi.com")
    monkeypatch.setenv("MINIMAX_IMAGE_EDIT_MODEL", "MiniMax-H3-Image")
    get_settings.cache_clear()

    p1 = _make_jpg(tmp_path / "prod_1.jpg", (240, 240, 240))
    p2 = _make_jpg(tmp_path / "prod_2.jpg", (220, 230, 220))
    p3 = _make_jpg(tmp_path / "prod_3.jpg", (210, 210, 230))
    fake_out = p1.read_bytes()

    captured: list[tuple[str, dict]] = []

    async def _fake_post(self, url, headers=None, json=None, **kwargs):
        captured.append((url, json))
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {
            "data": [{"b64_json": base64.b64encode(fake_out).decode("ascii")}],
        }
        return resp

    mm = MiniMaxProvider()
    try:
        with patch("httpx.AsyncClient.post", new=_fake_post):
            img_bytes, model_name = await mm.generate_image(
                prompt="Commercial macro shot of the exact white electric nail clipper.",
                ref_image_paths=[p1, p2, p3],
                aspect_ratio="9:16",
                resolution="720p",
                prompt_mode="product",
            )
        assert img_bytes == fake_out
        assert model_name == "MiniMax-H3-Image"
        assert len(captured) == 1
        called_url, payload = captured[0]
        assert called_url.endswith("/v1/images/edits")
        assert payload["model"] == "MiniMax-H3-Image"
        assert payload["aspect_ratio"] == "9:16"
        assert len(payload["images"]) == 3
        assert all(x["image_url"].startswith("data:image/jpeg;base64,") for x in payload["images"])
    finally:
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_product_refine_prompt_has_no_drama_bedroom_pollution(tmp_path: Path, monkeypatch):
    """TDD 2: 验证商品模式重抽时不会混入 'bedroom layout' / 'character faces' 等短剧提示词污染。"""
    from app.services.genai_provider import GenAIProvider
    from app.services.minimax_provider import MiniMaxProvider

    monkeypatch.setenv("MOCK_AI_MODE", "false")
    monkeypatch.setenv("MEDIA_PROVIDER_PRIORITY", "minimax_only")
    monkeypatch.setenv("MINIMAX_API_KEY", "sk-cp-test-h3")
    get_settings.cache_clear()

    p1 = _make_jpg(tmp_path / "prod_main.jpg", (235, 235, 235))
    fake_out = p1.read_bytes()
    seen_prompts: list[str] = []

    async def _fake_gen(self, **kwargs):
        seen_prompts.append(kwargs["prompt"])
        return fake_out, "MiniMax-H3-Image"

    provider = GenAIProvider()
    try:
        with patch.object(MiniMaxProvider, "generate_image", new=_fake_gen):
            await provider.generate_keyframe(
                prompt="Macro shot of electric nail clipper.",
                ref_image_paths=[p1],
                aspect_ratio="9:16",
                resolution="720p",
                refine_instruction="严格按照我上传的白色电动指甲刀实拍图来生成",
                prompt_mode="product",
            )
        assert len(seen_prompts) == 1
        pr = seen_prompts[0].lower()
        assert "bedroom" not in pr
        assert "character faces" not in pr
        assert "numbered image references" not in pr
        assert "no text" in pr or "no diagrams" in pr
    finally:
        get_settings.cache_clear()


def test_storyboard_prompt_requires_uploaded_product_in_every_shot():
    """TDD 3: 验证单品分镜提示词明确要求每个镜头都必须锚定用户上传的真实商品图。"""
    from app.services.genai_provider import GenAIProvider

    prompt = GenAIProvider._build_storyboard_prompt(
        product_name="电动指甲刀",
        product_description="一键修剪带打磨、绿灯提示、透明储屑仓",
        brand_guidelines="",
        platform="douyin",
        language="zh-CN",
        render_strategy="hybrid",
        input_mode="auto_script",
        user_script="",
        template_system_prompt="爆款带货",
        shot_count=3,
    )
    assert "上传" in prompt and "参考图" in prompt
    assert "不要" in prompt or "禁止" in prompt or "必须" in prompt
