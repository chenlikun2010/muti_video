"""TDD：验证总览任务来源分类（4大工作台区分与筛选）+ 单品工作台 HyperFrames 100% 锁品动效档 + FFmpeg 自动质检。"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image
from sqlalchemy import select

from app.core.config import get_settings


def _make_jpg(path: Path, rgb=(238, 226, 212)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (720, 1280), rgb).save(path, format="JPEG")


@pytest.mark.asyncio
async def test_tasks_api_classifies_all_four_workbenches_and_supports_filter(tmp_path: Path, monkeypatch):
    """TDD 1: /api/tasks 精准区分 slideshow / single_ecom / drama_story / agent_skill 四类工作台任务并支持筛选。"""
    db_file = tmp_path / "wb_class.sqlite3"
    storage_dir = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("MOCK_AI_MODE", "true")
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")

    from app.core.database import get_session_factory, init_db, reset_engine
    from app.main import create_app
    from app.models.entities import AgentRun, Product, ProductAsset, VideoTask

    get_settings.cache_clear()
    reset_engine()
    await init_db()

    _make_jpg(storage_dir / "products/p1/main.jpg")

    async with get_session_factory()() as db:
        prod = Product(sku="WB-01", name="电动指甲刀", category="个护", description="修剪打磨一体")
        db.add(prod)
        await db.flush()
        db.add(
            ProductAsset(
                product_id=prod.id,
                asset_role="main",
                original_filename="main.jpg",
                local_path="products/p1/main.jpg",
                file_md5="wb1",
                width=720,
                height=1280,
                sort_order=0,
            )
        )
        t_slide = VideoTask(product_id=prod.id, title="图文视频", render_strategy="slideshow_only", task_mode="standard_ecom")
        t_single = VideoTask(product_id=prod.id, title="单品视频", render_strategy="hyperframes_ecom", task_mode="standard_ecom")
        t_drama = VideoTask(product_id=prod.id, title="剧情短剧", render_strategy="hybrid", task_mode="drama_story")
        t_agent = VideoTask(product_id=prod.id, title="Agent视频", render_strategy="hybrid", task_mode="drama_story")
        db.add_all([t_slide, t_single, t_drama, t_agent])
        await db.flush()
        run = AgentRun(
            user_prompt="帮我拍一部雨夜捡猫短剧",
            selected_skill="short-drama-video",
            skill_mode="drama_story",
            product_id=prod.id,
            task_id=t_agent.id,
            status="COMPLETED",
        )
        db.add(run)
        await db.commit()
        ids = (t_slide.id, t_single.id, t_drama.id, t_agent.id, run.id)

    app = create_app(start_worker=False)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            r = await client.get("/api/tasks")
            assert r.status_code == 200
            by_id = {x["id"]: x for x in r.json()}
            assert by_id[ids[0]]["source_workbench"] == "slideshow"
            assert by_id[ids[1]]["source_workbench"] == "single_ecom"
            assert by_id[ids[2]]["source_workbench"] == "drama_story"
            assert by_id[ids[3]]["source_workbench"] == "agent_skill"
            assert by_id[ids[3]]["agent_run_id"] == ids[4]

            r_filt = await client.get("/api/tasks?source_workbench=slideshow")
            assert r_filt.status_code == 200
            assert [x["id"] for x in r_filt.json()] == [ids[0]]
    finally:
        reset_engine()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_single_ecom_hyperframes_lock_zero_video_ai_and_runs_ffmpeg_qc(tmp_path: Path, monkeypatch):
    """TDD 2: 单品工作台选择 hyperframes_ecom 锁品动效档 -> 0 次 AI 视频调用（零变形）-> 产出成片并附带 FFmpeg 物理质检报告。"""
    db_file = tmp_path / "hf_ecom.sqlite3"
    storage_dir = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("MOCK_AI_MODE", "true")
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")

    from app.core.database import get_session_factory, init_db, reset_engine
    from app.main import create_app
    from app.models.entities import Product, ProductAsset, VideoTask
    from app.services.audio_library_catalog import seed_builtin_sfx_tracks
    from app.services.drama_audio_service import seed_builtin_bgm_tracks
    from app.services.genai_provider import GenAIProvider
    from app.services.pipeline import execute_task_step

    get_settings.cache_clear()
    reset_engine()
    await init_db()

    _make_jpg(storage_dir / "products/p1/main.jpg", (240, 228, 215))

    async with get_session_factory()() as db:
        await seed_builtin_bgm_tracks(db)
        await seed_builtin_sfx_tracks(db)
        prod = Product(sku="HF-01", name="电动指甲刀", category="个护", description="一键修剪带打磨、不伤肉、碎屑自动收纳")
        db.add(prod)
        await db.flush()
        db.add(
            ProductAsset(
                product_id=prod.id,
                asset_role="main",
                original_filename="main.jpg",
                local_path="products/p1/main.jpg",
                file_md5="hf01",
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
            r_est = await client.post(
                "/api/tasks/estimate",
                json={"render_strategy": "hyperframes_ecom", "resolution": "720p", "billing_tier": "batch", "shot_count": 4},
            )
            assert r_est.status_code == 200
            assert r_est.json()["video_cost_usd"] == 0.0
            assert r_est.json()["ai_video_seconds_per_task"] == 0

            r = await client.post(
                "/api/tasks",
                json={
                    "product_id": pid,
                    "title": "电动指甲刀 HyperFrames 100% 锁品带货",
                    "render_strategy": "hyperframes_ecom",
                    "require_frame_review": False,
                    "voice_config": {
                        "enable_tts": False,
                        "enable_subtitles": False,
                        "bgm_mode": "mood_auto",
                        "bgm_mood": "tech_upbeat",
                        "enable_sfx": True,
                        "sfx_preset": "auto",
                        "slide_count": 4,
                        "transition_style": "fade",
                        "visual_style": "studio_luxury",
                        "compose_engine": "ffmpeg",
                    },
                },
            )
            assert r.status_code == 200, r.text
            tid = r.json()["id"]
            assert r.json()["source_workbench"] == "single_ecom"

            async with get_session_factory()() as db:
                t_obj = await db.scalar(select(VideoTask).where(VideoTask.id == tid))
                assert t_obj is not None
                t_obj.status = "SCRIPTING"
                await db.commit()

            with patch.object(GenAIProvider, "generate_video_clip", new=AsyncMock()) as mock_vid:
                async with get_session_factory()() as db:
                    await execute_task_step(db, tid)
                assert mock_vid.await_count == 0, "hyperframes_ecom 锁品模式严禁调用视频扩散模型！"

            r_done = await client.get(f"/api/tasks/{tid}")
            assert r_done.status_code == 200
            data = r_done.json()
            assert data["status"] == "COMPLETED"
            assert data["source_workbench"] == "single_ecom"
            qc = (data.get("voice_config_json") or {}).get("_qc_report") or {}
            assert qc.get("passed") is True, f"FFmpeg 自动物理质检应通过: {qc}"
            assert qc.get("contact_sheet_url"), "应生成缩略图接触表 URL"
    finally:
        reset_engine()
        get_settings.cache_clear()
