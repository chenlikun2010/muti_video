from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.models.entities import VideoTemplate
from app.schemas.dto import TemplateOut

router = APIRouter(prefix="/api/templates", tags=["电商分镜模板"])


@router.get("", response_model=list[TemplateOut])
async def list_templates(db: AsyncSession = Depends(get_db)):
    rows = (
        await db.scalars(
            select(VideoTemplate).where(VideoTemplate.is_active.is_(True)).order_by(VideoTemplate.id.asc())
        )
    ).all()
    return [TemplateOut.model_validate(r) for r in rows]
