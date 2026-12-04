import asyncio
from decimal import Decimal
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.models.entities import BgmTrack
from app.schemas.dto import BgmGenerateRequest, BgmTrackOut
from app.services.audio_library_catalog import SFX_MOOD_OPTIONS, get_free_audio_catalog
from app.services.drama_audio_service import MOOD_BGM_PRESETS, generate_lyria_bgm_track
from app.services.ffmpeg_service import probe_media_duration
from app.services.storage import get_storage, unique_filename

router = APIRouter(prefix="/api/bgm", tags=["情绪背景音乐与免费音效库"])


def _to_bgm_out(b: BgmTrack) -> BgmTrackOut:
    storage = get_storage()
    return BgmTrackOut(
        id=b.id,
        name=b.name,
        mood_tag=b.mood_tag,
        source_type=b.source_type,
        prompt=b.prompt,
        file_path=b.file_path,
        audio_url=storage.to_media_url(b.file_path) or "",
        duration_sec=b.duration_sec,
        is_active=b.is_active,
        created_at=b.created_at,
    )


@router.get("/moods")
async def list_mood_presets():
    return [
        {"mood_tag": k, "label": v["name"].replace("内置·", ""), "default_prompt": v["lyria_prompt"]}
        for k, v in MOOD_BGM_PRESETS.items()
    ]


@router.get("/free-catalog")
async def get_free_royalty_catalog():
    """返回 YouTube Audio Library 免署名纯音乐歌单与 Mixkit 免版权商用 SFX 推荐目录。"""
    return get_free_audio_catalog()


@router.post("/upload-batch", response_model=list[BgmTrackOut])
async def upload_bgm_or_sfx_batch(
    mood_tag: str = Form(default="warm_daily"),
    asset_kind: str = Form(default="bgm"),
    files: list[UploadFile] = File(...),
    db: AsyncSession = Depends(get_db),
):
    """一次性批量上传多首本地免版权 BGM 或 SFX 音频（支持拖拽导入 YouTube Audio Library / Mixkit 素材）。"""
    if not files:
        raise HTTPException(status_code=400, detail="请至少选择 1 个音频文件")
    storage = get_storage()
    is_sfx = asset_kind == "sfx" or mood_tag.startswith("sfx_")
    valid_sfx_tags = {x["mood_tag"] for x in SFX_MOOD_OPTIONS}
    if is_sfx and mood_tag not in valid_sfx_tags:
        mood_tag = "sfx_whoosh"

    created: list[BgmTrack] = []
    for f in files:
        raw = await f.read()
        if not raw:
            continue
        orig_name = (f.filename or "audio.mp3").strip()
        lower = orig_name.lower()
        if lower.endswith(".wav"):
            ext = ".wav"
        elif lower.endswith(".m4a"):
            ext = ".m4a"
        elif lower.endswith(".ogg"):
            ext = ".ogg"
        else:
            ext = ".mp3"
        display_name = orig_name.rsplit(".", 1)[0][:120] or f"音频_{mood_tag}"
        sub_dir = f"sfx/{mood_tag}" if is_sfx else mood_tag
        rel_path, _ = storage.save_bytes("bgm", sub_dir, unique_filename(f"batch_{mood_tag}", ext), raw)
        dur = await asyncio.to_thread(probe_media_duration, storage.resolve_local_path(rel_path))
        track = BgmTrack(
            name=display_name,
            mood_tag=mood_tag,
            source_type="sfx_upload" if is_sfx else "user_upload",
            prompt="批量导入免版权素材（YouTube/Mixkit/本地）",
            file_path=rel_path,
            duration_sec=Decimal(f"{(dur if dur > 0 else (1.0 if is_sfx else 30.0)):.2f}"),
            is_active=True,
        )
        db.add(track)
        created.append(track)

    if not created:
        raise HTTPException(status_code=400, detail="未读取到有效音频文件内容")
    await db.commit()
    for t in created:
        await db.refresh(t)
    return [_to_bgm_out(t) for t in created]


@router.get("", response_model=list[BgmTrackOut])
async def list_bgm_tracks(db: AsyncSession = Depends(get_db)):
    rows = (
        await db.scalars(select(BgmTrack).where(BgmTrack.is_active.is_(True)).order_by(BgmTrack.id.desc()))
    ).all()
    return [_to_bgm_out(b) for b in rows]


@router.post("/upload", response_model=BgmTrackOut)
async def upload_bgm_track(
    name: str = Form(...),
    mood_tag: str = Form(default="warm_daily"),
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
):
    """上传本地免版权 MP3 / WAV 背景音乐入库（¥0 免费永久复用）。"""
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="音频文件不能为空")
    ext = ".wav" if (file.filename or "").lower().endswith(".wav") else ".mp3"
    storage = get_storage()
    rel_path, _ = storage.save_bytes("bgm", mood_tag, unique_filename(f"upload_{mood_tag}", ext), raw)
    dur = await asyncio.to_thread(probe_media_duration, storage.resolve_local_path(rel_path))
    track = BgmTrack(
        name=name.strip(),
        mood_tag=mood_tag,
        source_type="user_upload",
        prompt="",
        file_path=rel_path,
        duration_sec=Decimal(f"{(dur if dur > 0 else 30.0):.2f}"),
        is_active=True,
    )
    db.add(track)
    await db.commit()
    await db.refresh(track)
    return _to_bgm_out(track)


@router.post("/generate", response_model=BgmTrackOut)
async def generate_ai_bgm_track(payload: BgmGenerateRequest, db: AsyncSession = Depends(get_db)):
    """一键调用 Lyria 3.5 生成 30 秒原创情绪配乐并永久缓存入库复用。"""
    try:
        rel_path, dur = await generate_lyria_bgm_track(
            name=payload.name,
            mood_tag=payload.mood_tag,
            prompt=payload.prompt,
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Lyria 3.5 生成配乐失败: {exc}") from exc

    preset = MOOD_BGM_PRESETS.get(payload.mood_tag, MOOD_BGM_PRESETS["warm_daily"])
    track = BgmTrack(
        name=payload.name.strip(),
        mood_tag=payload.mood_tag,
        source_type="lyria_ai",
        prompt=payload.prompt.strip() or preset["lyria_prompt"],
        file_path=rel_path,
        duration_sec=Decimal(f"{dur:.2f}"),
        is_active=True,
    )
    db.add(track)
    await db.commit()
    await db.refresh(track)
    return _to_bgm_out(track)


@router.delete("/{track_id}")
async def delete_bgm_track(track_id: int, db: AsyncSession = Depends(get_db)):
    track = await db.scalar(select(BgmTrack).where(BgmTrack.id == track_id))
    if not track:
        raise HTTPException(status_code=404, detail="音乐曲目不存在")
    track.is_active = False
    await db.commit()
    return {"ok": True}
