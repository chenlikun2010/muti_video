from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.database import get_db
from app.models.entities import ClientProfile, Product, ProductAsset, UserAccount
from app.schemas.dto import ProductAssetOut, ProductCreate, ProductOut, ProductUpdate
from app.services.auth_service import assert_client_access, get_optional_current_user
from app.services.knowledge_service import KnowledgeService
from app.services.storage import get_storage, normalize_uploaded_image, unique_filename

router = APIRouter(prefix="/api/products", tags=["商品与多图资产"])


def _to_product_out(product: Product, client_name: str = "") -> ProductOut:
    storage = get_storage()
    assets_out = [
        ProductAssetOut(
            id=a.id,
            product_id=a.product_id,
            asset_role=a.asset_role,
            original_filename=a.original_filename,
            local_path=a.local_path,
            media_url=storage.to_media_url(a.local_path) or "",
            cloud_uri=a.cloud_uri,
            file_md5=a.file_md5,
            width=a.width,
            height=a.height,
            sort_order=a.sort_order,
        )
        for a in sorted(product.assets, key=lambda x: x.sort_order)
    ]
    return ProductOut(
        id=product.id,
        client_id=product.client_id,
        client_name=client_name,
        sku=product.sku,
        name=product.name,
        category=product.category,
        description=product.description,
        brand_guidelines=product.brand_guidelines,
        created_at=product.created_at,
        assets=assets_out,
    )


def _check_product_tenant(user: UserAccount | None, product: Product) -> None:
    """多租户隔离校验：client_user 仅可读写归属于自身 client_id 的商品。"""
    if user is not None and user.role != "admin":
        if product.client_id is None or user.client_id is None or int(product.client_id) != int(user.client_id):
            raise HTTPException(status_code=403, detail="无权访问或修改其他客户的商品资料")


async def _sync_product_to_client_kb(db: AsyncSession, product: Product) -> None:
    if not product.client_id:
        return
    cli = await db.scalar(select(ClientProfile).where(ClientProfile.id == product.client_id))
    if not cli:
        return
    content = (
        f"商品名称：{product.name}\n"
        f"SKU：{product.sku}\n"
        f"类目：{product.category}\n"
        f"核心卖点与产品介绍：\n{product.description or '（暂无）'}\n"
        f"品牌视觉与使用规范：\n{product.brand_guidelines or '（暂无）'}"
    )
    await KnowledgeService().add_client_document(
        db,
        cli,
        title=f"[产品资料] {product.name} ({product.sku})",
        content_text=content,
        category="product_truth",
        tags=["product_sync", product.sku, product.category],
        source_type="product_sync",
    )


@router.get("/host-presets")
async def list_female_host_presets():
    """返回单品女主播口播带货模式可用的预设女主播形象与推荐音色列表。"""
    from app.services.host_anchor_service import FEMALE_HOST_PRESETS

    return FEMALE_HOST_PRESETS


@router.get("", response_model=list[ProductOut])
async def list_products(
    client_id: int | None = Query(default=None),
    unassigned_only: bool = Query(default=False),
    db: AsyncSession = Depends(get_db),
    user: UserAccount | None = Depends(get_optional_current_user),
):
    """按当前登录账号与客户维度隔离查询商品列表（client_user 强制仅可见本客户商品）。"""
    stmt = select(Product).options(selectinload(Product.assets)).order_by(Product.created_at.desc())
    if user is not None and user.role != "admin":
        if user.client_id is None:
            return []
        stmt = stmt.where(Product.client_id == user.client_id)
    elif unassigned_only:
        stmt = stmt.where(Product.client_id.is_(None))
    elif client_id is not None:
        stmt = stmt.where(Product.client_id == client_id)

    rows = (await db.scalars(stmt.limit(100))).all()
    cids = {p.client_id for p in rows if p.client_id is not None}
    cname_map: dict[int, str] = {}
    if cids:
        clis = (await db.scalars(select(ClientProfile).where(ClientProfile.id.in_(cids)))).all()
        cname_map = {c.id: c.name for c in clis}
    return [_to_product_out(p, cname_map.get(p.client_id or -1, "")) for p in rows]


@router.post("", response_model=ProductOut)
async def create_product(
    payload: ProductCreate,
    db: AsyncSession = Depends(get_db),
    user: UserAccount | None = Depends(get_optional_current_user),
):
    resolved_client_id = payload.client_id
    if user is not None and user.role != "admin":
        if user.client_id is None:
            raise HTTPException(status_code=403, detail="当前账号未绑定客户档案，无法创建商品")
        resolved_client_id = user.client_id
    elif resolved_client_id is not None:
        assert_client_access(user, resolved_client_id)

    cname = ""
    if resolved_client_id is not None:
        cli = await db.scalar(select(ClientProfile).where(ClientProfile.id == resolved_client_id))
        if not cli:
            raise HTTPException(status_code=404, detail=f"关联客户 #{resolved_client_id} 不存在")
        cname = cli.name

    product = Product(
        client_id=resolved_client_id,
        sku=payload.sku.strip(),
        name=payload.name.strip(),
        category=payload.category.strip() or "通用电商",
        description=payload.description.strip(),
        brand_guidelines=payload.brand_guidelines.strip(),
    )
    db.add(product)
    await db.commit()

    if payload.sync_to_kb and product.client_id:
        await _sync_product_to_client_kb(db, product)

    stmt = select(Product).options(selectinload(Product.assets)).where(Product.id == product.id)
    loaded = await db.scalar(stmt)
    return _to_product_out(loaded, cname)


@router.patch("/{product_id}", response_model=ProductOut)
async def update_product(
    product_id: int,
    payload: ProductUpdate,
    db: AsyncSession = Depends(get_db),
    user: UserAccount | None = Depends(get_optional_current_user),
):
    """更新客户商品介绍、SKU、类目、品牌规范或归属客户，支持同步刷新客户知识库。"""
    stmt = select(Product).options(selectinload(Product.assets)).where(Product.id == product_id)
    product = await db.scalar(stmt)
    if not product:
        raise HTTPException(status_code=404, detail="商品不存在")
    _check_product_tenant(user, product)

    if payload.sku is not None:
        product.sku = payload.sku.strip()
    if payload.name is not None:
        product.name = payload.name.strip()
    if payload.category is not None:
        product.category = payload.category.strip() or "通用电商"
    if payload.description is not None:
        product.description = payload.description.strip()
    if payload.brand_guidelines is not None:
        product.brand_guidelines = payload.brand_guidelines.strip()
    if payload.client_id is not None and (user is None or user.role == "admin"):
        product.client_id = payload.client_id

    await db.commit()
    if payload.sync_to_kb and product.client_id:
        await _sync_product_to_client_kb(db, product)

    loaded = await db.scalar(select(Product).options(selectinload(Product.assets)).where(Product.id == product_id))
    cname = ""
    if loaded and loaded.client_id:
        cli = await db.scalar(select(ClientProfile).where(ClientProfile.id == loaded.client_id))
        cname = cli.name if cli else ""
    return _to_product_out(loaded, cname)


@router.delete("/{product_id}")
async def delete_product(
    product_id: int,
    db: AsyncSession = Depends(get_db),
    user: UserAccount | None = Depends(get_optional_current_user),
):
    product = await db.scalar(select(Product).where(Product.id == product_id))
    if not product:
        raise HTTPException(status_code=404, detail="商品不存在")
    _check_product_tenant(user, product)
    await db.delete(product)
    await db.commit()
    return {"ok": True, "deleted_id": product_id}


@router.post("/{product_id}/assets", response_model=list[ProductAssetOut])
async def upload_product_assets(
    product_id: int,
    files: list[UploadFile] = File(...),
    roles: str = Form(default=""),
    db: AsyncSession = Depends(get_db),
    user: UserAccount | None = Depends(get_optional_current_user),
):
    """上传商品参考图（单商品最多 14 张，自动压缩与 MD5 去重）。"""
    stmt = select(Product).options(selectinload(Product.assets)).where(Product.id == product_id)
    product = await db.scalar(stmt)
    if not product:
        raise HTTPException(status_code=404, detail="商品不存在")
    _check_product_tenant(user, product)

    existing_count = len(product.assets)
    if existing_count + len(files) > 14:
        raise HTTPException(status_code=400, detail=f"Nano Banana 2.1 单商品最多融合 14 张参考图（当前已有 {existing_count} 张）")

    role_list = [r.strip() for r in roles.split(",") if r.strip()]
    existing_md5 = {a.file_md5 for a in product.assets}
    storage = get_storage()
    created: list[ProductAsset] = []

    for idx, upload in enumerate(files):
        raw = await upload.read()
        if not raw:
            continue
        try:
            norm_bytes, md5_hex, w, h, ext = normalize_uploaded_image(raw)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"图片 {upload.filename} 解析失败: {exc}") from exc

        if md5_hex in existing_md5:
            continue
        existing_md5.add(md5_hex)

        role = role_list[idx] if idx < len(role_list) else ("main" if existing_count + idx == 0 else "detail")
        rel_path, cloud_uri = storage.save_bytes(
            "uploads",
            f"product_{product_id}",
            unique_filename(f"ref_{existing_count + idx}", ext),
            norm_bytes,
        )
        asset = ProductAsset(
            product_id=product_id,
            asset_role=role,
            original_filename=upload.filename or f"image_{idx}.jpg",
            local_path=rel_path,
            cloud_uri=cloud_uri,
            file_md5=md5_hex,
            width=w,
            height=h,
            sort_order=existing_count + len(created),
        )
        db.add(asset)
        created.append(asset)

    await db.commit()
    for a in created:
        await db.refresh(a)

    return [
        ProductAssetOut(
            id=a.id,
            product_id=a.product_id,
            asset_role=a.asset_role,
            original_filename=a.original_filename,
            local_path=a.local_path,
            media_url=storage.to_media_url(a.local_path) or "",
            cloud_uri=a.cloud_uri,
            file_md5=a.file_md5,
            width=a.width,
            height=a.height,
            sort_order=a.sort_order,
        )
        for a in created
    ]


@router.post("/{product_id}/reference-video")
async def upload_product_reference_video(
    product_id: int,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
):
    """
    上传商品实拍使用参考视频（MP4/MOV/WebM）：
    1) 保存参考视频至本地存储；
    2) 本地 FFmpeg 均匀抽取最多 6 张真实操作关键帧并存入商品资产（asset_role='ref_video_frame'）；
    3) 调用多模态模型（优先 CLIProxy）提炼真实产品使用方式事实规范，写入商品 brand_guidelines 供后续分镜/生图/生视频严格遵循。
    """
    import asyncio
    import tempfile
    from pathlib import Path
    from app.services.reference_video_service import (
        analyze_reference_video_usage,
        extract_reference_video_keyframes,
    )

    stmt = select(Product).options(selectinload(Product.assets)).where(Product.id == product_id)
    product = await db.scalar(stmt)
    if not product:
        raise HTTPException(status_code=404, detail="商品不存在")

    raw = await file.read()
    if not raw or len(raw) < 1024:
        raise HTTPException(status_code=400, detail="上传的参考视频文件为空或损坏")
    if len(raw) > 150 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="参考视频大小不能超过 150MB")

    orig_name = file.filename or "reference_video.mp4"
    ext = Path(orig_name).suffix.lower()
    if ext not in (".mp4", ".mov", ".webm", ".m4v", ".mkv"):
        ext = ".mp4"

    storage = get_storage()
    vid_rel, _ = storage.save_bytes(
        "uploads",
        f"product_{product_id}",
        unique_filename("ref_video", ext),
        raw,
    )
    vid_abs = storage.resolve_local_path(vid_rel)

    existing_img_count = sum(1 for a in product.assets if a.asset_role != "ref_video")
    existing_md5 = {a.file_md5 for a in product.assets}
    # 留足名额（总图<=14，若已有图较多也至少保留 4 张参考视频演示帧，最多 6 张）
    max_new_frames = max(2, min(6, 14 - existing_img_count)) if existing_img_count < 14 else 0

    created_assets: list[ProductAsset] = []
    extracted_paths: list[Path] = []
    duration_sec = 0.0

    with tempfile.TemporaryDirectory(prefix="ref_vid_frames_") as tmp:
        raw_frames, duration_sec = await asyncio.to_thread(
            extract_reference_video_keyframes,
            vid_abs,
            Path(tmp),
            6,
        )
        if not raw_frames:
            raise HTTPException(status_code=400, detail="无法从该视频中解析画面帧，请确认视频编码正常（建议 H.264 MP4）")

        usage_summary = await analyze_reference_video_usage(
            frame_paths=raw_frames,
            product_name=product.name,
            product_description=product.description,
        )

        # 将抽取的关键帧标准化入库作为 ref_video_frame 资产（用于后续图生图严格参考握持与使用动作）
        for idx, fpath in enumerate(raw_frames[: max_new_frames or 0]):
            try:
                norm_bytes, md5_hex, w, h, f_ext = normalize_uploaded_image(fpath.read_bytes())
            except Exception:
                continue
            if md5_hex in existing_md5:
                continue
            existing_md5.add(md5_hex)
            rel_path, cloud_uri = storage.save_bytes(
                "uploads",
                f"product_{product_id}",
                unique_filename(f"ref_vframe_{idx + 1}", f_ext),
                norm_bytes,
            )
            asset = ProductAsset(
                product_id=product_id,
                asset_role="ref_video_frame",
                original_filename=f"{Path(orig_name).stem}_frame_{idx + 1}.jpg",
                local_path=rel_path,
                cloud_uri=cloud_uri,
                file_md5=md5_hex,
                width=w,
                height=h,
                sort_order=len(product.assets) + len(created_assets),
            )
            db.add(asset)
            created_assets.append(asset)
            extracted_paths.append(storage.resolve_local_path(rel_path))

    if usage_summary:
        tag = f"【参考视频真实使用方式】{usage_summary}"
        if tag not in (product.brand_guidelines or ""):
            product.brand_guidelines = (
                f"{product.brand_guidelines}\n{tag}".strip()
                if (product.brand_guidelines or "").strip()
                else tag
            )

    await db.commit()
    for a in created_assets:
        await db.refresh(a)

    return {
        "video_url": storage.to_media_url(vid_rel) or "",
        "video_path": vid_rel,
        "duration_sec": duration_sec,
        "usage_summary": usage_summary,
        "extracted_frames": [
            ProductAssetOut(
                id=a.id,
                product_id=a.product_id,
                asset_role=a.asset_role,
                original_filename=a.original_filename,
                local_path=a.local_path,
                media_url=storage.to_media_url(a.local_path) or "",
                cloud_uri=a.cloud_uri,
                file_md5=a.file_md5,
                width=a.width,
                height=a.height,
                sort_order=a.sort_order,
            )
            for a in created_assets
        ],
    }


@router.delete("/{product_id}/assets/{asset_id}")
async def delete_product_asset(
    product_id: int,
    asset_id: int,
    db: AsyncSession = Depends(get_db),
    user: UserAccount | None = Depends(get_optional_current_user),
):
    product = await db.scalar(select(Product).where(Product.id == product_id))
    if not product:
        raise HTTPException(status_code=404, detail="商品不存在")
    _check_product_tenant(user, product)
    asset = await db.scalar(
        select(ProductAsset).where(ProductAsset.id == asset_id, ProductAsset.product_id == product_id)
    )
    if not asset:
        raise HTTPException(status_code=404, detail="参考图不存在")
    await db.delete(asset)
    await db.commit()
    return {"ok": True}
