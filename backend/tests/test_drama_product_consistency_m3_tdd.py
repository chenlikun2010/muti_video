"""TDD：验证产品剧情短剧创作台（/drama）实物商品 100% 一致性五道防线（根治任务 #28 第 5 幕产品变形成圆柱剃须刀问题）：
1. 剧本防跳变护栏：含商品镜头若首帧单人持品、尾帧突增第 2 人或漏写稳态持品，自动收敛为同人同手稳态持品描述；
2. 参考图高权重前置与得体着装：首帧商品图排 Image 1..2，尾帧紧接锚点首帧排 Image 2..3，并强制将旧角色睡衣词净化为得体长袖居家服，杜绝尾帧被 Flow UNSAFE_GENERATION 拒收；
3. 首帧 + 尾帧双重 M2 门禁：尾帧若未通过 M2 实物一致性核验，自动锚定首帧纠偏重绘；
4. 视频生成刚体锁 + M3 视频级实物一致性门禁：
   - 强制向 generate_video_clip 注入非空 product_lock_prompt；
   - gflow 单帧重试保留完整动作描述与 product_lock_prompt（绝不置空 visual_prompt）；
   - 生成视频后自动执行 audit_video_product_consistency（28%/56%/82% 三帧核验），检出运动中变形成剃须刀立即重锁稳态尾帧并重生成视频；
   - 若极端情况二次扩散仍严重跑品（score < 70），自动启用真实锁品首帧微推镜 + 无损保留原声对白兜底，确保交付成片 0% 假产品！
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from PIL import Image

from app.core.config import get_settings


def _make_jpg(path: Path, rgb=(238, 222, 210), size=(720, 1280)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, rgb).save(path, format="JPEG")


def _make_spoken_mp4(path: Path, duration_sec: float = 4.0, rgb=(40, 60, 90)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    hex_c = f"0x{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"color=c={hex_c}:s=720x1280:r=25:d={duration_sec:.2f}",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=260:sample_rate=44100:duration={duration_sec:.2f}",
            "-af",
            "volume=0.25",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            str(path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )


def test_blueprint_repairs_act5_single_to_two_person_jump_and_locks_same_hand():
    from app.services.consistency_validator import validate_and_repair_drama_blueprint

    bp = {
        "characters": [
            {"name": "Gu Zong", "role_type": "protagonist", "gender": "male", "appearance_prompt": "CEO man in silk pajamas"},
            {"name": "Lin Na", "role_type": "partner", "gender": "female", "appearance_prompt": "Woman in lace camisole"},
        ],
        "locations": [{"name": "深夜主卧", "location_prompt": "Bedroom"}],
        "shots": [
            {
                "shot_index": 5,
                "act_number": 5,
                "render_mode": "ai_video",
                "duration_sec": 5,
                "scene_summary": "第5幕：两分钟速剪完，顾总赞叹十指光滑",
                "character_names": ["Gu Zong", "Lin Na"],
                "location_name": "深夜主卧",
                "include_product": True,
                "first_frame_prompt": "Medium closeup of Gu Zong looking down at his manicured fingers, holding the compact rose-gold electric nail clipper in his palm",
                "last_frame_prompt": "Medium closeup of Gu Zong turning to Lin Na with a bright smile, showing his smooth nails",
                "dialogues": [{"speaker": "Gu Zong", "text": "这才两分钟就剪完了？而且好光滑！"}],
            }
        ],
    }
    repaired, _ = validate_and_repair_drama_blueprint(bp, render_strategy="all_ai")
    s5 = repaired["shots"][0]
    assert s5["character_names"] == ["Gu Zong"]
    assert "Lin Na" not in s5["last_frame_prompt"]
    assert "same hand" in s5["last_frame_prompt"].lower()
    assert "camisole" not in repaired["characters"][1]["appearance_prompt"].lower()


def test_reference_bundle_puts_product_photos_first_and_sanitizes_legacy_sleepwear(tmp_path: Path):
    from types import SimpleNamespace
    from app.services.drama_pipeline import build_drama_shot_reference_bundle

    storage_dir = tmp_path / "storage"
    p_hero = storage_dir / "uploads/p15/ref_0.jpg"
    c_port = storage_dir / "casting/t28/gu.jpg"
    l_room = storage_dir / "casting/t28/room.jpg"
    s_first = storage_dir / "keyframes/t28/s5_first.jpg"
    for p in (p_hero, c_port, l_room, s_first):
        _make_jpg(p)

    with patch("app.services.drama_pipeline.get_storage") as mock_st, patch(
        "app.services.host_anchor_service.select_clean_product_photo_paths",
        return_value=[p_hero],
    ):
        mock_st.return_value.resolve_local_path.side_effect = lambda rel: (storage_dir / rel).resolve()
        task = SimpleNamespace(
            product=SimpleNamespace(name="打磨一体电动指甲刀"),
            characters=[
                SimpleNamespace(
                    id=25,
                    name="顾总",
                    role_type="protagonist",
                    gender="male",
                    age_range="30-35岁",
                    appearance_prompt="CEO man in silk sleepwear",
                    portrait_path="casting/t28/gu.jpg",
                )
            ],
            locations=[SimpleNamespace(id=9, name="主卧", reference_image_path="casting/t28/room.jpg")],
            voice_config_json={"product_visual_dna": {"silhouette": "compact horizontal oval body"}},
        )
        shot = SimpleNamespace(
            include_product=True,
            character_ids_json=[25],
            location_id=9,
            first_frame_path="keyframes/t28/s5_first.jpg",
        )

        # 首帧模式：官方商品图必须排在 Image 1 最高注意力槽位
        refs_first, block_first = build_drama_shot_reference_bundle(task, shot, frame_type="first", anchor_first_frame=False)
        assert refs_first[0] == p_hero.resolve()
        assert "Image 1: OFFICIAL REAL PRODUCT" in block_first
        assert "sleepwear" not in block_first.lower()

        # 尾帧模式：Image 1 为本镜首帧，Image 2 紧接官方商品实拍图，并附带 TAIL-FRAME RIGID PRODUCT LOCK
        refs_last, block_last = build_drama_shot_reference_bundle(task, shot, frame_type="last", anchor_first_frame=True)
        assert refs_last[0] == s_first.resolve()
        assert refs_last[1] == p_hero.resolve()
        assert "TAIL-FRAME RIGID PRODUCT LOCK" in block_last


def test_gflow_single_frame_pg_retry_preserves_visual_prompt_and_product_lock(tmp_path: Path):
    from app.services.gflow_provider import _build_gflow_native_audio_prompt

    prompt_txt = _build_gflow_native_audio_prompt(
        "Gu Zong holds the compact oval nail clipper steadily in his left palm",
        "这才两分钟就剪完了？而且好光滑！",
        "zh-CN",
        is_drama=True,
        emotion_tag="pleasant surprise",
        pg_safe=True,
        product_lock_prompt="Exact 3D shape: horizontal oval white and rose-gold body with circular black screen",
    )
    assert "RIGID PRODUCT IDENTITY LOCK" in prompt_txt
    assert "horizontal oval white and rose-gold body" in prompt_txt
    assert "holds the compact oval" in prompt_txt or "left palm" in prompt_txt


@pytest.mark.asyncio
async def test_drama_video_stage_m3_gate_catches_morphed_shaver_and_regenerates_clean_clip(tmp_path: Path, monkeypatch):
    """复现任务 #28 第 5 幕：首轮视频中间帧跑品变形成圆柱剃须刀 -> M3 拦截 -> 自动重锁稳态尾帧 + 注入反变形硬锁重生成通过！"""
    db_file = tmp_path / "drama_m3.sqlite3"
    storage_dir = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("MOCK_AI_MODE", "false")
    monkeypatch.setenv("DEFAULT_VIDEO_PROVIDER", "gflow_only")
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")

    from app.core.database import get_session_factory, init_db, reset_engine
    from app.models.entities import DramaCharacter, DramaLocation, Product, ProductAsset, ShotDialogue, VideoShot, VideoTask
    from app.services.drama_pipeline import load_drama_task_full, run_drama_video_stage
    from app.services.genai_provider import GenAIProvider, GenerationMeta

    get_settings.cache_clear()
    reset_engine()
    await init_db()

    _make_jpg(storage_dir / "uploads/p15/ref_0.jpg")
    _make_jpg(storage_dir / "keyframes/t28/s5_first.jpg")
    _make_jpg(storage_dir / "keyframes/t28/s5_last_old.jpg")

    async with get_session_factory()() as db:
        prod = Product(sku="SKU-15", name="打磨一体电动指甲刀", category="个护", description="玫瑰金白卵石机身+圆形数显屏")
        db.add(prod)
        await db.flush()
        db.add(
            ProductAsset(
                product_id=prod.id,
                asset_role="main",
                original_filename="ref_0.jpg",
                local_path="uploads/p15/ref_0.jpg",
                file_md5="m3p15",
                width=720,
                height=720,
                sort_order=0,
            )
        )
        task = VideoTask(
            product_id=prod.id,
            title="任务28复现测试",
            task_mode="drama_story",
            render_strategy="all_ai",
            status="VIDEO_GEN",
            voice_config_json={
                "video_provider": "gflow_only",
                "product_visual_dna": {
                    "silhouette": "Horizontally elongated oval body with curved dome",
                    "color_material": "Matte white lower body + rose-gold upper housing",
                    "signature_details": "Circular black screen + two rose-gold buttons",
                    "forbidden_morphs": "Never morph into a cylindrical electric shaver",
                },
            },
        )
        db.add(task)
        await db.flush()
        ch = DramaCharacter(task_id=task.id, name="顾总", role_type="protagonist", gender="male")
        loc = DramaLocation(task_id=task.id, name="主卧", location_prompt="Bedroom")
        db.add_all([ch, loc])
        await db.flush()
        shot = VideoShot(
            task_id=task.id,
            shot_index=5,
            act_number=5,
            render_mode="ai_video",
            duration_sec=5,
            character_ids_json=[ch.id],
            location_id=loc.id,
            include_product=True,
            scene_summary="第5幕：两分钟速剪完，顾总赞叹十指光滑",
            first_frame_prompt="Gu Zong holding the compact rose-gold electric nail clipper in his palm",
            last_frame_prompt="Gu Zong smiling with smooth nails",
            first_frame_path="keyframes/t28/s5_first.jpg",
            last_frame_path="keyframes/t28/s5_last_old.jpg",
            use_native_omni_dialogue=True,
            status="FRAME_READY",
        )
        db.add(shot)
        await db.flush()
        db.add(
            ShotDialogue(
                shot_id=shot.id,
                line_order=1,
                character_id=ch.id,
                speaker_name="顾总",
                text="这才两分钟就剪完了？而且好光滑！",
                emotion_tag="pleasant surprise",
            )
        )
        await db.commit()
        tid = task.id

    captured_video_calls: list[dict] = []

    async def _fake_gen_video(**kwargs):
        captured_video_calls.append(kwargs)
        _make_spoken_mp4(kwargs["output_video_path"], duration_sec=5.0)
        return GenerationMeta(model_id="gflow:omni-1.2-flash", has_native_audio=True)

    async def _fake_gen_kf(**kwargs):
        buf_p = tmp_path / "steady_last.jpg"
        _make_jpg(buf_p, rgb=(210, 225, 235))
        return buf_p.read_bytes(), GenerationMeta(model_id="cliproxy:gemini-3.1-flash-image")

    # 第一次 M3 检出跑品变形成圆柱剃须刀（score=35），重生成后第二次 M3 通过（score=94）
    m3_mock = AsyncMock(
        side_effect=[
            {
                "passed": False,
                "score": 35,
                "mismatch_reason": "Product morphed into a vertical cylindrical shaver stick in mid-shot",
                "fix_instruction": "Keep horizontal oval silhouette stationary in left palm without switching hands",
                "sampled_frames": 3,
            },
            {
                "passed": True,
                "score": 94,
                "mismatch_reason": "",
                "fix_instruction": "",
                "sampled_frames": 3,
            },
        ]
    )

    provider = GenAIProvider()
    with patch.object(provider, "generate_video_clip", side_effect=_fake_gen_video), patch.object(
        provider, "generate_keyframe", side_effect=_fake_gen_kf
    ), patch(
        "app.services.product_consistency_service.audit_video_product_consistency", m3_mock
    ), patch(
        "app.services.product_consistency_service.audit_frame_product_consistency",
        AsyncMock(return_value={"passed": True, "score": 95, "mismatch_reason": "", "fix_instruction": ""}),
    ):
        async with get_session_factory()() as db:
            full_task = await load_drama_task_full(db, tid)
            await run_drama_video_stage(db, full_task, provider)

    # 验证：1) 首轮调用就携带了非空 product_lock_prompt；2) M3 拦截后自动重绘稳态尾帧并发起第 2 次双帧锁品视频生成！
    assert len(captured_video_calls) == 2
    first_ctx = captured_video_calls[0]["dialogue_context"]
    retry_ctx = captured_video_calls[1]["dialogue_context"]
    assert "Horizontally elongated oval body" in first_ctx["product_lock_prompt"]
    assert "CRITICAL ANTI-MORPH FIX" in retry_ctx["product_lock_prompt"]
    assert captured_video_calls[1]["last_frame_path"] is not None
    assert "last_m3steady" in captured_video_calls[1]["last_frame_path"].name
