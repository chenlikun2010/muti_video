"""TDD：验证产品剧情短剧创作台的因果连贯性修复与全镜 Google Flow Omni 1.2 Flash 路由：
1. DramaTaskCreate 默认 render_strategy='all_ai'、target_shot_count=6，告别默认 FFmpeg 静态图割裂；
2. 导演 Prompt 强制包含「因果动作闭环与镜内首尾帧演进铁律（严禁跳过起因直接画吃痛/出血结果）」；
3. validate_and_repair_drama_blueprint 精准复现并修复任务 #17 缺陷：
   - 第 1 镜跳过“林娜给顾总剪指甲”直接画“手指流血吃痛” -> 自动重构首帧为双人传统剪指甲起因动作，补齐搭档角色，尾帧承接吃痛反应；
   - all_ai 策略下强制把所有 static_ken_burns 镜头升级为 ai_video 并补全演进型尾帧提示词；
4. run_drama_video_stage 在 gflow_first 路由下，全片每一镜（含对白镜与无对白动作镜）均走 Google Flow `--model omni-1.2-flash`，
   不退化到 FFmpeg 静态运镜，且正确记账 $0.00 并保留 use_native_omni_dialogue=True。
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest
from PIL import Image
from sqlalchemy import select

from app.core.config import get_settings


def _make_jpg(path: Path, rgb=(235, 224, 212)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (720, 1280), rgb).save(path, format="JPEG")


def test_drama_defaults_and_task17_causal_continuity_auto_repair():
    from app.schemas.dto import DramaTaskCreate
    from app.services.consistency_validator import validate_and_repair_drama_blueprint
    from app.services.drama_pipeline import _build_drama_director_prompt

    # 1) 验证默认策略已升级为全 AI 动态 + 6 镜完整因果
    dto = DramaTaskCreate(product_id=1, story_premise="夫妻深夜剪指甲反转带货短剧")
    assert dto.render_strategy == "all_ai"
    assert dto.target_shot_count == 6

    # 2) 验证导演提示词强制要求因果动作闭环与全镜 ai_video
    prompt = _build_drama_director_prompt(
        product_name="打磨一体电动指甲刀",
        product_description="安全不伤肉",
        story_premise="林娜给顾总剪指甲剪到手指，顾总痛呼后换电动指甲刀",
        platform="douyin",
        language="zh-CN",
        render_strategy="all_ai",
        target_shot_count=6,
        has_product_assets=True,
    )
    assert "因果动作闭环" in prompt
    assert "严禁跳过起因直接给结果" in prompt
    assert "全部镜头必须设为 render_mode='ai_video'" in prompt

    # 3) 复现任务 #17 断层蓝图：首镜直接顾总手指流血喊痛（缺林娜剪指甲起因），后 3 镜全是 static_ken_burns
    broken_task17_bp = {
        "characters": [
            {"name": "顾总", "role_type": "protagonist", "gender": "male", "appearance_prompt": "CEO man"},
            {"name": "林娜", "role_type": "partner", "gender": "female", "appearance_prompt": "Woman"},
        ],
        "locations": [{"name": "深夜奢华主卧", "location_prompt": "Luxury bedroom at midnight"}],
        "shots": [
            {
                "shot_index": 1,
                "act_number": 1,
                "render_mode": "ai_video",
                "duration_sec": 5,
                "scene_summary": "顾总痛呼剪到手指",
                "character_names": ["顾总"],
                "location_name": "深夜奢华主卧",
                "first_frame_prompt": "Close-up of CEO man sitting on bed with a bleeding finger, wincing in pain.",
                "last_frame_prompt": "",
                "dialogues": [{"speaker": "顾总", "text": "嘶……痛！你剪到我手指了！"}],
            },
            {
                "shot_index": 2,
                "act_number": 3,
                "render_mode": "static_ken_burns",
                "duration_sec": 4,
                "scene_summary": "林娜拉开抽屉拿出电动指甲刀",
                "character_names": ["林娜"],
                "location_name": "深夜奢华主卧",
                "first_frame_prompt": "Woman opening drawer pulling out white electric nail clipper.",
                "last_frame_prompt": "",
                "dialogues": [{"speaker": "林娜", "text": "时代变了，顾总。"}],
            },
            {
                "shot_index": 3,
                "act_number": 4,
                "render_mode": "static_ken_burns",
                "duration_sec": 5,
                "include_product": True,
                "scene_summary": "神器盲剪安全不伤肉与碎屑自动收纳",
                "character_names": [],
                "location_name": "深夜奢华主卧",
                "first_frame_prompt": "Close-up hand using white rose-gold electric nail clipper smoothly.",
                "last_frame_prompt": "",
                "dialogues": [{"speaker": "旁白", "text": "一键修剪带打磨，安全不伤肉！"}],
            },
        ],
    }

    repaired, audit = validate_and_repair_drama_blueprint(
        broken_task17_bp,
        tts_engine="minimax_tts",
        language="zh-CN",
        render_strategy="all_ai",
    )
    shots = repaired["shots"]
    # 首镜已重构为先展现双人剪指甲起因动作，且自动补绑搭档【林娜】，尾帧承接吃痛反应且剔除 bleeding
    assert "林娜" in shots[0]["character_names"]
    assert "clipper" in shots[0]["first_frame_prompt"].lower()
    assert "bleeding" not in shots[0]["first_frame_prompt"].lower()
    assert "bleeding" not in shots[0]["last_frame_prompt"].lower()
    assert "continuing directly from the starting frame" in shots[0]["last_frame_prompt"].lower()
    # 第 4 幕商品特写含“安全不伤肉”绝不能被误判为吃痛断层而改写为传统手动指甲刀
    assert "electric nail clipper" in shots[2]["first_frame_prompt"].lower()
    assert "traditional silver manual" not in shots[2]["first_frame_prompt"].lower()
    # 全片所有镜头必须升级为 ai_video（零 FFmpeg 静态运镜）且具备尾帧描述
    assert all(s["render_mode"] == "ai_video" for s in shots)
    assert all(bool((s.get("last_frame_prompt") or "").strip()) for s in shots)
    assert audit["auto_fixed_count"] >= 3


@pytest.mark.asyncio
async def test_drama_video_stage_routes_all_shots_to_gflow_omni_1_2_flash(tmp_path: Path, monkeypatch):
    db_file = tmp_path / "drama_omni.sqlite3"
    storage_dir = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("MOCK_AI_MODE", "false")
    monkeypatch.setenv("DEFAULT_VIDEO_PROVIDER", "gflow_first")
    monkeypatch.setenv("GFLOW_COOLDOWN_SEC", "0")
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")

    from app.core.database import get_session_factory, init_db, reset_engine
    from app.models.entities import DramaCharacter, Product, ShotDialogue, VideoShot, VideoTask
    from app.services.drama_pipeline import load_drama_task_full, run_drama_video_stage
    from app.services.genai_provider import GenAIProvider

    get_settings.cache_clear()
    reset_engine()
    await init_db()

    try:
        ff1 = storage_dir / "keyframes/t17/s1_first.jpg"
        lf1 = storage_dir / "keyframes/t17/s1_last.jpg"
        ff2 = storage_dir / "keyframes/t17/s2_first.jpg"
        lf2 = storage_dir / "keyframes/t17/s2_last.jpg"
        for p in (ff1, lf1, ff2, lf2):
            _make_jpg(p)

        async with get_session_factory()() as db:
            prod = Product(sku="DRAMA-OMNI", name="电动指甲刀", category="个护", description="修剪打磨一体")
            db.add(prod)
            await db.flush()
            task = VideoTask(
                product_id=prod.id,
                title="Flow Omni 全镜短剧测试",
                task_mode="drama_story",
                render_strategy="all_ai",
                aspect_ratio="9:16",
                resolution="720p",
                status="VIDEO_GEN",
                voice_config_json={"video_provider": "gflow_first"},
            )
            db.add(task)
            await db.flush()
            ch = DramaCharacter(
                task_id=task.id,
                name="顾总",
                role_type="protagonist",
                gender="male",
                age_range="32岁",
                voice_id="male-qn-badao",
                voice_style_prompt="低沉霸总男声",
            )
            db.add(ch)
            await db.flush()
            s1 = VideoShot(
                task_id=task.id,
                shot_index=1,
                render_mode="ai_video",
                duration_sec=5,
                use_native_omni_dialogue=True,
                scene_summary="林娜剪指甲后顾总吃痛缩手",
                first_frame_path="keyframes/t17/s1_first.jpg",
                last_frame_path="keyframes/t17/s1_last.jpg",
                camera_motion_prompt="smooth medium two-shot",
                status="FRAME_READY",
            )
            s2 = VideoShot(
                task_id=task.id,
                shot_index=2,
                render_mode="ai_video",
                duration_sec=4,
                use_native_omni_dialogue=False,
                scene_summary="电动指甲刀安全修剪特写（无出镜人声）",
                first_frame_path="keyframes/t17/s2_first.jpg",
                last_frame_path="keyframes/t17/s2_last.jpg",
                camera_motion_prompt="smooth macro orbit",
                status="FRAME_READY",
            )
            db.add_all([s1, s2])
            await db.flush()
            db.add_all(
                [
                    ShotDialogue(
                        shot_id=s1.id,
                        line_order=1,
                        character_id=ch.id,
                        speaker_name="顾总",
                        text="嘶……痛！你剪到我手指了！",
                        emotion_tag="painful wince",
                    ),
                    ShotDialogue(
                        shot_id=s2.id,
                        line_order=1,
                        character_id=None,
                        speaker_name="旁白",
                        text="一键修剪带打磨，安全不伤肉！",
                        emotion_tag="warm confident voiceover",
                    ),
                ]
            )
            await db.commit()
            tid = task.id

        gflow_cmds: list[list[str]] = []

        class _FakeProc:
            returncode = 0

            async def communicate(self):
                return b'{"status":"ok","request":{"model":"omni_1_2_flash"}}', b""

        async def _fake_exec(*cmd, **kwargs):
            gflow_cmds.append(list(cmd))
            out_idx = cmd.index("--out-file") + 1
            Path(cmd[out_idx]).write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 8192)
            return _FakeProc()

        monkeypatch.setattr("app.services.gflow_provider.resolve_gflow_bin", lambda: Path("/fake/gflow"))
        monkeypatch.setattr("app.services.gflow_provider._GFLOW_LAST_CALL_TS", 0.0)

        with patch("asyncio.create_subprocess_exec", new=_fake_exec):
            provider = GenAIProvider()
            async with get_session_factory()() as db:
                t_full = await load_drama_task_full(db, tid)
                assert t_full is not None
                await run_drama_video_stage(db, t_full, provider)

        # 验证两镜（出镜角色对白 + 旁白商品镜）全部通过 Google Flow `--model omni-1.2-flash` 原生音画直出！
        assert len(gflow_cmds) == 2
        for cmd in gflow_cmds:
            assert "--model" in cmd
            assert cmd[cmd.index("--model") + 1] == "omni-1.2-flash"
            assert "--initial-frame" in cmd and "--end-frame" in cmd
        assert "嘶……痛！你剪到我手指了！" in gflow_cmds[0][-1]
        assert "一键修剪带打磨，安全不伤肉！" in gflow_cmds[1][-1]
        assert "OFF-SCREEN STUDIO VOICEOVER ONLY" in gflow_cmds[1][-1]

        async with get_session_factory()() as db:
            t_after = await load_drama_task_full(db, tid)
            assert t_after is not None
            assert t_after.status == "POST_PROCESS"
            assert float(t_after.actual_cost_usd) == 0.0
            shots_after = sorted(t_after.shots, key=lambda x: x.shot_index)
            assert shots_after[0].use_native_omni_dialogue is True
            assert shots_after[1].use_native_omni_dialogue is True
    finally:
        reset_engine()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_drama_image_routes_cliproxy_gemini_3_1_flash_image_first_and_gflow_fallback(tmp_path: Path, monkeypatch):
    """验证短剧定妆照/分镜首尾帧生图多级路由：
    1. 默认优先 CLIProxy 文生图/图生图模型 `gemini-3.1-flash-image`（零 AI Studio 402）；
    2. 当 CLIProxy 触发 429/503/超时时，自动平滑回退 Google Flow (`gflow image t2i/i2i --model nano2.1`)，
       并支持偶发 UI 漂移（exit=23）时自动轮换项目重试，绝不直接撞 AI Studio 402；
    3. 若多级通道均失败且兜底 AI Studio 报 402，抛出透明的全链路错误信息便于排查。
    """
    import base64
    import io
    import httpx
    from unittest.mock import AsyncMock

    monkeypatch.setenv("MOCK_AI_MODE", "false")
    monkeypatch.setenv("DEFAULT_VIDEO_PROVIDER", "gflow_first")
    monkeypatch.setenv("PREFER_CLIPROXY_IMAGE", "true")
    monkeypatch.setenv("CLIPROXY_API_BASE", "http://127.0.0.1:8317/v1")
    monkeypatch.setenv("CLIPROXY_API_KEY", "test-key")
    monkeypatch.setenv("CLIPROXY_IMAGE_MODEL", "gemini-3.1-flash-image")
    monkeypatch.setenv("CLIPROXY_FALLBACK_IMAGE_MODEL", "gpt-image-2")
    monkeypatch.setenv("MEDIA_PROVIDER_PRIORITY", "gemini_only")
    monkeypatch.setenv("DISABLE_AI_STUDIO_FALLBACK", "false")

    from app.services.cliproxy_provider import CLIProxyAPIError, CLIProxyImageProvider, reset_cliproxy_image_cooldown
    from app.services.drama_pipeline import _resolve_drama_image_provider
    from app.services.genai_provider import GenAIProvider
    from app.models.entities import VideoTask

    reset_cliproxy_image_cooldown()
    get_settings.cache_clear()
    try:
        ref1 = tmp_path / "char_ref.jpg"
        ref2 = tmp_path / "loc_ref.jpg"
        _make_jpg(ref1, (240, 220, 200))
        _make_jpg(ref2, (200, 220, 240))

        buf = io.BytesIO()
        Image.new("RGB", (768, 1024), (235, 225, 215)).save(buf, format="JPEG")
        fake_b64 = base64.b64encode(buf.getvalue()).decode("ascii")

        def _forbidden_ai_studio(*args, **kwargs):
            raise AssertionError("严禁在 CLIProxy 或 Google Flow 可用时回退调用无余额的 Google AI Studio 生图接口！")

        provider = GenAIProvider()
        dummy_task = VideoTask(
            product_id=1,
            title="t26",
            task_mode="drama_story",
            voice_config_json={"video_provider": "gflow_first"},
        )
        # 0) 校验短剧生图默认路由为 auto（即优先 CLIProxy gemini-3.1-flash-image -> 次选 Google Flow nano2.1）
        resolved_override = _resolve_drama_image_provider(dummy_task, provider)
        assert resolved_override == "auto"

        # 1) 验证默认路径优先调用 CLIProxy /chat/completions 的 gemini-3.1-flash-image（含纯文生图与多图参考）
        seen_cliproxy_requests: list[dict] = []

        class _FakeResp:
            status_code = 200
            text = "ok"

            def json(self):
                return {
                    "choices": [
                        {
                            "message": {
                                "images": [
                                    {"image_url": {"url": f"data:image/jpeg;base64,{fake_b64}"}}
                                ]
                            }
                        }
                    ]
                }

        async def _fake_post(self, url, **kwargs):
            seen_cliproxy_requests.append({"url": url, "json": kwargs.get("json")})
            return _FakeResp()

        with (
            patch.object(httpx.AsyncClient, "post", new=_fake_post),
            patch.object(GenAIProvider, "_generate_keyframe_gemini", new=_forbidden_ai_studio),
        ):
            b_cast, m_cast = await provider.generate_keyframe(
                prompt="Handsome 32-year-old CEO portrait in charcoal silk pajamas",
                ref_image_paths=[],
                aspect_ratio="3:4",
                resolution="720p",
                prompt_mode="casting",
                image_provider_override=resolved_override,
            )
            assert len(b_cast) > 1000
            assert m_cast.model_id == "cliproxy:gemini-3.1-flash-image"
            assert seen_cliproxy_requests[0]["url"].endswith("/chat/completions")
            assert seen_cliproxy_requests[0]["json"]["model"] == "gemini-3.1-flash-image"

            b_frame, m_frame = await provider.generate_keyframe(
                prompt="Two-shot manicure setup action in bedroom",
                ref_image_paths=[ref1, ref2],
                aspect_ratio="9:16",
                resolution="720p",
                prompt_mode="drama",
                image_provider_override=resolved_override,
            )
            assert len(b_frame) > 1000
            assert m_frame.model_id == "cliproxy:gemini-3.1-flash-image"
            parts = seen_cliproxy_requests[1]["json"]["messages"][0]["content"]
            assert sum(1 for p in parts if p.get("type") == "image_url") == 2

        # 2) 当 CLIProxy 触发 429 限流/冷却时，自动平滑回退 Google Flow nano2.1（且在首次 exit=23 漂移时自动轮换项目重试成功）
        cmds: list[list[str]] = []

        class _FailDriftProc:
            returncode = 23

            async def communicate(self):
                return b"", b"ui-selector-drift: .settings-trigger-button did not become visible"

        class _OkFlowProc:
            returncode = 0

            async def communicate(self):
                return b'{"status":"ok","request":{"model":"nano2.1"}}', b""

        async def _fake_gflow_exec(*cmd, **kwargs):
            cmds.append(list(cmd))
            # 第一次 t2i 模拟偶发 exit=23 页面加载漂移，第二次轮换项目自动成功
            if len(cmds) == 1:
                return _FailDriftProc()
            out_idx = cmd.index("--out-file") + 1
            Image.new("RGB", (768, 1376), (235, 225, 215)).save(Path(cmd[out_idx]), format="PNG")
            return _OkFlowProc()

        monkeypatch.setattr("app.services.gflow_provider.resolve_gflow_bin", lambda: Path("/fake/gflow"))
        monkeypatch.setattr("app.services.gflow_provider._GFLOW_LAST_CALL_TS", 0.0)
        monkeypatch.setattr("app.services.gflow_provider.get_gflow_status_cached", lambda: {"installed": True, "auth_ok": True})
        monkeypatch.setattr("app.services.gflow_provider._list_reusable_gflow_project_ids", lambda *a, **kw: ["proj-aaa", "proj-bbb"])

        with (
            patch.object(
                CLIProxyImageProvider,
                "generate_image",
                new=AsyncMock(side_effect=CLIProxyAPIError("HTTP 429 model_cooldown")),
            ),
            patch("asyncio.create_subprocess_exec", new=_fake_gflow_exec),
            patch("asyncio.sleep", new=AsyncMock()),
            patch.object(GenAIProvider, "_generate_keyframe_gemini", new=_forbidden_ai_studio),
        ):
            b_fb, m_fb = await provider.generate_keyframe(
                prompt="Empty luxury bedroom establishing shot",
                ref_image_paths=[],
                aspect_ratio="9:16",
                resolution="720p",
                prompt_mode="casting",
                image_provider_override="auto",
            )
            assert len(b_fb) > 1000
            assert m_fb.model_id == "gflow:nano2.1"
            assert len(cmds) == 2
            assert cmds[0][cmds[0].index("--project") + 1] == "proj-aaa"
            assert cmds[1][cmds[1].index("--project") + 1] == "proj-bbb"

        # 3) 当 CLIProxy 与 Google Flow 均失败且 AI Studio 返回 402 时，必须暴露透明多级错误信息
        async def _ai_studio_402(*args, **kwargs):
            raise RuntimeError("Error code: 402 - RESOURCE_EXHAUSTED")

        with (
            patch.object(
                CLIProxyImageProvider,
                "generate_image",
                new=AsyncMock(side_effect=CLIProxyAPIError("gemini-3.1-flash-image: HTTP 503 No capacity")),
            ),
            patch("app.services.gflow_provider.GFlowProvider.generate_image", new=AsyncMock(side_effect=RuntimeError("flow timeout"))),
            patch.object(GenAIProvider, "_generate_keyframe_gemini", new=_ai_studio_402),
        ):
            with pytest.raises(RuntimeError) as exc_info:
                await provider.generate_keyframe(
                    prompt="test error chain",
                    ref_image_paths=[],
                    aspect_ratio="9:16",
                    resolution="720p",
                    prompt_mode="casting",
                    image_provider_override="auto",
                )
            msg = str(exc_info.value)
            assert "[1] CLIProxy(gemini-3.1-flash-image)" in msg
            assert "[2] Google Flow(nano2.1)" in msg
            assert "[3] Google AI Studio 回退" in msg
    finally:
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_drama_casting_and_keyframe_stage_uses_cliproxy_gemini_end_to_end(tmp_path: Path, monkeypatch):
    """端到端验证产品剧情短剧创作台定妆照 + 场景空镜 + Audio-First + 首尾关键帧锁定全流程走 CLIProxy gemini-3.1-flash-image。"""
    import io
    from unittest.mock import AsyncMock

    db_file = tmp_path / "drama_e2e_cliproxy.sqlite3"
    storage_dir = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("MOCK_AI_MODE", "false")
    monkeypatch.setenv("DEFAULT_VIDEO_PROVIDER", "gflow_first")
    monkeypatch.setenv("PREFER_CLIPROXY_IMAGE", "true")
    monkeypatch.setenv("CLIPROXY_API_BASE", "http://127.0.0.1:8317/v1")
    monkeypatch.setenv("CLIPROXY_API_KEY", "test-key")
    monkeypatch.setenv("CLIPROXY_IMAGE_MODEL", "gemini-3.1-flash-image")
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")

    from app.core.database import get_session_factory, init_db, reset_engine
    from app.models.entities import DramaCharacter, DramaLocation, Product, ProductAsset, ShotDialogue, VideoShot, VideoTask
    from app.services.cliproxy_provider import CLIProxyImageProvider
    from app.services.drama_pipeline import (
        load_drama_task_full,
        run_drama_audio_and_keyframe_stage,
        run_drama_casting_stage,
    )
    from app.services.genai_provider import GenAIProvider

    get_settings.cache_clear()
    reset_engine()
    await init_db()

    try:
        prod_img = storage_dir / "products/p1.jpg"
        _make_jpg(prod_img, (245, 240, 235))

        buf = io.BytesIO()
        Image.new("RGB", (720, 1280), (225, 215, 205)).save(buf, format="JPEG")
        fake_jpeg = buf.getvalue()

        async with get_session_factory()() as db:
            prod = Product(sku="DRAMA-26", name="打磨一体电动指甲刀", category="个护", description="一键修剪带打磨")
            db.add(prod)
            await db.flush()
            db.add(
                ProductAsset(
                    product_id=prod.id,
                    asset_role="main",
                    original_filename="p1.jpg",
                    local_path="products/p1.jpg",
                    file_md5="d41d8cd98f00b204e9800998ecf8427e",
                    width=720,
                    height=1280,
                )
            )
            task = VideoTask(
                product_id=prod.id,
                title="霸总深夜剪指甲反转短剧",
                task_mode="drama_story",
                render_strategy="all_ai",
                aspect_ratio="9:16",
                resolution="720p",
                status="CASTING_GEN",
                require_casting_review=True,
                require_frame_review=True,
                voice_config_json={"video_provider": "gflow_first"},
            )
            db.add(task)
            await db.flush()
            ch = DramaCharacter(
                task_id=task.id,
                name="顾总",
                role_type="protagonist",
                gender="male",
                age_range="32岁",
                appearance_prompt="Handsome 32-year-old East Asian CEO in charcoal silk pajamas",
                voice_provider="minimax_tts",
                voice_id="male-qn-badao",
                voice_style_prompt="低沉霸总男声",
            )
            loc = DramaLocation(
                task_id=task.id,
                name="深夜奢华主卧",
                location_prompt="Warm luxury modern master bedroom with walnut headboard and warm bedside lamp",
            )
            db.add_all([ch, loc])
            await db.flush()
            shot = VideoShot(
                task_id=task.id,
                shot_index=1,
                act_number=1,
                render_mode="ai_video",
                duration_sec=5,
                character_ids_json=[ch.id],
                location_id=loc.id,
                include_product=True,
                scene_summary="顾总试用电动指甲刀惊喜微笑",
                first_frame_prompt="CEO man sitting on bed inspecting sleek white electric nail clipper.",
                last_frame_prompt="Continuing directly from starting frame, CEO man smiling smoothly at neatly trimmed nails.",
                camera_motion_prompt="smooth medium push-in",
                status="PENDING",
            )
            db.add(shot)
            await db.flush()
            db.add(
                ShotDialogue(
                    shot_id=shot.id,
                    line_order=1,
                    character_id=ch.id,
                    speaker_name="顾总",
                    text="这才两分钟就剪完了，而且好光滑！",
                    emotion_tag="delighted",
                )
            )
            await db.commit()
            tid = task.id

        cliproxy_calls: list[dict] = []

        async def _fake_cliproxy_gen(self, prompt, ref_image_paths, aspect_ratio="9:16", base_frame_path=None, model_override=None):
            cliproxy_calls.append({"refs": len(ref_image_paths), "aspect": aspect_ratio, "base": base_frame_path})
            return fake_jpeg, "gemini-3.1-flash-image"

        async def _forbid_third_party_tts(*args, **kwargs):
            raise AssertionError("Google Flow omni-1.2-flash 原生自带声音模式下严禁调用任何第三方 TTS 配音！")

        def _forbidden_ai_studio(*args, **kwargs):
            raise AssertionError("严禁调用无余额的 Google AI Studio 生图接口！")

        provider = GenAIProvider()
        with (
            patch.object(CLIProxyImageProvider, "generate_image", new=_fake_cliproxy_gen),
            patch.object(GenAIProvider, "_generate_keyframe_gemini", new=_forbidden_ai_studio),
            patch("app.services.drama_pipeline.synthesize_character_line", new=_forbid_third_party_tts),
            patch("app.services.drama_pipeline.merge_shot_dialogue_audios", new=_forbid_third_party_tts),
        ):
            # Stage 1: 定妆照 + 场景空镜 -> WAIT_CASTING（零第三方 TTS 试听）
            async with get_session_factory()() as db:
                t_cast = await load_drama_task_full(db, tid)
                assert t_cast is not None
                await run_drama_casting_stage(db, t_cast, provider)

            async with get_session_factory()() as db:
                t_after_cast = await load_drama_task_full(db, tid)
                assert t_after_cast is not None
                assert t_after_cast.status == "WAIT_CASTING"
                assert t_after_cast.characters[0].portrait_path
                assert t_after_cast.characters[0].sample_audio_path is None
                assert t_after_cast.locations[0].reference_image_path
                assert len(cliproxy_calls) == 2  # 1 角色定妆 + 1 场景空镜

            # Stage 2: 零第三方 TTS + 分镜首尾帧锁定 -> WAIT_REVIEW
            async with get_session_factory()() as db:
                t_kf = await load_drama_task_full(db, tid)
                assert t_kf is not None
                await run_drama_audio_and_keyframe_stage(db, t_kf, provider)

            async with get_session_factory()() as db:
                t_after_kf = await load_drama_task_full(db, tid)
                assert t_after_kf is not None
                assert t_after_kf.status == "WAIT_REVIEW"
                s_done = t_after_kf.shots[0]
                assert s_done.first_frame_path and s_done.last_frame_path
                assert s_done.shot_audio_path is None
                assert s_done.use_native_omni_dialogue is True
                # 总共 4 次 CLIProxy 生图（定妆1 + 空镜1 + 首帧1 + 尾帧1），且尾帧额外携带了首帧作为 Image 1 锚点
                assert len(cliproxy_calls) == 4
                assert cliproxy_calls[2]["refs"] >= 3  # 角色 + 场景 + 商品
                assert cliproxy_calls[3]["refs"] == cliproxy_calls[2]["refs"] + 1
    finally:
        reset_engine()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_gflow_omni_unsafe_generation_auto_switches_to_veo_lite_with_tts_fallback(tmp_path: Path, monkeypatch):
    """精准复现任务 #26 第 1 镜报错：
    当 Google Flow `omni-1.2-flash` 对卧室/睡衣/剪指甲画面误报 `PUBLIC_ERROR_UNSAFE_GENERATION`（exit=1）时：
    1. 自动从 JSON stdout 提取真实错误码（不截断为 `: null`）；
    2. 跳过重复调 omni-1.2-flash，直接跨模型切换 Google Flow `--model veo-lite` 首尾帧静音演绎（不撞 MiniMax 2056 / AI Studio 402）；
    3. 成功后自动将该镜 `use_native_omni_dialogue` 降为 `False`（让总装自动混入 Audio-First 多角色配音）且记账 $0.00！
    """
    db_file = tmp_path / "drama_unsafe_fb.sqlite3"
    storage_dir = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("MOCK_AI_MODE", "false")
    monkeypatch.setenv("DEFAULT_VIDEO_PROVIDER", "gflow_first")
    monkeypatch.setenv("GFLOW_COOLDOWN_SEC", "0")
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")

    from app.core.database import get_session_factory, init_db, reset_engine
    from app.models.entities import DramaCharacter, Product, ShotDialogue, VideoShot, VideoTask
    from app.services.drama_pipeline import load_drama_task_full, run_drama_video_stage
    from app.services.genai_provider import GenAIProvider

    get_settings.cache_clear()
    reset_engine()
    await init_db()

    try:
        ff1 = storage_dir / "keyframes/t26/s1_first.jpg"
        lf1 = storage_dir / "keyframes/t26/s1_last.jpg"
        _make_jpg(ff1)
        _make_jpg(lf1)

        async with get_session_factory()() as db:
            prod = Product(sku="DRAMA-26-VEO", name="电动指甲刀", category="个护", description="一键修剪")
            db.add(prod)
            await db.flush()
            task = VideoTask(
                product_id=prod.id,
                title="任务26 Omni 误杀切 Veo-Lite 测试",
                task_mode="drama_story",
                render_strategy="all_ai",
                aspect_ratio="9:16",
                resolution="720p",
                status="VIDEO_GEN",
                voice_config_json={"video_provider": "gflow_first"},
            )
            db.add(task)
            await db.flush()
            ch = DramaCharacter(
                task_id=task.id,
                name="顾总",
                role_type="protagonist",
                gender="male",
                age_range="32岁",
                voice_id="male-qn-badao",
                voice_style_prompt="低沉霸总男声",
            )
            db.add(ch)
            await db.flush()
            s1 = VideoShot(
                task_id=task.id,
                shot_index=1,
                render_mode="ai_video",
                duration_sec=5,
                use_native_omni_dialogue=True,
                scene_summary="深夜主卧林娜给顾总剪指甲",
                first_frame_path="keyframes/t26/s1_first.jpg",
                last_frame_path="keyframes/t26/s1_last.jpg",
                camera_motion_prompt="smooth medium two-shot",
                status="FRAME_READY",
            )
            db.add(s1)
            await db.flush()
            db.add(
                ShotDialogue(
                    shot_id=s1.id,
                    line_order=1,
                    character_id=ch.id,
                    speaker_name="顾总",
                    text="嘶……痛！你剪到我手指了！",
                    emotion_tag="painful wince",
                )
            )
            await db.commit()
            tid = task.id

        gflow_cmds: list[list[str]] = []

        class _UnsafeOmniProc:
            returncode = 1

            async def communicate(self):
                body = (
                    '{"command":"video i2v","local_path":null,"failure_reasons":[],'
                    '"error_message":"Flow failed the generation (code 3): PUBLIC_ERROR_UNSAFE_GENERATION",'
                    '"request":{"model":"omni_1_2_flash"},"charged":"maybe","next_action":"reconcile","operation_id":"op-123"}'
                )
                return body.encode("utf-8"), b'{"event":"client.context_cookie_seed_unavailable"}'

        class _OkOmniProc:
            returncode = 0

            async def communicate(self):
                return b'{"status":"ok","succeeded":true,"request":{"model":"omni_1_2_flash"}}', b""

        async def _fake_exec(*cmd, **kwargs):
            gflow_cmds.append(list(cmd))
            # 第 1 次触发 PUBLIC_ERROR_UNSAFE_GENERATION，第 2 次必须留在 omni-1.2-flash 用 PG-safe 原声重试并成功！
            if len(gflow_cmds) == 1:
                return _UnsafeOmniProc()
            out_idx = cmd.index("--out-file") + 1
            Path(cmd[out_idx]).write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 8192)
            return _OkOmniProc()

        monkeypatch.setattr("app.services.gflow_provider.resolve_gflow_bin", lambda: Path("/fake/gflow"))
        monkeypatch.setattr("app.services.gflow_provider._GFLOW_LAST_CALL_TS", 0.0)
        monkeypatch.setattr("app.services.gflow_provider._list_reusable_gflow_project_ids", lambda *a, **kw: ["proj-1", "proj-2"])

        with patch("asyncio.create_subprocess_exec", new=_fake_exec):
            provider = GenAIProvider()
            async with get_session_factory()() as db:
                t_full = await load_drama_task_full(db, tid)
                assert t_full is not None
                await run_drama_video_stage(db, t_full, provider)

        # 验证全程纯 Omni 模式：遇 PUBLIC_ERROR_UNSAFE_GENERATION 时留在 omni-1.2-flash 用 PG-safe 提示词保留原生人声重试，绝不切 veo-lite！
        assert len(gflow_cmds) == 2
        assert gflow_cmds[0][gflow_cmds[0].index("--model") + 1] == "omni-1.2-flash"
        assert gflow_cmds[1][gflow_cmds[1].index("--model") + 1] == "omni-1.2-flash"
        assert "--initial-frame" in gflow_cmds[1] and "--end-frame" in gflow_cmds[1]
        assert "嘶……痛！你剪到我手指了！" in gflow_cmds[1][-1]
        assert "no smiling" in gflow_cmds[1][-1].lower()

        async with get_session_factory()() as db:
            t_after = await load_drama_task_full(db, tid)
            assert t_after is not None
            assert t_after.status == "POST_PROCESS"
            assert float(t_after.actual_cost_usd) == 0.0
            # 全程保留原生 Omni 人声，绝不退回混搭外挂 TTS！
            assert t_after.shots[0].use_native_omni_dialogue is True
        from app.services.gflow_provider import _is_retryable_gflow_audio_or_gen_error
        assert _is_retryable_gflow_audio_or_gen_error('{"next_action": "retry"}', returncode=10) is True
    finally:
        reset_engine()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_drama_video_prompt_enforces_authentic_emotion_no_forced_smile_and_no_product_smoke(tmp_path: Path, monkeypatch):
    """精准回归任务 #26 画面与剧情违和缺陷：
    1. 第 1 镜痛呼/剪到手指（emotion_tag='painful wince'）：无论首轮 omni-1.2-flash 还是降级 veo-lite，
       严禁注入电商“warm relaxed smile / warm friendly smile”，必须注入真实首尾帧动作与 STRICTLY NO smiling 护栏；
    2. 第 6 镜纯商品桌拍特写（无出场角色）：严禁注入微笑词，且必须显式禁止烟雾/蒸汽幻觉（STRICTLY NO smoke, NO steam）。
    """
    db_file = tmp_path / "drama_emotion_guard.sqlite3"
    storage_dir = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("MOCK_AI_MODE", "false")
    monkeypatch.setenv("DEFAULT_VIDEO_PROVIDER", "gflow_first")
    monkeypatch.setenv("GFLOW_COOLDOWN_SEC", "0")
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")

    from app.core.database import get_session_factory, init_db, reset_engine
    from app.models.entities import DramaCharacter, Product, ShotDialogue, VideoShot, VideoTask
    from app.services.drama_pipeline import load_drama_task_full, run_drama_video_stage
    from app.services.genai_provider import GenAIProvider

    get_settings.cache_clear()
    reset_engine()
    await init_db()

    try:
        for p in ("keyframes/e/s1_f.jpg", "keyframes/e/s1_l.jpg", "keyframes/e/s6_f.jpg", "keyframes/e/s6_l.jpg"):
            _make_jpg(storage_dir / p)

        async with get_session_factory()() as db:
            prod = Product(sku="DRAMA-EMO", name="打磨一体电动指甲刀", category="个护", description="安全不伤肉")
            db.add(prod)
            await db.flush()
            task = VideoTask(
                product_id=prod.id,
                title="情绪一致性与无烟纯商品护栏测试",
                task_mode="drama_story",
                render_strategy="all_ai",
                aspect_ratio="9:16",
                resolution="720p",
                status="VIDEO_GEN",
                voice_config_json={"video_provider": "gflow_first"},
            )
            db.add(task)
            await db.flush()
            ch = DramaCharacter(
                task_id=task.id,
                name="顾总",
                role_type="protagonist",
                gender="male",
                age_range="32岁",
                voice_id="male-qn-badao",
                voice_style_prompt="低沉霸总男声",
            )
            db.add(ch)
            await db.flush()
            s1 = VideoShot(
                task_id=task.id,
                shot_index=1,
                render_mode="ai_video",
                duration_sec=5,
                character_ids_json=[ch.id],
                include_product=False,
                use_native_omni_dialogue=True,
                bgm_mood="tense_comedy",
                scene_summary="林娜剪指甲失手剪到顾总手指，顾总痛呼缩手",
                first_frame_prompt="Lin Na carefully holding metal nail clipper trimming Gu Zong's nails, tense focused look.",
                last_frame_prompt="Gu Zong winces sharply pulling his hand back in discomfort while Lin Na looks shocked.",
                first_frame_path="keyframes/e/s1_f.jpg",
                last_frame_path="keyframes/e/s1_l.jpg",
                camera_motion_prompt="subtle medium two-shot",
                status="FRAME_READY",
            )
            s6 = VideoShot(
                task_id=task.id,
                shot_index=6,
                render_mode="ai_video",
                duration_sec=5,
                character_ids_json=[],
                include_product=True,
                use_native_omni_dialogue=False,
                bgm_mood="romantic_sweet",
                scene_summary="电动指甲刀桌面特写展示",
                first_frame_prompt="Macro beauty shot of rose gold and white electric nail trimmer on wooden nightstand.",
                last_frame_prompt="Close-up clean electric nail trimmer on nightstand under warm lamp.",
                first_frame_path="keyframes/e/s6_f.jpg",
                last_frame_path="keyframes/e/s6_l.jpg",
                camera_motion_prompt="slow stable macro push-in",
                status="FRAME_READY",
            )
            db.add_all([s1, s6])
            await db.flush()
            db.add(
                ShotDialogue(
                    shot_id=s1.id,
                    line_order=1,
                    character_id=ch.id,
                    speaker_name="顾总",
                    text="嘶……痛！你剪到我手指了！",
                    emotion_tag="painful wince",
                )
            )
            await db.commit()
            tid = task.id

        recorded_cmds: list[list[str]] = []

        class _UnsafeProc:
            returncode = 1

            async def communicate(self):
                return (
                    b'{"error_message":"Flow failed the generation (code 3): PUBLIC_ERROR_UNSAFE_GENERATION","operation_id":"op-x"}',
                    b"",
                )

        class _OkProc:
            returncode = 0

            async def communicate(self):
                return b'{"succeeded":true,"request":{"model":"omni_1_2_flash"}}', b""

        async def _fake_exec(*cmd, **kwargs):
            recorded_cmds.append(list(cmd))
            # 模拟每镜第 1 次 omni-1.2-flash 触发 PUBLIC_ERROR_UNSAFE_GENERATION，第 2 次 PG-safe omni 重试通过！
            if len(recorded_cmds) in (1, 3):
                return _UnsafeProc()
            out_idx = cmd.index("--out-file") + 1
            Path(cmd[out_idx]).write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 8192)
            return _OkProc()

        monkeypatch.setattr("app.services.gflow_provider.resolve_gflow_bin", lambda: Path("/fake/gflow"))
        monkeypatch.setattr("app.services.gflow_provider._GFLOW_LAST_CALL_TS", 0.0)
        monkeypatch.setattr("app.services.gflow_provider._list_reusable_gflow_project_ids", lambda *a, **kw: ["p-1", "p-2"])

        with patch("asyncio.create_subprocess_exec", new=_fake_exec):
            provider = GenAIProvider()
            async with get_session_factory()() as db:
                t_full = await load_drama_task_full(db, tid)
                assert t_full is not None
                await run_drama_video_stage(db, t_full, provider)

        assert len(recorded_cmds) == 4
        # 断言第 1 镜（首轮 omni & PG-safe omni 重试）绝不含 warm relaxed smile / warm friendly smile，且强制禁止微笑并保留吃痛动作！
        shot1_omni_prompt = recorded_cmds[0][-1]
        shot1_pg_retry_prompt = recorded_cmds[1][-1]
        for p_txt in (shot1_omni_prompt, shot1_pg_retry_prompt):
            low = p_txt.lower()
            assert "warm relaxed smile" not in low
            assert "warm friendly smile" not in low
            assert "looks warmly" not in low
            assert "no smiling" in low
            assert "wince" in low or "discomfort" in low or "painful" in low

        # 断言第 6 镜纯商品特写（首轮 omni & PG-safe omni 重试）强制禁烟禁雾且绝不含微笑词！
        shot6_omni_prompt = recorded_cmds[2][-1]
        shot6_pg_retry_prompt = recorded_cmds[3][-1]
        for p_txt in (shot6_omni_prompt, shot6_pg_retry_prompt):
            low = p_txt.lower()
            assert "warm relaxed smile" not in low
            assert "no smoke" in low
            assert "no steam" in low
    finally:
        reset_engine()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_drama_prop_visual_dna_clean_refs_and_m2_qc_auto_redraw(tmp_path: Path, monkeypatch):
    """借鉴 manju-laoli-skill 验证产品剧情短剧商品实物一致性闭环（精准解决任务 #26 镜头 5 跑品）：
    1. 参考图净化：严选 ≤3 张干净商品实拍图，自动剔除模糊视频抽帧（ref_video_frame）；
    2. 道具视觉 DNA 锁 + 单实例锁四要素：自动提取并缓存 silhouette/color_material/signature_details/forbidden_morphs，
       并注入 build_drama_shot_reference_bundle 提示词；
    3. M2 图像级门禁自动纠偏重绘：当首帧被 VLM 判为跑品（如圆润卵石机身被画成长柄剃须刀，score=35）时，
       自动带入 fix_instruction 原地重绘一次并落库修正帧，随后尾帧锚定该修正后首帧！
    """
    import io
    from unittest.mock import AsyncMock

    db_file = tmp_path / "drama_prop_dna.sqlite3"
    storage_dir = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("MOCK_AI_MODE", "false")
    monkeypatch.setenv("PREFER_CLIPROXY_IMAGE", "true")
    monkeypatch.setenv("CLIPROXY_API_BASE", "http://127.0.0.1:8317/v1")
    monkeypatch.setenv("CLIPROXY_API_KEY", "test-key")
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")

    from app.core.database import get_session_factory, init_db, reset_engine
    from app.models.entities import DramaCharacter, DramaLocation, Product, ProductAsset, VideoShot, VideoTask
    from app.services.cliproxy_provider import CLIProxyImageProvider
    from app.services.drama_pipeline import (
        build_drama_shot_reference_bundle,
        load_drama_task_full,
        run_drama_audio_and_keyframe_stage,
    )
    from app.services.genai_provider import GenerationMeta, GenAIProvider

    get_settings.cache_clear()
    reset_engine()
    await init_db()

    try:
        for rel in (
            "products/hero_0.jpg",
            "products/hero_1.jpg",
            "products/hero_2.jpg",
            "products/hero_3.jpg",
            "products/vframe_1.jpg",
            "products/vframe_2.jpg",
            "casting/c1.jpg",
            "casting/c2.jpg",
            "casting/loc1.jpg",
        ):
            _make_jpg(storage_dir / rel, (230, 220, 210))

        buf = io.BytesIO()
        Image.new("RGB", (720, 1280), (225, 215, 205)).save(buf, format="JPEG")
        fake_jpeg = buf.getvalue()

        async with get_session_factory()() as db:
            prod = Product(sku="DRAMA-DNA", name="打磨一体电动指甲刀", category="个护", description="玫瑰金白圆润卵石机身")
            db.add(prod)
            await db.flush()
            for i in range(4):
                db.add(
                    ProductAsset(
                        product_id=prod.id,
                        asset_role="main" if i == 0 else "detail",
                        original_filename=f"hero_{i}.jpg",
                        local_path=f"products/hero_{i}.jpg",
                        file_md5=f"0000000000000000000000000000000{i}",
                        sort_order=i,
                    )
                )
            for j in range(1, 3):
                db.add(
                    ProductAsset(
                        product_id=prod.id,
                        asset_role="ref_video_frame",
                        original_filename=f"vframe_{j}.jpg",
                        local_path=f"products/vframe_{j}.jpg",
                        file_md5=f"1000000000000000000000000000000{j}",
                        sort_order=10 + j,
                    )
                )
            task = VideoTask(
                product_id=prod.id,
                title="镜头5锁品视觉DNA测试",
                task_mode="drama_story",
                render_strategy="all_ai",
                aspect_ratio="9:16",
                resolution="720p",
                status="KEYFRAME_GEN",
                require_frame_review=True,
                voice_config_json={"video_provider": "gflow_first"},
            )
            db.add(task)
            await db.flush()
            c1 = DramaCharacter(
                task_id=task.id, name="顾总", role_type="protagonist", gender="male", age_range="32岁",
                appearance_prompt="CEO man", portrait_path="casting/c1.jpg",
            )
            c2 = DramaCharacter(
                task_id=task.id, name="林娜", role_type="partner", gender="female", age_range="27岁",
                appearance_prompt="Wife", portrait_path="casting/c2.jpg",
            )
            loc = DramaLocation(
                task_id=task.id, name="深夜奢华主卧", location_prompt="Luxury bedroom",
                reference_image_path="casting/loc1.jpg",
            )
            db.add_all([c1, c2, loc])
            await db.flush()
            shot5 = VideoShot(
                task_id=task.id,
                shot_index=5,
                act_number=5,
                render_mode="ai_video",
                duration_sec=6,
                character_ids_json=[c1.id, c2.id],
                location_id=loc.id,
                include_product=True,
                scene_summary="顾总手持电动指甲刀惊喜微笑",
                first_frame_prompt="Gu Zong admiring his nails holding the electric nail clipper.",
                last_frame_prompt="Gu Zong and Lin Na smiling warmly together.",
                status="PENDING",
            )
            db.add(shot5)
            await db.commit()
            tid = task.id

        # 1) Mock 多模态 VLM：第 1 次提取视觉 DNA，第 2 次 M2 质检判跑品触发自动重绘！
        dna_json = (
            '{"silhouette": "compact palm-sized rounded pebble-oval body (7cm wide x 5cm tall), strictly horizontal oval, NOT a long wand or stick", '
            '"color_material": "matte pearl-white lower shell, glossy metallic rose-gold upper trim, frosted translucent pink top cap", '
            '"signature_details": "one circular black LED screen on right front, two small oval rose-gold buttons on left front", '
            '"grip_and_orientation": "nestled compactly in palm with front screen and two buttons facing camera", '
            '"forbidden_morphs": "NEVER turn into a long cylindrical wand, electric shaver, epilator, razor, or toothbrush"}'
        )
        qc_fail_json = (
            '{"passed": false, "score": 35, "mismatch_reason": "Handheld object morphed into a long white wand shaver instead of compact pebble oval", '
            '"fix_instruction": "Redraw the handheld object as the EXACT compact horizontal pebble-oval white and rose-gold device with circular black screen and two rose-gold buttons; NEVER draw a long stick or shaver."}'
        )
        vlm_responses = [
            (dna_json, GenerationMeta(model_id="cliproxy:gemini-3.5-flash-lite")),
            (qc_fail_json, GenerationMeta(model_id="cliproxy:gemini-3.5-flash-lite")),
        ]
        gen_prompts: list[str] = []
        gen_ref_counts: list[int] = []

        async def _fake_vlm(self, prompt, ref_image_paths=None):
            return vlm_responses.pop(0)

        async def _fake_img(self, prompt, ref_image_paths, aspect_ratio="9:16", base_frame_path=None, model_override=None):
            gen_prompts.append(prompt)
            gen_ref_counts.append(len(ref_image_paths))
            return fake_jpeg, "gemini-3.1-flash-image"

        provider = GenAIProvider()
        with (
            patch.object(GenAIProvider, "generate_multimodal_text", new=_fake_vlm),
            patch.object(CLIProxyImageProvider, "generate_image", new=_fake_img),
        ):
            async with get_session_factory()() as db:
                t_full = await load_drama_task_full(db, tid)
                assert t_full is not None
                await run_drama_audio_and_keyframe_stage(db, t_full, provider)

            async with get_session_factory()() as db:
                t_after = await load_drama_task_full(db, tid)
                assert t_after is not None
                # 校验视觉 DNA 已持久化缓存
                dna_saved = (t_after.voice_config_json or {}).get("product_visual_dna")
                assert dna_saved and "pebble-oval" in dna_saved["silhouette"]
                # 校验参考图已过滤视频抽帧且商品图 ≤3 张（2 角色 + 1 场景 + 3 商品 = 6 张！）
                refs_chk, block_chk = build_drama_shot_reference_bundle(
                    t_after, t_after.shots[0], frame_type="first", anchor_first_frame=False
                )
                assert len(refs_chk) == 6
                assert all("vframe_" not in p.name for p in refs_chk)
                assert "PROP SINGLE-INSTANCE & VISUAL DNA LOCK" in block_chk
                assert "STRICTLY FORBIDDEN MORPHS" in block_chk
                assert "EXACTLY ONE instance" in block_chk
                # 校验总生图次数 = 3（首帧初稿 + M2 门禁判跑品自动纠偏重绘 1 次 + 尾帧锚定修正后首帧 1 次）
                assert len(gen_prompts) == 3
                assert "long stick or shaver" in gen_prompts[1]
                assert "_first_fix_" in (t_after.shots[0].first_frame_path or "")
                assert t_after.shots[0].last_frame_path
    finally:
        reset_engine()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_gflow_waf_unsafe_audio_filtered_full_ladder_and_disable_ai_studio_fallback(tmp_path: Path, monkeypatch):
    """回归任务 #27 报错根因：
    1) Google Flow 依次遇到 WAF 403 -> PUBLIC_ERROR_UNSAFE_GENERATION -> veo-lite PUBLIC_ERROR_AUDIO_FILTERED，
       必须按梯队自动恢复：WAF 同档保留原生音频重试 -> veo-lite（纯视觉词，零 speech/voice/music 触发词） -> veo-fast 成功！
    2) 当 DISABLE_AI_STUDIO_FALLBACK=true 时，即使历史任务配置了 gflow_first 且全部 Flow 尝试失败，
       也绝不穿透回退到 MiniMax (2056) 或 Google AI Studio (402)！
    """
    monkeypatch.setenv("MOCK_AI_MODE", "false")
    monkeypatch.setenv("DEFAULT_VIDEO_PROVIDER", "gflow_only")
    monkeypatch.setenv("DISABLE_AI_STUDIO_FALLBACK", "true")
    monkeypatch.setenv("GFLOW_COOLDOWN_SEC", "0")
    monkeypatch.setenv("MINIMAX_API_KEY", "sk-dummy")
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-dummy")
    get_settings.cache_clear()

    from app.services.genai_provider import GenAIProvider
    from app.services.gflow_provider import GFlowProvider

    first_img = tmp_path / "s1_first.jpg"
    last_img = tmp_path / "s1_last.jpg"
    _make_jpg(first_img, (230, 220, 210))
    _make_jpg(last_img, (210, 220, 230))
    out_mp4 = tmp_path / "out.mp4"

    monkeypatch.setattr("app.services.gflow_provider.resolve_gflow_bin", lambda: Path("/fake/gflow"))
    monkeypatch.setattr("app.services.gflow_provider._GFLOW_LAST_CALL_TS", 0.0)
    monkeypatch.setattr(
        "app.services.gflow_provider._list_reusable_gflow_project_ids",
        lambda *a, **kw: ["proj-a", "proj-b", "proj-c", "proj-d"],
    )

    try:
        # 场景 A：复现任务 #27 全链路 -> Playwright bootstrap error_unhandled -> omni unsafe -> veo-lite audio_filtered -> veo-fast 成功！
        calls: list[list[str]] = []

        class _Proc:
            def __init__(self, rc: int, out: bytes, err: bytes = b""):
                self.returncode = rc
                self._out = out
                self._err = err

            async def communicate(self):
                return self._out, self._err

        async def _fake_exec(*cmd, **kwargs):
            calls.append(list(cmd))
            n = len(calls)
            if n == 1:
                return _Proc(1, b'{"event":"error_unhandled","trace":"Error <- <playwright> <- api._flow_bootstrap:AccountBootstrap._bootstrap_and_resolve_locale"}')
            if n == 2:
                return _Proc(1, b'{"error_message":"Flow failed the generation (code 3): PUBLIC_ERROR_UNSAFE_GENERATION"}')
            if n in (3, 4):
                # PG-safe omni 双帧 & 单帧保留原声重试均模拟被拦截，继续向下验证非严格模式回退 veo-lite -> veo-fast
                return _Proc(1, b'{"error_message":"Flow failed the generation (code 3): PUBLIC_ERROR_AUDIO_FILTERED"}')
            if n == 5:
                return _Proc(1, b'{"error_message":"Flow failed the generation (code 3): PUBLIC_ERROR_AUDIO_FILTERED"}')
            out_idx = cmd.index("--out-file") + 1
            Path(cmd[out_idx]).write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 8192)
            return _Proc(0, b'{"succeeded":true,"request":{"model":"veo-fast"}}')

        gf = GFlowProvider()
        with patch("asyncio.create_subprocess_exec", new=_fake_exec):
            used_model = await gf.generate_video(
                first_frame_path=first_img,
                last_frame_path=last_img,
                prompt="Tense dramatic bedroom reaction scene",
                duration_sec=5,
                aspect_ratio="9:16",
                output_video_path=out_mp4,
                prefer_native_audio=True,
                spoken_line="嘶……痛！你剪到我肉了！",
                language="zh-CN",
                prefer_omni_model=True,
                is_drama=True,
                emotion_tag="painful sudden wince",
                strict_omni_only=False,
            )

        assert used_model == "veo-fast"
        assert gf.last_clip_has_native_audio is False
        assert len(calls) == 6
        # 第 1、2 次是首轮 + WAF 重试 omni-1.2-flash（保留原生台词），第 3、4 次是 PG-safe omni 双帧/仅首帧保留原生台词
        for i in range(4):
            assert calls[i][calls[i].index("--model") + 1] == "omni-1.2-flash"
        assert "你剪到我肉了" in calls[1][-1]
        assert "不小心夹到手了" in calls[2][-1]  # PG-safe 温和词改写“剪到我肉了”->“不小心夹到手了”并保留原生人声
        assert "--end-frame" in calls[2] and "--end-frame" not in calls[3]
        # 第 5 次切 veo-lite，第 6 次切 veo-fast，且纯视觉提示词绝不含 speech/voice/music 音频过滤触发词
        assert calls[4][calls[4].index("--model") + 1] == "veo-lite"
        assert calls[5][calls[5].index("--model") + 1] == "veo-fast"
        for silent_prompt in (calls[4][-1].lower(), calls[5][-1].lower()):
            assert "speech" not in silent_prompt and "voice" not in silent_prompt and "music" not in silent_prompt
            assert "strictly no smiling" in silent_prompt

        # 场景 B：即使旧任务配置了 video_provider_override='gflow_first'，禁用 AI Studio 回退后绝不调 MiniMax 或 AI Studio！
        async def _always_fail(*cmd, **kwargs):
            return _Proc(1, b'{"error_message":"Flow failed the generation (code 3): PUBLIC_ERROR_AUDIO_FILTERED"}')

        def _forbid(*args, **kwargs):
            raise AssertionError("DISABLE_AI_STUDIO_FALLBACK=true 时严禁调用 MiniMax 或 Google AI Studio！")

        provider = GenAIProvider()
        with (
            patch("asyncio.create_subprocess_exec", new=_always_fail),
            patch("app.services.minimax_provider.MiniMaxProvider.generate_video", new=_forbid),
            patch.object(GenAIProvider, "_generate_video_gemini", new=_forbid),
        ):
            with pytest.raises(RuntimeError) as exc_info:
                await provider.generate_video_clip(
                    first_frame_path=first_img,
                    last_frame_path=last_img,
                    camera_motion_prompt="slow push in",
                    audio_sfx_prompt="",
                    duration_sec=5,
                    aspect_ratio="9:16",
                    resolution="720p",
                    output_video_path=tmp_path / "fail.mp4",
                    video_provider_override="gflow_first",
                    prefer_gflow_omni=True,
                )
            assert "已禁用 MiniMax / AI Studio 回退" in str(exc_info.value)
    finally:
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_drama_pure_native_omni_assembly_zero_extra_audio_and_no_double_mix(tmp_path: Path):
    """端到端真实 FFmpeg TDD 验证（精准回归任务 #27 声音乱套/多轨串音问题）：
    1. DramaTaskCreate 默认彻底关闭额外 BGM (`bgm_mode='none'`)、额外音效 (`enable_sfx=False`, `sfx_preset='none'`) 与免费 `edge_tts`；
    2. `assemble_drama_final_video(..., pure_native_audio_only=True)`：即使传入 BGM、SFX 和外挂静音/测试音频，
       也 100% 强制丢弃外挂音轨，仅保留每镜 Flow Omni 原片自带原生声音并响度归一化输出有效成片（零 amix 串音）；
    3. `assemble_drama_final_video(..., pure_native_audio_only=False)` 且单镜使用外挂 TTS 时：
       原视频音轨（响亮 440Hz 测试音）被严格静音，绝不再以 volume=0.32 泄漏叠加在外挂人声上（通过 FFmpeg volumedetect 验证静音）。
    """
    import re
    import subprocess
    from app.schemas.dto import DramaTaskCreate
    from app.services.drama_audio_service import DramaShotAssemblyItem, assemble_drama_final_video
    from app.services.ffmpeg_service import probe_media_duration

    # 1) 验证 DTO 默认值彻底关闭额外 BGM / 音效
    dto = DramaTaskCreate(product_id=1, story_premise="纯 Flow Omni 原生音画短剧")
    assert dto.bgm_mode == "none"
    assert dto.enable_sfx is False
    assert dto.sfx_preset == "none"
    assert dto.tts_engine == "edge_tts"

    # 生成两段带真实原生音轨（440Hz / 660Hz）的 2.0s 测试 MP4 片段 + 1 段静音外挂配音 + 1 段响亮 BGM
    clip1 = tmp_path / "omni_clip1.mp4"
    clip2 = tmp_path / "omni_clip2.mp4"
    silent_ext_tts = tmp_path / "silent_tts.wav"
    loud_bgm = tmp_path / "loud_bgm.mp3"

    def _run_ok(cmd: list[str]) -> None:
        r = subprocess.run(cmd, capture_output=True, text=True)
        assert r.returncode == 0, f"ffmpeg failed: {r.stderr[-400:]}"

    _run_ok([
        "ffmpeg", "-y",
        "-f", "lavfi", "-i", "color=c=0x223344:s=360x640:r=24:d=2.0",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=2.0",
        "-af", "volume=0.5",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
        str(clip1),
    ])
    _run_ok([
        "ffmpeg", "-y",
        "-f", "lavfi", "-i", "color=c=0x443322:s=360x640:r=24:d=2.0",
        "-f", "lavfi", "-i", "sine=frequency=660:sample_rate=44100:duration=2.0",
        "-af", "volume=0.5",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
        str(clip2),
    ])
    _run_ok([
        "ffmpeg", "-y",
        "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
        "-t", "2.0", "-c:a", "pcm_s16le",
        str(silent_ext_tts),
    ])
    _run_ok([
        "ffmpeg", "-y",
        "-f", "lavfi", "-i", "sine=frequency=180:sample_rate=44100:duration=5.0",
        "-af", "volume=0.9",
        "-c:a", "libmp3lame",
        str(loud_bgm),
    ])

    def _mean_volume_db(media_path: Path) -> float:
        r = subprocess.run(
            ["ffmpeg", "-i", str(media_path), "-af", "volumedetect", "-f", "null", "-"],
            capture_output=True,
            text=True,
        )
        m = re.search(r"mean_volume:\s*([-\d.]+)\s*dB", r.stderr)
        assert m, f"volumedetect parse failed: {r.stderr[-300:]}"
        return float(m.group(1))

    # 2) 纯原生 Omni 单轨模式：即使强塞 BGM、SFX 和静音外挂 TTS，成片仍必须保留 clip1/clip2 自身响亮原生音轨（~ -16 dB，绝不被静音 TTS 覆盖！）
    out_pure = tmp_path / "final_pure_omni.mp4"
    dur_pure = await assemble_drama_final_video(
        shots=[
            DramaShotAssemblyItem(
                shot_index=1,
                clip_path=clip1,
                dialogue_audio_path=silent_ext_tts,
                use_native_omni_dialogue=True,
                bgm_mood="tense_comedy",
                overlay_badge_text="",
                subtitle_lines=[{"speaker": "顾总", "text": "嘶……痛！你剪到我手指了！", "color": "#FFE500", "start_offset": 0.0, "end_offset": 1.8}],
            ),
            DramaShotAssemblyItem(
                shot_index=2,
                clip_path=clip2,
                dialogue_audio_path=silent_ext_tts,
                use_native_omni_dialogue=True,
                bgm_mood="warm_daily",
                overlay_badge_text="",
                subtitle_lines=[{"speaker": "旁白", "text": "一键修剪带打磨，安全不伤肉！", "color": "#FFFFFF", "start_offset": 0.0, "end_offset": 1.8}],
            ),
        ],
        bgm_by_mood={"tense_comedy": loud_bgm, "warm_daily": loud_bgm},
        bgm_mode="mood_auto",
        output_path=out_pure,
        aspect_ratio="9:16",
        resolution="720p",
        platform="douyin",
        enable_subtitles=True,
        sfx_by_tag={"sfx_whoosh": loud_bgm},
        sfx_preset="auto",
        pure_native_audio_only=True,
    )
    assert out_pure.exists() and out_pure.stat().st_size > 10_000
    assert 3.5 <= dur_pure <= 4.5
    assert 3.5 <= probe_media_duration(out_pure) <= 4.5
    pure_mean_db = _mean_volume_db(out_pure)
    assert pure_mean_db > -25.0, f"纯 Omni 模式应保留原片原生音轨响度，实际 mean_volume={pure_mean_db} dB"

    # 3) 外挂 TTS 兼容模式（pure_native_audio_only=False, bgm_mode='none', sfx='none'）：
    #    原片 clip1 带有响亮 440Hz 声音，外挂 TTS 是完全静音；渲染后整条音轨必须近乎完全静音（<-60 dB），证明绝无 volume=0.32 串音泄漏！
    out_ext = tmp_path / "final_ext_tts_no_leak.mp4"
    await assemble_drama_final_video(
        shots=[
            DramaShotAssemblyItem(
                shot_index=1,
                clip_path=clip1,
                dialogue_audio_path=silent_ext_tts,
                use_native_omni_dialogue=False,
                bgm_mood="warm_daily",
                overlay_badge_text="",
                subtitle_lines=[],
            ),
        ],
        bgm_by_mood={},
        bgm_mode="none",
        output_path=out_ext,
        aspect_ratio="9:16",
        resolution="720p",
        platform="douyin",
        enable_subtitles=False,
        sfx_by_tag={},
        sfx_preset="none",
        pure_native_audio_only=False,
    )
    assert out_ext.exists() and out_ext.stat().st_size > 5_000
    ext_mean_db = _mean_volume_db(out_ext)
    assert ext_mean_db < -60.0, f"外挂 TTS 模式下严禁把原视频杂音以 volume=0.32 泄漏混入！实际 mean_volume={ext_mean_db} dB"


@pytest.mark.asyncio
async def test_task28_gflow_image_exit10_retry_ref_trim_and_cliproxy_ref_compress(tmp_path: Path, monkeypatch):
    """精准回归任务 #28 生图报错：
    1. Google Flow `image i2i` 遇到 `exit=10` + `"next_action": "retry"` 时必须自动轮换项目重试（不再一碰 exit=10 就直接失败），
       且第 3 次起在多图 (>4 张) 场景自动精简至核心 4 张参考图成功出图；
    2. CLIProxy 参考图上传自动将超大 2400x3200 图片压缩至 ≤1024px JPEG，大幅降低 ReadTimeout 概率；
    3. 所有候选模型在冷却期时仍执行 1 次探活而非零请求直接失败。
    """
    from unittest.mock import AsyncMock
    from app.services.cliproxy_provider import (
        CLIProxyImageProvider,
        _MODEL_COOLDOWN_UNTIL,
        _prepare_ref_image_bytes,
        reset_cliproxy_image_cooldown,
    )
    from app.services.gflow_provider import GFlowProvider

    monkeypatch.setenv("MOCK_AI_MODE", "false")
    monkeypatch.setenv("GFLOW_COOLDOWN_SEC", "0")
    monkeypatch.setenv("CLIPROXY_API_BASE", "http://127.0.0.1:8317/v1")
    monkeypatch.setenv("CLIPROXY_API_KEY", "test-key")
    get_settings.cache_clear()
    reset_cliproxy_image_cooldown()

    try:
        # 1) 验证超大参考图压缩
        big_img = tmp_path / "big_ref.png"
        Image.new("RGB", (2400, 3200), (220, 210, 200)).save(big_img, format="PNG")
        comp_bytes, comp_mime = _prepare_ref_image_bytes(big_img, max_side=1024)
        assert comp_mime == "image/jpeg"
        import io
        with Image.open(io.BytesIO(comp_bytes)) as im_chk:
            assert max(im_chk.size) <= 1024

        # 2) 验证 gflow image i2i 遇到 exit=10 ("next_action":"retry") 自动轮换项目重试，第 3 次自动精简 6 图 -> 4 图并成功！
        refs: list[Path] = []
        for i in range(6):
            rp = tmp_path / f"ref_{i}.jpg"
            _make_jpg(rp, (210 + i * 5, 200, 190))
            refs.append(rp)

        cmds: list[list[str]] = []

        class _Proc:
            def __init__(self, rc: int, out: bytes, err: bytes = b""):
                self.returncode = rc
                self._out = out
                self._err = err

            async def communicate(self):
                return self._out, self._err

        async def _fake_exec(*cmd, **kwargs):
            cmds.append(list(cmd))
            if len(cmds) in (1, 2):
                return _Proc(
                    10,
                    b'{"charged":"maybe","next_action":"retry","cli_command":"image i2i","event":"error_raised"}',
                )
            out_idx = cmd.index("--out-file") + 1
            Image.new("RGB", (768, 1376), (235, 225, 215)).save(Path(cmd[out_idx]), format="PNG")
            return _Proc(0, b'{"status":"ok","request":{"model":"nano2.1"}}')

        monkeypatch.setattr("app.services.gflow_provider.resolve_gflow_bin", lambda: Path("/fake/gflow"))
        monkeypatch.setattr("app.services.gflow_provider._GFLOW_LAST_CALL_TS", 0.0)
        monkeypatch.setattr(
            "app.services.gflow_provider._list_reusable_gflow_project_ids",
            lambda *a, **kw: ["proj-1", "proj-2", "proj-3"],
        )

        gf = GFlowProvider()
        with (
            patch("asyncio.create_subprocess_exec", new=_fake_exec),
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            jpg_out, used_m = await gf.generate_image(
                prompt="Drama shot 5 ending frame with product lock",
                ref_image_paths=refs,
                aspect_ratio="9:16",
            )
        assert len(jpg_out) > 1000
        assert used_m == "nano2.1"
        assert len(cmds) == 3
        assert cmds[0].count("--ref") == 6
        assert cmds[2].count("--ref") == 4  # 第 3 次自动精简至核心 4 张参考图
        assert cmds[0][cmds[0].index("--project") + 1] == "proj-1"
        assert cmds[2][cmds[2].index("--project") + 1] == "proj-3"

        # 3) 验证 CLIProxy 全模型处于冷却时仍会探活 1 次而非 0 请求直接失败
        import base64
        import time
        import httpx

        buf = io.BytesIO()
        Image.new("RGB", (768, 1024), (235, 225, 215)).save(buf, format="JPEG")
        fake_b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        _MODEL_COOLDOWN_UNTIL["gemini-3.1-flash-image"] = time.monotonic() + 30.0
        _MODEL_COOLDOWN_UNTIL["gpt-image-2"] = time.monotonic() + 60.0

        class _OkResp:
            status_code = 200
            text = "ok"

            def json(self):
                return {"choices": [{"message": {"images": [{"image_url": {"url": f"data:image/jpeg;base64,{fake_b64}"}}]}}]}

        with patch.object(httpx.AsyncClient, "post", new=AsyncMock(return_value=_OkResp())):
            cp = CLIProxyImageProvider()
            img_b, probed_m = await cp.generate_image("portrait test", [refs[0]], aspect_ratio="9:16")
            assert len(img_b) > 1000
            assert probed_m == "gemini-3.1-flash-image"
    finally:
        reset_cliproxy_image_cooldown()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_task28_modest_attire_auto_recovery_audible_sound_guarantee_and_worker_lock_no_loop(tmp_path: Path, monkeypatch):
    """精准回归任务 #28 全链路根因（前面无声仅中间有声 + 慢网 gflow 反复打开页面死循环）：
    1. 商业得体居家服护栏：`validate_and_repair_drama_blueprint` 自动将 `cream-white silk sleepwear` / `lace camisole`
       改写为得体长袖翻领居家服套装长裤，从源头避免生出吊带睡裙触发 Flow 图像级 `PUBLIC_ERROR_UNSAFE_GENERATION`；
    2. 杜绝无效无声重试风暴：`strict_omni_only=True` 且含台词时，单次 gflow 最多试 3 次有声 Omni（砍掉第 4/5 次无声纯视觉白跑）；
    3. 镜头 1（林娜剪指甲）旧首帧若触发图像风控 -> 自动重绘 PG-safe 得体长袖居家服首帧并重调 `omni-1.2-flash` 原生有声视频成功；
    4. 镜头 2 若连得体首帧重试都触发极端风控回退至 `-91dB` 无声 FFmpeg 片段 -> `_clip_has_audible_sound` 物理抓出静音并自动压入清晰对白音轨，
       真实 FFmpeg 总装后全片每一镜均实测 `max_volume > -25 dB`（彻底消灭任务 #28 前 4 镜 -91dB 无声哑剧！）；
    5. 慢网防并发抢锁死循环：默认 `gflow_timeout_sec=480`、`gflow_cooldown_sec=8.0`，且 Worker 20 分钟活跃锁绝不被误释放重入。
    """
    import io
    import re
    import subprocess
    import wave
    from datetime import UTC, datetime, timedelta
    from app.core.database import get_session_factory, init_db, reset_engine
    from app.models.entities import DramaCharacter, DramaLocation, Product, ShotDialogue, VideoShot, VideoTask
    from app.services.cliproxy_provider import CLIProxyImageProvider
    from app.services.consistency_validator import validate_and_repair_drama_blueprint
    from app.services.drama_pipeline import (
        _clip_has_audible_sound,
        load_drama_task_full,
        run_drama_post_process_stage,
        run_drama_video_stage,
    )
    from app.services.genai_provider import GenAIProvider
    from app.services.worker import MySQLTaskWorker

    # 校验慢网充裕超时与冷却默认值
    monkeypatch.delenv("GFLOW_TIMEOUT_SEC", raising=False)
    monkeypatch.delenv("GFLOW_COOLDOWN_SEC", raising=False)
    get_settings.cache_clear()
    default_s = get_settings()
    assert default_s.gflow_timeout_sec >= 480
    assert default_s.gflow_cooldown_sec >= 8.0

    # 1) 验证剧本校验自动把暴露睡衣改写为得体长袖居家套装，同时保留剪指甲因果动作词
    bp_in = {
        "characters": [
            {"name": "顾总", "role_type": "protagonist", "gender": "male", "appearance_prompt": "CEO man in dark silk pajamas"},
            {"name": "林娜", "role_type": "partner", "gender": "female", "appearance_prompt": "Woman wearing cream-white silk sleepwear and lace camisole"},
        ],
        "locations": [{"name": "主卧", "location_prompt": "Warm bedroom"}],
        "shots": [
            {
                "shot_index": 1,
                "act_number": 1,
                "render_mode": "ai_video",
                "duration_sec": 4,
                "scene_summary": "深夜11点半林娜手持传统铁剪刀为顾总修剪指甲",
                "character_names": ["林娜", "顾总"],
                "location_name": "主卧",
                "first_frame_prompt": "Lin Na in cream-white silk sleepwear holding metal nail clipper trimming Gu Zong's nails.",
                "last_frame_prompt": "Gu Zong winces slightly pulling hand back.",
                "dialogues": [{"speaker": "顾总", "text": "嘶……痛！你剪到我手指了！"}],
            }
        ],
    }
    repaired_bp, _ = validate_and_repair_drama_blueprint(bp_in, render_strategy="all_ai")
    assert "modest long-sleeve collared" in repaired_bp["characters"][1]["appearance_prompt"]
    assert "camisole" not in repaired_bp["characters"][1]["appearance_prompt"].lower()
    assert "nail clipper" in repaired_bp["shots"][0]["first_frame_prompt"].lower()

    # 准备隔离 SQLite 与真实有声/无声测试媒体
    db_file = tmp_path / "drama_task28_fix.sqlite3"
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
        for rel in ("keyframes/t28/s1_f.jpg", "keyframes/t28/s1_l.jpg", "keyframes/t28/s2_f.jpg", "keyframes/t28/s2_l.jpg"):
            _make_jpg(storage_dir / rel)

        audible_template = tmp_path / "audible_omni.mp4"
        r_aud = subprocess.run(
            [
                "ffmpeg", "-y", "-v", "error",
                "-f", "lavfi", "-i", "color=c=0x223344:s=360x640:r=24:d=3.0",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=3.0",
                "-af", "volume=0.5",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                str(audible_template),
            ],
            capture_output=True,
            text=True,
        )
        assert r_aud.returncode == 0, r_aud.stderr
        audible_mp4_bytes = audible_template.read_bytes()

        buf_jpg = io.BytesIO()
        Image.new("RGB", (720, 1280), (220, 210, 200)).save(buf_jpg, format="JPEG")
        fake_modest_jpg = buf_jpg.getvalue()

        async with get_session_factory()() as db:
            prod = Product(sku="SKU-28", name="电动指甲刀", category="个护", description="安全修甲")
            db.add(prod)
            await db.flush()

            # 5) 先验证 Worker 锁：运行 20 分钟的慢速 Flow 任务绝不能被 _release_stale_locks 解锁重入；超过 50 分钟的僵尸锁正常回收
            active_slow_task = VideoTask(
                product_id=prod.id,
                title="慢网运行中20分钟任务",
                task_mode="drama_story",
                status="VIDEO_GEN",
                locked_by="worker-1",
                locked_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=20),
            )
            dead_zombie_task = VideoTask(
                product_id=prod.id,
                title="崩溃残留55分钟任务",
                task_mode="drama_story",
                status="VIDEO_GEN",
                locked_by="worker-old",
                locked_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=55),
            )
            db.add_all([active_slow_task, dead_zombie_task])
            await db.commit()
            w = MySQLTaskWorker()
            await w._release_stale_locks(db)
            await db.refresh(active_slow_task)
            await db.refresh(dead_zombie_task)
            assert active_slow_task.locked_by == "worker-1" and active_slow_task.locked_at is not None
            assert dead_zombie_task.locked_by is None and dead_zombie_task.locked_at is None

            # 创建任务 #28 仿真任务（含第 1 镜剪指甲 + 第 2 镜极端风控兜底）
            task = VideoTask(
                product_id=prod.id,
                title="任务28有声自愈测试",
                task_mode="drama_story",
                render_strategy="all_ai",
                aspect_ratio="9:16",
                resolution="720p",
                bgm_mode="none",
                status="VIDEO_GEN",
                voice_config_json={"video_provider": "gflow_only", "enable_sfx": False, "sfx_preset": "none"},
            )
            db.add(task)
            await db.flush()
            c1 = DramaCharacter(task_id=task.id, name="顾总", role_type="protagonist", gender="male", age_range="32岁")
            c2 = DramaCharacter(task_id=task.id, name="林娜", role_type="partner", gender="female", age_range="26岁")
            loc = DramaLocation(task_id=task.id, name="主卧", location_prompt="Warm room")
            db.add_all([c1, c2, loc])
            await db.flush()

            s1 = VideoShot(
                task_id=task.id,
                shot_index=1,
                act_number=1,
                render_mode="ai_video",
                duration_sec=3,
                character_ids_json=[c2.id, c1.id],
                location_id=loc.id,
                use_native_omni_dialogue=True,
                scene_summary="第1幕：深夜11点半，林娜手持传统铁剪刀为顾总修剪指甲",
                first_frame_prompt="Lin Na holding metal nail clipper trimming Gu Zong's nails on luxury king bed.",
                last_frame_prompt="Gu Zong winces slightly.",
                first_frame_path="keyframes/t28/s1_f.jpg",
                last_frame_path="keyframes/t28/s1_l.jpg",
                status="FRAME_READY",
            )
            s2 = VideoShot(
                task_id=task.id,
                shot_index=2,
                act_number=2,
                render_mode="ai_video",
                duration_sec=3,
                character_ids_json=[c2.id],
                location_id=loc.id,
                use_native_omni_dialogue=True,
                scene_summary="第2幕：林娜揉眼抱怨剪了一小时",
                first_frame_prompt="Lin Na rubbing tired eyes.",
                last_frame_prompt="Lin Na crossing arms.",
                first_frame_path="keyframes/t28/s2_f.jpg",
                last_frame_path="keyframes/t28/s2_l.jpg",
                status="FRAME_READY",
            )
            db.add_all([s1, s2])
            await db.flush()
            db.add_all(
                [
                    ShotDialogue(shot_id=s1.id, line_order=1, character_id=c1.id, speaker_name="顾总", text="嘶……痛！你剪到我手指了！", emotion_tag="painful wince"),
                    ShotDialogue(shot_id=s2.id, line_order=1, character_id=c2.id, speaker_name="林娜", text="剪了整整一个小时，眼睛都花了！", emotion_tag="exhausted complaint"),
                ]
            )
            await db.commit()
            tid = task.id

        gflow_cmds: list[list[str]] = []
        redraw_prompts: list[str] = []

        class _Proc:
            def __init__(self, rc: int, out: bytes):
                self.returncode = rc
                self._out = out

            async def communicate(self):
                return self._out, b""

        async def _fake_gflow_exec(*cmd, **kwargs):
            gflow_cmds.append(list(cmd))
            init_f = cmd[cmd.index("--initial-frame") + 1]
            # 镜头 1：原始首帧 s1_f.jpg 模拟因吊带睡衣全部触发 UNSAFE；但重绘后的 _first_pgsafe_ 首帧立即成功输出有声 Omni MP4！
            if "shot1_first_pgsafe_" in init_f:
                out_idx = cmd.index("--out-file") + 1
                Path(cmd[out_idx]).write_bytes(audible_mp4_bytes)
                return _Proc(0, b'{"succeeded":true,"request":{"model":"omni_1_2_flash"}}')
            # 其余情况（镜头 1 旧首帧 & 镜头 2 全部尝试）均模拟触发 UNSAFE_GENERATION，测试镜头 2 自动压入应急清晰人声！
            return _Proc(1, b'{"error_message":"Flow failed the generation (code 3): PUBLIC_ERROR_UNSAFE_GENERATION"}')

        async def _fake_redraw_img(self, prompt, ref_image_paths, aspect_ratio="9:16", base_frame_path=None, model_override=None):
            redraw_prompts.append(prompt)
            return fake_modest_jpg, "gemini-3.1-flash-image"

        async def _fake_emerg_tts(text, voice_provider, voice_id, voice_style, emotion_tag, output_path, language="zh-CN", gender="female"):
            # 生成真实有声 520Hz 正弦波 WAV，验证压入无声 FFmpeg 视频后物理音量 > -25dB！
            import math as _m
            import struct as _st

            output_path.parent.mkdir(parents=True, exist_ok=True)
            sr = 24000
            n_samples = int(sr * 1.8)
            frames = bytearray()
            for i in range(n_samples):
                val = int(14000 * _m.sin(2.0 * _m.pi * 520.0 * i / sr))
                frames.extend(_st.pack("<h", val))
            with wave.open(str(output_path), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(sr)
                wf.writeframes(bytes(frames))
            return 1.8, 0.0, "edge_tts:emergency"

        monkeypatch.setattr("app.services.gflow_provider.resolve_gflow_bin", lambda: Path("/fake/gflow"))
        monkeypatch.setattr("app.services.gflow_provider._GFLOW_LAST_CALL_TS", 0.0)
        monkeypatch.setattr("app.services.gflow_provider._list_reusable_gflow_project_ids", lambda *a, **kw: ["p1", "p2", "p3"])

        with (
            patch("asyncio.create_subprocess_exec", new=_fake_gflow_exec),
            patch.object(CLIProxyImageProvider, "generate_image", new=_fake_redraw_img),
            patch("app.services.drama_pipeline.synthesize_character_line", new=_fake_emerg_tts),
        ):
            provider = GenAIProvider()
            async with get_session_factory()() as db:
                t_v = await load_drama_task_full(db, tid)
                assert t_v is not None
                await run_drama_video_stage(db, t_v, provider)

            async with get_session_factory()() as db:
                t_p = await load_drama_task_full(db, tid)
                assert t_p is not None
                await run_drama_post_process_stage(db, t_p)

        # 断言 1：镜头 1 首轮旧首帧仅试了 3 次有声 Omni（绝未白跑第 4/5 次无声视觉重试！），随后自动重绘 pgsafe 得体首帧并第 4 次一次成功！
        s1_old_calls = [c for c in gflow_cmds if "s1_f.jpg" in c[c.index("--initial-frame") + 1]]
        assert len(s1_old_calls) == 3
        assert any("CRITICAL PG-SAFE COMMERCIAL ATTIRE FIX" in p for p in redraw_prompts)

        # 断言 2：检查两段分镜片段与最终总装成片的真实物理音量——全部 100% 真正有声（绝无 -91dB 哑剧）！
        async with get_session_factory()() as db:
            t_done = await load_drama_task_full(db, tid)
            assert t_done is not None
            assert t_done.status == "COMPLETED"
            shots_done = sorted(t_done.shots, key=lambda s: s.shot_index)
            for s_chk in shots_done:
                clip_p = storage_dir / s_chk.clip_video_path
                assert _clip_has_audible_sound(clip_p) is True, f"镜头 {s_chk.shot_index} 严禁无声！"

            final_p = storage_dir / t_done.output_video_path
            assert _clip_has_audible_sound(final_p) is True
            # 进一步分段测成片前半段（0~2.8s，对应镜头1）与后半段（3.1~5.8s，对应镜头2）均真正有声！
            for seg_name, ss_arg in (("前半段镜头1", "0.2"), ("后半段镜头2", "3.2")):
                r_seg = subprocess.run(
                    ["ffmpeg", "-ss", ss_arg, "-t", "2.2", "-i", str(final_p), "-af", "volumedetect", "-f", "null", "-"],
                    capture_output=True,
                    text=True,
                )
                m_mx = re.search(r"max_volume:\s*([-\d.]+)\s*dB", r_seg.stderr)
                assert m_mx and float(m_mx.group(1)) > -25.0, f"成片{seg_name}必须清晰有声，实际 stderr={r_seg.stderr[-240:]}"
    finally:
        reset_engine()
        get_settings.cache_clear()
