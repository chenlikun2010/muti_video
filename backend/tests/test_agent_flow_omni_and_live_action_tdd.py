"""TDD：验证 /agent（AI 视频 Skill 对话 Agent）默认 Google Flow omni-1.2-flash 原生带音频视频、
默认不用 MiniMax 音频，以及 manju-laoli-skill（AI 广告片/品牌宣传片/概念片）与 short-drama-video（AI 短剧）默认真人实拍画风。
"""

from __future__ import annotations

import io
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from PIL import Image

from app.core.config import get_settings


def _fake_jpeg_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (720, 1280), (230, 222, 214)).save(buf, format="JPEG")
    return buf.getvalue()


def test_manju_laoli_defaults_to_live_action_brand_ad_film_and_no_default_3d():
    """验证 manju-laoli-skill 默认定位为 AI 广告片 / 品牌宣传片 / 概念片 + 真实人物实拍（拒绝默认 3D）。"""
    from app.services.manju_laoli_adapter import (
        build_laoli_director_prompt,
        build_laoli_front_locks_questions,
        mock_laoli_blueprint,
        recommend_style_lock_cards,
    )
    from app.services.short_drama_skill_engine import _build_plan_questions, _build_pure_story_prompt
    from app.services.skill_loader import SkillRegistry

    reg = SkillRegistry()
    # 1) 广告片 / 品牌宣传片 / 概念片自动路由至 manju-laoli-skill
    for prompt in ("帮我做一条高端咖啡AI广告片", "制作35秒科技品牌宣传片", "拍一条极简家居概念片"):
        sk = reg.route_skill(prompt)
        assert sk.name == "manju-laoli-skill"
        assert sk.default_config.get("video_provider") == "gflow_first"
        assert sk.default_config.get("audio_sync_mode") == "native_audio"
        assert sk.default_config.get("tts_engine") == "edge_tts"

    # 2) 默认画风锁候选卡全部为真人实拍商业广告/品牌概念片，严禁默认推荐 3D/国漫
    cards = recommend_style_lock_cards("拍一条极简科技品牌概念广告片", top_n=4)
    assert len(cards) >= 3
    for c in cards:
        blob = f"{c['name']} {c['genre']} {c['aesthetic_phrase']}".lower()
        assert "3d" not in blob and "国漫" not in blob and "三渲二" not in blob
        assert "实拍" in blob

    # 3) 前置锁确认卡明确默认 Google Flow omni-1.2-flash 原生音画 + 真人实拍广告片
    laoli_qs, _ = build_laoli_front_locks_questions("品牌概念广告片")
    q_map = {q["id"]: q for q in laoli_qs}
    assert q_map["source_type"]["options"][0]["value"] == "brand_ad"
    assert "omni-1.2-flash" in q_map["action_tier"]["question"].lower() or "omni 1.2 flash" in q_map["action_tier"]["options"][0]["label"].lower()

    # 4) 导演提示词与离线蓝图均为真人实拍商业广告片，不含 3D Chinese donghua
    laoli_prompt = build_laoli_director_prompt("极简咖啡机品牌概念广告片")
    assert "AI 广告片 / 品牌宣传片 / 概念片" in laoli_prompt
    assert "photorealistic live-action" in laoli_prompt.lower()
    assert "omni-1.2-flash" in laoli_prompt.lower()

    bp = mock_laoli_blueprint("极简智能手表品牌概念片")
    for ch in bp["characters"]:
        ap = ch["appearance_prompt"].lower()
        assert "photorealistic live-action" in ap and "real human actor" in ap
        assert "3d" not in ap and "donghua" not in ap

    # 5) short-drama-video（AI 短剧）同样强制真人实拍 + 默认 Google Flow omni-1.2-flash 原生带音频
    story_prompt = _build_pure_story_prompt("雨夜捡猫温情连续剧")
    assert "绝对真人实拍铁律" in story_prompt
    assert "photorealistic live-action" in story_prompt.lower()
    plan_qs = _build_plan_questions()
    model_q = next(q for q in plan_qs if q["id"] == "model_tier")
    assert model_q["options"][0]["value"] == "gflow_first"
    assert model_q["options"][0]["recommended"] is True


@pytest.mark.asyncio
async def test_agent_session_defaults_to_gflow_omni_native_audio_edge_tts_and_live_action_casting(tmp_path: Path, monkeypatch):
    """端到端验证 /agent 会话（覆盖 manju-laoli-skill 与 short-drama-video）：
    1. 默认不用 MiniMax 音频（tts_engine='edge_tts'，成片 audio_sync_mode='native_audio'）；
    2. 定妆照、场景与分镜首帧自动注入真人实拍反 3D 锁（STRICTLY NO 3D render）；
    3. Phase 3 视频生成默认调用 Google Flow `--model omni-1.2-flash` 原生带音频直出（$0.00 计费，不调 MiniMax）。
    """
    db_file = tmp_path / "agent_flow_omni.sqlite3"
    storage_dir = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("MOCK_AI_MODE", "false")
    monkeypatch.setenv("DEFAULT_VIDEO_PROVIDER", "gflow_first")
    monkeypatch.setenv("DEFAULT_TTS_ENGINE", "minimax_tts")  # 即使 .env 为 minimax_tts，/agent 默认也不该用 MiniMax 音频！
    monkeypatch.setenv("PREFER_CLIPROXY_IMAGE", "true")
    monkeypatch.setenv("CLIPROXY_API_BASE", "http://127.0.0.1:8317/v1")
    monkeypatch.setenv("CLIPROXY_API_KEY", "test-key")
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")

    from app.core.database import get_session_factory, init_db, reset_engine
    from app.services.cliproxy_provider import CLIProxyImageProvider
    from app.services.genai_provider import GenerationMeta
    from app.services.manju_laoli_adapter import mock_laoli_blueprint
    from app.services.short_drama_skill_engine import ConversationalShortDramaEngine

    get_settings.cache_clear()
    reset_engine()
    await init_db()

    try:
        tts_providers_called: list[str] = []
        img_prompts_called: list[str] = []
        gflow_cmds: list[list[str]] = []
        fake_jpg = _fake_jpeg_bytes()

        async def _fake_tts(text, voice_provider, voice_id, voice_style, emotion_tag, output_path, language="zh-CN", gender="female"):
            tts_providers_called.append(voice_provider)
            assert voice_provider != "minimax_tts", "默认严禁使用 MiniMax 音频！"
            output_path.parent.mkdir(parents=True, exist_ok=True)
            # 写一个最小合法 WAV 头避免外部依赖
            import wave
            with wave.open(str(output_path), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(16000)
                wf.writeframes(b"\x00\x00" * 16000)
            return 2.2, 0.0, "edge_tts:mock"

        async def _fake_cliproxy_img(self, prompt, ref_image_paths, aspect_ratio="9:16", base_frame_path=None, model_override=None):
            img_prompts_called.append(prompt)
            return fake_jpg, "gemini-3.1-flash-image"

        class _OkOmniProc:
            returncode = 0

            async def communicate(self):
                return b'{"succeeded":true,"request":{"model":"omni_1_2_flash"}}', b""

        async def _fake_exec(*cmd, **kwargs):
            gflow_cmds.append(list(cmd))
            out_idx = cmd.index("--out-file") + 1
            Path(cmd[out_idx]).write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 8192)
            return _OkOmniProc()

        bp = mock_laoli_blueprint("高端咖啡机品牌概念广告片")
        bp["shots"] = bp["shots"][:1]  # 精简为 1 段加速端到端验证

        engine = ConversationalShortDramaEngine()
        monkeypatch.setattr("app.services.gflow_provider.resolve_gflow_bin", lambda: Path("/fake/gflow"))
        monkeypatch.setattr("app.services.gflow_provider._GFLOW_LAST_CALL_TS", 0.0)
        monkeypatch.setattr("app.services.gflow_provider._list_reusable_gflow_project_ids", lambda *a, **kw: ["proj-1"])

        def _fake_trim(src: Path, dst: Path) -> float:
            import shutil
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            return 2.2

        with (
            patch.object(
                ConversationalShortDramaEngine,
                "_generate_pure_blueprint",
                new=AsyncMock(return_value=(bp, "mock:script")),
            ),
            patch("app.services.short_drama_skill_engine.synthesize_character_line", new=_fake_tts),
            patch("app.services.short_drama_skill_engine.trim_audio_dead_silence", new=_fake_trim),
            patch.object(CLIProxyImageProvider, "generate_image", new=_fake_cliproxy_img),
            patch("asyncio.create_subprocess_exec", new=_fake_exec),
            patch.object(
                ConversationalShortDramaEngine,
                "_align_and_stitch_all_shots",
                new=AsyncMock(
                    return_value=(
                        [],
                        {"video_duration_sec": 6.0, "av_drift_sec": 0.0},
                        {"ok": True, "video_duration_sec": 6.0},
                        {"distinct_ok": True, "min_speaker_delta_hz": 58.0},
                        {"video_url": "/media/out.mp4", "ok": True, "portrait_coverage_pct": 100.0},
                        1,
                    )
                ),
            ),
        ):
            async with get_session_factory()() as db:
                # Turn 1：发起品牌概念广告片会话（不传 tts_engine，验证默认 edge_tts + gflow_first + native_audio + live_action_only）
                run = await engine.start_session(
                    db=db,
                    user_prompt="帮我拍一条极简咖啡机品牌概念广告片",
                    skill_name="auto",
                )
                assert run.selected_skill == "manju-laoli-skill"
                assert run.plan_json["model_tier"] == "gflow_first"
                assert run.plan_json["audio_sync_mode"] == "native_audio"
                assert run.plan_json["tts_engine"] == "edge_tts"
                assert run.plan_json["live_action_only"] is True
                assert all(p == "edge_tts" for p in tts_providers_called)

                # Turn 2：确认前置锁 -> 生成真人定妆照、场景与首帧
                run2 = await engine.handle_reply(
                    db=db,
                    run_id=run.id,
                    answers={
                        "source_type": "brand_ad",
                        "aspect_ratio": "9:16",
                        "seam_mode": "held_end_frame",
                        "style_lock": "auto_recommended",
                        "action_tier": "R2_commercial",
                    },
                    sync=True,
                )
                assert run2.plan_json["model_tier"] == "gflow_first"
                assert len(img_prompts_called) >= 3
                assert all("strictly no 3d render" in p.lower() for p in img_prompts_called)

                # Turn 3：确认渲染视频 -> 默认调用 Google Flow `--model omni-1.2-flash` 原生带音频视频！
                run3 = await engine.handle_reply(
                    db=db,
                    run_id=run.id,
                    answers={"next_action": "render_all"},
                    sync=True,
                )
                assert run3.status == "COMPLETED"
                assert len(gflow_cmds) == 1
                cmd0 = gflow_cmds[0]
                assert cmd0[cmd0.index("--model") + 1] == "omni-1.2-flash"
                # 验证传入了原生中文台词，且标记了 has_native_audio=True
                assert "世界越喧嚣" in cmd0[-1]
                assert run3.plan_json["segments"][0]["has_native_audio"] is True
    finally:
        reset_engine()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_agent_upload_product_and_company_images_end_to_end(tmp_path: Path, monkeypatch):
    """端到端 TDD 验证 /agent 上传产品图/公司图与填写公司名生成视频全链路：
    1. POST /api/agent/uploads 正常保存并规范化产品图与公司实景图，返回 rel_path / url；
    2. 发起会话支持只传产品图+公司名（即使 user_prompt 留空或简短）也能自动匹配 manju-laoli-skill 并提取视觉 DNA；
    3. 剧本多模态生成直接接收上传的参考图；
    4. Phase 2 场景图接收到公司实景参考图，含产品镜首帧接收到产品参考图 + PROP SINGLE-INSTANCE & VISUAL DNA LOCK；
    5. 对话中支持追加上传参考图并刷新 brand_context。
    """
    db_file = tmp_path / "agent_brand_upload.sqlite3"
    storage_dir = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("MOCK_AI_MODE", "false")
    monkeypatch.setenv("DEFAULT_VIDEO_PROVIDER", "gflow_first")
    monkeypatch.setenv("DEFAULT_TTS_ENGINE", "minimax_tts")
    monkeypatch.setenv("PREFER_CLIPROXY_IMAGE", "true")
    monkeypatch.setenv("PREFER_CLIPROXY_SCRIPT", "true")
    monkeypatch.setenv("CLIPROXY_API_BASE", "http://127.0.0.1:8317/v1")
    monkeypatch.setenv("CLIPROXY_API_KEY", "test-key")
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")

    import httpx
    from app.core.database import get_session_factory, init_db, reset_engine
    from app.main import app
    from app.services.cliproxy_provider import CLIProxyImageProvider
    from app.services.genai_provider import GenAIProvider, GenerationMeta
    from app.services.manju_laoli_adapter import mock_laoli_blueprint
    from app.services.short_drama_skill_engine import ConversationalShortDramaEngine

    get_settings.cache_clear()
    reset_engine()
    await init_db()

    try:
        fake_jpg = _fake_jpeg_bytes()
        multimodal_calls: list[tuple[str, list[Path]]] = []
        img_calls: list[tuple[str, list[Path]]] = []

        async def _fake_multimodal_text(self, prompt: str, ref_image_paths=None):
            refs = list(ref_image_paths or [])
            multimodal_calls.append((prompt, refs))
            if "Visual DNA extractor" in prompt:
                return (
                    '{"silhouette":"Compact palm-sized pearl-white rounded oval device",'
                    '"color_material":"Matte pearl-white body with rose-gold metallic trim",'
                    '"signature_details":"Single front circular button and recessed micro-blade slot",'
                    '"grip_and_orientation":"Held naturally in palm facing camera",'
                    '"forbidden_morphs":"Never turn into a long cylindrical wand or shaver"}',
                    GenerationMeta(model_id="cliproxy:gemini-3.5-flash-lite", input_tokens=100, output_tokens=80, latency_ms=20),
                )
            if "M2 Visual Product Consistency QC Inspector" in prompt:
                return (
                    '{"passed": true, "score": 95, "mismatch_reason": "", "fix_instruction": ""}',
                    GenerationMeta(model_id="cliproxy:gemini-3.5-flash-lite", input_tokens=100, output_tokens=50, latency_ms=20),
                )
            bp = mock_laoli_blueprint(
                "极简智造科技智能指甲刀宣传片",
                brand_context={"company_name": "极简智造科技", "product_name": "静音电动指甲刀", "reference_images": [{}]},
            )
            bp["shots"] = bp["shots"][:2]
            import json
            return (
                json.dumps(bp, ensure_ascii=False),
                GenerationMeta(model_id="cliproxy:gemini-3.5-flash-lite", input_tokens=300, output_tokens=400, latency_ms=50),
            )

        async def _fake_cliproxy_img(self, prompt, ref_image_paths, aspect_ratio="9:16", base_frame_path=None, model_override=None):
            img_calls.append((prompt, list(ref_image_paths or [])))
            return fake_jpg, "gemini-3.1-flash-image"

        async def _fake_tts(text, voice_provider, voice_id, voice_style, emotion_tag, output_path, language="zh-CN", gender="female"):
            assert voice_provider == "edge_tts"
            output_path.parent.mkdir(parents=True, exist_ok=True)
            import wave
            with wave.open(str(output_path), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(16000)
                wf.writeframes(b"\x00\x00" * 16000)
            return 2.0, 0.0, "edge_tts:mock"

        def _fake_trim(src: Path, dst: Path) -> float:
            import shutil
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            return 2.0

        with (
            patch.object(GenAIProvider, "generate_multimodal_text", new=_fake_multimodal_text),
            patch.object(CLIProxyImageProvider, "generate_image", new=_fake_cliproxy_img),
            patch("app.services.short_drama_skill_engine.synthesize_character_line", new=_fake_tts),
            patch("app.services.short_drama_skill_engine.trim_audio_dead_silence", new=_fake_trim),
        ):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                # 1) 上传产品图与公司实景图
                up_prod = await client.post(
                    "/api/agent/uploads",
                    files=[("files", ("nail_clipper.jpg", fake_jpg, "image/jpeg"))],
                    data={"kind": "product"},
                )
                assert up_prod.status_code == 200, up_prod.text
                prod_item = up_prod.json()["items"][0]
                assert prod_item["kind"] == "product"
                assert prod_item["rel_path"].startswith("agent_uploads/product/")
                assert prod_item["url"].startswith("/media/agent_uploads/product/")

                up_comp = await client.post(
                    "/api/agent/uploads",
                    files=[("files", ("company_hq.jpg", fake_jpg, "image/jpeg"))],
                    data={"kind": "company"},
                )
                assert up_comp.status_code == 200, up_comp.text
                comp_item = up_comp.json()["items"][0]
                assert comp_item["kind"] == "company"

                # 2) 仅凭上传图片 + 公司名 + 产品名发起会话（user_prompt 留空测试自动补齐！）
                sess_res = await client.post(
                    "/api/agent/sessions",
                    json={
                        "user_prompt": "",
                        "skill_name": "auto",
                        "company_name": "极简智造科技",
                        "product_name": "静音电动指甲刀",
                        "reference_images": [prod_item, comp_item],
                    },
                )
                assert sess_res.status_code == 200, sess_res.text
                run_data = sess_res.json()
                assert run_data["selected_skill"] == "manju-laoli-skill"
                bc = run_data["plan_json"]["brand_context"]
                assert bc["company_name"] == "极简智造科技"
                assert bc["product_name"] == "静音电动指甲刀"
                assert len(bc["reference_images"]) == 2
                assert "pearl-white rounded oval" in bc["visual_dna"]["silhouette"]
                # 用户消息气泡保留上传附件与公司/产品标签
                user_msg = run_data["messages_json"][0]
                assert len(user_msg["attachments"]) == 2
                assert user_msg["company_name"] == "极简智造科技"
                # 验证多模态视觉 DNA + 多模态剧本生成均真正收到了上传的图片文件！
                assert len(multimodal_calls) >= 2
                assert all(len(refs) >= 2 for _, refs in multimodal_calls[:2])

                # 3) 推进 Phase 2（生成真人定妆 + 公司场景参考 + 锁产品首帧）
                rep_res = await client.post(
                    f"/api/agent/sessions/{run_data['id']}/reply",
                    json={
                        "answers": {
                            "source_type": "brand_ad",
                            "aspect_ratio": "9:16",
                            "seam_mode": "held_end_frame",
                            "style_lock": "auto_recommended",
                            "action_tier": "R2_commercial",
                        },
                        "sync": True,
                    },
                )
                assert rep_res.status_code == 200, rep_res.text
                # 验证：空场景参考图收到了上传的公司实景图；首帧生成收到了产品参考图 + 道具单实例视觉 DNA 锁！
                loc_calls = [(p, r) for p, r in img_calls if "Empty film location" in p]
                assert loc_calls and len(loc_calls[0][1]) >= 1
                ff_calls = [(p, r) for p, r in img_calls if "STRICT CHARACTER & LOCATION CONTINUITY" in p]
                assert len(ff_calls) == 2
                for ff_prompt, ff_refs in ff_calls:
                    assert "PROP SINGLE-INSTANCE & VISUAL DNA LOCK" in ff_prompt
                    assert "pearl-white rounded oval" in ff_prompt
                    assert any("agent_uploads" in str(x) for x in ff_refs)
                # 同步验证 Phase 2 为含产品镜自动生成了锁定尾帧（锚定首帧 + 官方产品图）！
                lf_calls = [(p, r) for p, r in img_calls if "STRICT ENDING-FRAME PRODUCT & CONTINUITY LOCK" in p]
                assert len(lf_calls) == 2
                for lf_prompt, lf_refs in lf_calls:
                    assert "PROP SINGLE-INSTANCE & VISUAL DNA LOCK" in lf_prompt
                    assert str(lf_refs[0]).endswith("_first.jpg")
                    assert any("agent_uploads" in str(x) for x in lf_refs[1:])
                rep_data = rep_res.json()
                assert all(seg.get("last_frame_rel_path") for seg in rep_data["plan_json"]["segments"])
    finally:
        reset_engine()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_agent_product_dual_frame_lock_strict_omni_and_m3_video_qc_auto_retry(tmp_path: Path, monkeypatch):
    """精准回归 /agent 破晓之光（Run #13 第 2 镜 · 沈知夏）视频中段产品变形跑品问题：
    1. Phase 3 生成含上传产品图的视频镜时，若历史会话缺少锁定尾帧，自动即时生成产品锁定尾帧（Image 1=首帧 + 官方产品图），
       并将 `--initial-frame` 与 `--end-frame` 双帧钉死送入 Google Flow `--model omni-1.2-flash`；
    2. 启用 `strict_omni_only=True`（遇偶发审核误杀时优先在 omni-1.2-flash 用 PG-safe 重试，绝不掉回易变形的 veo-lite）
       并注入完整不被截断的 `RIGID PRODUCT IDENTITY LOCK`（含标志细节与禁变形黑名单）；
    3. M3 视频级实物一致性门禁从真实 FFmpeg MP4 抽取中/后段帧比对上传产品实拍图：
       首次检出跑品（score=35，圆润卵石机身变成长条剃须刀且屏幕消失）-> 自动加强 `CRITICAL ANTI-MORPH FIX` 重生成 1 次 -> 复检通过（score=92）！
    """
    import subprocess
    from app.core.database import get_session_factory, init_db, reset_engine
    from app.models.entities import AgentRun
    from app.services.cliproxy_provider import CLIProxyImageProvider
    from app.services.genai_provider import GenAIProvider, GenerationMeta
    from app.services.short_drama_skill_engine import ConversationalShortDramaEngine

    db_file = tmp_path / "agent_m3_product_qc.sqlite3"
    storage_dir = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("MOCK_AI_MODE", "false")
    monkeypatch.setenv("DEFAULT_VIDEO_PROVIDER", "gflow_only")
    monkeypatch.setenv("DISABLE_AI_STUDIO_FALLBACK", "true")
    monkeypatch.setenv("GFLOW_COOLDOWN_SEC", "0")
    monkeypatch.setenv("PREFER_CLIPROXY_IMAGE", "true")
    monkeypatch.setenv("CLIPROXY_API_BASE", "http://127.0.0.1:8317/v1")
    monkeypatch.setenv("CLIPROXY_API_KEY", "test-key")
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")

    get_settings.cache_clear()
    reset_engine()
    await init_db()

    try:
        fake_jpg = _fake_jpeg_bytes()
        # 准备上传的产品实拍图 + 沈知夏定妆照 + 空场景 + 锁定首帧（复现 Run #13 缺少 last_frame_rel_path 的初始态）
        prod_rel = "agent_uploads/product/real_nail_trimmer.jpg"
        char_rel = "agent_sessions/run_1/casting/char_02.jpg"
        loc_rel = "agent_sessions/run_1/casting/loc_01.jpg"
        ff_rel = "agent_sessions/run_1/frames/seg_02_first.jpg"
        for rel in (prod_rel, char_rel, loc_rel, ff_rel):
            p = storage_dir / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(fake_jpg)

        # 生成一段真实可被 ffmpeg 抽帧的 2.5s MP4 模板供 mock gflow 输出
        template_mp4 = tmp_path / "template_clip.mp4"
        r_ff = subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error",
                "-f", "lavfi", "-i", "color=c=0x334455:s=360x640:r=24:d=2.5",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=2.5",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                str(template_mp4),
            ],
            capture_output=True,
            text=True,
        )
        assert r_ff.returncode == 0, r_ff.stderr
        template_mp4_bytes = template_mp4.read_bytes()

        async with get_session_factory()() as db:
            run = AgentRun(
                user_prompt="破晓之光极简电动指甲刀品牌概念片",
                selected_skill="manju-laoli-skill",
                skill_mode="manju_laoli_director",
                status="COMPLETED",
                current_stage="completed",
                plan_json={
                    "title": "破晓之光 · 极简电动指甲刀品牌概念片",
                    "skill_name": "manju-laoli-skill",
                    "skill_mode": "manju_laoli_director",
                    "aspect_ratio": "9:16",
                    "model_tier": "gflow_first",
                    "audio_sync_mode": "native_audio",
                    "live_action_only": True,
                    "brand_context": {
                        "company_name": "",
                        "product_name": "极简电动指甲刀",
                        "reference_images": [
                            {"rel_path": prod_rel, "url": f"/media/{prod_rel}", "kind": "product", "label": "tu1.jpg"}
                        ],
                        "visual_dna": {
                            "silhouette": "Compact asymmetric oval pod, horizontal orientation, width-to-height 2:1",
                            "color_material": "Matte white curved lower body with glossy rose-gold top trim and frosted cap",
                            "signature_details": "Circular black LED screen on right front and two oval rose-gold buttons on left front",
                            "grip_and_orientation": "Held horizontally in palm with front screen and buttons facing camera",
                            "forbidden_morphs": "Never morph into an elongated electric shaver, computer mouse, or lipstick tube",
                        },
                    },
                    "characters": [
                        {"name": "沈知夏", "role_type": "protagonist", "gender": "female", "age_range": "28岁", "portrait_rel_path": char_rel}
                    ],
                    "locations": [
                        {"name": "晨光工作室", "reference_rel_path": loc_rel}
                    ],
                    "segments": [
                        {
                            "index": 2,
                            "speaker": "沈知夏",
                            "character_names": ["沈知夏"],
                            "location_name": "晨光工作室",
                            "include_product": True,
                            "duration_sec": 5,
                            "audio_duration_sec": 2.4,
                            "lead_pause_sec": 0.35,
                            "tail_pause_sec": 0.55,
                            "scene_summary": "沈知夏在晨光中展示并使用电动指甲刀",
                            "last_frame_prompt": "Shen Zhixia smiling gently holding the exact horizontal oval device facing camera",
                            "camera_motion_prompt": "gentle lateral dolly",
                            "line_text": "零噪音、零飞屑，这才是极简护理。",
                            "emotion_tag": "calm poised confident",
                            "first_frame_rel_path": ff_rel,
                            "last_frame_rel_path": None,  # 模拟 Run #13 旧状态：尚无锁定尾帧
                            "clip_rel_path": "agent_sessions/run_1/clips/clip_02_old.mp4",
                        }
                    ],
                    "usage_logs": [],
                },
                messages_json=[],
                steps_trace_json=[],
                pending_questions_json=[],
                qa_report_json={},
            )
            db.add(run)
            await db.commit()
            rid = run.id

        gflow_cmds: list[list[str]] = []
        m3_calls: list[list[Path]] = []
        end_frame_prompts: list[str] = []

        async def _fake_cliproxy_img(self, prompt, ref_image_paths, aspect_ratio="9:16", base_frame_path=None, model_override=None):
            end_frame_prompts.append(prompt)
            return fake_jpg, "gemini-3.1-flash-image"

        async def _fake_vlm(self, prompt: str, ref_image_paths=None):
            refs = list(ref_image_paths or [])
            if "M2 Visual Product Consistency QC Inspector" in prompt:
                return (
                    '{"passed": true, "score": 94, "mismatch_reason": "", "fix_instruction": ""}',
                    GenerationMeta(model_id="cliproxy:gemini-3.5-flash-lite"),
                )
            if "M3 Video Product Consistency QC Inspector" in prompt:
                m3_calls.append(refs)
                if len(m3_calls) == 1:
                    return (
                        '{"passed": false, "score": 35, "mismatch_reason": "Mid-video morphed oval pod into elongated generic shaver and circular black LED screen disappeared", '
                        '"fix_instruction": "Hold the exact horizontal 2:1 oval white/rose-gold pod rigidly facing camera so the circular black LED screen and two oval rose-gold buttons stay visible on every frame"}',
                        GenerationMeta(model_id="cliproxy:gemini-3.5-flash-lite"),
                    )
                return (
                    '{"passed": true, "score": 92, "mismatch_reason": "", "fix_instruction": ""}',
                    GenerationMeta(model_id="cliproxy:gemini-3.5-flash-lite"),
                )
            return ('{}', GenerationMeta(model_id="cliproxy:gemini-3.5-flash-lite"))

        class _Proc:
            def __init__(self, rc: int, out: bytes):
                self.returncode = rc
                self._out = out

            async def communicate(self):
                return self._out, b""

        async def _fake_exec(*cmd, **kwargs):
            gflow_cmds.append(list(cmd))
            # 第 1 次模拟偶发 PUBLIC_ERROR_UNSAFE_GENERATION：必须留在 omni-1.2-flash 重试，绝不能退回 veo-lite！
            if len(gflow_cmds) == 1:
                return _Proc(1, b'{"error_message":"Flow failed the generation (code 3): PUBLIC_ERROR_UNSAFE_GENERATION"}')
            out_idx = cmd.index("--out-file") + 1
            Path(cmd[out_idx]).write_bytes(template_mp4_bytes)
            return _Proc(0, b'{"succeeded":true,"request":{"model":"omni_1_2_flash"}}')

        engine = ConversationalShortDramaEngine()
        monkeypatch.setattr("app.services.gflow_provider.resolve_gflow_bin", lambda: Path("/fake/gflow"))
        monkeypatch.setattr("app.services.gflow_provider._GFLOW_LAST_CALL_TS", 0.0)
        monkeypatch.setattr("app.services.gflow_provider._list_reusable_gflow_project_ids", lambda *a, **kw: ["proj-1", "proj-2"])

        with (
            patch.object(CLIProxyImageProvider, "generate_image", new=_fake_cliproxy_img),
            patch.object(GenAIProvider, "generate_multimodal_text", new=_fake_vlm),
            patch("asyncio.create_subprocess_exec", new=_fake_exec),
            patch.object(
                ConversationalShortDramaEngine,
                "_align_and_stitch_all_shots",
                new=AsyncMock(
                    return_value=(
                        [],
                        {"video_duration_sec": 5.0, "av_drift_sec": 0.0},
                        {"ok": True, "video_duration_sec": 5.0},
                        {"distinct_ok": True, "min_speaker_delta_hz": 59.0},
                        {"video_url": "/media/final_v2.mp4", "ok": True, "portrait_coverage_pct": 100.0},
                        2,
                    )
                ),
            ),
        ):
            async with get_session_factory()() as db:
                updated = await engine.rework_shot(
                    db=db,
                    run_id=rid,
                    segment_index=2,
                    rework_type="regenerate_action",
                    instruction="保持手中电动指甲刀与上传实物图完全一致，不旋转不变形",
                    sync=True,
                )

        seg2 = updated.plan_json["segments"][0]
        # 1) 验证自动补生成了产品锁定尾帧！
        assert seg2.get("last_frame_rel_path") and seg2["last_frame_rel_path"].endswith("seg_02_last.jpg")
        assert len(end_frame_prompts) == 1
        assert "STRICT ENDING-FRAME PRODUCT & CONTINUITY LOCK" in end_frame_prompts[0]
        assert "Circular black LED screen" in end_frame_prompts[0]

        # 2) 验证全部 3 次 gflow 调用（1次首轮触发unsafe + 1次PG-safe omni重试成功 + 1次M3拦下跑品后刚体锁自动重生成）
        #    100% 全部留在 `--model omni-1.2-flash`（绝不掉回 veo-lite），且全部携带 `--initial-frame` + `--end-frame` 双帧！
        assert len(gflow_cmds) == 3
        for cmd in gflow_cmds:
            assert cmd[cmd.index("--model") + 1] == "omni-1.2-flash"
            assert "--initial-frame" in cmd and "--end-frame" in cmd
            assert "RIGID PRODUCT IDENTITY LOCK" in cmd[-1]
            assert "Circular black LED screen" in cmd[-1]

        # 3) 验证 M3 视频级实物门禁真实从 MP4 抽取了 2 帧并送审（1 官方图 + 1 首帧 + 2 视频实抽帧 = 4 张），
        #    拦截首版变形后自动带入 `CRITICAL ANTI-MORPH FIX` 重生成并最终通过！
        assert len(m3_calls) == 2
        assert len(m3_calls[0]) == 4
        assert "CRITICAL ANTI-MORPH FIX" in gflow_cmds[2][-1]
        vqc_saved = seg2.get("video_product_qc") or {}
        assert vqc_saved.get("auto_retried") is True
        assert vqc_saved.get("initial_score") == 35
        assert vqc_saved.get("score") == 92
        assert vqc_saved.get("passed") is True
    finally:
        reset_engine()
        get_settings.cache_clear()
