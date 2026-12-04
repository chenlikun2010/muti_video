from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image

from app.core.config import get_settings


def _fake_jpeg_bytes(color: tuple[int, int, int]) -> bytes:
    import io

    buf = io.BytesIO()
    Image.new("RGB", (360, 640), color).save(buf, format="JPEG", quality=85)
    return buf.getvalue()


@pytest.mark.asyncio
async def test_speaker_portrait_always_placed_first_as_primary_ref_for_first_frame(tmp_path: Path):
    """TDD-1: 根治“大爷台词配女生画面”Bug——生成分镜首帧时，说话人定妆照必须永远排在 ref_image_paths[0] 作为主参考！"""
    from app.services.short_drama_skill_engine import build_segment_first_frame_refs_and_prompt

    female_portrait = tmp_path / "char_01_sunian.jpg"
    male_portrait = tmp_path / "char_02_laozhang.jpg"
    booth_loc = tmp_path / "loc_01_subway.jpg"
    female_portrait.write_bytes(_fake_jpeg_bytes((220, 150, 160)))
    male_portrait.write_bytes(_fake_jpeg_bytes((70, 95, 140)))
    booth_loc.write_bytes(_fake_jpeg_bytes((40, 50, 60)))

    plan = {
        "characters": [
            {"name": "苏念", "gender": "female", "age_range": "26岁", "appearance_prompt": "26-year-old female designer"},
            {"name": "老张", "gender": "male", "age_range": "62岁", "appearance_prompt": "62-year-old male security guard in dark blue uniform"},
        ],
        "locations": [{"name": "地铁出口保安亭"}],
    }
    # 复现真实故障现场：character_names 里女生苏念排在第 1 位，但说话人和画面主体是 62 岁大爷老张！
    seg = {
        "index": 4,
        "speaker": "老张",
        "character_names": ["苏念", "老张"],
        "location_name": "地铁出口保安亭",
        "scene_summary": "大爷指着保安亭微笑安慰苏念",
        "line_text": "没事，亭子里还有三把呢，快回吧。",
        "first_frame_prompt": "62-year-old security guard pointing toward a cozy glowing security booth behind him, warm smile on wrinkled face",
    }

    refs, prompt = build_segment_first_frame_refs_and_prompt(
        seg=seg,
        plan=plan,
        char_path_map={"苏念": female_portrait, "老张": male_portrait},
        loc_path_map={"地铁出口保安亭": booth_loc},
    )

    assert len(refs) >= 1
    # 核心断言：ref_image_paths[0] 必须是说话人老张（而非苏念），确保 MiniMax subject_reference 锁死大爷！
    assert refs[0] == male_portrait, f"首帧主参考图必须是说话人老张，实际却是: {refs[0].name}"
    assert "老张" in prompt
    assert "Image 1" in prompt


@pytest.mark.asyncio
async def test_edit_assets_and_rerender_after_completion_e2e(tmp_path: Path, monkeypatch):
    """TDD-2: 验证定妆照/空场景/锁定首帧均可修改重画，且成片后支持局部改首帧并重出单镜或重生成全片。"""
    db_file = tmp_path / "test_edit_assets.sqlite3"
    storage_dir = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("MOCK_AI_MODE", "true")
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")

    from app.core.database import get_session_factory, init_db, reset_engine
    from app.main import create_app
    from app.services.drama_audio_service import seed_builtin_bgm_tracks
    from app.services.seed_templates import seed_default_templates

    get_settings.cache_clear()
    reset_engine()
    await init_db()
    async with get_session_factory()() as db:
        await seed_default_templates(db)
        await seed_builtin_bgm_tracks(db)

    app = create_app(start_worker=False)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 1) 跑完 Turn 1 -> Turn 2 -> Turn 3 出 v1 成片
            s1 = await client.post(
                "/api/agent/sessions",
                json={"user_prompt": "一个下雨的夜，小姐姐苏念捡了只流浪猫回家，婆婆陈秀兰不同意，做成30秒连续剧"},
            )
            assert s1.status_code == 200
            run_id = s1.json()["id"]

            s2 = await client.post(
                f"/api/agent/sessions/{run_id}/reply",
                json={"answers": {"aspect_ratio": "9:16", "model_tier": "minimax_first", "delivery_plan": "standard_30s"}, "sync": True},
            )
            assert s2.status_code == 200
            run_cast = s2.json()
            old_char_url = run_cast["plan_json"]["characters"][0]["portrait_url"]
            old_loc_url = run_cast["plan_json"]["locations"][0]["reference_image_url"]
            old_seg3_ff_url = next(s for s in run_cast["plan_json"]["segments"] if s["index"] == 3)["first_frame_url"]

            # 2) 成片前：支持修改重画角色定妆照与固定空场景
            ed_char = await client.post(
                f"/api/agent/sessions/{run_id}/edit-asset",
                json={
                    "asset_type": "character",
                    "target_name": run_cast["plan_json"]["characters"][0]["name"],
                    "instruction": "换成米白色针织开衫，戴细框眼镜，柔和电影光",
                    "sync": True,
                },
            )
            assert ed_char.status_code == 200, ed_char.text
            new_char_url = ed_char.json()["plan_json"]["characters"][0]["portrait_url"]
            assert new_char_url and new_char_url != old_char_url

            ed_loc = await client.post(
                f"/api/agent/sessions/{run_id}/edit-asset",
                json={
                    "asset_type": "location",
                    "target_name": run_cast["plan_json"]["locations"][0]["name"],
                    "instruction": "把天色压暗成深夜雨夜，只有一盏昏黄路灯",
                    "sync": True,
                },
            )
            assert ed_loc.status_code == 200, ed_loc.text
            new_loc_url = ed_loc.json()["plan_json"]["locations"][0]["reference_image_url"]
            assert new_loc_url and new_loc_url != old_loc_url

            # 3) 生成完整 v1 成片
            s3 = await client.post(
                f"/api/agent/sessions/{run_id}/reply",
                json={"answers": {"next_action": "render_all"}, "sync": True},
            )
            assert s3.status_code == 200
            assert s3.json()["qa_report_json"]["version"] == 1

            # 4) 成片后：修改第 3 镜锁定首帧（锁定出镜人物为说话人陈秀兰）并自动重生成该镜视频 + 重拼 v2 成片！
            ed_ff = await client.post(
                f"/api/agent/sessions/{run_id}/edit-asset",
                json={
                    "asset_type": "first_frame",
                    "segment_index": 3,
                    "character_names": ["陈秀兰"],
                    "instruction": "单人中景特写65岁婆婆陈秀兰皱眉抱臂质问，不要出现其他人",
                    "also_rerender_video": True,
                    "sync": True,
                },
            )
            assert ed_ff.status_code == 200, ed_ff.text
            run_v2 = ed_ff.json()
            assert run_v2["status"] == "COMPLETED"
            assert run_v2["qa_report_json"]["version"] == 2
            seg3_new = next(s for s in run_v2["plan_json"]["segments"] if s["index"] == 3)
            assert seg3_new["first_frame_url"] != old_seg3_ff_url
            assert seg3_new["character_names"] == ["陈秀兰"]
            assert run_v2["qa_report_json"]["av_drift_sec"] < 0.10

            # 5) 成片后：支持一键按最新素材重新生成全片 -> v3
            rerender_res = await client.post(
                f"/api/agent/sessions/{run_id}/rerender-all",
                json={"sync": True},
            )
            assert rerender_res.status_code == 200, rerender_res.text
            run_v3 = rerender_res.json()
            assert run_v3["status"] == "COMPLETED"
            assert run_v3["qa_report_json"]["version"] == 3
            assert run_v3["qa_report_json"]["av_drift_sec"] < 0.10
    finally:
        reset_engine()
        get_settings.cache_clear()
