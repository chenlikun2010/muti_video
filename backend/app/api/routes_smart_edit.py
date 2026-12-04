"""素材智能剪辑与产品脚本包装 REST API（基于 claude-video-editing 规范）。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.models.entities import SmartEditJob
from app.schemas.dto import (
    SmartEditFeedbackRequest,
    SmartEditJobCreate,
    SmartEditJobOut,
    SmartEditRenderRequest,
    SmartEditScriptUpdate,
    SmartEditUploadedMediaItem,
)
from app.services.ffmpeg_service import probe_media_duration
from app.services.media_qc_service import probe_video_stream_metadata
from app.services.smart_video_edit_service import (
    _build_chapters_from_edl,
    _normalize_and_guard_edl_segments,
    analyze_and_generate_smart_script,
    apply_feedback_to_smart_script,
    render_smart_edit_job,
    run_smart_edit_background_pipeline,
    run_smart_edit_background_render,
)
from app.services.storage import get_storage, normalize_uploaded_image, unique_filename

router = APIRouter(prefix="/api/smart-edit", tags=["素材智能剪辑与产品脚本包装"])

_ALLOWED_VIDEO_EXTS = {".mp4", ".mov", ".webm", ".m4v", ".mkv"}
_ALLOWED_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}


def _to_job_out(job: SmartEditJob) -> SmartEditJobOut:
    storage = get_storage()
    deliverables = dict(job.deliverables_json or {})
    for key_rel, key_url in (
        ("fcpxml_rel_path", "fcpxml_url"),
        ("premiere_xml_rel_path", "premiere_xml_url"),
        ("cut_sheet_rel_path", "cut_sheet_url"),
        ("broll_sheet_rel_path", "broll_sheet_url"),
        ("publish_info_rel_path", "publish_info_url"),
    ):
        if deliverables.get(key_rel):
            deliverables[key_url] = storage.to_media_url(deliverables[key_rel])

    img_rels = list(job.product_image_rel_paths_json or [])
    return SmartEditJobOut(
        id=job.id,
        title=job.title,
        product_id=job.product_id,
        task_id=job.task_id,
        product_name=job.product_name,
        product_description=job.product_description,
        brand_name=job.brand_name or "",
        platform=job.platform,
        aspect_ratio=job.aspect_ratio,
        resolution=job.resolution,
        audio_mode=job.audio_mode,
        tts_engine=job.tts_engine,
        voice_name=job.voice_name,
        visual_theme=job.visual_theme,
        bgm_mode=job.bgm_mode,
        bgm_track_id=job.bgm_track_id,
        enable_sfx=job.enable_sfx,
        target_duration_sec=job.target_duration_sec,
        source_videos_json=job.source_videos_json or [],
        srt_rel_path=job.srt_rel_path,
        srt_url=storage.to_media_url(job.srt_rel_path),
        logo_rel_path=job.logo_rel_path,
        logo_url=storage.to_media_url(job.logo_rel_path),
        product_image_rel_paths_json=img_rels,
        product_image_urls=[storage.to_media_url(r) or "" for r in img_rels if r],
        analysis_json=job.analysis_json or {},
        script_plan_json=job.script_plan_json or {},
        status=job.status,
        progress_pct=job.progress_pct,
        progress_message=job.progress_message,
        error_message=job.error_message,
        source_total_duration_sec=job.source_total_duration_sec,
        rough_cut_path=job.rough_cut_path,
        rough_cut_url=storage.to_media_url(job.rough_cut_path),
        output_video_path=job.output_video_path,
        output_video_url=storage.to_media_url(job.output_video_path),
        output_duration_sec=job.output_duration_sec,
        deliverables_json=deliverables,
        qc_report_json=job.qc_report_json or {},
        created_at=job.created_at,
        updated_at=job.updated_at,
    )


@router.post("/uploads", response_model=list[SmartEditUploadedMediaItem])
async def upload_smart_edit_media(
    files: list[UploadFile] = File(...),
    media_kind: str = Form(default="video"),
):
    """上传导入的原视频（支持多段）、可选 .srt 字幕、品牌 Logo 或产品参考图。"""
    if media_kind not in ("video", "srt", "logo", "product_image"):
        raise HTTPException(status_code=400, detail="不支持的媒体类型")
    if not files:
        raise HTTPException(status_code=400, detail="请选择要上传的文件")

    storage = get_storage()
    items: list[SmartEditUploadedMediaItem] = []

    for f in files:
        orig_name = f.filename or "upload"
        ext = Path(orig_name).suffix.lower()
        raw = await f.read()
        if not raw:
            raise HTTPException(status_code=400, detail=f"文件为空: {orig_name}")

        if media_kind == "video":
            if ext not in _ALLOWED_VIDEO_EXTS:
                raise HTTPException(status_code=400, detail=f"仅支持 MP4/MOV/WEBM/M4V/MKV 视频格式: {orig_name}")
            fname = unique_filename(Path(orig_name).stem[:24] or "video", ext)
            rel_path, _ = storage.save_bytes("smart_edit", "uploads/videos", fname, raw)
            local_p = storage.resolve_local_path(rel_path)
            dur = await asyncio.to_thread(probe_media_duration, local_p)
            meta = await asyncio.to_thread(probe_video_stream_metadata, local_p)
            if not meta.get("has_video") or dur <= 0.1:
                local_p.unlink(missing_ok=True)
                raise HTTPException(status_code=400, detail=f"无法读取有效视频流: {orig_name}")
            items.append(
                SmartEditUploadedMediaItem(
                    rel_path=rel_path,
                    url=storage.to_media_url(rel_path) or "",
                    filename=orig_name,
                    media_kind="video",
                    duration_sec=round(dur, 2),
                    width=int(meta.get("width") or 0),
                    height=int(meta.get("height") or 0),
                    fps=float(meta.get("fps") or 30.0),
                    has_audio=bool(meta.get("has_audio")),
                )
            )
        elif media_kind == "srt":
            if ext not in (".srt", ".txt", ".vtt"):
                raise HTTPException(status_code=400, detail="字幕文件仅支持 .srt / .vtt / .txt")
            fname = unique_filename(Path(orig_name).stem[:24] or "sub", ext)
            rel_path, _ = storage.save_bytes("smart_edit", "uploads/subtitles", fname, raw)
            items.append(
                SmartEditUploadedMediaItem(
                    rel_path=rel_path,
                    url=storage.to_media_url(rel_path) or "",
                    filename=orig_name,
                    media_kind="srt",
                )
            )
        else:
            if ext not in _ALLOWED_IMAGE_EXTS:
                raise HTTPException(status_code=400, detail=f"图片仅支持 JPG/PNG/WEBP: {orig_name}")
            if media_kind == "logo" and ext == ".png":
                # 保留透明底 PNG Logo（符合 claude-video-editing 规范）
                fname = unique_filename(Path(orig_name).stem[:24] or "logo", ".png")
                rel_path, _ = storage.save_bytes("smart_edit", "uploads/logos", fname, raw)
                w, h = 0, 0
            else:
                norm_bytes, _md5, w, h, norm_ext = normalize_uploaded_image(raw)
                fname = unique_filename(Path(orig_name).stem[:24] or media_kind, norm_ext)
                rel_path, _ = storage.save_bytes("smart_edit", f"uploads/{media_kind}", fname, norm_bytes)
            items.append(
                SmartEditUploadedMediaItem(
                    rel_path=rel_path,
                    url=storage.to_media_url(rel_path) or "",
                    filename=orig_name,
                    media_kind=media_kind,
                    width=w,
                    height=h,
                )
            )
    return items


@router.get("/jobs", response_model=list[SmartEditJobOut])
async def list_smart_edit_jobs(
    limit: int = Query(default=40, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
):
    rows = (
        await db.scalars(
            select(SmartEditJob).order_by(SmartEditJob.created_at.desc()).limit(limit)
        )
    ).all()
    return [_to_job_out(r) for r in rows]


@router.get("/jobs/{job_id}", response_model=SmartEditJobOut)
async def get_smart_edit_job(job_id: int, db: AsyncSession = Depends(get_db)):
    job = await db.scalar(select(SmartEditJob).where(SmartEditJob.id == job_id))
    if not job:
        raise HTTPException(status_code=404, detail="智能剪辑任务不存在")
    return _to_job_out(job)


@router.post("/jobs", response_model=SmartEditJobOut)
async def create_smart_edit_job(payload: SmartEditJobCreate, db: AsyncSession = Depends(get_db)):
    """创建智能剪辑任务：导入原视频 + 产品描述 -> 生成剪辑脚本与 EDL（可选一键自动渲染成片）。"""
    storage = get_storage()
    src_videos: list[dict] = []
    for idx, rel in enumerate(payload.source_video_rel_paths):
        p = storage.resolve_local_path(rel)
        if not p.exists():
            raise HTTPException(status_code=400, detail=f"原视频不存在，请重新上传: {rel}")
        src_videos.append(
            {
                "index": idx,
                "filename": p.name,
                "rel_path": rel,
                "url": storage.to_media_url(rel),
            }
        )

    job = SmartEditJob(
        title=f"{payload.product_name} · 智能视频剪辑",
        product_id=payload.product_id,
        product_name=payload.product_name.strip(),
        product_description=payload.product_description.strip(),
        brand_name=payload.brand_name.strip(),
        platform=payload.platform,
        aspect_ratio=payload.aspect_ratio,
        resolution=payload.resolution,
        audio_mode=payload.audio_mode,
        tts_engine=payload.tts_engine,
        voice_name=payload.voice_name,
        visual_theme=payload.visual_theme,
        bgm_mode=payload.bgm_mode,
        bgm_track_id=payload.bgm_track_id,
        enable_sfx=payload.enable_sfx,
        target_duration_sec=payload.target_duration_sec,
        source_videos_json=src_videos,
        srt_rel_path=payload.srt_rel_path,
        logo_rel_path=payload.logo_rel_path,
        product_image_rel_paths_json=payload.product_image_rel_paths,
        script_plan_json={"user_notes": payload.user_notes.strip()} if payload.user_notes.strip() else {},
        status="ANALYZING",
        progress_pct=5,
        progress_message="任务已创建，正在解析导入视频与产品卖点...",
    )
    db.add(job)
    await db.commit()
    await db.refresh(job)

    if payload.sync:
        job = await analyze_and_generate_smart_script(db, job.id)
        if payload.auto_render and job.status == "SCRIPT_READY":
            job = await render_smart_edit_job(db, job.id)
        return _to_job_out(job)

    asyncio.create_task(
        run_smart_edit_background_pipeline(job.id, auto_render=payload.auto_render),
        name=f"smart-edit-init-{job.id}",
    )
    return _to_job_out(job)


@router.patch("/jobs/{job_id}/script", response_model=SmartEditJobOut)
async def update_smart_edit_script(
    job_id: int,
    payload: SmartEditScriptUpdate,
    db: AsyncSession = Depends(get_db),
):
    """前端可视化微调剪辑脚本、EDL 切点、卖点卡、音轨模式或视觉主题。"""
    job = await db.scalar(select(SmartEditJob).where(SmartEditJob.id == job_id))
    if not job:
        raise HTTPException(status_code=404, detail="智能剪辑任务不存在")
    if job.status in ("ANALYZING", "RENDERING"):
        raise HTTPException(status_code=409, detail="当前正在处理中，请等待当前步骤完成后再编辑")

    plan = dict(job.script_plan_json or {})
    if payload.main_title is not None:
        plan["main_title"] = payload.main_title.strip()
        job.title = payload.main_title.strip()[:250] or job.title
    if payload.alt_titles is not None:
        plan["alt_titles"] = [t.strip() for t in payload.alt_titles if t.strip()]
    if payload.summary_copy is not None:
        plan["summary_copy"] = payload.summary_copy.strip()
    if payload.hashtags is not None:
        plan["hashtags"] = [h.strip() for h in payload.hashtags if h.strip()]
    if payload.audio_mode is not None:
        job.audio_mode = payload.audio_mode
        if payload.audio_mode in ("keep_original", "ai_voiceover"):
            plan["audio_mode_resolved"] = payload.audio_mode
    if payload.visual_theme is not None:
        job.visual_theme = payload.visual_theme
    if payload.bgm_mode is not None:
        job.bgm_mode = payload.bgm_mode
    if payload.bgm_track_id is not None:
        job.bgm_track_id = payload.bgm_track_id
    if payload.enable_sfx is not None:
        job.enable_sfx = payload.enable_sfx
    if payload.edl_segments is not None:
        raw_segs = [s.model_dump() for s in payload.edl_segments]
        segs = _normalize_and_guard_edl_segments(
            raw_segs,
            list(job.source_videos_json or []),
            job.product_name,
            job.product_description,
        )
        plan["edl_segments"] = segs
        plan["chapters"] = _build_chapters_from_edl(segs)

    job.script_plan_json = plan
    if job.status == "FAILED":
        job.status = "SCRIPT_READY"
    job.progress_message = "剪辑脚本与 EDL 已保存，可点击执行智能剪辑渲染成片"
    await db.commit()
    await db.refresh(job)
    return _to_job_out(job)


@router.post("/jobs/{job_id}/feedback", response_model=SmartEditJobOut)
async def revise_script_with_feedback(
    job_id: int,
    payload: SmartEditFeedbackRequest,
    db: AsyncSession = Depends(get_db),
):
    """输入自然语言或时间码意见（如“删掉第2段”、“把第1段卖点改成超静音”），AI 自动调整 EDL。"""
    job = await db.scalar(select(SmartEditJob).where(SmartEditJob.id == job_id))
    if not job:
        raise HTTPException(status_code=404, detail="智能剪辑任务不存在")
    updated = await apply_feedback_to_smart_script(db, job_id, payload.feedback)
    return _to_job_out(updated)


@router.post("/jobs/{job_id}/render", response_model=SmartEditJobOut)
async def trigger_smart_edit_render(
    job_id: int,
    payload: SmartEditRenderRequest,
    db: AsyncSession = Depends(get_db),
):
    """对已确认的剪辑脚本执行智能剪辑、动效包装、混音与全套交付件导出。"""
    job = await db.scalar(select(SmartEditJob).where(SmartEditJob.id == job_id))
    if not job:
        raise HTTPException(status_code=404, detail="智能剪辑任务不存在")
    if job.status == "RENDERING":
        raise HTTPException(status_code=409, detail="任务正在渲染中，请稍候")

    if payload.sync:
        done = await render_smart_edit_job(db, job_id, compose_engine=payload.compose_engine)
        return _to_job_out(done)

    job.status = "RENDERING"
    job.progress_pct = 55
    job.progress_message = "已启动智能剪辑渲染流水线..."
    job.error_message = None
    await db.commit()
    await db.refresh(job)

    asyncio.create_task(
        run_smart_edit_background_render(job.id, compose_engine=payload.compose_engine),
        name=f"smart-edit-render-{job.id}",
    )
    return _to_job_out(job)


@router.get("/jobs/{job_id}/download/{artifact_kind}")
async def download_smart_edit_artifact(
    job_id: int,
    artifact_kind: str,
    db: AsyncSession = Depends(get_db),
):
    """一键下载精剪成片、粗剪对比片、剪映 FCPXML、Premiere XML、剪辑单 MD 或章节详情 TXT。"""
    job = await db.scalar(select(SmartEditJob).where(SmartEditJob.id == job_id))
    if not job:
        raise HTTPException(status_code=404, detail="智能剪辑任务不存在")

    storage = get_storage()
    deliver = job.deliverables_json or {}
    mapping = {
        "final_mp4": (job.output_video_path, f"smart_edit_{job.id}_final.mp4", "video/mp4"),
        "rough_mp4": (job.rough_cut_path, f"smart_edit_{job.id}_rough_cut.mp4", "video/mp4"),
        "fcpxml": (deliver.get("fcpxml_rel_path"), f"smart_edit_{job.id}.fcpxml", "application/xml"),
        "premiere": (deliver.get("premiere_xml_rel_path"), f"smart_edit_{job.id}_Premiere.xml", "application/xml"),
        "cut_sheet": (deliver.get("cut_sheet_rel_path"), f"smart_edit_{job.id}_剪辑单.md", "text/markdown; charset=utf-8"),
        "broll_sheet": (deliver.get("broll_sheet_rel_path"), f"smart_edit_{job.id}_Broll清单.md", "text/markdown; charset=utf-8"),
        "publish_info": (deliver.get("publish_info_rel_path"), f"smart_edit_{job.id}_标题与章节详情.txt", "text/plain; charset=utf-8"),
    }
    if artifact_kind not in mapping:
        raise HTTPException(status_code=400, detail=f"不支持的交付件类型: {artifact_kind}")

    rel_p, dl_name, media_type = mapping[artifact_kind]
    if not rel_p:
        raise HTTPException(status_code=404, detail="该交付件尚未生成，请先执行智能剪辑渲染")
    local_p = storage.resolve_local_path(str(rel_p))
    if not local_p.exists():
        raise HTTPException(status_code=404, detail="本地交付文件不存在")
    return FileResponse(path=str(local_p), filename=dl_name, media_type=media_type)


@router.delete("/jobs/{job_id}")
async def delete_smart_edit_job(job_id: int, db: AsyncSession = Depends(get_db)):
    job = await db.scalar(select(SmartEditJob).where(SmartEditJob.id == job_id))
    if not job:
        raise HTTPException(status_code=404, detail="智能剪辑任务不存在")
    await db.delete(job)
    await db.commit()
    return {"ok": True, "deleted_id": job_id}
