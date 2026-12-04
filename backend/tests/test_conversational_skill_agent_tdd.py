from pathlib import Path
import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import ROOT_DIR, get_settings


def test_pure_story_routes_to_short_drama_video_skill():
    """TDD-1: 纯故事连续剧应路由到 short-drama-video Skill，带货商品剧情则路由到 ecommerce-short-drama。"""
    from app.services.skill_loader import SkillRegistry

    reg = SkillRegistry()
    pure_skill = reg.get_skill("short-drama-video")
    assert pure_skill is not None, "缺少纯剧情短剧 Skill: .agents/skills/short-drama-video/SKILL.md"
    assert pure_skill.mode == "short_drama_skill"
    assert "align_and_mux.py" in pure_skill.script_files
    assert "check_mix.py" in pure_skill.script_files
    assert "f0_check.py" in pure_skill.script_files

    routed_pure = reg.route_skill(
        "一个下雨的夜，小姐姐苏念捡了只流浪猫回家，婆婆陈秀兰不同意，做成30秒连续剧，两人声音必须不一样",
        has_product=False,
    )
    assert routed_pure.name == "short-drama-video"

    routed_ecom = reg.route_skill(
        "帮我用电动指甲刀商品图拍一个霸总和老婆的带货短剧，结尾引导点击小黄车",
        has_product=True,
    )
    assert routed_ecom.name == "ecommerce-short-drama"


@pytest.mark.asyncio
async def test_conversational_short_drama_agent_full_interactive_lifecycle(tmp_path: Path, monkeypatch):
    """TDD-2: 验证对话+选择交互式 Skill Agent 全链路：
    Turn 1 剧本分镜+双音色试配+F0实测+三项确认卡（零视频扣费）
    -> Turn 1.5 自然语言对话改台词（局部重配）
    -> Turn 2 回答三项选择卡 -> 生成定妆照+空场景+锁定首帧 -> 审角确认卡
    -> Turn 3 确认付费生成 -> 分段视频 + align_and_mux + check_mix + f0_check + 成片交付与偏差报告
    """
    db_file = tmp_path / "test_conv_agent.sqlite3"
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
            # ------------------------------------------------------------------
            # Turn 1: 用户发一句纯故事需求 -> 零视频生成，先出剧本+试音+F0实测+三项确认卡
            # ------------------------------------------------------------------
            s1 = await client.post(
                "/api/agent/sessions",
                json={
                    "user_prompt": "一个下雨的夜，小姐姐苏念捡了只流浪猫回家，婆婆陈秀兰不同意，最后勉强留宿一宿，做成30秒连续剧，婆婆和小姐姐声音必须明显不同",
                    "skill_name": "auto",
                },
            )
            assert s1.status_code == 200, s1.text
            run = s1.json()
            run_id = run["id"]
            assert run["selected_skill"] == "short-drama-video"
            assert run["status"] == "WAITING_CONFIRM"
            assert run["current_stage"] == "awaiting_plan_confirm"
            assert len(run["messages_json"]) >= 2
            assert run["messages_json"][0]["role"] == "user"
            assert run["messages_json"][1]["role"] == "assistant"

            # 确认纯故事剧本里绝对没有硬塞霸总/电动指甲刀/小黄车
            plan_str = str(run["plan_json"])
            assert "苏念" in plan_str
            assert "陈秀兰" in plan_str or "婆婆" in plan_str
            assert "电动指甲刀" not in plan_str
            assert "小黄车" not in plan_str

            # 确认 Turn 1 已完成双音色试配与 F0 实测，并给出 3 个确认问题
            questions = run["pending_questions_json"]
            assert len(questions) == 3
            q_ids = {q["id"] for q in questions}
            assert {"aspect_ratio", "model_tier", "delivery_plan"} <= q_ids
            f0_in_plan = run["plan_json"].get("f0_report") or {}
            assert f0_in_plan.get("speaker_count", 0) >= 2
            assert f0_in_plan.get("distinct_ok") is True

            # ------------------------------------------------------------------
            # Turn 1.5: 用户用自然语言局部修改第4段台词（不重新生成整集）
            # ------------------------------------------------------------------
            s_edit = await client.post(
                f"/api/agent/sessions/{run_id}/reply",
                json={"message": "把第4段台词改成：妈，就留它住一宿，明天我就抱走。"},
            )
            assert s_edit.status_code == 200, s_edit.text
            run_edit = s_edit.json()
            assert run_edit["status"] == "WAITING_CONFIRM"
            seg4 = next(s for s in run_edit["plan_json"]["segments"] if s["index"] == 4)
            assert "妈，就留它住一宿" in seg4["line_text"]

            # ------------------------------------------------------------------
            # Turn 2: 用户点击三项确认卡选项 -> 生成定妆照+固定空场景+每段锁定首帧
            # ------------------------------------------------------------------
            s2 = await client.post(
                f"/api/agent/sessions/{run_id}/reply",
                json={
                    "answers": {
                        "aspect_ratio": "9:16",
                        "model_tier": "minimax_first",
                        "delivery_plan": "standard_30s",
                    },
                    "sync": True,
                },
            )
            assert s2.status_code == 200, s2.text
            run2 = s2.json()
            assert run2["status"] == "WAITING_CONFIRM"
            assert run2["current_stage"] == "awaiting_render_confirm"
            # 用户气泡里应记录清晰的 Q/A 格式化回复
            user_msgs = [m for m in run2["messages_json"] if m["role"] == "user"]
            assert any("Q:" in m["content"] and "A:" in m["content"] for m in user_msgs)
            # 每个角色定妆照 + 每个分镜锁定首帧必须全部生成（0 纯文生漂移）
            for ch in run2["plan_json"]["characters"]:
                assert ch.get("portrait_url"), f"角色 {ch['name']} 缺少定妆照"
            for seg in run2["plan_json"]["segments"]:
                assert seg.get("first_frame_url"), f"第 {seg['index']} 段缺少锁定首帧（严禁纯文生漂移）"
            assert len(run2["pending_questions_json"]) >= 1
            assert run2["pending_questions_json"][0]["id"] == "next_action"

            # ------------------------------------------------------------------
            # Turn 3: 用户确认付费生成 -> 分段视频 + align_and_mux + check_mix + f0_check + 偏差报告
            # ------------------------------------------------------------------
            s3 = await client.post(
                f"/api/agent/sessions/{run_id}/reply",
                json={
                    "answers": {"next_action": "render_all"},
                    "sync": True,
                },
            )
            assert s3.status_code == 200, s3.text
            run3 = s3.json()
            assert run3["status"] == "COMPLETED"
            assert run3["current_stage"] == "completed"
            qa = run3["qa_report_json"]
            assert qa["ok"] is True
            assert qa["av_drift_sec"] < 0.15
            assert qa["f0_report"]["distinct_ok"] is True
            assert qa.get("video_url")
            assert "交付说明" in qa.get("delivery_report_md", "")
            # 确认磁盘成片存在且非空
            out_path = Path(qa["output_video_path"])
            assert out_path.exists() and out_path.stat().st_size > 1024

            # 交付报告下载接口同样可用
            rep = await client.get(f"/api/agent/runs/{run_id}/report")
            assert rep.status_code == 200
            assert "苏念" in rep.text or "交付说明" in rep.text
    finally:
        reset_engine()
        get_settings.cache_clear()
