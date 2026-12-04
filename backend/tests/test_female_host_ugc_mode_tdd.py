"""TDD：验证单品视频创作工作台「女主播手持产品口播带货 (female_host_ugc)」全流程：
1. /api/products/host-presets 返回 4 套预设女主播形象；
2. Step 1.5 自动锁定唯一女主播定妆照（若用户上传 host_portrait 模特照则 ¥0 直接复用，不生成新定妆照）；
3. A-Roll（Shot 1 & Shot 4）使用 Image 1=女主播定妆照 + Image 2..N=商品图，B-Roll（Shot 2 & Shot 3）严禁传入女主播人脸照；
4. A-Roll 启用 AI 动态视频 + B-Roll 100% 锁品静态动效，通过 HyperFrames/FFmpeg 混排成片并自动跑完 FFmpeg 物理质检。
"""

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
async def test_female_host_ugc_presets_aroll_broll_split_and_e2e_pipeline(tmp_path: Path, monkeypatch):
    db_file = tmp_path / "host_ugc.sqlite3"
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
    from app.services.host_anchor_service import build_host_ugc_keyframe_request
    from app.services.pipeline import execute_task_step

    get_settings.cache_clear()
    reset_engine()
    await init_db()

    prod_img = storage_dir / "products/p1/main.jpg"
    host_img = storage_dir / "products/p1/host_custom.jpg"
    _make_jpg(prod_img, (240, 228, 215))
    _make_jpg(host_img, (250, 232, 232))

    async with get_session_factory()() as db:
        await seed_builtin_bgm_tracks(db)
        await seed_builtin_sfx_tracks(db)
        prod = Product(sku="UGC-01", name="打磨一体电动指甲刀", category="个护", description="修剪打磨二合一")
        db.add(prod)
        await db.flush()
        db.add_all(
            [
                ProductAsset(
                    product_id=prod.id,
                    asset_role="main",
                    original_filename="main.jpg",
                    local_path="products/p1/main.jpg",
                    file_md5="ugc_p1",
                    width=720,
                    height=1280,
                    sort_order=0,
                ),
                ProductAsset(
                    product_id=prod.id,
                    asset_role="host_portrait",
                    original_filename="host_custom.jpg",
                    local_path="products/p1/host_custom.jpg",
                    file_md5="ugc_h1",
                    width=720,
                    height=1280,
                    sort_order=1,
                ),
            ]
        )
        await db.commit()
        pid = prod.id

    app = create_app(start_worker=False)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 1) 验证预设女主播形象接口
            r_hp = await client.get("/api/products/host-presets")
            assert r_hp.status_code == 200
            presets = r_hp.json()
            assert len(presets) >= 4
            assert any(p["id"] == "crisp_influencer" for p in presets)

            # 2) 创建女主播手持口播任务（A-Roll AI 动态 + B-Roll 锁品特写）
            r = await client.post(
                "/api/tasks",
                json={
                    "product_id": pid,
                    "title": "女主播手持电动指甲刀口播带货",
                    "render_strategy": "hyperframes_ecom",
                    "require_frame_review": False,
                    "voice_config": {
                        "enable_tts": False,
                        "tts_engine": "minimax_tts",
                        "voice_name": "Chinese (Mandarin)_Crisp_Girl",
                        "enable_subtitles": False,
                        "bgm_mode": "mood_auto",
                        "bgm_mood": "quirky_twist",
                        "compose_engine": "ffmpeg",
                        "slide_count": 4,
                        "presentation_mode": "female_host_ugc",
                        "host_preset_id": "crisp_influencer",
                        "aroll_ai_video": True,
                        "video_provider": "gflow_first",
                    },
                },
            )
            assert r.status_code == 200, r.text
            tid = r.json()["id"]

            async with get_session_factory()() as db:
                t_obj = await db.scalar(select(VideoTask).where(VideoTask.id == tid))
                assert t_obj is not None
                t_obj.status = "SCRIPTING"
                await db.commit()

            # 执行全流程（Mock AI 模式下验证：A-Roll Shot 1 & Shot 4 为 ai_video，B-Roll Shot 2 & Shot 3 为 static_ken_burns）
            async with get_session_factory()() as db:
                await execute_task_step(db, tid)

            r_done = await client.get(f"/api/tasks/{tid}")
            assert r_done.status_code == 200
            data = r_done.json()
            assert data["status"] == "COMPLETED"
            vc = data["voice_config_json"]
            # 用户上传了 host_portrait，应直接复用该图（而非重新生成）
            assert vc["host_portrait_path"] == "products/p1/host_custom.jpg"
            assert vc["host_portrait_url"] == "/media/products/p1/host_custom.jpg"
            assert (vc.get("_qc_report") or {}).get("passed") is True

            shots = sorted(data["shots"], key=lambda s: s["shot_index"])
            assert len(shots) == 4
            assert shots[0]["render_mode"] == "ai_video"
            assert shots[1]["render_mode"] == "static_ken_burns"
            assert shots[2]["render_mode"] == "static_ken_burns"
            assert shots[3]["render_mode"] == "ai_video"

            # 3) 验证参考包隔离：A-Roll 必须以女主播照为 Image 1 + 商品图为 Image 2；B-Roll 绝不能包含女主播照！
            async with get_session_factory()() as db:
                from app.services.pipeline import _load_task_full

                full_task = await _load_task_full(db, tid)
                assert full_task is not None
                s1 = next(s for s in full_task.shots if s.shot_index == 1)
                s2 = next(s for s in full_task.shots if s.shot_index == 2)
                p1, refs1, mode1 = build_host_ugc_keyframe_request(
                    full_task, s1, 4, host_img, [prod_img], usage_hint="正面朝上握持"
                )
                assert mode1 == "drama"
                assert refs1[0] == host_img and prod_img in refs1
                assert "Image 1: FIXED FEMALE PRESENTER ANCHOR" in p1

                p2, refs2, mode2 = build_host_ugc_keyframe_request(
                    full_task, s2, 4, host_img, [prod_img], usage_hint="正面朝上握持"
                )
                assert mode2 == "product"
                assert host_img not in refs2
                assert "NO HUMAN FACE IN FRAME" in p2
                # A-Roll 默认 last_frame_prompt 为空时，采用单首帧平滑 I2V，不额外生成易跳变的尾帧
                assert s1.last_frame_path is None
    finally:
        reset_engine()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_task22_consistency_regression_aroll_last_frame_redraw_and_aspect_guard(tmp_path: Path, monkeypatch):
    """
    回归测试（对应任务 #22 人物衣着和场景不一致问题）：
    1. 模拟商品含 3 张实拍图 + 6 张参考视频抽帧（共 9 张素材，超过 CLIProxy 8 图上限）；
    2. A-Roll 当 last_frame_prompt 为空时跳过冗余尾帧；当显式指定 last_frame_prompt 或人工重抽尾帧时，
       必须将 Image 1=本镜首帧、Image 2=固定女主播定妆照、Image 3..N=干净商品图（<=5 图，绝不含 ref_video_frame），
       且强制 prompt_mode='drama' 并透传 image_provider_override；
    3. 非女主播模式（product_showcase）在 9 图素材下生成尾帧，也必须把本镜首帧排在 Image 1（<=6 图），绝不被 8 图截断；
    4. CLIProxy _normalize_to_jpeg 在 9:16 请求下若备选模型误返回横屏图，自动居中裁切回 9:16 竖屏。
    """
    import io

    db_file = tmp_path / "task22_reg.sqlite3"
    storage_dir = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("MOCK_AI_MODE", "true")
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")

    from app.core.database import get_session_factory, init_db, reset_engine
    from app.models.entities import Product, ProductAsset, VideoShot, VideoTask
    from app.services.cliproxy_provider import _normalize_to_jpeg
    from app.services.genai_provider import GenAIProvider
    from app.services.pipeline import _load_task_full, redraw_single_keyframe, run_keyframe_stage

    get_settings.cache_clear()
    reset_engine()
    await init_db()

    try:
        # 创建 3 张商品实拍图（1 main + 2 detail）+ 6 张参考视频抽帧 + 1 张自定义女主播照
        assets_spec = [
            ("main", "products/p22/main.jpg"),
            ("detail", "products/p22/detail1.jpg"),
            ("detail", "products/p22/detail2.jpg"),
            *[("ref_video_frame", f"products/p22/vframe_{i}.jpg") for i in range(6)],
            ("host_portrait", "products/p22/host_anchor.jpg"),
        ]
        for _, rel in assets_spec:
            _make_jpg(storage_dir / rel, (235, 224, 212))

        async with get_session_factory()() as db:
            prod = Product(sku="SKU-544325", name="打磨一体电动指甲刀", category="个护", description="白金玫瑰色电动指甲刀")
            db.add(prod)
            await db.flush()
            asset_objs: list[ProductAsset] = []
            for idx, (role, rel) in enumerate(assets_spec):
                a = ProductAsset(
                    product_id=prod.id,
                    asset_role=role,
                    original_filename=Path(rel).name,
                    local_path=rel,
                    file_md5=f"md5_{idx}",
                    width=720,
                    height=1280,
                    sort_order=idx,
                )
                db.add(a)
                asset_objs.append(a)
            await db.flush()
            non_host_ids = [a.id for a in asset_objs if a.asset_role != "host_portrait"]
            assert len(non_host_ids) == 9

            # 任务 A：女主播模式，Shot 1 无 last_frame_prompt（应跳过尾帧），Shot 4 有显式 last_frame_prompt（应严格双锚点生成尾帧）
            task_host = VideoTask(
                product_id=prod.id,
                title="[SKU-544325] 女主播回归验证",
                render_strategy="hyperframes_ecom",
                aspect_ratio="9:16",
                resolution="720p",
                status="KEYFRAME_GEN",
                require_frame_review=True,
                voice_config_json={
                    "presentation_mode": "female_host_ugc",
                    "host_preset_id": "gentle_daily",
                    "aroll_ai_video": True,
                    "image_provider": "cliproxy_gemini",
                },
            )
            db.add(task_host)
            await db.flush()
            db.add_all(
                [
                    VideoShot(
                        task_id=task_host.id,
                        shot_index=1,
                        render_mode="ai_video",
                        duration_sec=5,
                        ref_asset_ids_json=non_host_ids,
                        scene_summary="女主播开场手持展示",
                        first_frame_prompt="Medium shot holding electric nail clipper",
                        last_frame_prompt="",
                        narration_text="剪指甲再也不乱飞",
                    ),
                    VideoShot(
                        task_id=task_host.id,
                        shot_index=2,
                        render_mode="static_ken_burns",
                        duration_sec=4,
                        ref_asset_ids_json=non_host_ids,
                        scene_summary="手部近景操作演示",
                        first_frame_prompt="Macro close-up hands trimming fingernail",
                        last_frame_prompt="",
                        narration_text="长按开机一秒平整",
                    ),
                    VideoShot(
                        task_id=task_host.id,
                        shot_index=3,
                        render_mode="static_ken_burns",
                        duration_sec=4,
                        ref_asset_ids_json=non_host_ids,
                        scene_summary="机身细节特写",
                        first_frame_prompt="Macro close-up frosted pink cover",
                        last_frame_prompt="",
                        narration_text="细腻温润不伤手",
                    ),
                    VideoShot(
                        task_id=task_host.id,
                        shot_index=4,
                        render_mode="ai_video",
                        duration_sec=5,
                        ref_asset_ids_json=non_host_ids,
                        scene_summary="女主播微笑收尾促单",
                        first_frame_prompt="Medium shot smiling female presenter holding product",
                        last_frame_prompt="Gentle warm nod holding the same product closer toward camera",
                        narration_text="点击下方小黄车带回家",
                    ),
                ]
            )

            # 任务 B：非女主播模式（product_showcase）在 9 图素材下生成 AI 尾帧
            task_prod = VideoTask(
                product_id=prod.id,
                title="[SKU-544325] 纯产品尾帧首图锚定验证",
                render_strategy="hybrid",
                aspect_ratio="9:16",
                resolution="720p",
                status="KEYFRAME_GEN",
                require_frame_review=True,
                voice_config_json={
                    "presentation_mode": "product_showcase",
                    "image_provider": "cliproxy_gemini",
                },
            )
            db.add(task_prod)
            await db.flush()
            db.add(
                VideoShot(
                    task_id=task_prod.id,
                    shot_index=1,
                    render_mode="ai_video",
                    duration_sec=5,
                    ref_asset_ids_json=non_host_ids,
                    scene_summary="产品桌面特写演示",
                    first_frame_prompt="Clean studio close-up of electric nail clipper",
                    last_frame_prompt="Slightly rotated view highlighting metallic trim",
                    narration_text="电动打磨一机搞定",
                )
            )
            await db.commit()
            host_tid, prod_tid = task_host.id, task_prod.id

        recorded_calls: list[dict] = []
        orig_gen_kf = GenAIProvider.generate_keyframe

        async def _spy_generate_keyframe(self, *args, **kwargs):
            recorded_calls.append(
                {
                    "prompt": kwargs.get("prompt", args[0] if args else ""),
                    "ref_image_paths": list(kwargs.get("ref_image_paths", args[1] if len(args) > 1 else [])),
                    "prompt_mode": kwargs.get("prompt_mode", "product"),
                    "image_provider_override": kwargs.get("image_provider_override"),
                }
            )
            return await orig_gen_kf(self, *args, **kwargs)

        with patch.object(GenAIProvider, "generate_keyframe", new=_spy_generate_keyframe):
            provider = GenAIProvider()
            async with get_session_factory()() as db:
                t_host = await _load_task_full(db, host_tid)
                assert t_host is not None
                await run_keyframe_stage(db, t_host, provider)

            async with get_session_factory()() as db:
                t_host_after = await _load_task_full(db, host_tid)
                assert t_host_after is not None
                shots_h = sorted(t_host_after.shots, key=lambda s: s.shot_index)
                # Shot 1 无 last_frame_prompt -> 必须跳过尾帧，杜绝冗余生成
                assert shots_h[0].first_frame_path is not None
                assert shots_h[0].last_frame_path is None
                # Shot 4 有显式 last_frame_prompt -> 生成了尾帧，且严格锚定首帧 + 主播照
                assert shots_h[3].first_frame_path is not None
                assert shots_h[3].last_frame_path is not None
                shot4_id = shots_h[3].id
                shot4_first_abs = (storage_dir / shots_h[3].first_frame_path).resolve()

            # 检查 Shot 4 尾帧调用参数（应为最后一次调用）
            shot4_last_call = recorded_calls[-1]
            host_abs = (storage_dir / "products/p22/host_anchor.jpg").resolve()
            assert shot4_last_call["prompt_mode"] == "drama"
            assert shot4_last_call["image_provider_override"] == "cliproxy_gemini"
            assert len(shot4_last_call["ref_image_paths"]) <= 5
            assert shot4_last_call["ref_image_paths"][0].resolve() == shot4_first_abs
            assert shot4_last_call["ref_image_paths"][1].resolve() == host_abs
            assert all("vframe_" not in p.name for p in shot4_last_call["ref_image_paths"])
            assert "OPENING FRAME OF THIS EXACT SAME VIDEO SHOT" in shot4_last_call["prompt"]
            assert "FIXED FEMALE PRESENTER ANCHOR" in shot4_last_call["prompt"]

            # 验证审片墙人工重抽 A-Roll 尾帧同样严格双锁（Image 1=首帧，Image 2=主播照，无 ref_video_frame）
            recorded_calls.clear()
            async with get_session_factory()() as db:
                await redraw_single_keyframe(db, host_tid, shot4_id, "last", "保持毛衣与背景完全不变，微笑更自然")
            assert len(recorded_calls) == 1
            redraw_call = recorded_calls[0]
            assert redraw_call["prompt_mode"] == "drama"
            assert redraw_call["image_provider_override"] == "cliproxy_gemini"
            assert len(redraw_call["ref_image_paths"]) <= 5
            assert redraw_call["ref_image_paths"][0].resolve() == shot4_first_abs
            assert redraw_call["ref_image_paths"][1].resolve() == host_abs
            assert all("vframe_" not in p.name for p in redraw_call["ref_image_paths"])

            # 验证非女主播模式（product_showcase）在 9 图素材下生成尾帧：首帧必须在 Image 1，总图数 <= 6
            recorded_calls.clear()
            async with get_session_factory()() as db:
                t_prod = await _load_task_full(db, prod_tid)
                assert t_prod is not None
                await run_keyframe_stage(db, t_prod, provider)
            async with get_session_factory()() as db:
                t_prod_after = await _load_task_full(db, prod_tid)
                assert t_prod_after is not None
                s1_prod = t_prod_after.shots[0]
                s1_first_abs = (storage_dir / s1_prod.first_frame_path).resolve()
            assert len(recorded_calls) == 2
            prod_last_call = recorded_calls[1]
            assert prod_last_call["image_provider_override"] == "cliproxy_gemini"
            assert len(prod_last_call["ref_image_paths"]) <= 6
            assert prod_last_call["ref_image_paths"][0].resolve() == s1_first_abs
            assert "ENDING FRAME CONTINUING DIRECTLY FROM IMAGE 1" in prod_last_call["prompt"]

        # 验证画幅保护：9:16 请求下若备选模型返回 1536x1024 横屏图，自动居中裁切回竖屏 9:16
        buf = io.BytesIO()
        Image.new("RGB", (1536, 1024), (210, 190, 175)).save(buf, format="JPEG")
        fixed_bytes = _normalize_to_jpeg(buf.getvalue(), aspect_ratio="9:16")
        with Image.open(io.BytesIO(fixed_bytes)) as out_im:
            w, h = out_im.size
            assert h > w
            assert abs((w / h) - (9 / 16)) < 0.02
    finally:
        reset_engine()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_gflow_silent_prompt_sanitization_and_audio_filter_auto_retry(tmp_path: Path, monkeypatch):
    """验证 gflow 提示词自动剥离人声/音效词，且遇到 PUBLIC_ERROR_AUDIO_FILTERED 自动用安全静音词重试成功。"""
    from app.services.gflow_provider import (
        GFlowProvider,
        _sanitize_gflow_visual_prompt,
    )

    cleaned = _sanitize_gflow_visual_prompt(
        "Gentle warm smile, subtle conversational head nod. Sound design: soft ambient home sound, clear sweet voice."
    )
    assert "clear sweet voice" not in cleaned.lower()
    assert "conversational" not in cleaned.lower()
    assert "sound design" not in cleaned.lower()
    assert "silent" in cleaned.lower() and "no speech" in cleaned.lower()

    first_frame = tmp_path / "shot1.jpg"
    out_mp4 = tmp_path / "out.mp4"
    _make_jpg(first_frame)

    calls: list[list[str]] = []

    class _FakeProc:
        def __init__(self, rc: int, out: bytes, err: bytes):
            self.returncode = rc
            self._out = out
            self._err = err

        async def communicate(self):
            return self._out, self._err

    async def _fake_exec(*cmd, **kwargs):
        calls.append(list(cmd))
        if len(calls) == 1:
            return _FakeProc(1, b": null", b"")
        out_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 8192)
        return _FakeProc(0, b'{"model":"veo-lite"}', b"")

    monkeypatch.setattr("app.services.gflow_provider.resolve_gflow_bin", lambda: Path("/fake/gflow"))
    monkeypatch.setattr(
        "app.services.gflow_provider._fetch_latest_gflow_error_detail",
        lambda _bin: "generation-failed: Flow failed the generation (code 3): PUBLIC_ERROR_AUDIO_FILTERED",
    )
    monkeypatch.setattr("asyncio.create_subprocess_exec", _fake_exec)
    monkeypatch.setattr("app.services.gflow_provider._GFLOW_LAST_CALL_TS", 0.0)

    provider = GFlowProvider()
    provider.settings = type(
        "S",
        (),
        {"gflow_model": "", "gflow_cooldown_sec": 0.0, "gflow_timeout_sec": 60},
    )()
    model_used = await provider.generate_video(
        first_frame_path=first_frame,
        last_frame_path=None,
        prompt="Warm smile, Sound design: clear sweet voice",
        duration_sec=5,
        aspect_ratio="9:16",
        output_video_path=out_mp4,
        prefer_native_audio=True,
        spoken_line="剪指甲总是到处乱飞？一定要看这个！",
        language="zh-CN",
    )
    assert model_used == "veo-lite"
    assert len(calls) == 2
    # 第 1 次尝试优先走 Flow omni-1.2-flash 原生人声口播；触发过滤后第 2 次自动降级静音兜底，且标记 last_clip_has_native_audio=False 供后期补配音
    assert "--model" in calls[0] and "omni-1.2-flash" in calls[0]
    assert "剪指甲总是到处乱飞？一定要看这个！" in calls[0][-1]
    assert "no background music" in calls[0][-1].lower()
    assert "silent visual-only" in calls[1][-1].lower()
    assert provider.last_clip_has_native_audio is False

    # 第 1 次原生人声即成功时，标记 last_clip_has_native_audio=True（后期直接保留 Veo 原生人声，不重复叠 TTS）
    calls.clear()

    async def _fake_exec_native_ok(*cmd, **kwargs):
        calls.append(list(cmd))
        out_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 8192)
        return _FakeProc(0, b'{"model":"veo-lite"}', b"")

    monkeypatch.setattr("asyncio.create_subprocess_exec", _fake_exec_native_ok)
    model_ok = await provider.generate_video(
        first_frame_path=first_frame,
        last_frame_path=None,
        prompt="Warm smile holding product",
        duration_sec=5,
        aspect_ratio="9:16",
        output_video_path=out_mp4,
        prefer_native_audio=True,
        spoken_line="点击下方小黄车把好物带回家吧",
        language="zh-CN",
    )
    assert model_ok == "veo-lite"
    assert len(calls) == 1
    assert provider.last_clip_has_native_audio is True
