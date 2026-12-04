import io
import zipfile
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.models.entities import BatchJob, VideoTask
from app.schemas.dto import BatchJobOut
from app.services.batch_importer import generate_batch_excel_template, import_batch_spreadsheet
from app.services.storage import get_storage

router = APIRouter(prefix="/api/batches", tags=["批量导入与批次管理"])


@router.get("/template")
async def download_import_template():
    """下载标准电商批量导入 Excel 模板。"""
    data = generate_batch_excel_template()
    return StreamingResponse(
        io.BytesIO(data),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="ecommerce_video_batch_template.xlsx"'},
    )


@router.get("", response_model=list[BatchJobOut])
async def list_batches(db: AsyncSession = Depends(get_db)):
    rows = (await db.scalars(select(BatchJob).order_by(BatchJob.created_at.desc()).limit(50))).all()
    return [BatchJobOut.model_validate(b) for b in rows]


@router.post("/import", response_model=BatchJobOut)
async def import_batch(
    spreadsheet: UploadFile = File(..., description="CSV 或 XLSX 批量任务表"),
    images_zip: UploadFile | None = File(default=None, description="商品参考图 ZIP 压缩包"),
    batch_name: str = Form(default=""),
    platform: str = Form(default="douyin"),
    billing_tier: str = Form(default="batch"),
    resolution: str = Form(default="720p"),
    aspect_ratio: str = Form(default="9:16"),
    render_strategy: str = Form(default="hybrid"),
    require_frame_review: bool = Form(default=True),
    budget_cap_usd: float = Form(default=10.0),
    db: AsyncSession = Depends(get_db),
):
    sheet_bytes = await spreadsheet.read()
    zip_bytes = await images_zip.read() if images_zip else None
    try:
        batch = await import_batch_spreadsheet(
            db=db,
            batch_name=batch_name,
            sheet_filename=spreadsheet.filename or "batch.xlsx",
            sheet_bytes=sheet_bytes,
            images_zip_bytes=zip_bytes,
            default_platform=platform,
            billing_tier=billing_tier,
            resolution=resolution,
            default_aspect_ratio=aspect_ratio,
            default_render_strategy=render_strategy,
            require_frame_review=require_frame_review,
            budget_cap_usd=budget_cap_usd,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return BatchJobOut.model_validate(batch)


@router.post("/{batch_id}/resume", response_model=BatchJobOut)
async def resume_paused_batch(
    batch_id: int,
    new_budget_cap_usd: float | None = Form(default=None),
    db: AsyncSession = Depends(get_db),
):
    """解除预算熔断并可选调高预算上限。"""
    batch = await db.scalar(select(BatchJob).where(BatchJob.id == batch_id))
    if not batch:
        raise HTTPException(status_code=404, detail="批次不存在")
    if new_budget_cap_usd is not None:
        from decimal import Decimal

        batch.budget_cap_usd = Decimal(f"{new_budget_cap_usd:.4f}")
    batch.status = "RUNNING"
    await db.commit()
    await db.refresh(batch)
    return BatchJobOut.model_validate(batch)


@router.get("/{batch_id}/export-zip")
async def export_batch_videos_zip(batch_id: int, db: AsyncSession = Depends(get_db)):
    """将指定批次已完成的全部成片 MP4 一键打包为 ZIP 下载。"""
    tasks = (
        await db.scalars(
            select(VideoTask).where(
                VideoTask.batch_job_id == batch_id,
                VideoTask.status == "COMPLETED",
                VideoTask.output_video_path.is_not(None),
            )
        )
    ).all()
    if not tasks:
        raise HTTPException(status_code=404, detail="该批次尚无已完成的成片可导出")

    storage = get_storage()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        for t in tasks:
            abs_path = storage.resolve_local_path(t.output_video_path)
            if abs_path.exists():
                zf.write(abs_path, arcname=abs_path.name)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="batch_{batch_id}_videos.zip"'},
    )
