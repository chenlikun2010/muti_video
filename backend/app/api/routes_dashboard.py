from datetime import UTC, datetime
from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db
from app.models.entities import ApiUsageLog, VideoTask
from app.schemas.dto import DashboardSummaryOut
from app.services.ffmpeg_service import check_ffmpeg_capabilities

router = APIRouter(prefix="/api/dashboard", tags=["费用看板与系统健康"])


@router.get("/summary", response_model=DashboardSummaryOut)
async def get_dashboard_summary(db: AsyncSession = Depends(get_db)):
    settings = get_settings()
    rate = settings.usd_to_cny_rate
    now = datetime.now(UTC).replace(tzinfo=None)
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    month_start = today_start.replace(day=1)

    today_usd = float(
        await db.scalar(
            select(func.coalesce(func.sum(ApiUsageLog.estimated_cost_usd), 0)).where(
                ApiUsageLog.created_at >= today_start
            )
        )
        or 0
    )
    month_usd = float(
        await db.scalar(
            select(func.coalesce(func.sum(ApiUsageLog.estimated_cost_usd), 0)).where(
                ApiUsageLog.created_at >= month_start
            )
        )
        or 0
    )

    total_tasks = int(await db.scalar(select(func.count(VideoTask.id))) or 0)
    completed_tasks = int(
        await db.scalar(select(func.count(VideoTask.id)).where(VideoTask.status == "COMPLETED")) or 0
    )
    waiting_review_tasks = int(
        await db.scalar(
            select(func.count(VideoTask.id)).where(VideoTask.status.in_(["WAIT_CASTING", "WAIT_REVIEW"]))
        )
        or 0
    )
    running_tasks = int(
        await db.scalar(
            select(func.count(VideoTask.id)).where(
                VideoTask.status.in_(["PENDING", "SCRIPTING", "CASTING_GEN", "KEYFRAME_GEN", "VIDEO_GEN", "POST_PROCESS"])
            )
        )
        or 0
    )
    failed_tasks = int(
        await db.scalar(select(func.count(VideoTask.id)).where(VideoTask.status == "FAILED")) or 0
    )

    completed_cost_usd = float(
        await db.scalar(
            select(func.coalesce(func.sum(VideoTask.actual_cost_usd), 0)).where(
                VideoTask.status == "COMPLETED"
            )
        )
        or 0
    )
    avg_cost_cny = round((completed_cost_usd / completed_tasks) * rate, 2) if completed_tasks > 0 else 0.0

    ffmpeg_caps = check_ffmpeg_capabilities()
    return DashboardSummaryOut(
        today_cost_usd=round(today_usd, 4),
        today_cost_cny=round(today_usd * rate, 2),
        month_cost_usd=round(month_usd, 4),
        month_cost_cny=round(month_usd * rate, 2),
        total_tasks=total_tasks,
        completed_tasks=completed_tasks,
        waiting_review_tasks=waiting_review_tasks,
        running_tasks=running_tasks,
        failed_tasks=failed_tasks,
        avg_cost_cny=avg_cost_cny,
        usd_to_cny_rate=rate,
        system_status={
            "database_dialect": db.bind.dialect.name if db.bind else "mysql",
            "enterprise_mode": settings.gemini_enterprise,
            "api_key_configured": bool(settings.gemini_api_key),
            "mock_ai_mode": settings.mock_ai_mode,
            "script_model": settings.gemini_script_model,
            "image_model": settings.gemini_image_model,
            "video_model": settings.gemini_video_model,
            "ffmpeg_available": ffmpeg_caps["available"],
            "ffmpeg_ass_subtitles": ffmpeg_caps["ass_filter"],
            "storage_backend": settings.storage_backend,
        },
    )
