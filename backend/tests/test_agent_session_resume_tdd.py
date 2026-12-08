import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select

from app.core.database import get_session_factory
from app.models.entities import AgentRun
from app.services.short_drama_skill_engine import ConversationalShortDramaEngine
from app.services.storage import get_storage


@pytest.mark.asyncio
async def test_resume_failed_session_reuses_completed_clips_and_frames():
    storage = get_storage()
    engine = ConversationalShortDramaEngine()
    factory = get_session_factory()

    async with factory() as db:
        run = AgentRun(
            user_prompt="雨夜捡猫测试断点续跑",
            selected_skill="short-drama-video",
            skill_mode="drama_story",
            status="FAILED",
            current_stage="rendering_video",
            plan_json={
                "aspect_ratio": "9:16",
                "segments": [
                    {"index": 1, "first_frame_rel_path": ""},
                    {"index": 2, "first_frame_rel_path": ""},
                ],
            },
            messages_json=[],
            pending_questions_json=[],
        )
        db.add(run)
        await db.commit()
        await db.refresh(run)
        run_id = run.id

        # 造出两段的首帧文件 + 第 1 段已完成视频文件（未写回 clip_rel_path，验证磁盘自动恢复）
        frames_dir = engine._run_dir(run_id) / "frames"
        clips_dir = engine._run_dir(run_id) / "clips"
        frames_dir.mkdir(parents=True, exist_ok=True)
        clips_dir.mkdir(parents=True, exist_ok=True)

        f1 = frames_dir / "seg_01.jpg"
        f2 = frames_dir / "seg_02.jpg"
        f1.write_bytes(b"\xff\xd8\xff\xe0" + b"0" * 2048)
        f2.write_bytes(b"\xff\xd8\xff\xe0" + b"0" * 2048)
        c1 = clips_dir / "clip_01.mp4"
        c1.write_bytes(b"0" * 4096)

        run.plan_json = {
            "aspect_ratio": "9:16",
            "segments": [
                {"index": 1, "first_frame_rel_path": f"agent_sessions/run_{run_id}/frames/seg_01.jpg"},
                {"index": 2, "first_frame_rel_path": f"agent_sessions/run_{run_id}/frames/seg_02.jpg"},
            ],
        }
        await db.commit()

        with patch.object(engine, "_run_phase3_video_and_deliver", new=AsyncMock(return_value=run)) as mock_p3:
            resumed = await engine.resume_failed_session(db, run_id, sync=True)
            assert mock_p3.await_count == 1
            assert resumed.status == "RENDERING"
            assert resumed.current_stage == "rendering_video"
            segs = resumed.plan_json["segments"]
            # 第 1 段磁盘已有视频应被自动识别保留，第 2 段保持待生成
            assert segs[0].get("clip_rel_path") == f"agent_sessions/run_{run_id}/clips/clip_01.mp4"
            assert not segs[1].get("clip_rel_path")

        # 测试在 FAILED 状态下直接发文本「继续」也会自动触发断点续跑
        run.status = "FAILED"
        await db.commit()
        with patch.object(engine, "resume_failed_session", new=AsyncMock(return_value=run)) as mock_res:
            await engine.handle_reply(db, run_id, message="继续")
            assert mock_res.await_count == 1

        # 清理测试数据
        await db.delete(run)
        await db.commit()
