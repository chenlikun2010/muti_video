from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image

from app.core.config import get_settings


@pytest.mark.asyncio
async def test_video_provider_default_omni_and_explicit_minimax_routing(tmp_path: Path, monkeypatch):
    """TDD: 验证 /drama 与 /create 默认视频模型为 gemini_omni，且可手动切换 minimax_first 真正控制底层路由。"""
    from app.schemas.dto import DramaTaskCreate, VoiceConfig
    from app.services.genai_provider import GenAIProvider
    from app.services.minimax_provider import MiniMaxProvider

    # 1) Schema 默认值校验：默认 auto，按 .env 动态解析为 gemini_omni 或 minimax_only
    assert VoiceConfig().video_provider == "auto"
    assert DramaTaskCreate(product_id=1, story_premise="测试五幕短剧创意内容").video_provider == "auto"
    monkeypatch.setenv("DEFAULT_VIDEO_PROVIDER", "gemini_omni")
    get_settings.cache_clear()
    assert get_settings().resolve_video_provider(VoiceConfig().video_provider) == "gemini_omni"

    # 2) 路由实测：即使全局 .env 为 minimax_first，传入 video_provider_override="gemini_omni" 必须跳过 MiniMax 直连 Omni 1.2 Flash
    monkeypatch.setenv("MOCK_AI_MODE", "false")
    monkeypatch.setenv("MEDIA_PROVIDER_PRIORITY", "minimax_first")
    monkeypatch.setenv("MINIMAX_API_KEY", "sk-cp-test")
    monkeypatch.setenv("GEMINI_API_KEY", "test-gem")
    get_settings.cache_clear()

    img = tmp_path / "f1.jpg"
    Image.new("RGB", (360, 640), (80, 100, 140)).save(img, "JPEG")
    out_omni = tmp_path / "out_omni.mp4"
    out_mm = tmp_path / "out_mm.mp4"

    mm_mock = AsyncMock(side_effect=lambda **kw: (kw["output_video_path"].write_bytes(b"MM"), "MiniMax-Hailuo-2.3")[1])
    gem_mock = AsyncMock(side_effect=lambda **kw: (kw["output_video_path"].write_bytes(b"OMNI"), (1000, 2000))[1])

    provider = GenAIProvider()
    try:
        with patch.object(MiniMaxProvider, "generate_video", new=mm_mock), patch.object(
            GenAIProvider, "_generate_video_gemini", new=gem_mock
        ):
            # A) 显式选 gemini_omni -> 不调 MiniMax，直走 Gemini Omni 1.2 Flash
            meta_omni = await provider.generate_video_clip(
                first_frame_path=img,
                last_frame_path=None,
                camera_motion_prompt="smooth pan",
                audio_sfx_prompt="quiet",
                duration_sec=5,
                aspect_ratio="9:16",
                resolution="720p",
                output_video_path=out_omni,
                video_provider_override="gemini_omni",
            )
            assert mm_mock.await_count == 0
            assert gem_mock.await_count == 1
            assert "gemini-omni" in meta_omni.model_id

            # B) 显式选 minimax_first -> 优先调 MiniMax
            meta_mm = await provider.generate_video_clip(
                first_frame_path=img,
                last_frame_path=None,
                camera_motion_prompt="smooth pan",
                audio_sfx_prompt="quiet",
                duration_sec=5,
                aspect_ratio="9:16",
                resolution="720p",
                output_video_path=out_mm,
                video_provider_override="minimax_first",
            )
            assert mm_mock.await_count == 1
            assert meta_mm.model_id.startswith("minimax:")
    finally:
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_drama_and_create_apis_persist_video_provider(tmp_path: Path, monkeypatch):
    """TDD: 验证 POST /api/drama/tasks 与 POST /api/tasks 正确持久化默认 gemini_omni 与用户选择的 minimax_first。"""
    db_file = tmp_path / "test_vp_api.sqlite3"
    storage_dir = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("MOCK_AI_MODE", "true")
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")
    monkeypatch.setenv("DEFAULT_VIDEO_PROVIDER", "gemini_omni")

    from app.core.database import get_session_factory, init_db, reset_engine
    from app.main import create_app
    from app.models.entities import Product, ProductAsset

    get_settings.cache_clear()
    reset_engine()
    await init_db()

    img_rel = "products/p1/main.jpg"
    img_abs = storage_dir / img_rel
    img_abs.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (512, 512), (200, 180, 160)).save(img_abs, "JPEG")

    async with get_session_factory()() as db:
        prod = Product(sku="VP-1", name="电动指甲刀", category="个护", description="测试")
        db.add(prod)
        await db.flush()
        db.add(
            ProductAsset(
                product_id=prod.id,
                asset_role="main",
                original_filename="main.jpg",
                local_path=img_rel,
                file_md5="abc123",
                width=512,
                height=512,
                sort_order=0,
            )
        )
        await db.commit()
        pid = prod.id

    app = create_app(start_worker=False)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 1) /drama 默认 -> gemini_omni
            rd1 = await client.post(
                "/api/drama/tasks",
                json={"product_id": pid, "story_premise": "深夜剪指甲五幕测试短剧内容"},
            )
            assert rd1.status_code == 200, rd1.text
            assert rd1.json()["voice_config_json"]["video_provider"] == "gemini_omni"

            # 2) /drama 手动选 minimax_first
            rd2 = await client.post(
                "/api/drama/tasks",
                json={
                    "product_id": pid,
                    "story_premise": "深夜剪指甲五幕测试短剧内容",
                    "video_provider": "minimax_first",
                },
            )
            assert rd2.status_code == 200, rd2.text
            assert rd2.json()["voice_config_json"]["video_provider"] == "minimax_first"

            # 3) /create 默认 -> gemini_omni
            rc1 = await client.post("/api/tasks", json={"product_id": pid})
            assert rc1.status_code == 200, rc1.text
            assert rc1.json()["voice_config_json"]["video_provider"] == "gemini_omni"

            # 4) /create 手动选 minimax_first
            rc2 = await client.post(
                "/api/tasks",
                json={"product_id": pid, "voice_config": {"video_provider": "minimax_first"}},
            )
            assert rc2.status_code == 200, rc2.text
            assert rc2.json()["voice_config_json"]["video_provider"] == "minimax_first"
    finally:
        reset_engine()
        get_settings.cache_clear()
