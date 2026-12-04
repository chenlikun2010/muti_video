from pathlib import Path
import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import ROOT_DIR, get_settings


def test_manju_laoli_skill_installed_and_routed():
    """TDD-1: 验证 manju-laoli-skill（1总控 + 10子技能完整套装）已规范安装并可自动路由。"""
    from app.services.skill_loader import SkillRegistry

    skill_root = ROOT_DIR / ".agents" / "skills" / "manju-laoli-skill"
    assert (skill_root / "SKILL.md").exists(), "缺少顶层 manju-laoli-skill/SKILL.md"
    assert (skill_root / "suite" / "short-drama-director" / "SKILL.md").exists(), "缺少总控 short-drama-director"
    assert (skill_root / "suite" / "sd-combat-engine" / "SKILL.md").exists(), "缺少子技能 sd-combat-engine"
    assert (skill_root / "suite" / "sd-asset-engine" / "SKILL.md").exists(), "缺少子技能 sd-asset-engine"
    assert (skill_root / "suite" / "sd-feed-engine" / "SKILL.md").exists(), "缺少子技能 sd-feed-engine"

    reg = SkillRegistry()
    all_names = {s.name for s in reg.list_skills()}
    assert "manju-laoli-skill" in all_names
    # 遵循老李规范：10 个内部子技能不污染顶层技能列表
    assert "sd-combat-engine" not in all_names

    sk = reg.get_skill("manju-laoli-skill")
    assert sk is not None
    assert sk.mode == "manju_laoli_director"
    assert int(sk.default_config.get("max_total_duration_sec", 0)) == 40
    assert sk.default_config.get("video_provider") == "gflow_first"
    assert sk.default_config.get("tts_engine") == "edge_tts"

    routed = reg.route_skill("帮我用漫剧老李做一集国漫3D修仙玄幻复仇短剧，打戏高燃", has_product=False)
    assert routed.name == "manju-laoli-skill"


def test_manju_laoli_style_recommender_and_40s_hard_cap():
    """TDD-2: 验证漫剧老李画风锁推荐引擎（打戏自动排除低星风格）与 ≤40 秒硬时长预算裁剪。"""
    from app.services.manju_laoli_adapter import (
        enforce_40s_duration_budget,
        recommend_style_lock_cards,
    )

    cards = recommend_style_lock_cards("国漫3D修仙玄幻复仇打戏", top_n=4)
    assert len(cards) >= 3
    # 含打戏时，必须硬排除打斗星级 <= 1 的文艺风格（如王家卫）
    assert all(c["combat_stars"] >= 2 for c in cards)
    assert all(c["aesthetic_phrase"] for c in cards)

    # 故意构造总时长超标（7段 × 9s = 63s）的分镜表 -> 必须硬压到 ≤ 40.0s
    overlong_segs = [
        {
            "index": i + 1,
            "audio_duration_sec": 7.5,
            "lead_pause_sec": 0.5,
            "tail_pause_sec": 1.0,
            "target_clip_duration_sec": 9.0,
            "duration_sec": 9,
        }
        for i in range(7)
    ]
    res = enforce_40s_duration_budget(overlong_segs, max_total_sec=40.0)
    assert res["adjusted"] is True
    assert res["planned_total_duration_sec"] <= 40.0
    total_after = sum(s["target_clip_duration_sec"] for s in overlong_segs)
    assert total_after <= 40.0


@pytest.mark.asyncio
async def test_manju_laoli_conversational_session_locks_40s_minimax_first_e2e(tmp_path: Path, monkeypatch):
    """TDD-3: 验证 manju-laoli-skill 完整对话制片闭环：五道前置锁+画风锁 -> MiniMax优先 -> 七段式投喂稿 -> ≤40秒成片交付。"""
    db_file = tmp_path / "test_laoli.sqlite3"
    storage_dir = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("MOCK_AI_MODE", "true")
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")
    monkeypatch.setenv("MEDIA_PROVIDER_PRIORITY", "minimax_first")
    monkeypatch.setenv("MINIMAX_API_KEY", "sk-cp-dummy")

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
            # Turn 1: 发起漫剧老李对话会话
            s1 = await client.post(
                "/api/agent/sessions",
                json={
                    "user_prompt": "帮我用漫剧老李做一集国漫3D修仙玄幻短剧：外门弟子林渊雨夜在剑冢觉醒断剑反杀长老，打戏高燃",
                    "skill_name": "auto",
                },
            )
            assert s1.status_code == 200, s1.text
            run1 = s1.json()
            run_id = run1["id"]
            assert run1["selected_skill"] == "manju-laoli-skill"
            assert run1["skill_mode"] == "manju_laoli_director"
            assert run1["status"] == "WAITING_CONFIRM"
            assert run1["plan_json"]["max_total_duration_sec"] == 40
            assert run1["plan_json"]["model_tier"] == "gflow_first"
            assert run1["plan_json"]["tts_engine"] == "edge_tts"
            planned_total = sum(s["target_clip_duration_sec"] for s in run1["plan_json"]["segments"])
            assert planned_total <= 40.0

            # 必须弹出漫剧老李前置锁 + 画风锁
            q_ids = {q["id"] for q in run1["pending_questions_json"]}
            assert {"source_type", "aspect_ratio", "seam_mode", "style_lock", "action_tier"} <= q_ids

            # Turn 2: 锁定五道锁与画风锁 -> 生成定妆照+空场景+锁定首帧 + 七段式工业投喂稿
            style_q = next(q for q in run1["pending_questions_json"] if q["id"] == "style_lock")
            chosen_style = style_q["options"][0]["value"]
            s2 = await client.post(
                f"/api/agent/sessions/{run_id}/reply",
                json={
                    "answers": {
                        "source_type": "original",
                        "aspect_ratio": "9:16",
                        "seam_mode": "held_end_frame",
                        "style_lock": chosen_style,
                        "action_tier": "R3_fantasy",
                    },
                    "sync": True,
                },
            )
            assert s2.status_code == 200, s2.text
            run2 = s2.json()
            assert run2["status"] == "WAITING_CONFIRM"
            assert run2["plan_json"]["model_tier"] == "gflow_first"
            assert run2["plan_json"]["style_aesthetic_phrase"]
            feed_md = run2["plan_json"].get("seven_section_feed_md", "")
            for sec_tag in ("【画幅风格】", "【场景资产】", "【核心人物】", "【站位声明】", "【时间轴分镜】", "【音效】", "【强制禁止项】"):
                assert sec_tag in feed_md, f"七段式投喂稿缺少栏目: {sec_tag}"

            # Turn 3: 确认付费生成 -> ≤40 秒零漂移成片交付
            s3 = await client.post(
                f"/api/agent/sessions/{run_id}/reply",
                json={"answers": {"next_action": "render_all"}, "sync": True},
            )
            assert s3.status_code == 200, s3.text
            run3 = s3.json()
            assert run3["status"] == "COMPLETED"
            qa = run3["qa_report_json"]
            assert qa["ok"] is True
            assert qa["video_duration_sec"] <= 40.0, f"漫剧老李成片超过 40 秒限制: {qa['video_duration_sec']}s"
            assert qa["av_drift_sec"] < 0.12
            assert qa["f0_report"]["distinct_ok"] is True
            assert "交付说明" in qa.get("delivery_report_md", "")
    finally:
        reset_engine()
        get_settings.cache_clear()
