"""TDD：验证单品工作台参考视频上传 -> FFmpeg 抽取操作关键帧 -> 多模态解析真实产品使用方式并注入分镜全链路。"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.core.config import get_settings


def _make_sample_mp4(path: Path, duration_sec: float = 4.0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    res = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=size=480x854:rate=15:duration={duration_sec}",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(path),
        ],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stderr


@pytest.mark.asyncio
async def test_upload_reference_video_extracts_frames_analyzes_usage_and_grounds_pipeline(
    tmp_path: Path, monkeypatch
):
    """上传实拍参考视频 -> 自动抽帧入库 ref_video_frame -> 生成真实用法说明写入商品规范 -> 仅凭视频也可直接创建单品视频任务。"""
    db_file = tmp_path / "ref_video.sqlite3"
    storage_dir = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("MOCK_AI_MODE", "true")
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")

    from app.core.database import get_session_factory, init_db, reset_engine
    from app.main import create_app
    from app.models.entities import Product, VideoTask
    from app.services.audio_library_catalog import seed_builtin_sfx_tracks
    from app.services.drama_audio_service import seed_builtin_bgm_tracks
    from app.services.pipeline import execute_task_step

    get_settings.cache_clear()
    reset_engine()
    await init_db()

    async with get_session_factory()() as db:
        await seed_builtin_bgm_tracks(db)
        await seed_builtin_sfx_tracks(db)

    sample_mp4 = tmp_path / "demo_usage.mp4"
    _make_sample_mp4(sample_mp4, duration_sec=4.0)

    app = create_app(start_worker=False)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            r_p = await client.post(
                "/api/products",
                json={
                    "sku": "RV-001",
                    "name": "打磨一体电动指甲刀",
                    "category": "个护",
                    "description": "修剪打磨二合一",
                },
            )
            assert r_p.status_code == 200
            pid = r_p.json()["id"]

            # 1) 上传参考视频（无需额外传图片，也应自动抽取操作关键帧 + 解析真实使用方式）
            with sample_mp4.open("rb") as fh:
                r_v = await client.post(
                    f"/api/products/{pid}/reference-video",
                    files={"file": ("demo_usage.mp4", fh, "video/mp4")},
                )
            assert r_v.status_code == 200, r_v.text
            rv_data = r_v.json()
            assert rv_data["video_url"].startswith("/media/")
            assert rv_data["duration_sec"] >= 3.5
            assert len(rv_data["extracted_frames"]) >= 4
            assert all(f["asset_role"] == "ref_video_frame" for f in rv_data["extracted_frames"])
            assert "握持" in rv_data["usage_summary"]

            # 验证商品 brand_guidelines 已自动持久化真实使用方式
            async with get_session_factory()() as db:
                prod = await db.scalar(select(Product).where(Product.id == pid))
                assert prod is not None
                assert "参考视频真实使用方式" in (prod.brand_guidelines or "")

            # 2) 使用该参考视频解析结果直接创建单品任务并跑通全流程
            r_t = await client.post(
                "/api/tasks",
                json={
                    "product_id": pid,
                    "title": "参考视频锁用法测试",
                    "render_strategy": "hyperframes_ecom",
                    "require_frame_review": False,
                    "voice_config": {
                        "enable_tts": False,
                        "enable_subtitles": False,
                        "bgm_mode": "mood_auto",
                        "bgm_mood": "quirky_twist",
                        "compose_engine": "ffmpeg",
                        "slide_count": 3,
                        "reference_video_url": rv_data["video_url"],
                        "reference_video_usage": rv_data["usage_summary"],
                    },
                },
            )
            assert r_t.status_code == 200, r_t.text
            tid = r_t.json()["id"]

            async with get_session_factory()() as db:
                t_obj = await db.scalar(select(VideoTask).where(VideoTask.id == tid))
                assert t_obj is not None
                t_obj.status = "SCRIPTING"
                await db.commit()

            async with get_session_factory()() as db:
                await execute_task_step(db, tid)

            r_done = await client.get(f"/api/tasks/{tid}")
            assert r_done.status_code == 200
            assert r_done.json()["status"] == "COMPLETED"
            assert r_done.json()["output_video_url"]
    finally:
        reset_engine()
        get_settings.cache_clear()
