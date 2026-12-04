import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image

from app.core.config import get_settings


def _make_jpg(path: Path, color: tuple[int, int, int]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (720, 1280), color).save(path, format="JPEG", quality=90)
    return path


def _make_wav(path: Path, freq: int, duration: float, volume: float = 0.45) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    res = subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=44100:duration={duration:.2f}",
            "-af", f"volume={volume}",
            "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le",
            str(path),
        ],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stderr
    return path


def test_slideshow_only_pricing_has_zero_video_cost():
    """TDD 1: 验证 slideshow_only 图文视频计价中视频模型费用严格为 0，仅计算图生图费用。"""
    from app.services.pricing import estimate_cost

    est = estimate_cost(
        render_strategy="slideshow_only",
        resolution="720p",
        billing_tier="batch",
        shot_count=5,
        task_count=1,
    )
    assert est.ai_video_seconds_per_task == 0
    assert est.video_cost_usd == 0.0
    assert est.images_per_task == 5
    assert est.total_duration_per_task == 15
    assert est.per_task_cny < 2.0


@pytest.mark.asyncio
async def test_image_provider_override_routes_to_gemini_nano_or_minimax_h3(tmp_path: Path, monkeypatch):
    """TDD 2: 验证图生图支持按 image_provider_override 显式指定 gemini_nano 或 minimax_h3。"""
    from app.services.genai_provider import GenAIProvider
    from app.services.minimax_provider import MiniMaxProvider

    monkeypatch.setenv("MOCK_AI_MODE", "false")
    monkeypatch.setenv("MEDIA_PROVIDER_PRIORITY", "minimax_first")
    monkeypatch.setenv("MINIMAX_API_KEY", "sk-cp-test")
    monkeypatch.setenv("GEMINI_API_KEY", "test-gem")
    get_settings.cache_clear()

    ref = _make_jpg(tmp_path / "prod.jpg", (230, 220, 210))
    fake_bytes = ref.read_bytes()

    mm_mock = AsyncMock(return_value=(fake_bytes, "MiniMax-H3-Image"))
    gem_mock = AsyncMock(return_value=(fake_bytes, 800, 1120))

    provider = GenAIProvider()
    try:
        with patch.object(MiniMaxProvider, "generate_image", new=mm_mock), patch.object(
            GenAIProvider, "_generate_keyframe_gemini", new=gem_mock
        ):
            # A) 显式选 gemini_nano -> 跳过 MiniMax 直连 Nano Banana 2.1
            _, m_gem = await provider.generate_keyframe(
                prompt="Cream minimal product showcase",
                ref_image_paths=[ref],
                aspect_ratio="9:16",
                resolution="720p",
                image_provider_override="gemini_nano",
            )
            assert mm_mock.await_count == 0
            assert gem_mock.await_count == 1
            assert "nano-banana" in m_gem.model_id

            # B) 显式选 minimax_h3 -> 直连 MiniMax-H3-Image
            _, m_mm = await provider.generate_keyframe(
                prompt="Cream minimal product showcase",
                ref_image_paths=[ref],
                aspect_ratio="9:16",
                resolution="720p",
                image_provider_override="minimax_h3",
            )
            assert mm_mock.await_count == 1
            assert m_mm.model_id == "minimax:MiniMax-H3-Image"
    finally:
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_slideshow_e2e_pipeline_uses_zero_video_ai_and_produces_xfade_bgm_mp4(tmp_path: Path, monkeypatch):
    """TDD 3: 端到端验证图文视频全流程：创建 slideshow_only 任务 -> 生成 5 张介绍图 -> 0 次视频 AI 调用 -> FFmpeg xfade + 舒缓 BGM 成片。"""
    db_file = tmp_path / "slideshow_e2e.sqlite3"
    storage_dir = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("MOCK_AI_MODE", "true")
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")

    from app.core.database import get_session_factory, init_db, reset_engine
    from app.main import create_app
    from app.models.entities import Product, ProductAsset
    from app.services.audio_library_catalog import seed_builtin_sfx_tracks
    from app.services.drama_audio_service import seed_builtin_bgm_tracks
    from app.services.genai_provider import GenAIProvider
    from app.services.media_qc_service import measure_integrated_lufs
    from app.services.pipeline import execute_task_step
    from app.services.shot_sync_engine import probe_stream_duration

    get_settings.cache_clear()
    reset_engine()
    await init_db()

    img_rel = "products/p1/main.jpg"
    _make_jpg(storage_dir / img_rel, (235, 225, 215))

    async with get_session_factory()() as db:
        await seed_builtin_bgm_tracks(db)
        await seed_builtin_sfx_tracks(db)
        prod = Product(sku="SLIDE-1", name="电动指甲刀", category="个护", description="一键修剪带打磨、不伤肉、碎屑自动收纳")
        db.add(prod)
        await db.flush()
        db.add(
            ProductAsset(
                product_id=prod.id,
                asset_role="main",
                original_filename="main.jpg",
                local_path=img_rel,
                file_md5="slide123",
                width=720,
                height=1280,
                sort_order=0,
            )
        )
        await db.commit()
        pid = prod.id

    app = create_app(start_worker=False)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            r = await client.post(
                "/api/tasks",
                json={
                    "product_id": pid,
                    "title": "电动指甲刀舒缓图文视频",
                    "render_strategy": "slideshow_only",
                    "require_frame_review": False,
                    "voice_config": {
                        "enable_tts": False,
                        "enable_subtitles": False,
                        "bgm_mode": "mood_auto",
                        "bgm_mood": "warm_daily",
                        "enable_sfx": True,
                        "sfx_preset": "subtle",
                        "image_provider": "auto",
                        "slide_count": 5,
                        "slide_duration_sec": 3,
                        "transition_style": "fade",
                        "visual_style": "cream_minimal",
                        "compose_engine": "ffmpeg",
                    },
                },
            )
            assert r.status_code == 200, r.text
            tid = r.json()["id"]

            # 严密监控：整个图文视频流程绝不能调用 generate_video_clip（0 视频模型费用！）
            from sqlalchemy import select
            from app.models.entities import VideoTask

            async with get_session_factory()() as db:
                t_obj = await db.scalar(select(VideoTask).where(VideoTask.id == tid))
                assert t_obj is not None
                t_obj.status = "SCRIPTING"
                await db.commit()

            with patch.object(GenAIProvider, "generate_video_clip", new=AsyncMock()) as mock_vid:
                async with get_session_factory()() as db:
                    await execute_task_step(db, tid)
                assert mock_vid.await_count == 0, "图文视频严禁调用任何视频生成模型！"

            r_done = await client.get(f"/api/tasks/{tid}")
            assert r_done.status_code == 200
            data = r_done.json()
            assert data["status"] == "COMPLETED"
            assert len(data["shots"]) == 5
            assert all(s["render_mode"] == "static_ken_burns" for s in data["shots"])
            assert all(s["first_frame_path"] and not s["last_frame_path"] for s in data["shots"])

            out_path = storage_dir / data["output_video_path"]
            assert out_path.exists()
            vd = probe_stream_duration(out_path, "v:0")
            ad = probe_stream_duration(out_path, "a:0")
            # 5 张 × 3s - 4 次 0.45s 叠化 ≈ 13.2s
            assert 12.0 <= vd <= 16.0
            assert abs(vd - ad) < 0.12
            lufs = measure_integrated_lufs(out_path)
            assert lufs is not None and lufs > -32.0, f"舒缓背景音乐未正确混入成片: lufs={lufs}"
    finally:
        reset_engine()
        get_settings.cache_clear()
