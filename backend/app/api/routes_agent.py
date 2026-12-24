from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import PlainTextResponse, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db
from app.models.entities import AgentRun, BgmTrack
from app.schemas.dto import (
    AgentRunCreate,
    AgentRunOut,
    AgentSessionCreate,
    AgentSessionReply,
    SessionAssetEditRequest,
    SessionAudioSyncModeRequest,
    SessionRerenderAllRequest,
    ShotReworkRequest,
    SkillDetailOut,
    SkillSummaryOut,
)
from app.services.storage import get_storage, normalize_uploaded_image, unique_filename
from app.services.short_drama_skill_engine import (
    ConversationalShortDramaEngine,
    sync_legacy_agent_run_status,
)
from app.services.skill_agent import VideoSkillAgent
from app.services.skill_loader import SkillRegistry
from app.services.tiktok_product_video import TikTokDraftUnavailable


def _to_run_out(r: AgentRun) -> AgentRunOut:
    return AgentRunOut(
        id=r.id,
        user_prompt=r.user_prompt,
        selected_skill=r.selected_skill,
        skill_mode=r.skill_mode,
        product_id=r.product_id,
        task_id=r.task_id,
        status=r.status,
        current_stage=getattr(r, "current_stage", None) or "init",
        plan_json=r.plan_json or {},
        consistency_audit_json=r.consistency_audit_json or {},
        steps_trace_json=r.steps_trace_json or [],
        messages_json=getattr(r, "messages_json", None) or [],
        pending_questions_json=getattr(r, "pending_questions_json", None) or [],
        qa_report_json=r.qa_report_json or {},
        created_at=r.created_at,
        updated_at=r.updated_at,
    )

router = APIRouter(prefix="/api/agent", tags=["Skill-Driven 视频 Agent"])


@router.get("/providers")
async def get_media_provider_routing():
    """查询当前图片/视频/音频生成引擎路由优先级与 .env 全局默认配置。"""
    s = get_settings()
    default_vp = s.resolve_video_provider()
    default_tts = s.resolve_tts_engine()
    from app.services.gflow_provider import get_gflow_status_cached
    from app.services.hyperframes_service import is_hyperframes_available

    gflow_st = get_gflow_status_cached()

    return {
        "priority": s.media_provider_priority,
        "default_video_provider": default_vp,
        "default_tts_engine": default_tts,
        "hyperframes_available": is_hyperframes_available(),
        "prefer_cliproxy_script": bool(s.prefer_cliproxy_script),
        "cliproxy_script_model": s.cliproxy_script_model,
        "gflow_installed": bool(gflow_st.get("installed")),
        "gflow_auth_ok": bool(gflow_st.get("auth_ok")),
        "gflow_status_message": str(gflow_st.get("message") or ""),
        "minimax_configured": bool((s.minimax_api_key or "").strip()),
        "minimax_api_base": s.minimax_api_base,
        "minimax_image_model": s.minimax_image_model,
        "minimax_video_model": s.minimax_video_model,
        "minimax_fl2v_video_model": s.minimax_fl2v_video_model,
        "minimax_speech_model": s.minimax_speech_model,
        "minimax_music_model": s.minimax_music_model,
        "gemini_configured": bool((s.gemini_api_key or "").strip()),
        "gemini_image_model": s.gemini_image_model,
        "gemini_video_model": s.gemini_video_model,
        "prefer_cliproxy_image": bool(s.prefer_cliproxy_image),
        "cliproxy_configured": bool((s.cliproxy_api_base or "").strip() and (s.cliproxy_api_key or "").strip()),
        "cliproxy_api_base": s.cliproxy_api_base,
        "cliproxy_image_model": s.cliproxy_image_model,
        "cliproxy_fallback_image_model": s.cliproxy_fallback_image_model,
        "mock_ai_mode": s.mock_ai_mode,
        "strategy_label": (
            "默认 Google Flow (omni-1.2-flash 原生带音频 0ms 对口型) + CLIProxy 优先出图"
            if default_vp in ("gflow_first", "gflow_only")
            else (
                "优先 MiniMax 海螺（图片 + 视频 + 语音 + 配乐），额度不足/异常自动回退 Google Gemini"
                if s.media_provider_priority == "minimax_first"
                else (
                    "仅使用 Google Gemini（Omni 1.2 Flash 原生人声）"
                    if s.media_provider_priority == "gemini_only"
                    else "仅使用 MiniMax 海螺（图片 + 视频 + 语音 + 配乐，不消耗 Google 额度）"
                )
            )
        ),
    }


@router.get("/skills", response_model=list[SkillSummaryOut])
async def list_available_skills():
    registry = SkillRegistry()
    return [
        SkillSummaryOut(
            name=s.name,
            title=s.title,
            mode=s.mode,
            description=s.description,
            triggers=s.triggers,
            default_config=s.default_config,
            reference_files=s.reference_files,
            script_files=s.script_files,
        )
        for s in registry.list_skills()
    ]


@router.get("/skills/{skill_name}", response_model=SkillDetailOut)
async def get_skill_detail(skill_name: str):
    registry = SkillRegistry()
    s = registry.get_skill(skill_name)
    if not s:
        raise HTTPException(status_code=404, detail="Skill 不存在")
    return SkillDetailOut(
        name=s.name,
        title=s.title,
        mode=s.mode,
        description=s.description,
        triggers=s.triggers,
        default_config=s.default_config,
        reference_files=s.reference_files,
        script_files=s.script_files,
        instructions=s.instructions,
    )


@router.get("/skills/{skill_name}/references/{filename}")
async def get_skill_reference(skill_name: str, filename: str):
    registry = SkillRegistry()
    try:
        content = registry.read_reference(skill_name, filename)
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"skill_name": skill_name, "filename": filename, "content": content}


@router.get("/runs", response_model=list[AgentRunOut])
async def list_agent_runs(db: AsyncSession = Depends(get_db)):
    rows = (await db.scalars(select(AgentRun).order_by(AgentRun.created_at.desc()).limit(50))).all()
    await sync_legacy_agent_run_status(db, list(rows))
    return [_to_run_out(r) for r in rows]


@router.post("/uploads")
async def upload_agent_reference_images(
    files: list[UploadFile] = File(...),
    kind: str = Form(default="product", pattern="^(product|company|logo|scene|other)$"),
):
    """在 /agent 对话窗口中直接上传产品图、公司/办公实景图或品牌 Logo 参考图。"""
    if not files:
        raise HTTPException(status_code=400, detail="请至少选择一张图片上传")
    storage = get_storage()
    uploaded: list[dict] = []
    for f in files[:8]:
        raw = await f.read()
        if not raw:
            continue
        try:
            norm_bytes, _md5, width, height, ext = normalize_uploaded_image(raw)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"图片【{f.filename or '未知文件'}】格式无效或已损坏: {exc}") from exc
        fname = unique_filename(f"agent_{kind}", ext)
        rel_path, _ = storage.save_bytes("agent_uploads", kind, fname, norm_bytes)
        uploaded.append({
            "rel_path": rel_path,
            "url": storage.to_media_url(rel_path) or "",
            "label": (f.filename or fname)[:120],
            "kind": kind,
            "width": width,
            "height": height,
        })
    if not uploaded:
        raise HTTPException(status_code=400, detail="未读取到有效图片内容")
    return {"items": uploaded}


@router.post("/sessions", response_model=AgentRunOut)
async def create_conversational_session(payload: AgentSessionCreate, db: AsyncSession = Depends(get_db)):
    """发起对话 + 选择交互式 Skill Agent 会话（支持直接上传产品图/公司图/填写公司名，默认 Google Flow omni-1.2-flash 原生音频，不用 MiniMax 音频）。"""
    engine = ConversationalShortDramaEngine()
    raw_tts = (payload.tts_engine or "").strip().lower()
    resolved_tts = raw_tts if raw_tts in ("edge_tts", "gemini_tts", "minimax_tts") else "edge_tts"
    refs = [item.model_dump() for item in (payload.reference_images or [])]
    if not (payload.user_prompt or "").strip() and not refs and not payload.reference_videos and not (payload.company_name or "").strip() and not (payload.product_name or "").strip() and not payload.product_id:
        raise HTTPException(status_code=400, detail="请输入视频需求，或上传产品/公司图片、填写公司/产品名称")
    try:
        run = await engine.start_session(
            db=db,
            user_prompt=payload.user_prompt,
            skill_name=payload.skill_name,
            product_id=payload.product_id,
            tts_engine=resolved_tts,
            company_name=payload.company_name,
            product_name=payload.product_name,
            reference_images=refs,
            reference_videos=[item.model_dump() for item in payload.reference_videos],
        )
    except TikTokDraftUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _to_run_out(run)


@router.post("/sessions/{run_id}/reply", response_model=AgentRunOut)
async def reply_conversational_session(
    run_id: int,
    payload: AgentSessionReply,
    db: AsyncSession = Depends(get_db),
):
    """提交交互式选择确认卡答案或自由文本局部修改指令（支持追加产品/公司参考图），推进 Skill Agent 对话制片。"""
    engine = ConversationalShortDramaEngine()
    refs = [item.model_dump() for item in (payload.reference_images or [])]
    try:
        run = await engine.handle_reply(
            db=db,
            run_id=run_id,
            message=payload.message,
            answers=payload.answers,
            reference_images=refs,
            sync=payload.sync,
            reference_videos=[item.model_dump() for item in payload.reference_videos],
        )
    except TikTokDraftUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _to_run_out(run)


@router.post("/sessions/{run_id}/rework-shot", response_model=AgentRunOut)
async def rework_session_shot(
    run_id: int,
    payload: ShotReworkRequest,
    db: AsyncSession = Depends(get_db),
):
    """规则 4：对不合格单镜进行局部精准返工（时间剪辑微调 ¥0 / 口型同步 / 动作重生成）并零漂移重拼全片。"""
    engine = ConversationalShortDramaEngine()
    try:
        run = await engine.rework_shot(
            db=db,
            run_id=run_id,
            segment_index=payload.segment_index,
            rework_type=payload.rework_type,
            lead_pause_sec=payload.lead_pause_sec,
            tail_pause_sec=payload.tail_pause_sec,
            video_trim_start_sec=payload.video_trim_start_sec,
            instruction=payload.instruction,
            sync=payload.sync,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _to_run_out(run)


@router.post("/sessions/{run_id}/edit-asset", response_model=AgentRunOut)
async def edit_session_asset(
    run_id: int,
    payload: SessionAssetEditRequest,
    db: AsyncSession = Depends(get_db),
):
    """修改重画角色定妆照、固定空场景或任意分段锁定首帧（支持重画首帧后自动重出该镜视频并重拼全片）。"""
    engine = ConversationalShortDramaEngine()
    try:
        run = await engine.edit_session_asset(
            db=db,
            run_id=run_id,
            asset_type=payload.asset_type,
            target_name=payload.target_name,
            segment_index=payload.segment_index,
            speaker=payload.speaker,
            character_names=payload.character_names,
            instruction=payload.instruction,
            also_rerender_video=payload.also_rerender_video,
            sync=payload.sync,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _to_run_out(run)


@router.post("/sessions/{run_id}/upload-asset", response_model=AgentRunOut)
async def upload_session_asset(
    run_id: int,
    asset_type: str = Form(..., pattern="^(character|location|first_frame)$"),
    target_name: str = Form(default=""),
    segment_index: int | None = Form(default=None),
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
):
    """上传本地图片直接替换角色定妆照、固定空场景或分镜锁定首帧（¥0 成本）。"""
    raw = await file.read()
    norm_bytes, *_ = normalize_uploaded_image(raw)
    engine = ConversationalShortDramaEngine()
    try:
        run = await engine.upload_session_asset(
            db=db,
            run_id=run_id,
            asset_type=asset_type,
            image_bytes=norm_bytes,
            target_name=target_name,
            segment_index=segment_index,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _to_run_out(run)


@router.post("/sessions/{run_id}/rerender-all", response_model=AgentRunOut)
async def rerender_all_session_shots(
    run_id: int,
    payload: SessionRerenderAllRequest,
    db: AsyncSession = Depends(get_db),
):
    """按当前最新修改后的定妆照、锁定首帧与语音时间轴，一键重新生成全片视频。"""
    engine = ConversationalShortDramaEngine()
    try:
        run = await engine.rerender_all_shots(db=db, run_id=run_id, sync=payload.sync)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _to_run_out(run)


@router.post("/sessions/{run_id}/resume", response_model=AgentRunOut)
async def resume_failed_session(
    run_id: int,
    payload: SessionRerenderAllRequest | None = None,
    db: AsyncSession = Depends(get_db),
):
    """断点续跑失败/中断的 Skill Agent 会话：完整保留已完成的定妆照、锁定首帧与已生成视频片段，仅继续未完成步骤。"""
    engine = ConversationalShortDramaEngine()
    try:
        run = await engine.resume_failed_session(
            db=db,
            run_id=run_id,
            sync=bool(payload.sync) if payload is not None else False,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _to_run_out(run)


@router.post("/sessions/{run_id}/audio-sync-mode", response_model=AgentRunOut)
async def switch_session_audio_sync_mode(
    run_id: int,
    payload: SessionAudioSyncModeRequest,
    db: AsyncSession = Depends(get_db),
):
    """¥0 本地秒级切换口型同步引擎（方案A: 固定声线+原声VAD自动裁头微变速 / 方案B: 保留视频原生人声0ms口型）并重拼新版成片。"""
    engine = ConversationalShortDramaEngine()
    try:
        run = await engine.switch_audio_sync_mode(
            db=db,
            run_id=run_id,
            audio_sync_mode=payload.audio_sync_mode,
            sync=payload.sync,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _to_run_out(run)


@router.post("/runs", response_model=AgentRunOut)
async def create_agent_run(payload: AgentRunCreate, db: AsyncSession = Depends(get_db)):
    agent = VideoSkillAgent()
    try:
        run = await agent.start_run(
            db=db,
            user_prompt=payload.user_prompt,
            product_id=payload.product_id,
            skill_name=payload.skill_name,
            platform=payload.platform,
            language=payload.language,
            aspect_ratio=payload.aspect_ratio,
            resolution=payload.resolution,
            render_strategy=payload.render_strategy,
            tts_engine=payload.tts_engine,
            bgm_mode=payload.bgm_mode,
            require_casting_review=payload.require_casting_review,
            require_frame_review=payload.require_frame_review,
            auto_execute=payload.auto_execute,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _to_run_out(run)


@router.get("/runs/{run_id}", response_model=AgentRunOut)
async def get_agent_run(run_id: int, db: AsyncSession = Depends(get_db)):
    run = await db.scalar(select(AgentRun).where(AgentRun.id == run_id))
    if not run:
        raise HTTPException(status_code=404, detail="Agent 运行记录不存在")
    await sync_legacy_agent_run_status(db, [run])
    return _to_run_out(run)


@router.post("/runs/{run_id}/cancel", response_model=AgentRunOut)
async def cancel_agent_run(run_id: int, db: AsyncSession = Depends(get_db)):
    """手动结束/终止正在执行或待确认的 Agent 任务（同时取消后台协程与关联底层 VideoTask）。"""
    engine = ConversationalShortDramaEngine()
    try:
        run = await engine.cancel_session(db=db, run_id=run_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return _to_run_out(run)


@router.delete("/runs/{run_id}")
async def delete_agent_run(run_id: int, db: AsyncSession = Depends(get_db)):
    """终止并删除指定的 Agent 对话记录。"""
    engine = ConversationalShortDramaEngine()
    try:
        await engine.delete_session(db=db, run_id=run_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"ok": True, "deleted_id": run_id}


@router.post("/runs/{run_id}/verify", response_model=AgentRunOut)
async def verify_agent_run_qa(run_id: int, db: AsyncSession = Depends(get_db)):
    agent = VideoSkillAgent()
    try:
        run = await agent.verify_run(db, run_id)
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _to_run_out(run)


@router.get("/runs/{run_id}/report")
async def download_delivery_report(run_id: int, db: AsyncSession = Depends(get_db)):
    """获取或下载中文《成片交付说明与偏差报告》Markdown 原文。"""
    run = await db.scalar(select(AgentRun).where(AgentRun.id == run_id))
    if not run:
        raise HTTPException(status_code=404, detail="Agent 运行记录不存在")
    md = (run.qa_report_json or {}).get("delivery_report_md")
    if not md:
        raise HTTPException(status_code=400, detail="该任务尚未执行 QA 质检，请先点击「运行交付 QA」生成报告")
    return PlainTextResponse(
        content=md,
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'inline; filename="delivery_report_run_{run_id}.md"'},
    )


@router.get("/runs/{run_id}/export-timeline")
async def export_agent_run_timeline(
    run_id: int,
    fmt: str = Query(default="fcpxml", pattern="^(fcpxml|premiere)$"),
    db: AsyncSession = Depends(get_db),
):
    """一键导出剪映/FCPX (.fcpxml 1.10) 或 Premiere (.xml FCP7) 专业剪辑工程时间轴。"""
    from pathlib import Path
    from app.services.genai_provider import _aspect_to_dimensions
    from app.services.storage import get_storage
    from app.services.timeline_export_service import (
        TimelineClipItem,
        build_fcpxml_1_10,
        build_premiere_fcp7_xml,
    )

    run = await db.scalar(select(AgentRun).where(AgentRun.id == run_id))
    if not run:
        raise HTTPException(status_code=404, detail="Agent 运行记录不存在")

    storage = get_storage()
    plan = run.plan_json or {}
    segments = plan.get("segments") or []
    clips: list[TimelineClipItem] = []

    for seg in segments:
        rel = seg.get("aligned_clip_rel_path") or seg.get("clip_rel_path")
        if not rel:
            continue
        p = storage.resolve_local_path(rel)
        if not p.exists():
            continue
        idx = seg.get("index") or (len(clips) + 1)
        spk = str(seg.get("speaker") or "")
        clips.append(
            TimelineClipItem(
                name=f"第{idx}镜·{spk or '画面'}",
                file_path=p,
                duration_sec=float(seg.get("exact_duration_sec") or seg.get("duration_sec") or 0.0),
                speaker=spk,
                subtitle_text=str(seg.get("line_text") or seg.get("scene_summary") or ""),
            )
        )

    if not clips:
        out_path_str = (run.qa_report_json or {}).get("output_video_path")
        if out_path_str and Path(out_path_str).exists():
            clips.append(
                TimelineClipItem(
                    name=str(plan.get("title") or f"agent_run_{run_id}"),
                    file_path=Path(out_path_str),
                    duration_sec=float((run.qa_report_json or {}).get("video_duration_sec") or 0.0),
                )
            )
    if not clips:
        raise HTTPException(status_code=400, detail="该会话尚未生成可导出的视频片段")

    bgm_row = await db.scalar(
        select(BgmTrack)
        .where(BgmTrack.is_active.is_(True), ~BgmTrack.mood_tag.startswith("sfx_"))
        .order_by(BgmTrack.id.asc())
        .limit(1)
    )
    bgm_abs = storage.resolve_local_path(bgm_row.file_path) if (bgm_row and bgm_row.file_path) else None
    if bgm_abs and not bgm_abs.exists():
        bgm_abs = None

    aspect = str(plan.get("aspect_ratio") or "9:16")
    width, height = _aspect_to_dimensions(aspect, "720p")
    proj_name = str(plan.get("title") or f"AI短剧_run_{run_id}")

    if fmt == "premiere":
        xml_text = build_premiere_fcp7_xml(proj_name, clips, width=width, height=height, fps=25, bgm_path=bgm_abs)
        filename = f"agent_run_{run_id}_premiere.xml"
    else:
        xml_text = build_fcpxml_1_10(proj_name, clips, width=width, height=height, fps=25, bgm_path=bgm_abs)
        filename = f"agent_run_{run_id}_jianying_fcpx.fcpxml"

    return Response(
        content=xml_text.encode("utf-8"),
        media_type="application/xml; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
