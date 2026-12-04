import csv
import io
import zipfile
from decimal import Decimal
from pathlib import Path
from openpyxl import Workbook, load_workbook
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.entities import BatchJob, Product, ProductAsset, VideoTask
from app.services.pricing import estimate_cost
from app.services.storage import get_storage, normalize_uploaded_image, unique_filename


TEMPLATE_HEADERS = [
    "sku",
    "product_name",
    "category",
    "description",
    "user_script",
    "image_files",
    "platform",
    "language",
    "aspect_ratio",
    "render_strategy",
]

SAMPLE_ROWS = [
    [
        "SKU-DY-001",
        "极简磨砂保温杯 500ml",
        "家居百货",
        "316不锈钢内胆、12小时长效保温、车载便携防漏、莫兰迪哑光质感",
        "",
        "cup_main.jpg;cup_detail.jpg",
        "douyin",
        "zh-CN",
        "9:16",
        "hybrid",
    ],
    [
        "SKU-TT-002",
        "GlowDrop Vitamin C Serum 30ml",
        "Beauty",
        "20% stable Vitamin C, lightweight non-sticky glow, dermatologist tested",
        "Tired of dull morning skin?\nWatch this 3-second glass-skin glow drop in action.\nGrab yours in the TikTok Shop cart today!",
        "serum_front.jpg;serum_dropper.jpg",
        "tiktok",
        "en-US",
        "9:16",
        "hybrid",
    ],
]


def generate_batch_excel_template() -> bytes:
    """生成标准电商批量建单 Excel 模板（含抖音与 TikTok 示例）。"""
    wb = Workbook()
    ws = wb.active
    ws.title = "批量视频任务表"
    ws.append(TEMPLATE_HEADERS)
    for row in SAMPLE_ROWS:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _parse_rows_from_spreadsheet(filename: str, content: bytes) -> list[dict[str, str]]:
    lower = filename.lower()
    rows: list[dict[str, str]] = []
    if lower.endswith(".csv"):
        text = content.decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(text))
        for r in reader:
            cleaned = {str(k).strip().lower(): (str(v).strip() if v is not None else "") for k, v in r.items() if k}
            if cleaned.get("sku") or cleaned.get("product_name"):
                rows.append(cleaned)
    elif lower.endswith((".xlsx", ".xlsm")):
        wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        ws = wb.active
        it = ws.iter_rows(values_only=True)
        headers = [str(h).strip().lower() if h is not None else "" for h in next(it, [])]
        for vals in it:
            item = {
                headers[i]: (str(vals[i]).strip() if i < len(vals) and vals[i] is not None else "")
                for i in range(len(headers))
                if headers[i]
            }
            if item.get("sku") or item.get("product_name"):
                rows.append(item)
    else:
        raise ValueError("仅支持 .csv 或 .xlsx 表格文件")
    return rows


async def import_batch_spreadsheet(
    db: AsyncSession,
    batch_name: str,
    sheet_filename: str,
    sheet_bytes: bytes,
    images_zip_bytes: bytes | None,
    default_platform: str,
    billing_tier: str,
    resolution: str,
    default_aspect_ratio: str,
    default_render_strategy: str,
    require_frame_review: bool,
    budget_cap_usd: float,
) -> BatchJob:
    """解析表格 + 可选 ZIP 图片包，一次性批量创建商品、资产、批次与视频任务。"""
    rows = _parse_rows_from_spreadsheet(sheet_filename, sheet_bytes)
    if not rows:
        raise ValueError("导入表格中没有有效数据行，请参考标准模板填写 sku 和 product_name")

    # 预解压图片字典（按 basename 忽略大小写匹配）
    zip_images: dict[str, bytes] = {}
    if images_zip_bytes:
        with zipfile.ZipFile(io.BytesIO(images_zip_bytes)) as zf:
            for info in zf.infolist():
                if info.is_dir() or info.filename.startswith("__MACOSX"):
                    continue
                base = Path(info.filename).name.lower()
                if base.endswith((".jpg", ".jpeg", ".png", ".webp")):
                    zip_images[base] = zf.read(info)

    est = estimate_cost(
        render_strategy=default_render_strategy,
        resolution=resolution,
        billing_tier=billing_tier,
        shot_count=3,
        task_count=len(rows),
    )

    batch = BatchJob(
        batch_name=batch_name or f"批量导入_{len(rows)}条",
        source_type="csv_import",
        platform=default_platform,
        billing_tier=billing_tier,
        resolution=resolution,
        aspect_ratio=default_aspect_ratio,
        render_strategy=default_render_strategy,
        require_frame_review=require_frame_review,
        budget_cap_usd=Decimal(f"{budget_cap_usd:.4f}"),
        estimated_cost_usd=Decimal(f"{est.total_usd:.4f}"),
        total_tasks=len(rows),
        status="RUNNING",
    )
    db.add(batch)
    await db.flush()

    storage = get_storage()
    for row in rows:
        sku = row.get("sku") or f"SKU-{batch.id}"
        name = row.get("product_name") or sku
        category = row.get("category") or "通用电商"
        desc = row.get("description") or ""
        user_script = row.get("user_script") or ""
        platform = row.get("platform") if row.get("platform") in ("douyin", "tiktok") else default_platform
        language = row.get("language") or ("en-US" if platform == "tiktok" else "zh-CN")
        aspect = row.get("aspect_ratio") if row.get("aspect_ratio") in ("9:16", "16:9", "1:1") else default_aspect_ratio
        strategy = row.get("render_strategy") if row.get("render_strategy") in ("hybrid", "all_ai") else default_render_strategy

        product = Product(sku=sku, name=name, category=category, description=desc)
        db.add(product)
        await db.flush()

        # 绑定最多 14 张参考图
        raw_files = row.get("image_files", "")
        file_names = [f.strip() for f in raw_files.replace(",", ";").split(";") if f.strip()][:14]
        for order, fname in enumerate(file_names):
            raw_bytes = zip_images.get(Path(fname).name.lower())
            if not raw_bytes:
                continue
            norm_bytes, md5_hex, w, h, ext = normalize_uploaded_image(raw_bytes)
            rel_path, cloud_uri = storage.save_bytes(
                "uploads", f"product_{product.id}", unique_filename(f"ref_{order}", ext), norm_bytes
            )
            db.add(
                ProductAsset(
                    product_id=product.id,
                    asset_role="main" if order == 0 else "detail",
                    original_filename=fname,
                    local_path=rel_path,
                    cloud_uri=cloud_uri,
                    file_md5=md5_hex,
                    width=w,
                    height=h,
                    sort_order=order,
                )
            )

        row_est = estimate_cost(
            render_strategy=strategy,
            resolution=resolution,
            billing_tier=billing_tier,
            shot_count=3,
            task_count=1,
        )
        from app.services.language_catalog import default_edge_voice_for_language

        default_voice = default_edge_voice_for_language(language, platform=platform)
        task = VideoTask(
            batch_job_id=batch.id,
            product_id=product.id,
            title=f"[{sku}] {name}",
            platform=platform,
            language=language,
            aspect_ratio=aspect,
            resolution=resolution,
            billing_tier=billing_tier,
            render_strategy=strategy,
            require_frame_review=require_frame_review,
            input_mode="custom_script" if user_script else "auto_script",
            user_script=user_script,
            voice_config_json={
                "enable_tts": True,
                "voice_name": default_voice,
                "rate": "+5%",
                "enable_subtitles": True,
                "keep_native_sfx": True,
            },
            estimated_cost_usd=Decimal(f"{row_est.per_task_usd:.4f}"),
            status="PENDING",
            progress_message="批量导入成功，等待调度执行",
        )
        db.add(task)

    await db.commit()
    await db.refresh(batch)
    return batch
