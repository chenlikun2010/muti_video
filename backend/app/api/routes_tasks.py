from decimal import Decimal
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import get_settings
from app.core.database import get_db
from app.models.entities import AgentRun, BgmTrack, Product, VideoShot, VideoTask
from app.schemas.dto import (
    BatchApproveRequest,
    CostEstimateOut,
    CostEstimateRequest,
    FrameRedrawRequest,
    VideoShotOut,
    VideoShotUpdate,
    VideoTaskCreate,
    VideoTaskOut,
)
from app.services.pipeline import redraw_single_keyframe
from app.services.pricing import estimate_cost
from app.services.storage import get_storage, normalize_uploaded_image, unique_filename

router = APIRouter(prefix="/api/tasks", tags=["视频任务与人工审帧"])


def _to_shot_out(shot: VideoShot) -> VideoShotOut:
    storage = get_storage()
    return VideoShotOut(
        id=shot.id,
        task_id=shot.task_id,
        shot_index=shot.shot_index,
        act_number=getattr(shot, "act_number", 1),
        render_mode=shot.render_mode,
        duration_sec=shot.duration_sec,
        ref_asset_ids_json=shot.ref_asset_ids_json or [],
        character_ids_json=getattr(shot, "character_ids_json", None) or [],
        location_id=getattr(shot, "location_id", None),
        include_product=getattr(shot, "include_product", True),
        bgm_mood=getattr(shot, "bgm_mood", "warm_daily"),
        overlay_badge_text=getattr(shot, "overlay_badge_text", ""),
        use_native_omni_dialogue=getattr(shot, "use_native_omni_dialogue", False),
        shot_audio_url=storage.to_media_url(getattr(shot, "shot_audio_path", None)),
        shot_audio_duration_sec=getattr(shot, "shot_audio_duration_sec", None),
        scene_summary=shot.scene_summary,
        first_frame_prompt=shot.first_frame_prompt,
        last_frame_prompt=shot.last_frame_prompt,
        camera_motion_prompt=shot.camera_motion_prompt,
        audio_sfx_prompt=shot.audio_sfx_prompt,
        narration_text=shot.narration_text,
        reuse_prev_last_frame=shot.reuse_prev_last_frame,
        first_frame_path=shot.first_frame_path,
        last_frame_path=shot.last_frame_path,
        first_frame_url=storage.to_media_url(shot.first_frame_path),
        last_frame_url=storage.to_media_url(shot.last_frame_path),
        clip_video_path=shot.clip_video_path,
        clip_video_url=storage.to_media_url(shot.clip_video_path),
        status=shot.status,
        cost_usd=shot.cost_usd,
    )


def _resolve_source_workbench(task: VideoTask, agent_run_id: int | None = None) -> str:
    """精确区分 5 大工作台来源：agent_skill / smart_edit / slideshow / drama_story / single_ecom。"""
    if agent_run_id is not None:
        return "agent_skill"
    if (getattr(task, "task_mode", None) or "") == "smart_edit" or task.render_strategy == "smart_edit":
        return "smart_edit"
    if task.render_strategy == "slideshow_only":
        return "slideshow"
    if (getattr(task, "task_mode", None) or "standard_ecom") == "drama_story":
        return "drama_story"
    return "single_ecom"


def _to_task_out(task: VideoTask, agent_run_id: int | None = None) -> VideoTaskOut:
    storage = get_storage()
    main_img = ""
    if task.product and task.product.assets:
        main_img = storage.to_media_url(task.product.assets[0].local_path) or ""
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
        require_casting_review=bool(getattr(task, "require_casting_review", True))
        if getattr(task, "require_casting_review", None) is not None
        else True,
        task_mode=getattr(task, "task_mode", None) or "standard_ecom",
        source_workbench=_resolve_source_workbench(task, agent_run_id=agent_run_id),
        agent_run_id=agent_run_id,
        story_premise=getattr(task, "story_premise", None) or "",
        tts_engine=getattr(task, "tts_engine", None) or "gemini_tts",
        bgm_mode=getattr(task, "bgm_mode", None) or "mood_auto",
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
        shots=[_to_shot_out(s) for s in sorted(task.shots, key=lambda x: x.shot_index)],
    )


@router.post("/estimate", response_model=CostEstimateOut)
async def estimate_video_cost(payload: CostEstimateRequest):
    return estimate_cost(
        render_strategy=payload.render_strategy,
        resolution=payload.resolution,
        billing_tier=payload.billing_tier,
        shot_count=payload.shot_count,
        ai_video_seconds=payload.ai_video_seconds,
        task_count=payload.task_count,
    )


@router.get("", response_model=list[VideoTaskOut])
async def list_tasks(
    status: str | None = Query(default=None),
    batch_job_id: int | None = Query(default=None),
    source_workbench: str | None = Query(default=None),
    limit: int = Query(default=60, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
):
    stmt = (
        select(VideoTask)
        .options(
            selectinload(VideoTask.product).selectinload(Product.assets),
            selectinload(VideoTask.shots),
        )
        .order_by(VideoTask.created_at.desc())
        .limit(limit)
    )
    if status:
        stmt = stmt.where(VideoTask.status == status)
    if batch_job_id is not None:
        stmt = stmt.where(VideoTask.batch_job_id == batch_job_id)
    rows = (await db.scalars(stmt)).all()
    task_ids = [t.id for t in rows]
    agent_map: dict[int, int] = {}
    if task_ids:
        pairs = (
            await db.execute(
                select(AgentRun.task_id, AgentRun.id).where(AgentRun.task_id.in_(task_ids))
            )
        ).all()
        for tid, run_id in pairs:
            if tid is not None:
                agent_map[int(tid)] = int(run_id)
    out = [_to_task_out(t, agent_run_id=agent_map.get(t.id)) for t in rows]
    if source_workbench:
        out = [x for x in out if x.source_workbench == source_workbench]
    return out


@router.post("", response_model=VideoTaskOut)
async def create_task(payload: VideoTaskCreate, db: AsyncSession = Depends(get_db)):
    product = await db.scalar(
        select(Product).options(selectinload(Product.assets)).where(Product.id == payload.product_id)
    )
    if not product:
        raise HTTPException(status_code=404, detail="商品不存在")
    if not product.assets:
        raise HTTPException(status_code=400, detail="请至少先为该商品上传 1 张产品图")

    if payload.render_strategy == "slideshow_only":
        est_shots = payload.voice_config.slide_count
    elif payload.render_strategy == "hyperframes_ecom":
        est_shots = max(3, min(8, int(payload.voice_config.slide_count or 4)))
    else:
        est_shots = 3
    est = estimate_cost(
        render_strategy=payload.render_strategy,
        resolution=payload.resolution,
        billing_tier=payload.billing_tier,
        shot_count=est_shots,
        task_count=1,
    )
    vc_dict = payload.voice_config.model_dump()
    vc_dict["video_provider"] = get_settings().resolve_video_provider(vc_dict.get("video_provider"))
    init_msg = "已加入队列，等待拆解分镜"
    if payload.render_strategy == "slideshow_only":
        init_msg = "图文视频任务已入队，等待 AI 策划产品卖点图与图生图"
    elif payload.render_strategy == "hyperframes_ecom":
        init_msg = "单品 100% 锁品动效任务已入队，等待 AI 拆解带货脚本并多图锁品绘制"
    task = VideoTask(
        product_id=payload.product_id,
        template_id=payload.template_id,
        title=payload.title.strip() or f"[{product.sku}] {product.name}",
        platform=payload.platform,
        language=payload.language,
        aspect_ratio=payload.aspect_ratio,
        resolution=payload.resolution,
        billing_tier=payload.billing_tier,
        render_strategy=payload.render_strategy,
        require_frame_review=payload.require_frame_review,
        input_mode=payload.input_mode,
        user_script=payload.user_script.strip(),
        voice_config_json=vc_dict,
        estimated_cost_usd=Decimal(f"{est.per_task_usd:.4f}"),
        status="PENDING",
        progress_pct=0,
        progress_message=init_msg,
    )
    db.add(task)
    await db.commit()

    stmt = (
        select(VideoTask)
        .options(selectinload(VideoTask.product).selectinload(Product.assets), selectinload(VideoTask.shots))
        .where(VideoTask.id == task.id)
    )
    loaded = await db.scalar(stmt)
    return _to_task_out(loaded)


@router.get("/{task_id}", response_model=VideoTaskOut)
async def get_task(task_id: int, db: AsyncSession = Depends(get_db)):
    stmt = (
        select(VideoTask)
        .options(selectinload(VideoTask.product).selectinload(Product.assets), selectinload(VideoTask.shots))
        .where(VideoTask.id == task_id)
    )
    task = await db.scalar(stmt)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    run_id = await db.scalar(select(AgentRun.id).where(AgentRun.task_id == task.id).limit(1))
    return _to_task_out(task, agent_run_id=int(run_id) if run_id is not None else None)


@router.patch("/{task_id}/shots/{shot_id}", response_model=VideoShotOut)
async def update_shot(
    task_id: int,
    shot_id: int,
    payload: VideoShotUpdate,
    db: AsyncSession = Depends(get_db),
):
    """可视化分镜编辑：修改文案、时长、切换 AI动态/静态运镜 或尾帧复用。"""
    shot = await db.scalar(select(VideoShot).where(VideoShot.id == shot_id, VideoShot.task_id == task_id))
    if not shot:
        raise HTTPException(status_code=404, detail="分镜不存在")
    updates = payload.model_dump(exclude_unset=True)
    for k, v in updates.items():
        setattr(shot, k, v)
    await db.commit()
    await db.refresh(shot)
    return _to_shot_out(shot)


@router.post("/{task_id}/shots/{shot_id}/redraw", response_model=VideoShotOut)
async def redraw_shot_frame(
    task_id: int,
    shot_id: int,
    payload: FrameRedrawRequest,
    db: AsyncSession = Depends(get_db),
):
    """人工审片墙：单帧微调重抽。"""
    try:
        shot = await redraw_single_keyframe(
            db,
            task_id=task_id,
            shot_id=shot_id,
            frame_type=payload.frame_type,
            instruction=payload.instruction,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"重抽失败: {exc}") from exc
    return _to_shot_out(shot)


@router.post("/{task_id}/shots/{shot_id}/replace-frame", response_model=VideoShotOut)
async def replace_shot_frame_with_local_image(
    task_id: int,
    shot_id: int,
    frame_type: str = Form(...),
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
):
    """人工审片墙：直接上传本地实拍图替换首帧或尾帧（¥0 费用）。"""
    if frame_type not in ("first", "last"):
        raise HTTPException(status_code=400, detail="frame_type 必须为 first 或 last")
    shot = await db.scalar(select(VideoShot).where(VideoShot.id == shot_id, VideoShot.task_id == task_id))
    if not shot:
        raise HTTPException(status_code=404, detail="分镜不存在")
    raw = await file.read()
    norm_bytes, _, _, _, ext = normalize_uploaded_image(raw)
    storage = get_storage()
    rel_path, cloud_uri = storage.save_bytes(
        "keyframes",
        f"task_{task_id}",
        unique_filename(f"shot{shot.shot_index}_{frame_type}_manual", ext),
        norm_bytes,
    )
    if frame_type == "first":
        shot.first_frame_path = rel_path
        shot.first_frame_cloud_uri = cloud_uri
    else:
        shot.last_frame_path = rel_path
        shot.last_frame_cloud_uri = cloud_uri
    shot.clip_video_path = None
    shot.status = "FRAME_READY"
    await db.commit()
    await db.refresh(shot)
    return _to_shot_out(shot)


@router.post("/{task_id}/approve", response_model=VideoTaskOut)
async def approve_task_for_video(task_id: int, db: AsyncSession = Depends(get_db)):
    """人工审帧通过，放行进入 Step 3 视频生成与后期总装。"""
    stmt = (
        select(VideoTask)
        .options(selectinload(VideoTask.product).selectinload(Product.assets), selectinload(VideoTask.shots))
        .where(VideoTask.id == task_id)
    )
    task = await db.scalar(stmt)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task.status not in ("WAIT_REVIEW", "FAILED"):
        raise HTTPException(status_code=400, detail=f"当前状态 {task.status} 不可直接放行")
    task.status = "VIDEO_GEN"
    task.error_message = None
    task.progress_message = "审帧通过，已排队等待生成视频片段"
    await db.commit()
    await db.refresh(task)
    return _to_task_out(task)


@router.post("/{task_id}/reassemble", response_model=VideoTaskOut)
async def reassemble_task(
    task_id: int,
    compose_engine: str = Query(default="hyperframes", pattern="^(hyperframes|ffmpeg)$"),
    db: AsyncSession = Depends(get_db),
):
    """零 API 费用重新合成成片（保留已有首帧与视频片段，支持一键用 HyperFrames 动效混排重新合成 + FFmpeg 质检）。"""
    stmt = (
        select(VideoTask)
        .options(selectinload(VideoTask.product).selectinload(Product.assets), selectinload(VideoTask.shots))
        .where(VideoTask.id == task_id)
    )
    task = await db.scalar(stmt)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    vc = dict(task.voice_config_json or {})
    vc["compose_engine"] = compose_engine
    if compose_engine == "hyperframes":
        vc["_force_hyperframes"] = True
    else:
        vc["_force_hyperframes"] = False
    task.voice_config_json = vc
    task.status = "POST_PROCESS"
    task.progress_pct = 86
    task.error_message = None
    task.progress_message = (
        "已提交 HyperFrames 重新合成（含 AI 动态片段与锁品动效混排 + FFmpeg 物理质检，¥0 费用）"
        if compose_engine == "hyperframes"
        else "已提交 FFmpeg 重新合成与物理质检（¥0 费用）"
    )
    await db.commit()
    await db.refresh(task)
    return _to_task_out(task)


@router.post("/batch-approve")
async def batch_approve_tasks(payload: BatchApproveRequest, db: AsyncSession = Depends(get_db)):
    """人工审片墙：一键批量放行多条已审核任务。"""
    rows = (
        await db.scalars(
            select(VideoTask).where(VideoTask.id.in_(payload.task_ids), VideoTask.status == "WAIT_REVIEW")
        )
    ).all()
    for t in rows:
        t.status = "VIDEO_GEN"
        t.progress_message = "批量审帧通过，已排队等待生成视频片段"
    await db.commit()
    return {"approved_count": len(rows), "approved_ids": [t.id for t in rows]}


@router.post("/{task_id}/retry", response_model=VideoTaskOut)
async def retry_failed_task(task_id: int, db: AsyncSession = Depends(get_db)):
    """断点续传重试：自动保留已完成的关键帧和片段，绝不重复扣费。"""
    stmt = (
        select(VideoTask)
        .options(
            selectinload(VideoTask.product).selectinload(Product.assets),
            selectinload(VideoTask.shots),
            selectinload(VideoTask.characters),
            selectinload(VideoTask.locations),
        )
        .where(VideoTask.id == task_id)
    )
    task = await db.scalar(stmt)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")

    has_shots = bool(task.shots)
    all_frames_ready = has_shots and all(
        s.first_frame_path and (s.render_mode != "ai_video" or s.last_frame_path) for s in task.shots
    )
    is_drama_task = getattr(task, "task_mode", "standard_ecom") == "drama_story"
    casting_incomplete = is_drama_task and (
        any(c.role_type != "narrator" and c.appearance_prompt.strip() and not c.portrait_path for c in (task.characters or []))
        or any(loc.location_prompt.strip() and not loc.reference_image_path for loc in (task.locations or []))
    )
    task.locked_by = None
    task.locked_at = None
    task.error_message = None
    if all_frames_ready:
        task.status = "VIDEO_GEN"
    elif casting_incomplete:
        task.status = "CASTING_GEN"
    elif is_drama_task and has_shots:
        task.status = "KEYFRAME_GEN"
    else:
        task.status = "PENDING"
    task.progress_message = "已触发断点重试（自动跳过已完成步骤）"
    await db.commit()
    await db.refresh(task)
    return _to_task_out(task)


@router.post("/{task_id}/cancel", response_model=VideoTaskOut)
async def cancel_task(task_id: int, db: AsyncSession = Depends(get_db)):
    """手动结束/取消未完成的视频生产任务，立即释放队列锁并不再消耗后续 API 费用。"""
    stmt = (
        select(VideoTask)
        .options(selectinload(VideoTask.product).selectinload(Product.assets), selectinload(VideoTask.shots))
        .where(VideoTask.id == task_id)
    )
    task = await db.scalar(stmt)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task.status != "COMPLETED":
        task.status = "CANCELLED"
        task.locked_by = None
        task.locked_at = None
        task.progress_message = "用户已手动结束任务"
        await db.commit()
        await db.refresh(task)
    return _to_task_out(task)


@router.get("/{task_id}/download")
async def download_task_video(task_id: int, db: AsyncSession = Depends(get_db)):
    task = await db.scalar(select(VideoTask).where(VideoTask.id == task_id))
    if not task or not task.output_video_path:
        raise HTTPException(status_code=404, detail="成片尚未生成")
    abs_path = get_storage().resolve_local_path(task.output_video_path)
    if not abs_path.exists():
        raise HTTPException(status_code=404, detail="成片文件不存在")
    return FileResponse(path=str(abs_path), media_type="video/mp4", filename=abs_path.name)


@router.get("/{task_id}/export-timeline")
async def export_task_timeline(
    task_id: int,
    fmt: str = Query(default="fcpxml", pattern="^(fcpxml|premiere)$"),
    db: AsyncSession = Depends(get_db),
):
    """一键导出单品/剧情视频任务的分镜时间轴工程（剪映/FCPX .fcpxml 或 Premiere .xml）。"""
    from app.services.genai_provider import _aspect_to_dimensions
    from app.services.timeline_export_service import (
        TimelineClipItem,
        build_fcpxml_1_10,
        build_premiere_fcp7_xml,
    )

    stmt = select(VideoTask).options(selectinload(VideoTask.shots)).where(VideoTask.id == task_id)
    task = await db.scalar(stmt)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")

    storage = get_storage()
    clips: list[TimelineClipItem] = []
    for shot in sorted(task.shots, key=lambda s: s.shot_index):
        if not shot.clip_video_path:
            continue
        p = storage.resolve_local_path(shot.clip_video_path)
        if not p.exists():
            continue
        clips.append(
            TimelineClipItem(
                name=f"第{shot.shot_index}镜·{(shot.scene_summary or '')[:16]}",
                file_path=p,
                duration_sec=float(shot.duration_sec or 0),
                subtitle_text=shot.narration_text or "",
            )
        )
    if not clips and task.output_video_path:
        out_p = storage.resolve_local_path(task.output_video_path)
        if out_p.exists():
            clips.append(
                TimelineClipItem(
                    name=task.title or f"task_{task.id}",
                    file_path=out_p,
                    duration_sec=float(task.output_duration_sec or 0),
                )
            )
    if not clips:
        raise HTTPException(status_code=400, detail="该任务尚未生成可导出的视频片段")

    bgm_row = await db.scalar(
        select(BgmTrack)
        .where(BgmTrack.is_active.is_(True), ~BgmTrack.mood_tag.startswith("sfx_"))
        .order_by(BgmTrack.id.desc())
        .limit(1)
    )
    bgm_abs = storage.resolve_local_path(bgm_row.file_path) if (bgm_row and bgm_row.file_path) else None
    if bgm_abs and not bgm_abs.exists():
        bgm_abs = None

    width, height = _aspect_to_dimensions(task.aspect_ratio or "9:16", task.resolution or "720p")
    proj_name = task.title or f"AI视频_task_{task.id}"

    if fmt == "premiere":
        xml_text = build_premiere_fcp7_xml(proj_name, clips, width=width, height=height, fps=25, bgm_path=bgm_abs)
        filename = f"task_{task_id}_premiere.xml"
    else:
        xml_text = build_fcpxml_1_10(proj_name, clips, width=width, height=height, fps=25, bgm_path=bgm_abs)
        filename = f"task_{task_id}_jianying_fcpx.fcpxml"

    return Response(
        content=xml_text.encode("utf-8"),
        media_type="application/xml; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
