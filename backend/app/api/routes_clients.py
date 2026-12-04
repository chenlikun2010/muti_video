"""出海客户档案、多店铺防关联、双引擎知识库（WeKnora 无头/MySQL）与美区 TikTok 合规预检 API。"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.database import get_db
from app.models.entities import ClientKbDoc, ClientProfile, ClientStore, UserAccount
from app.services.auth_service import (
    assert_client_access,
    get_optional_current_user,
    require_admin_user,
)
from app.services.knowledge_service import KnowledgeService
from app.services.us_tiktok_compliance import (
    run_us_tiktok_compliance_preflight,
    seed_us_tiktok_risk_policy_kb,
)

router = APIRouter(prefix="/api/clients", tags=["出海客户与美区风控知识库"])


class ClientCreateRequest(BaseModel):
    code: str = Field(default="", max_length=64)
    name: str = Field(..., min_length=1, max_length=128)
    brand_name: str = Field(default="", max_length=128)
    product_category: str = Field(default="general", max_length=64)
    target_markets: list[str] = Field(default_factory=lambda: ["US"])
    default_languages: list[str] = Field(default_factory=lambda: ["en-US"])
    kb_provider: str = Field(default="builtin_mysql", pattern="^(builtin_mysql|weknora)$")
    weknora_base_url: str | None = None
    weknora_api_key: str | None = None
    forbidden_words: list[str] = Field(default_factory=list)


class StoreCreateRequest(BaseModel):
    store_name: str = Field(..., min_length=1, max_length=128)
    platform: str = Field(default="tiktok_us", pattern="^(tiktok_us|amazon_us|tiktok_global)$")
    region: str = Field(default="US", max_length=16)
    proxy_profile_tag: str = Field(default="", max_length=128)
    daily_post_limit: int = Field(default=3, ge=1, le=20)


class KbDocCreateRequest(BaseModel):
    category: str = Field(
        default="product_truth",
        pattern="^(product_truth|brand_compliance|market_research|ad_creative_feedback)$",
    )
    title: str = Field(..., min_length=1, max_length=255)
    content_text: str = Field(..., min_length=1)
    tags: list[str] = Field(default_factory=list)


class KbSearchRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=500)
    top_k: int = Field(default=5, ge=1, le=15)
    include_shared_policy: bool = True


class CompliancePreflightRequest(BaseModel):
    text: str = Field(..., min_length=1)
    product_name: str = Field(default="")
    product_category: str = Field(default="general")
    client_id: int | None = None
    is_live_stream: bool = False


def _serialize_client(c: ClientProfile) -> dict[str, Any]:
    return {
        "id": c.id,
        "code": c.code,
        "name": c.name,
        "brand_name": c.brand_name,
        "product_category": c.product_category,
        "target_markets": c.target_markets_json or ["US"],
        "default_languages": c.default_languages_json or ["en-US"],
        "kb_provider": c.kb_provider,
        "weknora_kb_id": c.weknora_kb_id,
        "weknora_configured": bool(c.weknora_kb_id or c.weknora_base_url),
        "compliance_rules": c.compliance_rules_json or {},
        "is_active": c.is_active,
        "stores": [
            {
                "id": s.id,
                "store_name": s.store_name,
                "platform": s.platform,
                "region": s.region,
                "proxy_profile_tag": s.proxy_profile_tag,
                "daily_post_limit": s.daily_post_limit,
                "is_active": s.is_active,
            }
            for s in (c.stores or [])
        ],
        "created_at": c.created_at.isoformat() if c.created_at else None,
    }


def _serialize_doc(d: ClientKbDoc) -> dict[str, Any]:
    return {
        "id": d.id,
        "client_id": d.client_id,
        "category": d.category,
        "title": d.title,
        "content_text": d.content_text,
        "source_type": d.source_type,
        "weknora_doc_id": d.weknora_doc_id,
        "tags": d.tags_json or [],
        "is_shared": d.is_shared,
        "created_at": d.created_at.isoformat() if d.created_at else None,
    }


@router.get("/shared-policies")
async def list_shared_us_tiktok_policies(
    db: AsyncSession = Depends(get_db),
    _user: UserAccount | None = Depends(get_optional_current_user),
):
    """获取预装的《美区 TikTok 平台风控共享知识库（2026.12 版）》全部条款文档。"""
    await seed_us_tiktok_risk_policy_kb(db)
    rows = (
        await db.scalars(
            select(ClientKbDoc)
            .where(ClientKbDoc.is_shared.is_(True))
            .order_by(ClientKbDoc.id.asc())
        )
    ).all()
    return [_serialize_doc(r) for r in rows]


@router.post("/compliance/preflight")
async def preflight_us_tiktok_compliance(
    payload: CompliancePreflightRequest,
    db: AsyncSession = Depends(get_db),
    user: UserAccount | None = Depends(get_optional_current_user),
):
    """创作前/发布前美区 TikTok 6 道红线实时合规预检（供 /clients 与 /create 页面联动调用）。"""
    cat = payload.product_category
    client_rules: dict[str, Any] = {}
    if payload.client_id is not None:
        assert_client_access(user, payload.client_id)
        cli = await db.scalar(select(ClientProfile).where(ClientProfile.id == payload.client_id))
        if cli:
            if cat == "general" and cli.product_category:
                cat = cli.product_category
            client_rules = dict(cli.compliance_rules_json or {})
    return run_us_tiktok_compliance_preflight(
        text=payload.text,
        product_name=payload.product_name,
        product_category=cat,
        client_rules=client_rules,
        is_live_stream=payload.is_live_stream,
    )


@router.get("")
async def list_clients(
    db: AsyncSession = Depends(get_db),
    user: UserAccount | None = Depends(get_optional_current_user),
):
    """列出当前登录用户可见的出海客户档案（client_user 严格隔离，仅可见自己所属客户）。"""
    stmt = select(ClientProfile).options(selectinload(ClientProfile.stores)).order_by(ClientProfile.id.desc())
    if user is not None and user.role != "admin":
        if user.client_id is None:
            return []
        stmt = stmt.where(ClientProfile.id == user.client_id)
    rows = (await db.scalars(stmt)).all()
    return [_serialize_client(c) for c in rows]


@router.post("")
async def create_client(
    payload: ClientCreateRequest,
    db: AsyncSession = Depends(get_db),
    _admin: UserAccount | None = Depends(require_admin_user),
):
    """创建出海客户档案，并自动初始化独立知识库（支持 builtin_mysql 与 WeKnora 无头建库）。"""
    code = (payload.code or "").strip() or f"CLI-{uuid.uuid4().hex[:6].upper()}"
    exists = await db.scalar(select(ClientProfile).where(ClientProfile.code == code))
    if exists:
        raise HTTPException(status_code=409, detail=f"客户编码已存在: {code}")

    cli = ClientProfile(
        code=code,
        name=payload.name.strip(),
        brand_name=(payload.brand_name or payload.name).strip(),
        product_category=payload.product_category,
        target_markets_json=payload.target_markets or ["US"],
        default_languages_json=payload.default_languages or ["en-US"],
        kb_provider=payload.kb_provider,
        weknora_base_url=(payload.weknora_base_url or "").strip() or None,
        weknora_api_key=(payload.weknora_api_key or "").strip() or None,
        compliance_rules_json={"forbidden_words": [w.strip() for w in payload.forbidden_words if w.strip()]},
    )
    db.add(cli)
    await db.commit()
    await db.refresh(cli)

    kb_svc = KnowledgeService()
    provision_info = await kb_svc.provision_client_kb(db, cli)

    full_cli = await db.scalar(
        select(ClientProfile).options(selectinload(ClientProfile.stores)).where(ClientProfile.id == cli.id)
    )
    out = _serialize_client(full_cli or cli)
    out["kb_provision"] = provision_info
    return out


@router.post("/{client_id}/stores")
async def add_client_store(
    client_id: int,
    payload: StoreCreateRequest,
    db: AsyncSession = Depends(get_db),
    user: UserAccount | None = Depends(get_optional_current_user),
):
    """为指定客户添加海外防关联店铺档案（支持多 TK 店 + 多亚马逊店）。"""
    assert_client_access(user, client_id)
    cli = await db.scalar(select(ClientProfile).where(ClientProfile.id == client_id))
    if not cli:
        raise HTTPException(status_code=404, detail="客户不存在")
    store = ClientStore(
        client_id=client_id,
        store_name=payload.store_name.strip(),
        platform=payload.platform,
        region=payload.region.strip() or "US",
        proxy_profile_tag=payload.proxy_profile_tag.strip(),
        daily_post_limit=payload.daily_post_limit,
    )
    db.add(store)
    await db.commit()
    await db.refresh(store)
    return {
        "id": store.id,
        "client_id": store.client_id,
        "store_name": store.store_name,
        "platform": store.platform,
        "region": store.region,
        "proxy_profile_tag": store.proxy_profile_tag,
        "daily_post_limit": store.daily_post_limit,
        "is_active": store.is_active,
    }


@router.get("/{client_id}/kb/docs")
async def list_client_kb_docs(
    client_id: int,
    include_shared: bool = Query(default=False),
    db: AsyncSession = Depends(get_db),
    user: UserAccount | None = Depends(get_optional_current_user),
):
    assert_client_access(user, client_id)
    stmt = select(ClientKbDoc).where(ClientKbDoc.client_id == client_id).order_by(ClientKbDoc.id.desc())
    docs = (await db.scalars(stmt)).all()
    out = [_serialize_doc(d) for d in docs]
    if include_shared:
        shared = (
            await db.scalars(select(ClientKbDoc).where(ClientKbDoc.is_shared.is_(True)).order_by(ClientKbDoc.id.asc()))
        ).all()
        out.extend(_serialize_doc(s) for s in shared)
    return out


@router.post("/{client_id}/kb/docs")
async def add_client_kb_doc(
    client_id: int,
    payload: KbDocCreateRequest,
    db: AsyncSession = Depends(get_db),
    user: UserAccount | None = Depends(get_optional_current_user),
):
    """录入客户专属知识文档（自动同步至 WeKnora 无头知识库或本地 MySQL）。"""
    assert_client_access(user, client_id)
    cli = await db.scalar(select(ClientProfile).where(ClientProfile.id == client_id))
    if not cli:
        raise HTTPException(status_code=404, detail="客户不存在")
    kb_svc = KnowledgeService()
    doc = await kb_svc.add_client_document(
        db,
        cli,
        title=payload.title,
        content_text=payload.content_text,
        category=payload.category,
        tags=payload.tags,
        source_type="manual_note",
    )
    return _serialize_doc(doc)


@router.post("/{client_id}/kb/upload")
async def upload_client_kb_file(
    client_id: int,
    file: UploadFile = File(...),
    category: str = Form(default="product_truth"),
    db: AsyncSession = Depends(get_db),
    user: UserAccount | None = Depends(get_optional_current_user),
):
    """上传客户 Word (.docx/.doc) / PDF (.pdf) / Excel (.xlsx) / PPT (.pptx) / MD / TXT / CSV 知识文档并自动解析入库。"""
    from app.services.doc_parser_service import extract_document_text

    assert_client_access(user, client_id)
    cli = await db.scalar(select(ClientProfile).where(ClientProfile.id == client_id))
    if not cli:
        raise HTTPException(status_code=404, detail="客户不存在")
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="上传文件为空")
    fname = (file.filename or "客户资料.txt").strip()
    try:
        text_content, meta = extract_document_text(fname, raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"文档解析失败 ({fname}): {str(exc)[:200]}") from exc

    if not text_content.strip():
        raise HTTPException(
            status_code=400,
            detail="未能提取到有效文本内容（如为纯图片扫描版 PDF，请启用 WeKnora OCR 解析或提供可复制文本版）",
        )

    kb_svc = KnowledgeService()
    fmt_tag = str(meta.get("format") or "file")
    doc = await kb_svc.add_client_document(
        db,
        cli,
        title=fname[:255],
        content_text=text_content[:120000],
        category=category,
        tags=["file_upload", fmt_tag],
        source_type="file_upload",
    )
    out = _serialize_doc(doc)
    out["parse_meta"] = meta
    return out


@router.delete("/{client_id}/kb/docs/{doc_id}")
async def delete_client_kb_doc(
    client_id: int,
    doc_id: int,
    db: AsyncSession = Depends(get_db),
    user: UserAccount | None = Depends(get_optional_current_user),
):
    assert_client_access(user, client_id)
    doc = await db.scalar(
        select(ClientKbDoc).where(ClientKbDoc.id == doc_id, ClientKbDoc.client_id == client_id, ClientKbDoc.is_shared.is_(False))
    )
    if not doc:
        raise HTTPException(status_code=404, detail="文档不存在或不允许删除全局共享风控库")
    await db.delete(doc)
    await db.commit()
    return {"ok": True, "deleted_id": doc_id}


class ClaimProductsRequest(BaseModel):
    product_ids: list[int] = Field(..., min_length=1)


@router.post("/{client_id}/products/claim")
async def claim_unassigned_products_to_client(
    client_id: int,
    payload: ClaimProductsRequest,
    db: AsyncSession = Depends(get_db),
    _admin: UserAccount | None = Depends(require_admin_user),
):
    """管理员一键将历史未归属商品（client_id IS NULL）认领绑定到指定客户产品库。"""
    from app.models.entities import Product

    cli = await db.scalar(select(ClientProfile).where(ClientProfile.id == client_id))
    if not cli:
        raise HTTPException(status_code=404, detail="客户不存在")
    rows = (
        await db.scalars(
            select(Product).where(Product.id.in_(payload.product_ids), Product.client_id.is_(None))
        )
    ).all()
    for p in rows:
        p.client_id = client_id
    await db.commit()
    return {"ok": True, "client_id": client_id, "claimed_ids": [p.id for p in rows]}


@router.post("/{client_id}/kb/search")
async def search_client_kb(
    client_id: int,
    payload: KbSearchRequest,
    db: AsyncSession = Depends(get_db),
    user: UserAccount | None = Depends(get_optional_current_user),
):
    """在统一页面内执行客户知识库混合检索（WeKnora 无头 / MySQL 兜底 + 合并美区风控共享库）。"""
    assert_client_access(user, client_id)
    kb_svc = KnowledgeService()
    return await kb_svc.hybrid_retrieve(
        db,
        client_id=client_id,
        query=payload.query,
        top_k=payload.top_k,
        include_shared_policy=payload.include_shared_policy,
    )
