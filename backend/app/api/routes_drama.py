import math
from decimal import Decimal
from pathlib import Path
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import get_settings
from app.core.database import get_db
from app.models.entities import (
    DramaCharacter,
    DramaLocation,
    Product,
    ShotDialogue,
    VideoShot,
    VideoTask,
)
from app.schemas.dto import (
    CastingRedrawRequest,
    DramaCharacterOut,
    DramaCharacterUpdate,
    DramaLocationOut,
    DramaTaskCreate,
    ShotDialogueOut,
    ShotDialogueUpdate,
    VideoShotOut,
    VideoTaskOut,
)
from app.services.drama_audio_service import (
    GEMINI_VOICE_CATALOG,
    MINIMAX_VOICE_CATALOG,
    merge_shot_dialogue_audios,
    synthesize_character_line,
)
from app.services.drama_pipeline import load_drama_task_full
from app.services.genai_provider import GenAIProvider
from app.services.pricing import estimate_cost, keyframe_unit_cost_usd
from app.services.storage import get_storage, normalize_uploaded_image, unique_filename

router = APIRouter(prefix="/api/drama", tags=["产品剧情短剧引擎"])


def _to_char_out(c: DramaCharacter) -> DramaCharacterOut:
    storage = get_storage()
    return DramaCharacterOut(
        id=c.id,
        task_id=c.task_id,
        name=c.name,
        role_type=c.role_type,
        gender=c.gender,
        age_range=c.age_range,
        appearance_prompt=c.appearance_prompt,
        portrait_path=c.portrait_path,
        portrait_url=storage.to_media_url(c.portrait_path),
        voice_provider=c.voice_provider,
        voice_id=c.voice_id,
        voice_style_prompt=c.voice_style_prompt,
        sample_audio_url=storage.to_media_url(c.sample_audio_path),
        subtitle_color=c.subtitle_color,
        is_reusable=c.is_reusable,
    )


def _to_loc_out(loc: DramaLocation) -> DramaLocationOut:
    storage = get_storage()
    return DramaLocationOut(
        id=loc.id,
        task_id=loc.task_id,
        name=loc.name,
        location_prompt=loc.location_prompt,
        reference_image_path=loc.reference_image_path,
        reference_image_url=storage.to_media_url(loc.reference_image_path),
        is_reusable=loc.is_reusable,
    )


def _to_dialogue_out(d: ShotDialogue) -> ShotDialogueOut:
    storage = get_storage()
    return ShotDialogueOut(
        id=d.id,
        shot_id=d.shot_id,
        line_order=d.line_order,
        character_id=d.character_id,
        speaker_name=d.speaker_name,
        text=d.text,
        emotion_tag=d.emotion_tag,
        audio_url=storage.to_media_url(d.audio_path),
        audio_duration_sec=d.audio_duration_sec,
        start_offset_sec=d.start_offset_sec,
    )


def serialize_drama_task(task: VideoTask) -> VideoTaskOut:
    storage = get_storage()
    main_img = ""
    if task.product and task.product.assets:
        main_img = storage.to_media_url(task.product.assets[0].local_path) or ""

    shots_out: list[VideoShotOut] = []
    for s in sorted(task.shots, key=lambda x: x.shot_index):
        dlgs = [_to_dialogue_out(d) for d in sorted(s.dialogues, key=lambda x: x.line_order)]
        shots_out.append(
            VideoShotOut(
                id=s.id,
                task_id=s.task_id,
                shot_index=s.shot_index,
                act_number=s.act_number,
                render_mode=s.render_mode,
                duration_sec=s.duration_sec,
                ref_asset_ids_json=s.ref_asset_ids_json or [],
                character_ids_json=s.character_ids_json or [],
                location_id=s.location_id,
                include_product=s.include_product,
                bgm_mood=s.bgm_mood,
                overlay_badge_text=s.overlay_badge_text,
                use_native_omni_dialogue=s.use_native_omni_dialogue,
                shot_audio_url=storage.to_media_url(s.shot_audio_path),
                shot_audio_duration_sec=s.shot_audio_duration_sec,
                scene_summary=s.scene_summary,
                first_frame_prompt=s.first_frame_prompt,
                last_frame_prompt=s.last_frame_prompt,
                camera_motion_prompt=s.camera_motion_prompt,
                audio_sfx_prompt=s.audio_sfx_prompt,
                narration_text=s.narration_text,
                reuse_prev_last_frame=s.reuse_prev_last_frame,
                first_frame_path=s.first_frame_path,
                last_frame_path=s.last_frame_path,
                first_frame_url=storage.to_media_url(s.first_frame_path),
                last_frame_url=storage.to_media_url(s.last_frame_path),
                clip_video_path=s.clip_video_path,
                clip_video_url=storage.to_media_url(s.clip_video_path),
                status=s.status,
                cost_usd=s.cost_usd,
                dialogues=dlgs,
            )
        )

    return VideoTaskOut(
        id=task.id,
        batch_job_id=task.batch_job_id,
        product_id=task.product_id,
        product_name=task.product.name if task.product else "",
        product_sku=task.product.sku if task.product else "",
        product_main_image_url=main_img,
        template_id=task.template_id,
        title=task.title,
        platform=task.platform,
        language=task.language,
        aspect_ratio=task.aspect_ratio,
        resolution=task.resolution,
        billing_tier=task.billing_tier,
        render_strategy=task.render_strategy,
        require_frame_review=task.require_frame_review,
        require_casting_review=bool(task.require_casting_review)
        if task.require_casting_review is not None
        else True,
        task_mode=task.task_mode or "standard_ecom",
        story_premise=task.story_premise or "",
        tts_engine=task.tts_engine or "gemini_tts",
        bgm_mode=task.bgm_mode or "mood_auto",
        input_mode=task.input_mode,
        user_script=task.user_script,
        voice_config_json=task.voice_config_json or {},
        status=task.status,
        progress_pct=task.progress_pct,
        progress_message=task.progress_message,
        retry_count=task.retry_count,
        error_message=task.error_message,
        output_video_path=task.output_video_path,
        output_video_url=storage.to_media_url(task.output_video_path),
        output_duration_sec=task.output_duration_sec,
        estimated_cost_usd=task.estimated_cost_usd,
        actual_cost_usd=task.actual_cost_usd,
        created_at=task.created_at,
        updated_at=task.updated_at,
        shots=shots_out,
        characters=[_to_char_out(c) for c in task.characters],
        locations=[_to_loc_out(loc) for loc in task.locations],
    )


@router.get("/voices")
async def list_voice_options():
    from app.services.language_catalog import build_edge_voice_catalog, build_language_options_payload

    return {
        "minimax_voices": MINIMAX_VOICE_CATALOG,
        "gemini_voices": GEMINI_VOICE_CATALOG,
        "edge_voices": build_edge_voice_catalog(),
        "languages": build_language_options_payload(),
    }


@router.get("/reusable-cast")
async def list_reusable_cast(db: AsyncSession = Depends(get_db)):
    chars = (
        await db.scalars(
            select(DramaCharacter).where(DramaCharacter.is_reusable.is_(True)).order_by(DramaCharacter.id.desc())
        )
    ).all()
    locs = (
        await db.scalars(
            select(DramaLocation).where(DramaLocation.is_reusable.is_(True)).order_by(DramaLocation.id.desc())
        )
    ).all()
    return {
        "characters": [_to_char_out(c) for c in chars],
        "locations": [_to_loc_out(loc) for loc in locs],
    }


@router.post("/tasks", response_model=VideoTaskOut)
async def create_drama_task(payload: DramaTaskCreate, db: AsyncSession = Depends(get_db)):
    """创建产品剧情短剧任务（自动拆解角色/场景/正反打分镜，支持两段式省钱审片）。"""
    product = await db.scalar(
        select(Product).options(selectinload(Product.assets)).where(Product.id == payload.product_id)
    )
    if not product:
        raise HTTPException(status_code=404, detail="商品不存在")
    if not product.assets:
        raise HTTPException(status_code=400, detail="请至少先为商品上传 1 张产品图")

    # 剧情短剧预估：默认 4 镜 15 秒控本档仅约 2 镜 AI 动态（8s），大幅压低成本；长剧按比例线性估算
    if payload.render_strategy == "hybrid":
        ai_shots = max(2, int(round(payload.target_shot_count * 0.50)))
        ai_sec = ai_shots * 4
    else:
        ai_shots = max(3, int(round(payload.target_shot_count * 0.85)))
        ai_sec = ai_shots * 4
    est = estimate_cost(
        render_strategy=payload.render_strategy,
        resolution=payload.resolution,
        billing_tier=payload.billing_tier,
        shot_count=payload.target_shot_count,
        ai_video_seconds=ai_sec,
        task_count=1,
    )
    # 额外加上 3 张定妆/定景照 + 多角色 TTS 极低成本
    extra_usd = 3 * keyframe_unit_cost_usd("720p", payload.billing_tier) + 0.006

    settings = get_settings()
    resolved_vp = settings.resolve_video_provider(payload.video_provider)
    resolved_tts = settings.resolve_tts_engine(payload.tts_engine)

    task = VideoTask(
        product_id=payload.product_id,
        title=payload.title.strip() or f"【剧情】{product.name}",
        platform=payload.platform,
        language=payload.language,
        aspect_ratio=payload.aspect_ratio,
        resolution=payload.resolution,
        billing_tier=payload.billing_tier,
        render_strategy=payload.render_strategy,
        require_casting_review=payload.require_casting_review,
        require_frame_review=payload.require_frame_review,
        task_mode="drama_story",
        story_premise=payload.story_premise.strip(),
        tts_engine=resolved_tts,
        bgm_mode=payload.bgm_mode,
        input_mode="custom_script",
        user_script=payload.story_premise.strip(),
        voice_config_json={
            "enable_subtitles": True,
            "target_shot_count": payload.target_shot_count,
            "video_provider": resolved_vp,
            "enable_sfx": payload.enable_sfx,
            "sfx_preset": payload.sfx_preset,
        },
        estimated_cost_usd=Decimal(f"{est.per_task_usd + extra_usd:.4f}"),
        status="PENDING",
        progress_pct=0,
        progress_message="剧情任务已入队，等待 AI 导演拆解角色与分镜",
    )
    db.add(task)
    await db.commit()

    loaded = await load_drama_task_full(db, task.id)
    return serialize_drama_task(loaded)


@router.get("/tasks", response_model=list[VideoTaskOut])
async def list_drama_tasks(db: AsyncSession = Depends(get_db)):
    stmt = (
        select(VideoTask)
        .options(
            selectinload(VideoTask.product).selectinload(Product.assets),
            selectinload(VideoTask.characters),
            selectinload(VideoTask.locations),
            selectinload(VideoTask.shots).selectinload(VideoShot.dialogues),
        )
        .where(VideoTask.task_mode == "drama_story")
        .order_by(VideoTask.created_at.desc())
        .limit(50)
    )
    rows = (await db.scalars(stmt)).all()
    return [serialize_drama_task(t) for t in rows]


@router.get("/tasks/{task_id}", response_model=VideoTaskOut)
async def get_drama_task(task_id: int, db: AsyncSession = Depends(get_db)):
    task = await load_drama_task_full(db, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="剧情任务不存在")
    return serialize_drama_task(task)


@router.patch("/tasks/{task_id}/characters/{char_id}", response_model=DramaCharacterOut)
async def update_drama_character(
    task_id: int,
    char_id: int,
    payload: DramaCharacterUpdate,
    db: AsyncSession = Depends(get_db),
):
    """修改角色外貌、声线（Gemini 3.8 TTS / Edge-TTS）、字幕颜色或收藏到全局演员库，改声线后自动重生成试听音频。"""
    ch = await db.scalar(
        select(DramaCharacter).where(DramaCharacter.id == char_id, DramaCharacter.task_id == task_id)
    )
    if not ch:
        raise HTTPException(status_code=404, detail="角色不存在")
    task = await db.scalar(select(VideoTask).where(VideoTask.id == task_id))
    updates = payload.model_dump(exclude_unset=True)
    voice_changed = any(k in updates for k in ("voice_provider", "voice_id", "voice_style_prompt"))
    for k, v in updates.items():
        setattr(ch, k, v)

    if voice_changed and task:
        storage = get_storage()
        abs_wav, rel_wav = storage.allocate_path(
            "casting", f"task_{task_id}", unique_filename(f"voice_sample_{ch.id}", ".wav")
        )
        sample_text = f"你好，我是{ch.name}，这是调整后的专属剧情声线试听。"
        await synthesize_character_line(
            text=sample_text,
            voice_provider=ch.voice_provider,
            voice_id=ch.voice_id,
            voice_style=ch.voice_style_prompt,
            emotion_tag="自然清晰",
            output_path=abs_wav,
            language=task.language,
            gender=ch.gender,
        )
        ch.sample_audio_path = rel_wav

    await db.commit()
    await db.refresh(ch)
    return _to_char_out(ch)


@router.post("/tasks/{task_id}/characters/{char_id}/redraw", response_model=DramaCharacterOut)
async def redraw_character_portrait(
    task_id: int,
    char_id: int,
    payload: CastingRedrawRequest,
    db: AsyncSession = Depends(get_db),
):
    """卡点 A：单角色定妆照一句话微调重抽。"""
    ch = await db.scalar(
        select(DramaCharacter).where(DramaCharacter.id == char_id, DramaCharacter.task_id == task_id)
    )
    if not ch:
        raise HTTPException(status_code=404, detail="角色不存在")
    storage = get_storage()
    provider = GenAIProvider()
    task_for_char = await db.scalar(select(VideoTask).where(VideoTask.id == task_id))
    img_ov_c = str(((task_for_char.voice_config_json if task_for_char else None) or {}).get("image_provider") or "auto")
    base_abs = storage.resolve_local_path(ch.portrait_path) if ch.portrait_path else None
    img_bytes, _ = await provider.generate_keyframe(
        prompt=f"Consistent film casting portrait: {ch.appearance_prompt}",
        ref_image_paths=[],
        aspect_ratio="3:4",
        resolution="720p",
        refine_instruction=payload.instruction,
        base_frame_path=base_abs,
        prompt_mode="casting",
        image_provider_override=img_ov_c,
    )
    rel_path, _ = storage.save_bytes(
        "casting", f"task_{task_id}", unique_filename(f"char_{ch.id}_v", ".jpg"), img_bytes
    )
    ch.portrait_path = rel_path
    await db.commit()
    await db.refresh(ch)
    return _to_char_out(ch)


@router.post("/tasks/{task_id}/characters/{char_id}/upload-portrait", response_model=DramaCharacterOut)
async def upload_character_portrait(
    task_id: int,
    char_id: int,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
):
    """卡点 A：上传真人/固定模特照片直接替换角色定妆照（¥0）。"""
    ch = await db.scalar(
        select(DramaCharacter).where(DramaCharacter.id == char_id, DramaCharacter.task_id == task_id)
    )
    if not ch:
        raise HTTPException(status_code=404, detail="角色不存在")
    raw = await file.read()
    norm_bytes, _, _, _, ext = normalize_uploaded_image(raw)
    storage = get_storage()
    rel_path, _ = storage.save_bytes(
        "casting", f"task_{task_id}", unique_filename(f"char_{ch.id}_manual", ext), norm_bytes
    )
    ch.portrait_path = rel_path
    await db.commit()
    await db.refresh(ch)
    return _to_char_out(ch)


@router.post("/tasks/{task_id}/locations/{loc_id}/redraw", response_model=DramaLocationOut)
async def redraw_location_image(
    task_id: int,
    loc_id: int,
    payload: CastingRedrawRequest,
    db: AsyncSession = Depends(get_db),
):
    loc = await db.scalar(
        select(DramaLocation).where(DramaLocation.id == loc_id, DramaLocation.task_id == task_id)
    )
    if not loc:
        raise HTTPException(status_code=404, detail="场景不存在")
    task = await db.scalar(select(VideoTask).where(VideoTask.id == task_id))
    storage = get_storage()
    provider = GenAIProvider()
    img_ov_l = str(((task.voice_config_json if task else None) or {}).get("image_provider") or "auto")
    base_abs = storage.resolve_local_path(loc.reference_image_path) if loc.reference_image_path else None
    img_bytes, _ = await provider.generate_keyframe(
        prompt=f"Consistent film set empty room establishing shot: {loc.location_prompt}",
        ref_image_paths=[],
        aspect_ratio=task.aspect_ratio if task else "9:16",
        resolution="720p",
        refine_instruction=payload.instruction,
        base_frame_path=base_abs,
        prompt_mode="casting",
        image_provider_override=img_ov_l,
    )
    rel_path, _ = storage.save_bytes(
        "casting", f"task_{task_id}", unique_filename(f"loc_{loc.id}_v", ".jpg"), img_bytes
    )
    loc.reference_image_path = rel_path
    await db.commit()
    await db.refresh(loc)
    return _to_loc_out(loc)


@router.post("/tasks/{task_id}/approve-casting", response_model=VideoTaskOut)
async def approve_casting_stage(task_id: int, db: AsyncSession = Depends(get_db)):
    """卡点 A 审核通过：放行进入 Audio-First 多角色对白配音 + 14 图融合锁全部首尾关键帧。"""
    task = await load_drama_task_full(db, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="剧情任务不存在")
    if task.status not in ("WAIT_CASTING", "FAILED"):
        raise HTTPException(status_code=400, detail=f"当前状态 {task.status} 不可确认定妆")
    task.status = "KEYFRAME_GEN"
    task.error_message = None
    task.progress_message = "定妆审核通过，正在合成各角色对白并 14 图融合锁定全部首尾帧..."
    await db.commit()
    loaded = await load_drama_task_full(db, task_id)
    return serialize_drama_task(loaded)


@router.patch("/tasks/{task_id}/dialogues/{dialogue_id}", response_model=ShotDialogueOut)
async def update_and_resynthesize_dialogue(
    task_id: int,
    dialogue_id: int,
    payload: ShotDialogueUpdate,
    db: AsyncSession = Depends(get_db),
):
    """修改某句台词/情绪/说话人，并自动重新配音 + 重新测算锁定该镜时长（保持 100% 音画同步）。"""
    dlg = await db.scalar(select(ShotDialogue).where(ShotDialogue.id == dialogue_id))
    if not dlg:
        raise HTTPException(status_code=404, detail="对白条目不存在")
    shot = await db.scalar(
        select(VideoShot)
        .options(selectinload(VideoShot.dialogues))
        .where(VideoShot.id == dlg.shot_id, VideoShot.task_id == task_id)
    )
    if not shot:
        raise HTTPException(status_code=404, detail="所属分镜不存在")
    task = await load_drama_task_full(db, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")

    updates = payload.model_dump(exclude_unset=True)
    for k, v in updates.items():
        setattr(dlg, k, v)

    char_map = {c.id: c for c in task.characters}
    ch = char_map.get(dlg.character_id) if dlg.character_id else None
    if ch and "speaker_name" not in updates:
        dlg.speaker_name = ch.name

    storage = get_storage()
    abs_line, rel_line = storage.allocate_path(
        "dialogues", f"task_{task_id}", unique_filename(f"s{shot.shot_index}_l{dlg.line_order}_v", ".wav")
    )
    dur, tts_cost, _ = await synthesize_character_line(
        text=dlg.text,
        voice_provider=ch.voice_provider if ch else task.tts_engine,
        voice_id=ch.voice_id if ch else "Kore",
        voice_style=ch.voice_style_prompt if ch else "",
        emotion_tag=dlg.emotion_tag,
        output_path=abs_line,
        language=task.language,
        gender=ch.gender if ch else "female",
    )
    dlg.audio_path = rel_line
    dlg.audio_duration_sec = Decimal(f"{dur:.2f}")
    dlg.cost_usd = Decimal(f"{tts_cost:.6f}")

    # 重新合并该镜全部对白并同步更新镜头时长
    all_lines = sorted(shot.dialogues, key=lambda x: x.line_order)
    line_paths = [storage.resolve_local_path(x.audio_path) for x in all_lines if x.audio_path]
    if line_paths:
        abs_merged, rel_merged = storage.allocate_path(
            "dialogues", f"task_{task_id}", unique_filename(f"shot{shot.shot_index}_merged_v", ".wav")
        )
        total_dur, offsets = await merge_shot_dialogue_audios(line_paths, abs_merged)
        shot.shot_audio_path = rel_merged
        shot.shot_audio_duration_sec = Decimal(f"{total_dur:.2f}")
        for x, (st_off, _) in zip([x for x in all_lines if x.audio_path], offsets):
            x.start_offset_sec = Decimal(f"{st_off:.2f}")
        max_cap = 10 if shot.render_mode == "ai_video" else 12
        shot.duration_sec = max(3, min(max_cap, int(math.ceil(total_dur + 0.35))))
    shot.narration_text = " ".join(x.text for x in all_lines if x.text.strip())
    await db.commit()
    await db.refresh(dlg)
    return _to_dialogue_out(dlg)


@router.post("/tasks/{task_id}/reassemble", response_model=VideoTaskOut)
async def reassemble_drama_video(task_id: int, db: AsyncSession = Depends(get_db)):
    """零费用一键重新总装成片（复用全部已生成镜头片段与对白，仅重跑零漂移 FFmpeg 三轨混音总装）。"""
    from app.services.drama_pipeline import run_drama_post_process_stage

    task = await load_drama_task_full(db, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="剧情任务不存在")
    if not any(s.clip_video_path for s in task.shots):
        raise HTTPException(status_code=400, detail="尚未生成任何镜头视频片段，无法重新总装")
    await run_drama_post_process_stage(db, task)
    loaded = await load_drama_task_full(db, task_id)
    return serialize_drama_task(loaded)


@router.post("/tasks/{task_id}/shots/{shot_id}/regenerate-clip", response_model=VideoTaskOut)
async def regenerate_single_drama_shot_clip(
    task_id: int,
    shot_id: int,
    refresh_tail_frame: bool = True,
    db: AsyncSession = Depends(get_db),
):
    """
    单镜视频局部重生成（其余合格镜头 100% 复用不重跑）：
    - 若为含商品镜头且 refresh_tail_frame=True，先基于本镜锁定首帧 + 官方商品实拍图生成零换手、得体着装的稳态尾帧；
    - 清空该镜旧 clip_video_path 并将任务切回 VIDEO_GEN，由异步 Worker 走 5 层刚体锁品 + M3 门禁重出该镜并自动重新总装成片！
    """
    from app.services.drama_pipeline import build_drama_shot_reference_bundle, _resolve_drama_image_provider
    from app.services.product_consistency_service import ensure_product_visual_dna

    task = await load_drama_task_full(db, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="剧情任务不存在")
    shot = next((s for s in task.shots if s.id == shot_id), None)
    if not shot:
        raise HTTPException(status_code=404, detail="分镜不存在")
    if not shot.first_frame_path:
        raise HTTPException(status_code=400, detail="该分镜尚未生成首帧")

    storage = get_storage()
    provider = GenAIProvider()
    if refresh_tail_frame and shot.include_product and shot.render_mode == "ai_video":
        await ensure_product_visual_dna(task, provider)
        # 统一首尾帧为首帧实际出镜角色，防止尾帧突增第二人触发换手变形
        ff_low = (shot.first_frame_prompt or "").lower()
        mentioned_ids = [
            c.id for c in task.characters if c.role_type != "narrator" and c.name and c.name.lower() in ff_low
        ]
        if len(mentioned_ids) == 1:
            shot.character_ids_json = mentioned_ids
        refs_last, block_last = build_drama_shot_reference_bundle(
            task, shot, frame_type="last", anchor_first_frame=True
        )
        steady_prompt = (
            f"{block_last}\nENDING STATE TO RENDER (RIGID PROP LOCK FROM IMAGE 1):\n"
            f"Keep the EXACT SAME person(s), camera framing, modest long-sleeve attire, and keep '{task.product.name}' "
            "resting in the EXACT SAME palm/spot and horizontal orientation facing camera as Image 1 — "
            "ZERO hand switching, ZERO rotation, ZERO extra people added; only transition facial expression naturally to a warm satisfied smile."
        )
        img_bytes, _ = await provider.generate_keyframe(
            prompt=steady_prompt,
            ref_image_paths=refs_last[:5],
            aspect_ratio=task.aspect_ratio,
            resolution=task.resolution,
            prompt_mode="drama",
            image_provider_override=_resolve_drama_image_provider(task, provider),
        )
        rel_last, _ = storage.save_bytes(
            "keyframes", f"task_{task.id}", unique_filename(f"shot{shot.shot_index}_last_steady", ".jpg"), img_bytes
        )
        shot.last_frame_path = rel_last

    shot.clip_video_path = None
    shot.status = "FRAME_READY"
    task.status = "VIDEO_GEN"
    task.locked_by = None
    task.locked_at = None
    task.error_message = None
    task.progress_pct = 75
    task.progress_message = f"正在按五层刚体锁品 + M3 门禁局部重生成第 {shot.act_number} 幕（镜头 {shot.shot_index}）视频并重新总装..."
    await db.commit()
    loaded = await load_drama_task_full(db, task_id)
    return serialize_drama_task(loaded)
