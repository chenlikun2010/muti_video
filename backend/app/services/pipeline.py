import asyncio
import logging
import math
import re
from decimal import Decimal
from pathlib import Path
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.entities import (
    ApiUsageLog,
    BatchJob,
    BgmTrack,
    Product,
    ProductAsset,
    VideoShot,
    VideoTask,
    VideoTemplate,
)
from app.services.ffmpeg_service import assemble_final_video, assemble_slideshow_video, render_ken_burns_clip
from app.services.genai_provider import GenAIProvider
from app.services.pricing import (
    SCRIPT_BASE_USD,
    check_and_trip_budget_cap,
    keyframe_unit_cost_usd,
    tier_multiplier,
    video_clip_cost_usd,
)
from app.services.storage import get_storage, unique_filename

logger = logging.getLogger(__name__)


async def _record_usage(
    db: AsyncSession,
    task: VideoTask,
    stage: str,
    model_id: str,
    cost_usd: float,
    input_tokens: int = 0,
    output_tokens: int = 0,
    cached_tokens: int = 0,
    latency_ms: int = 0,
    shot_id: int | None = None,
) -> None:
    cost_dec = Decimal(f"{cost_usd:.6f}")
    log = ApiUsageLog(
        task_id=task.id,
        shot_id=shot_id,
        stage=stage,
        model_id=model_id,
        billing_tier=task.billing_tier,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached_tokens=cached_tokens,
        estimated_cost_usd=cost_dec,
        latency_ms=latency_ms,
        http_status=200,
    )
    db.add(log)
    task.actual_cost_usd = Decimal(str(task.actual_cost_usd)) + Decimal(f"{cost_usd:.4f}")
    if task.batch_job_id:
        batch = await db.scalar(select(BatchJob).where(BatchJob.id == task.batch_job_id))
        if batch:
            batch.actual_cost_usd = Decimal(str(batch.actual_cost_usd)) + Decimal(f"{cost_usd:.4f}")


async def _sync_batch_counters(db: AsyncSession, batch_job_id: int | None) -> None:
    if not batch_job_id:
        return
    batch = await db.scalar(select(BatchJob).where(BatchJob.id == batch_job_id))
    if not batch:
        return
    total = await db.scalar(select(func.count(VideoTask.id)).where(VideoTask.batch_job_id == batch_job_id)) or 0
    done = await db.scalar(
        select(func.count(VideoTask.id)).where(
            VideoTask.batch_job_id == batch_job_id, VideoTask.status == "COMPLETED"
        )
    ) or 0
    failed = await db.scalar(
        select(func.count(VideoTask.id)).where(
            VideoTask.batch_job_id == batch_job_id, VideoTask.status == "FAILED"
        )
    ) or 0
    batch.total_tasks = total
    batch.completed_tasks = done
    batch.failed_tasks = failed
    if batch.status != "PAUSED_BUDGET" and total > 0:
        if done + failed >= total:
            batch.status = "COMPLETED" if failed == 0 else "PARTIAL_FAILED"
        else:
            batch.status = "RUNNING"


async def _load_task_full(db: AsyncSession, task_id: int) -> VideoTask | None:
    stmt = (
        select(VideoTask)
        .options(
            selectinload(VideoTask.product).selectinload(Product.assets),
            selectinload(VideoTask.shots),
        )
        .execution_options(populate_existing=True)
        .where(VideoTask.id == task_id)
    )
    return await db.scalar(stmt)


def _is_image_asset(asset: ProductAsset) -> bool:
    """过滤非图片资产与女主播人像照（仅保留商品本体实拍图与参考视频演示帧）。"""
    if (asset.asset_role or "").lower() in ("ref_video", "host_portrait"):
        return False
    ext = Path(asset.local_path or "").suffix.lower()
    return ext not in (".mp4", ".mov", ".webm", ".m4v", ".mkv")


def _resolve_shot_ref_paths(task: VideoTask, shot: VideoShot) -> list[Path]:
    storage = get_storage()
    assets = [a for a in task.product.assets if _is_image_asset(a)]
    asset_map = {a.id: a for a in assets}
    chosen: list[ProductAsset] = []
    if shot.ref_asset_ids_json:
        for aid in shot.ref_asset_ids_json:
            if aid in asset_map:
                chosen.append(asset_map[aid])
    if not chosen:
        chosen = list(assets[:14])
    return [storage.resolve_local_path(a.local_path) for a in chosen[:14]]


_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3040-\u30ff]")
_HANGUL_RE = re.compile(r"[\uac00-\ud7a3]")
_THAI_RE = re.compile(r"[\u0e00-\u0e7f]")
_WORD_RE = re.compile(r"[A-Za-z0-9\u00C0-\u024F\u1E00-\u1EFF]+")


def estimate_narration_duration_sec(text: str, language: str = "zh-CN") -> float:
    """
    Audio-First 预估单镜口播所需安全视频时长（秒），支持中/英/韩/日/德/马来/泰/越/印尼/西/法等全部语种：
    - 中文/日文按 ~4.3 字/秒；韩文按 ~4.6 音节/秒；泰文按 ~9.0 字符/秒；
    - 空格分词的拉丁语系（英/德/马来/越/印尼/西/法）按 ~2.3 词/秒；
    - 叠加标点停顿与 0.95s 开头+句尾安全留白，确保尾字绝不被切镜截断。
    """
    clean = (text or "").strip()
    if not clean:
        return 3.0
    cjk_cnt = len(_CJK_RE.findall(clean))
    hangul_cnt = len(_HANGUL_RE.findall(clean))
    thai_cnt = len(_THAI_RE.findall(clean))
    word_cnt = len(_WORD_RE.findall(clean))
    strong_punc = sum(clean.count(p) for p in ("。", "！", "？", "!", "?"))
    soft_punc = sum(clean.count(p) for p in ("，", "、", "；", ",", ";", "：", ":"))

    if hangul_cnt > 0:
        speech_sec = hangul_cnt / 4.6 + word_cnt / 2.4 + cjk_cnt / 4.3 + strong_punc * 0.30 + soft_punc * 0.18
    elif thai_cnt > 0:
        speech_sec = thai_cnt / 9.0 + word_cnt / 2.4 + strong_punc * 0.30 + soft_punc * 0.18
    elif cjk_cnt == 0 and word_cnt > 0:
        speech_sec = word_cnt / 2.3 + strong_punc * 0.30 + soft_punc * 0.18
    else:
        speech_sec = cjk_cnt / 4.3 + word_cnt / 2.6 + strong_punc * 0.32 + soft_punc * 0.20

    # 开头 0.25s + 句尾 0.70s 安全留白，确保尾字绝不被切镜截断
    total = speech_sec + 0.95
    return round(max(3.0, min(10.0, total)), 2)


async def run_scripting_stage(db: AsyncSession, task: VideoTask, provider: GenAIProvider) -> None:
    """Step 1: 智能分镜拆解（如已存在分镜则幂等跳过）。"""
    if task.shots:
        task.status = "KEYFRAME_GEN"
        task.progress_pct = 20
        task.progress_message = "复用已有分镜，准备锁定首尾关键帧"
        await db.commit()
        return

    task.progress_pct = 10
    task.progress_message = "Step 1/4：AI 正在根据商品图拆解电商分镜脚本..."
    await db.commit()

    script_cost = SCRIPT_BASE_USD * tier_multiplier(task.billing_tier)
    if not await check_and_trip_budget_cap(db, task.batch_job_id, script_cost):
        task.status = "PENDING"
        task.progress_message = "批次已触发预算熔断，暂停执行"
        await db.commit()
        return

    template = None
    if task.template_id:
        template = await db.scalar(select(VideoTemplate).where(VideoTemplate.id == task.template_id))
    vc = task.voice_config_json or {}
    is_slideshow = task.render_strategy == "slideshow_only"
    is_hf_ecom = task.render_strategy == "hyperframes_ecom"
    is_host_ugc = str(vc.get("presentation_mode") or "product_showcase").strip().lower() == "female_host_ugc"
    aroll_ai_video = bool(vc.get("aroll_ai_video", True))
    style_hints = {
        "cream_minimal": "小红书极简奶油风，柔和自然晨光，莫兰迪米白/浅木色桌面，干净高级留白",
        "studio_luxury": "高级商业棚拍质感，柔光箱轮廓高光，大理石/磨砂展台，杂志大片光影",
        "warm_home": "温馨居家生活场景，暖阳透过纱帘，真实居家桌面与使用手部互动",
        "tech_clean": "现代极客科技风，极简纯色柔光背景，突出金属光泽、按键与工业设计细节",
    }
    if is_slideshow:
        v_style = style_hints.get(str(vc.get("visual_style") or "cream_minimal"), style_hints["cream_minimal"])
        from app.services.language_catalog import get_language_spec

        slide_lang = get_language_spec(task.language, platform=task.platform)
        if task.platform == "tiktok" or not slide_lang.code.startswith("zh"):
            market_rule = (
                f"目标投放平台为海外 TikTok Shop（目标语种：{slide_lang.label} / {slide_lang.code}）。"
                f"所有场景布景必须贴合海外本土生活与商业摄影审美，画面描述中严禁出现任何中文文字、中文包装贴纸或国内平台水印；"
                f"每张卡片的 narration_text 必须 100% 使用地道自然的 {slide_lang.english_name}（{slide_lang.native_name}）撰写精炼卖点短标题，严禁出现任何中文字符。"
            )
        else:
            market_rule = (
                "目标投放平台为国内抖音/小红书，画面与卖点文案贴合国内种草与电商带货场景，narration_text 使用精炼中文卖点短标题。"
            )
        system_prompt = (
            f"请围绕商品卖点策划一组高颜值【图文轮播介绍卡片】（纯靠高清图生图卖点展示 + 舒缓背景音乐转化）。"
            f"{market_rule}"
            f"整体统一视觉风格：{v_style}。每张图展示不同角度/场景/核心卖点（封面吸睛、核心功能特写、细节材质、真实使用场景、开箱促单定格）。"
        )
        shot_count = max(3, min(10, int(vc.get("slide_count") or 5)))
    elif is_host_ugc:
        v_style = style_hints.get(str(vc.get("visual_style") or "warm_home"), style_hints["warm_home"])
        base_tpl = template.system_prompt if template else "请围绕商品核心卖点设计高转化 15 秒女主播手持口播带货脚本。"
        system_prompt = (
            f"{base_tpl}\n"
            "【女主播手持产品口播带货 · A-Roll + B-Roll 黄金 4 镜编排铁律】：\n"
            "- 第 1 镜（A-Roll 开场钩子，3~4秒）：女主播中景微笑面向镜头，自然手持真实商品举于胸前展示外观，直接抛出生活痛点与吸睛开场口播；\n"
            "- 第 2 镜（B-Roll 真实使用特写，4秒）：【严禁出现人脸！】纯手部近景严格按真实用法演示商品开机与核心功能操作，女主播以画外音顺畅讲解；\n"
            "- 第 3 镜（B-Roll 材质细节与卖点证言，3~4秒）：【严禁出现人脸！】商品细节、收纳/核心亮点的高清锁品特写，强化信任；\n"
            "- 第 4 镜（A-Roll 收尾促单，3~4秒）：同一位女主播回到中景微笑举起商品展示使用效果，自然点头引导点左下角下单。\n"
            f"整体画面基调：{v_style}。每镜口播文案 10~18 字，口语自然亲切像真实闺蜜分享。"
        )
        shot_count = max(3, min(6, int(vc.get("slide_count") or 4)))
    elif is_hf_ecom:
        v_style = style_hints.get(str(vc.get("visual_style") or "studio_luxury"), style_hints["studio_luxury"])
        base_tpl = template.system_prompt if template else "请围绕商品核心卖点设计高转化 15 秒电商短视频分镜。"
        system_prompt = (
            f"{base_tpl}\n"
            f"【HyperFrames 100% 锁品动效模式】：不调用 AI 视频扩散模型以彻底消除商品变形跑品风险，"
            f"所有镜头均以多图锁品高精商业摄影图为基础 + HyperFrames 电影级动效 + 口播配音呈现。统一画风：{v_style}。"
        )
        shot_count = max(3, min(8, int(vc.get("slide_count") or 4)))
    else:
        system_prompt = template.system_prompt if template else "请围绕商品核心卖点设计高转化短视频分镜。"
        shot_count = template.default_shot_count if template else 3

    ref_video_usage = str(vc.get("reference_video_usage") or "").strip()
    if ref_video_usage:
        system_prompt += (
            "\n【重要·实拍参考视频真实使用方式事实（必须 100% 严格遵守，严禁违背物理操作事实）】：\n"
            f"{ref_video_usage}\n"
            "请确保每个分镜的画面描述（first_frame_prompt/last_frame_prompt）、运镜指令和口播文案完全符合上述真实握持、朝向与操作步骤！"
        )

    # 若关联了出海客户知识库（client_id），自动检索客户卖点与美区风控规则注入脚本生成上下文
    bound_client_id = vc.get("client_id") or getattr(task.product, "client_id", None)
    if bound_client_id:
        try:
            from app.services.knowledge_service import KnowledgeService

            kb_ctx = await KnowledgeService().build_creation_rag_context(
                db,
                client_id=int(bound_client_id),
                product_name=task.product.name,
                product_description=task.product.description,
            )
            if kb_ctx:
                system_prompt += f"\n\n{kb_ctx}\n"
        except Exception as exc:
            logger.warning("检索客户知识库注入分镜失败（忽略继续生成）: %s", exc)

    storage = get_storage()
    img_assets = [a for a in task.product.assets if _is_image_asset(a)]
    photo_assets = [a for a in img_assets if a.asset_role != "ref_video_frame"]
    vframe_assets = [a for a in img_assets if a.asset_role == "ref_video_frame"]
    # 若存在参考视频演示帧，混合传入产品原图（最多2张）+ 参考视频时序演示帧（最多3张），让导演同时看清产品外观与真实使用方式
    if vframe_assets:
        script_assets = [*photo_assets[:2], *vframe_assets[:3]]
    else:
        script_assets = img_assets[:4]
    ref_paths = [storage.resolve_local_path(a.local_path) for a in script_assets]

    shots_data, meta = await provider.generate_storyboard(
        product_name=task.product.name,
        product_description=task.product.description,
        brand_guidelines=task.product.brand_guidelines,
        platform=task.platform,
        language=task.language,
        render_strategy=task.render_strategy,
        input_mode=task.input_mode,
        user_script=task.user_script,
        template_system_prompt=system_prompt,
        ref_image_paths=ref_paths,
        shot_count=shot_count,
    )

    all_asset_ids = [a.id for a in img_assets[:14]]
    slide_dur = max(2, min(8, int(vc.get("slide_duration_sec") or 3)))
    total_planned = len(shots_data)
    from app.services.host_anchor_service import is_aroll_host_shot

    for item in shots_data:
        narration = str(item.get("narration_text") or "")
        s_idx = int(item["shot_index"])
        if is_slideshow:
            shot_render_mode = "static_ken_burns"
            shot_duration = slide_dur
            shot_last_prompt = ""
            shot_reuse_prev = False
        elif is_host_ugc:
            est_sec = int(math.ceil(estimate_narration_duration_sec(narration, task.language)))
            planned_sec = max(int(item.get("duration_sec") or 4), est_sec)
            aroll = is_aroll_host_shot(s_idx, total_planned)
            if aroll:
                shot_render_mode = "ai_video" if aroll_ai_video else "static_ken_burns"
                shot_last_prompt = ""  # A-Roll 采用单首帧平滑自然中景出镜，省 50% 生图费且动作更自然
                shot_reuse_prev = False
            else:
                # B-Roll：hyperframes_ecom 下严格 100% 锁品静态动效，hybrid 下允许第 2 镜为手部实拍动态演示
                if is_hf_ecom:
                    shot_render_mode = "static_ken_burns"
                elif task.render_strategy == "all_ai" or (task.render_strategy == "hybrid" and s_idx == 2):
                    shot_render_mode = "ai_video"
                else:
                    shot_render_mode = "static_ken_burns"
                shot_last_prompt = "" if shot_render_mode == "static_ken_burns" else item["last_frame_prompt"]
                shot_reuse_prev = False
            shot_duration = max(3, min(10, planned_sec))
        elif is_hf_ecom:
            est_sec = int(math.ceil(estimate_narration_duration_sec(narration, task.language)))
            planned_sec = max(int(item.get("duration_sec") or 4), est_sec)
            shot_render_mode = "static_ken_burns"
            shot_duration = max(3, min(10, planned_sec))
            shot_last_prompt = ""
            shot_reuse_prev = False
        else:
            est_sec = int(math.ceil(estimate_narration_duration_sec(narration, task.language)))
            planned_sec = max(int(item.get("duration_sec") or 4), est_sec)
            max_cap = 10 if item["render_mode"] == "ai_video" else 12
            shot_render_mode = item["render_mode"]
            shot_duration = max(3, min(max_cap, planned_sec))
            shot_last_prompt = item["last_frame_prompt"]
            shot_reuse_prev = item["reuse_prev_last_frame"]
        shot = VideoShot(
            task_id=task.id,
            shot_index=item["shot_index"],
            render_mode=shot_render_mode,
            duration_sec=shot_duration,
            ref_asset_ids_json=all_asset_ids,
            scene_summary=item["scene_summary"],
            first_frame_prompt=item["first_frame_prompt"],
            last_frame_prompt=shot_last_prompt,
            camera_motion_prompt=item["camera_motion_prompt"],
            audio_sfx_prompt=item["audio_sfx_prompt"],
            narration_text=narration,
            reuse_prev_last_frame=shot_reuse_prev,
            status="PENDING",
        )
        db.add(shot)

    await _record_usage(
        db,
        task=task,
        stage="script",
        model_id=meta.model_id,
        cost_usd=script_cost,
        input_tokens=meta.input_tokens,
        output_tokens=meta.output_tokens,
        cached_tokens=meta.cached_tokens,
        latency_ms=meta.latency_ms,
    )
    task.status = "KEYFRAME_GEN"
    task.progress_pct = 25
    task.progress_message = (
        f"图文卡片策划完成（共 {len(shots_data)} 张），准备调用图生图模型生成产品介绍图"
        if is_slideshow
        else f"分镜拆解完成（共 {len(shots_data)} 镜），准备锁定首尾关键帧"
    )
    await db.commit()


async def run_keyframe_stage(db: AsyncSession, task: VideoTask, provider: GenAIProvider) -> None:
    """Step 2: 首尾关键帧锁定（含 14 图融合、女主播定妆照双锚点锁脸、连续尾帧复用、幂等跳过）。"""
    from app.services.host_anchor_service import (
        build_host_ugc_keyframe_request,
        ensure_task_host_portrait,
        is_aroll_host_shot,
        is_host_ugc_task,
        select_clean_product_photo_paths,
    )

    storage = get_storage()
    shots = sorted(task.shots, key=lambda s: s.shot_index)
    total = max(1, len(shots))
    unit_cost = keyframe_unit_cost_usd(task.resolution, task.billing_tier)
    prev_last_path: str | None = None
    prev_last_cloud: str | None = None

    # 女主播手持口播模式 Step 1.5：先锁定唯一女主播定妆照（用户自传模特照则直接 ¥0 复用）
    host_ugc_mode = is_host_ugc_task(task)
    host_portrait_path: Path | None = None
    if host_ugc_mode:
        task.progress_pct = 26
        task.progress_message = "Step 1.5/4：正在锁定唯一带货女主播定妆照（确保全片绝不换脸换衣）..."
        await db.commit()
        host_portrait_path, anchor_usage = await ensure_task_host_portrait(task, provider, unit_cost)
        if anchor_usage:
            await _record_usage(
                db,
                task=task,
                stage="keyframe",
                model_id=anchor_usage["model_id"],
                cost_usd=anchor_usage["cost_usd"],
                input_tokens=anchor_usage["input_tokens"],
                output_tokens=anchor_usage["output_tokens"],
                latency_ms=anchor_usage["latency_ms"],
            )
        await db.commit()

    for idx, shot in enumerate(shots):
        ref_paths = _resolve_shot_ref_paths(task, shot)
        img_override = str((task.voice_config_json or {}).get("image_provider") or "auto")
        usage_hint = str((task.voice_config_json or {}).get("reference_video_usage") or "").strip()
        is_aroll = host_ugc_mode and is_aroll_host_shot(shot.shot_index, total)
        clean_photo_paths = select_clean_product_photo_paths(task, fallback_paths=ref_paths, max_count=4)

        # 1) 首帧生成（支持复用上一镜尾帧省 1 张生图费）
        if not shot.first_frame_path:
            if shot.reuse_prev_last_frame and prev_last_path:
                shot.first_frame_path = prev_last_path
                shot.first_frame_cloud_uri = prev_last_cloud
            else:
                if not await check_and_trip_budget_cap(db, task.batch_job_id, unit_cost):
                    task.status = "PENDING"
                    task.progress_message = "批次触发预算熔断，已暂停生图"
                    await db.commit()
                    return
                task.progress_pct = 28 + int(22 * idx / total)
                task.progress_message = f"Step 2/4：正在锁定镜头 {shot.shot_index}/{total} 首帧..."
                await db.commit()

                if host_ugc_mode:
                    # A-Roll 使用干净商品实拍图（优先 main 主图，<=4 张）+ 女主播定妆照；B-Roll 使用商品实拍图 + 参考视频操作帧
                    kf_prompt, kf_refs, kf_mode = build_host_ugc_keyframe_request(
                        task=task,
                        shot=shot,
                        total_shots=total,
                        host_portrait_path=host_portrait_path,
                        product_ref_paths=clean_photo_paths if is_aroll else ref_paths,
                        usage_hint=usage_hint,
                        frame_type="first",
                    )
                else:
                    kf_prompt = shot.first_frame_prompt or shot.scene_summary
                    if usage_hint:
                        kf_prompt = f"{kf_prompt}. Strictly follow real product usage from reference video: {usage_hint[:280]}"
                    kf_refs = ref_paths
                    kf_mode = "product"

                img_bytes, meta = await provider.generate_keyframe(
                    prompt=kf_prompt,
                    ref_image_paths=kf_refs,
                    aspect_ratio=task.aspect_ratio,
                    resolution=task.resolution,
                    prompt_mode=kf_mode,
                    image_provider_override=img_override,
                )
                rel_path, cloud_uri = storage.save_bytes(
                    "keyframes",
                    f"task_{task.id}",
                    unique_filename(f"shot{shot.shot_index}_first", ".jpg"),
                    img_bytes,
                )
                shot.first_frame_path = rel_path
                shot.first_frame_cloud_uri = cloud_uri
                shot.cost_usd = Decimal(str(shot.cost_usd)) + Decimal(f"{unit_cost:.4f}")
                await _record_usage(
                    db, task=task, shot_id=shot.id, stage="keyframe",
                    model_id=meta.model_id, cost_usd=unit_cost,
                    input_tokens=meta.input_tokens, output_tokens=meta.output_tokens,
                    latency_ms=meta.latency_ms,
                )

        # 2) 尾帧生成：
        # - 静态运镜镜头只需首帧（省 50% 生图费）；
        # - 女主播 A-Roll 镜头在 last_frame_prompt 为空时，默认采用「单首帧平滑 I2V 动画」，
        #   既彻底消除首尾帧换衣/换景风险，又节省 50% 生图耗时与费用；
        # - 当确实需要生成尾帧时（如显式填写 last_frame_prompt 或非 A-Roll AI 视频），
        #   强制将本镜首帧排在 Image 1（+ A-Roll 双锁女主播定妆照 Image 2，总图数 <= 6），杜绝被 8 图上限截断！
        need_last_frame = (
            shot.render_mode == "ai_video"
            and not shot.last_frame_path
            and not (is_aroll and not (shot.last_frame_prompt or "").strip())
        )
        if need_last_frame:
            if not await check_and_trip_budget_cap(db, task.batch_job_id, unit_cost):
                task.status = "PENDING"
                task.progress_message = "批次触发预算熔断，已暂停生图"
                await db.commit()
                return
            task.progress_message = f"Step 2/4：正在锁定镜头 {shot.shot_index}/{total} 尾帧（连续锚定首帧）..."
            await db.commit()

            ff_abs = storage.resolve_local_path(shot.first_frame_path) if shot.first_frame_path else None
            if ff_abs and not ff_abs.exists():
                ff_abs = None

            if host_ugc_mode:
                last_prompt, last_refs, last_mode = build_host_ugc_keyframe_request(
                    task=task,
                    shot=shot,
                    total_shots=total,
                    host_portrait_path=host_portrait_path,
                    product_ref_paths=clean_photo_paths if is_aroll else ref_paths,
                    usage_hint=usage_hint,
                    frame_type="last",
                    first_frame_path=ff_abs,
                )
            else:
                raw_last = (shot.last_frame_prompt or "").strip() or f"{shot.first_frame_prompt} - subtle ending angle highlight"
                if ff_abs:
                    # 必须将本镜首帧放在 Image 1（最前），防止超过 8 图时被 CLIProxyImageProvider._collect_refs 截断丢弃！
                    last_refs = [ff_abs]
                    seen_lr = {str(ff_abs.resolve())}
                    for p in ref_paths:
                        if p.exists() and str(p.resolve()) not in seen_lr:
                            seen_lr.add(str(p.resolve()))
                            last_refs.append(p)
                        if len(last_refs) >= 6:
                            break
                    last_prompt = (
                        "ENDING FRAME CONTINUING DIRECTLY FROM IMAGE 1 (SAME SINGLE SHOT): "
                        "Keep the EXACT scene, background, lighting, and exact uploaded product from Image 1; "
                        f"smoothly evolve to ending state: {raw_last}"
                    )
                else:
                    last_refs = list(ref_paths[:6])
                    last_prompt = raw_last
                if usage_hint:
                    last_prompt = f"{last_prompt}. Strictly follow real product usage from reference video: {usage_hint[:240]}"
                last_mode = "product"

            img_bytes, meta = await provider.generate_keyframe(
                prompt=last_prompt,
                ref_image_paths=last_refs,
                aspect_ratio=task.aspect_ratio,
                resolution=task.resolution,
                prompt_mode=last_mode,
                image_provider_override=img_override,
            )
            rel_path, cloud_uri = storage.save_bytes(
                "keyframes",
                f"task_{task.id}",
                unique_filename(f"shot{shot.shot_index}_last", ".jpg"),
                img_bytes,
            )
            shot.last_frame_path = rel_path
            shot.last_frame_cloud_uri = cloud_uri
            shot.cost_usd = Decimal(str(shot.cost_usd)) + Decimal(f"{unit_cost:.4f}")
            await _record_usage(
                db, task=task, shot_id=shot.id, stage="keyframe",
                model_id=meta.model_id, cost_usd=unit_cost,
                input_tokens=meta.input_tokens, output_tokens=meta.output_tokens,
                latency_ms=meta.latency_ms,
            )

        shot.status = "FRAME_READY"
        prev_last_path = shot.last_frame_path or shot.first_frame_path
        prev_last_cloud = shot.last_frame_cloud_uri or shot.first_frame_cloud_uri
        await db.commit()

    # 成本防火墙：默认暂停等待人工审帧确认，确认商品无变形后再花钱生成视频！
    if task.require_frame_review:
        task.status = "WAIT_REVIEW"
        task.progress_pct = 55
        task.progress_message = "首尾关键帧已锁定，等待人工审片确认后生成视频（成本防火墙）"
    else:
        task.status = "VIDEO_GEN"
        task.progress_pct = 55
        task.progress_message = "首尾关键帧已锁定，自动进入视频生成阶段"
    await db.commit()


def _shot_shows_speaking_face(scene_summary: str = "", first_frame_prompt: str = "", last_frame_prompt: str = "") -> bool:
    """判断单品镜头首尾帧是否明确包含出镜人脸口播；默认手部/商品特写严格返回 False，避免视频模型切人脸导致商品变形。"""
    combined = f"{scene_summary} {first_frame_prompt} {last_frame_prompt}".lower()
    explicit_face_markers = (
        "host face",
        "presenter speaking",
        "speaking to camera",
        "talking to camera",
        "looking at camera",
        "female host",
        "male host",
        "influencer face",
        "anchor",
        "出镜口播",
        "面对镜头",
        "主播出镜",
        "真人出镜说话",
    )
    return any(m in combined for m in explicit_face_markers)


def _build_ecom_shot_dialogue_context(
    narration_text: str,
    duration_sec: int,
    language: str,
    voice_config: dict | None = None,
    scene_summary: str = "",
    first_frame_prompt: str = "",
    last_frame_prompt: str = "",
) -> dict | None:
    """
    单品视频创作工作台原生语音上下文构造：
    - 手部特写/纯商品展示镜（默认）：严格使用 `shot_framing="product_macro_voiceover"` + `is_lip_sync=False`，
      以画外音播报，严禁视频模型切出虚构人脸导致手中商品变形跑品！
    - 仅当分镜明确指定出镜主播面对镜头口播时，才开启 `front_talking` + `is_lip_sync=True`。
    """
    vc = voice_config or {}
    mode = str(vc.get("audio_sync_mode") or "native_audio").lower()
    if mode != "native_audio" or not bool(vc.get("enable_tts", True)):
        return None
    line = (narration_text or "").strip()
    if not line:
        return None
    from app.services.language_catalog import get_language_spec

    lang_spec = get_language_spec(language)
    is_zh = lang_spec.code == "zh-CN"
    has_face = _shot_shows_speaking_face(scene_summary, first_frame_prompt, last_frame_prompt)
    return {
        "speaker": ("带货主播" if is_zh else f"{lang_spec.english_name} presenter") if has_face else ("带货画外音" if is_zh else f"{lang_spec.english_name} voiceover narrator"),
        "line_text": line,
        "emotion_tag": "energetic friendly clear commercial presentation" if has_face else "energetic crisp commercial voiceover",
        "scene_action": (
            "presenting the product naturally with expressive gestures"
            if has_face
            else (scene_summary.strip() or "smooth hands-only product demonstration between the exact starting and final frames")
        ),
        "voice_desc": lang_spec.voice_desc,
        "shot_framing": "front_talking" if has_face else "product_macro_voiceover",
        "lead_pause_sec": 0.20,
        "audio_duration_sec": round(max(1.8, float(duration_sec) - 0.85), 2),
        "tail_pause_sec": 0.65,
        "is_lip_sync": has_face,
    }


async def run_video_stage(db: AsyncSession, task: VideoTask, provider: GenAIProvider) -> None:
    """Step 3: 混合片段渲染（AI 动态主镜走 Omni Flash 1.2 + 省钱静态镜走本地 FFmpeg Ken Burns）。"""
    storage = get_storage()
    shots = sorted(task.shots, key=lambda s: s.shot_index)
    total = max(1, len(shots))

    for idx, shot in enumerate(shots):
        if shot.clip_video_path and storage.resolve_local_path(shot.clip_video_path).exists():
            shot.status = "CLIP_READY"
            continue

        if not shot.first_frame_path:
            raise RuntimeError(f"镜头 {shot.shot_index} 缺少首帧图片，无法生成视频")

        first_abs = storage.resolve_local_path(shot.first_frame_path)
        last_abs = storage.resolve_local_path(shot.last_frame_path) if shot.last_frame_path else None
        clip_abs, clip_rel = storage.allocate_path(
            "clips",
            f"task_{task.id}",
            unique_filename(f"shot{shot.shot_index}", ".mp4"),
        )

        task.progress_pct = 55 + int(30 * idx / total)
        if shot.render_mode == "ai_video":
            # Audio-First 护栏：审片墙可能改长了口播文案，生视频前自动校核并扩足安全时长（杜绝话没说完就切镜！）
            if (shot.narration_text or "").strip():
                needed_sec = int(math.ceil(estimate_narration_duration_sec(shot.narration_text, task.language)))
                max_cap = 10 if (last_abs and last_abs.exists()) else 15
                if shot.duration_sec < needed_sec:
                    shot.duration_sec = min(max_cap, needed_sec)
            clip_cost = video_clip_cost_usd(shot.duration_sec, task.resolution, task.billing_tier)
            if not await check_and_trip_budget_cap(db, task.batch_job_id, clip_cost):
                task.status = "WAIT_REVIEW"
                task.progress_message = "批次触发预算熔断，已暂停 AI 视频生成"
                await db.commit()
                return

            vp_choice = provider.settings.resolve_video_provider((task.voice_config_json or {}).get("video_provider"))
            vp_label = (
                "Google Flow 免费积分 (gflow-cli)"
                if vp_choice.startswith("gflow")
                else ("MiniMax 海螺" if vp_choice.startswith("minimax") else "Gemini Omni 1.2 Flash")
            )
            task.progress_message = f"Step 3/4：{vp_label} 正在生成镜头 {shot.shot_index}/{total}（{shot.duration_sec}s 动态音画）..."
            await db.commit()

            # 音频策略：
            # - audio_sync_mode == "native_audio"（默认优先）：向 Veo / Omni 注入干净中文口播对白，直接生成原生人声 + 0ms 对口型；
            #   若 Veo 偶发触发 PUBLIC_ERROR_AUDIO_FILTERED 会自动降级静音重试并将 meta.has_native_audio 置为 False，后期自动补录 TTS；
            # - audio_sync_mode == "tts_voiceover"（用户可选）：不注入原生人声，全片 4 镜统一由后期配音 + 曲库 BGM 合成。
            vc_v = task.voice_config_json or {}
            is_host_ugc_v = str(vc_v.get("presentation_mode") or "") == "female_host_ugc"
            audio_sync_mode_v = str(vc_v.get("audio_sync_mode") or "native_audio").strip().lower()
            from app.services.host_anchor_service import is_aroll_host_shot

            aroll_v = is_host_ugc_v and is_aroll_host_shot(shot.shot_index, total)
            motion_prompt_v = shot.camera_motion_prompt
            if aroll_v:
                motion_prompt_v = (
                    "Natural friendly medium-shot UGC presenter motion: gentle warm smile, subtle relaxed head nod "
                    "and natural eye contact while holding the exact product steady near chest height; strictly preserve exact "
                    f"presenter face, outfit, room background, and product shape without distortion. {shot.camera_motion_prompt}"
                )
            want_native_voice = (
                audio_sync_mode_v == "native_audio"
                and bool(vc_v.get("enable_tts", True))
                and bool((shot.narration_text or "").strip())
            )
            if want_native_voice and aroll_v:
                from app.services.language_catalog import get_language_spec

                _aroll_lang_spec = get_language_spec(task.language, platform=task.platform)
                ecom_dlg_ctx = {
                    "speaker": "带货女主播" if _aroll_lang_spec.code == "zh-CN" else f"{_aroll_lang_spec.english_name} female presenter",
                    "line_text": (shot.narration_text or "").strip(),
                    "language": _aroll_lang_spec.code,
                    "emotion_tag": "warm friendly enthusiastic commercial presentation",
                    "scene_action": motion_prompt_v,
                    "voice_desc": _aroll_lang_spec.voice_desc,
                    "shot_framing": "front_talking",
                    "lead_pause_sec": 0.20,
                    "audio_duration_sec": round(max(1.8, float(shot.duration_sec) - 0.85), 2),
                    "tail_pause_sec": 0.65,
                    "is_lip_sync": True,
                }
            elif want_native_voice and not is_host_ugc_v:
                ecom_dlg_ctx = _build_ecom_shot_dialogue_context(
                    narration_text=shot.narration_text,
                    duration_sec=shot.duration_sec,
                    language=task.language,
                    voice_config=vc_v,
                    scene_summary=shot.scene_summary or "",
                    first_frame_prompt=shot.first_frame_prompt or "",
                    last_frame_prompt=shot.last_frame_prompt or "",
                )
                if ecom_dlg_ctx is not None:
                    ecom_dlg_ctx["language"] = task.language or "zh-CN"
            else:
                ecom_dlg_ctx = None
            # 走 gflow 或女主播模式时，不把带 "background tune / voice" 的杂项音效词塞进视频模型，防触发 Veo 音频审核
            sfx_for_video = "" if (vp_choice.startswith("gflow") or is_host_ugc_v) else shot.audio_sfx_prompt
            meta = await provider.generate_video_clip(
                first_frame_path=first_abs,
                last_frame_path=last_abs,
                camera_motion_prompt=motion_prompt_v,
                audio_sfx_prompt=sfx_for_video,
                duration_sec=shot.duration_sec,
                aspect_ratio=task.aspect_ratio,
                resolution=task.resolution,
                output_video_path=clip_abs,
                first_frame_cloud_uri=shot.first_frame_cloud_uri,
                last_frame_cloud_uri=shot.last_frame_cloud_uri,
                dialogue_context=ecom_dlg_ctx,
                video_provider_override=vp_choice,
            )
            shot.use_native_omni_dialogue = bool(
                ecom_dlg_ctx is not None
                and (
                    getattr(meta, "has_native_audio", False)
                    or (meta.model_id or "").startswith(("gemini-omni", "fallback:gemini-omni"))
                )
            )
            billed_clip_cost = 0.0 if (meta.model_id or "").startswith("gflow:") else clip_cost
            shot.cost_usd = Decimal(str(shot.cost_usd)) + Decimal(f"{billed_clip_cost:.4f}")
            await _record_usage(
                db, task=task, shot_id=shot.id, stage="video",
                model_id=meta.model_id, cost_usd=billed_clip_cost,
                input_tokens=meta.input_tokens, output_tokens=meta.output_tokens,
                latency_ms=meta.latency_ms,
            )
        else:
            task.progress_message = f"Step 3/4：FFmpeg 零成本静态运镜渲染镜头 {shot.shot_index}/{total}..."
            await db.commit()
            await asyncio.to_thread(
                render_ken_burns_clip,
                first_abs,
                clip_abs,
                shot.duration_sec,
                task.aspect_ratio,
                task.resolution,
                idx,
            )

        shot.clip_video_path = clip_rel
        shot.status = "CLIP_READY"
        await db.commit()

    task.status = "POST_PROCESS"
    task.progress_pct = 88
    task.progress_message = "全部镜头已就绪，开始本地 FFmpeg 后期拼接、配音与字幕总装..."
    await db.commit()


async def resolve_ecom_bgm_and_sfx(
    db: AsyncSession,
    voice_config: dict | None,
) -> tuple[Path | None, dict[str, Path]]:
    """
    从 MySQL 曲库（aiv_bgm_tracks）为单品带货任务解析背景音乐与 Mixkit/内置免费商用 SFX：
    - BGM：优先采用用户上传的 YouTube/本地免版权曲目或 AI 原创曲目，回退至对应情绪内置 BGM，严格排除 sfx_*；
    - SFX：优先采用用户上传的 Mixkit 免费商用音效（source_type='sfx_upload'），未上传则自动使用内置免费 SFX（source_type='sfx_builtin'）。
    """
    vc = voice_config or {}
    storage = get_storage()
    bgm_mode = str(vc.get("bgm_mode") or "mood_auto").lower()
    bgm_mood = str(vc.get("bgm_mood") or "tech_upbeat").lower()
    bgm_track_id = vc.get("bgm_track_id")
    enable_sfx = bool(vc.get("enable_sfx", True))
    sfx_preset = str(vc.get("sfx_preset") or "auto").lower()

    bgm_path: Path | None = None
    if bgm_mode != "none":
        if bgm_mode == "specific_track" and bgm_track_id:
            row = await db.scalar(
                select(BgmTrack).where(
                    BgmTrack.id == int(bgm_track_id),
                    BgmTrack.is_active.is_(True),
                    ~BgmTrack.mood_tag.startswith("sfx_"),
                )
            )
            if row and row.file_path:
                p = storage.resolve_local_path(row.file_path)
                if p.exists():
                    bgm_path = p

        if bgm_path is None:
            bgm_rows = (
                await db.scalars(
                    select(BgmTrack)
                    .where(BgmTrack.is_active.is_(True), ~BgmTrack.mood_tag.startswith("sfx_"))
                    .order_by(BgmTrack.id.desc())
                )
            ).all()
            # 优先用户上传/AI原创，再内置；优先匹配所选情绪，其次任意可用 BGM
            def _bgm_rank(b: BgmTrack) -> tuple[int, int, int]:
                mood_match = 0 if b.mood_tag == bgm_mood else 1
                src_rank = 0 if b.source_type in ("user_upload", "lyria_ai") else 1
                return (mood_match, src_rank, -b.id)

            for row in sorted(bgm_rows, key=_bgm_rank):
                p = storage.resolve_local_path(row.file_path)
                if p.exists():
                    bgm_path = p
                    break

    sfx_by_tag: dict[str, Path] = {}
    if enable_sfx and sfx_preset != "none":
        sfx_rows = (
            await db.scalars(
                select(BgmTrack)
                .where(BgmTrack.is_active.is_(True), BgmTrack.mood_tag.startswith("sfx_"))
                .order_by(BgmTrack.id.desc())
            )
        ).all()

        def _sfx_rank(b: BgmTrack) -> tuple[int, int]:
            # 用户导入的 Mixkit 商用音效（sfx_upload）优先级高于内置程序音效（sfx_builtin）
            return (0 if b.source_type == "sfx_upload" else 1, -b.id)

        for row in sorted(sfx_rows, key=_sfx_rank):
            if row.mood_tag in sfx_by_tag:
                continue
            p = storage.resolve_local_path(row.file_path)
            if p.exists():
                sfx_by_tag[row.mood_tag] = p

    return bgm_path, sfx_by_tag


async def run_post_process_stage(db: AsyncSession, task: VideoTask) -> None:
    """Step 4: 本地 FFmpeg 零成本成片总装（含动态 -24dB BGM 闪避 + Mixkit/内置免费商用 SFX 卡点）。"""
    storage = get_storage()
    shots = sorted(task.shots, key=lambda s: s.shot_index)
    clip_paths = [storage.resolve_local_path(s.clip_video_path) for s in shots if s.clip_video_path]
    narrations = [s.narration_text for s in shots]

    safe_sku = "".join(ch for ch in task.product.sku if ch.isalnum() or ch in ("-", "_")) or f"p{task.product_id}"
    ratio_tag = task.aspect_ratio.replace(":", "x")
    out_abs, out_rel = storage.allocate_path(
        "outputs",
        f"batch_{task.batch_job_id or 'single'}",
        unique_filename(f"{safe_sku}_{task.platform}_{ratio_tag}_t{task.id}", ".mp4"),
    )

    bgm_path, sfx_by_tag = await resolve_ecom_bgm_and_sfx(db, task.voice_config_json or {})
    vc = dict(task.voice_config_json or {})
    engine_used = "ffmpeg"
    hf_meta: dict | None = None

    is_host_ugc = str(vc.get("presentation_mode") or "product_showcase").strip().lower() == "female_host_ugc"
    if (
        task.render_strategy in ("slideshow_only", "hyperframes_ecom")
        or is_host_ugc
        or bool(vc.get("_force_hyperframes"))
    ):
        requested_engine = str(vc.get("compose_engine") or "hyperframes").lower()
        used_hyperframes = False
        audio_mode_post = str(vc.get("audio_sync_mode") or "native_audio").strip().lower()
        native_audio_flags = [
            bool(
                audio_mode_post == "native_audio"
                and s.render_mode == "ai_video"
                and bool(s.use_native_omni_dialogue)
            )
            for s in shots
        ]
        if requested_engine == "hyperframes":
            from app.services.hyperframes_service import (
                assemble_slideshow_with_hyperframes,
                is_hyperframes_available,
            )

            if is_hyperframes_available():
                slides_payload = [
                    {
                        "image_path": storage.resolve_local_path(s.first_frame_path),
                        "video_path": (
                            storage.resolve_local_path(s.clip_video_path)
                            if (s.render_mode == "ai_video" and s.clip_video_path)
                            else None
                        ),
                        "render_mode": s.render_mode,
                        "use_native_audio": bool(
                            audio_mode_post == "native_audio"
                            and s.render_mode == "ai_video"
                            and bool(s.use_native_omni_dialogue)
                        ),
                        "caption": s.narration_text or "",
                        "scene_summary": s.scene_summary or "",
                        "duration_sec": float(s.duration_sec or vc.get("slide_duration_sec") or 3),
                    }
                    for s in shots
                    if s.first_frame_path
                ]
                try:
                    task.progress_pct = 88
                    task.progress_message = "正在渲染动效图文视频..."
                    await db.commit()
                    duration, hf_meta = await assemble_slideshow_with_hyperframes(
                        slides=slides_payload,
                        product_name=task.product.name,
                        output_path=out_abs,
                        aspect_ratio=task.aspect_ratio,
                        resolution=task.resolution,
                        language=task.language,
                        voice_config=vc,
                        bgm_path=bgm_path,
                        sfx_by_tag=sfx_by_tag,
                    )
                    engine_used = "hyperframes"
                    used_hyperframes = True
                except Exception as exc:
                    logger.warning("HyperFrames 渲染失败，自动平滑回退至 FFmpeg 图文总装: %s", exc)
                    hf_meta = {"engine": "ffmpeg_fallback", "fallback_reason": str(exc)[:300]}

        if not used_hyperframes:
            duration = await assemble_slideshow_video(
                clip_paths=clip_paths,
                narrations=narrations,
                output_path=out_abs,
                aspect_ratio=task.aspect_ratio,
                resolution=task.resolution,
                platform=task.platform,
                language=task.language,
                voice_config=vc,
                bgm_path=bgm_path,
                sfx_by_tag=sfx_by_tag,
                native_audio_flags=native_audio_flags,
            )
    else:
        duration = await assemble_final_video(
            clip_paths=clip_paths,
            narrations=narrations,
            output_path=out_abs,
            aspect_ratio=task.aspect_ratio,
            resolution=task.resolution,
            platform=task.platform,
            language=task.language,
            voice_config=vc,
            bgm_path=bgm_path,
            sfx_by_tag=sfx_by_tag,
        )

    # 自动执行 FFmpeg 物理质检（参考 claude-video-editing：流校验 + 黑屏 + 定格 + 静音 + LUFS + 抽帧总览表）
    try:
        from app.services.media_qc_service import run_ffmpeg_video_qc

        task.progress_pct = 95
        task.progress_message = "成片已渲染，正在执行自动化成片质检与抽帧核验..."
        await db.commit()
        qc = await asyncio.to_thread(run_ffmpeg_video_qc, out_abs, out_abs.parent)
        sheet_rel_url: str | None = None
        if qc.get("contact_sheet_path"):
            sheet_p = Path(qc["contact_sheet_path"])
            try:
                rel_p = sheet_p.resolve().relative_to(storage.root_dir.resolve()).as_posix()
                sheet_rel_url = storage.to_media_url(rel_p)
            except Exception:
                sheet_rel_url = None
        qc["contact_sheet_url"] = sheet_rel_url
        qc["engine_used"] = engine_used
        if hf_meta:
            qc["hyperframes"] = hf_meta
        vc["_qc_report"] = qc
        task.voice_config_json = vc
    except Exception as qc_exc:
        logger.warning("FFmpeg 自动质检异常（不影响成片交付）: %s", qc_exc)

    task.output_video_path = out_rel
    task.output_duration_sec = Decimal(f"{duration:.2f}")
    task.status = "COMPLETED"
    task.progress_pct = 100
    qc_ok = (vc.get("_qc_report") or {}).get("passed")
    engine_label = "HyperFrames" if engine_used == "hyperframes" else "FFmpeg"
    qc_tag = "FFmpeg 质检通过" if qc_ok else ("FFmpeg 质检有提示" if qc_ok is False else "已完成")
    task.progress_message = f"成片制作完成（{engine_label} 渲染 · {qc_tag}），可预览或导出"
    task.error_message = None
    await _sync_batch_counters(db, task.batch_job_id)
    await db.commit()


async def execute_task_step(db: AsyncSession, task_id: int) -> None:
    """按当前状态机推进单条视频任务（同时支持普通带货混剪与产品剧情短剧两段式审片）。"""
    from app.services.drama_pipeline import (
        load_drama_task_full,
        run_drama_audio_and_keyframe_stage,
        run_drama_casting_stage,
        run_drama_post_process_stage,
        run_drama_scripting_stage,
        run_drama_video_stage,
    )

    task = await _load_task_full(db, task_id)
    if not task:
        return
    is_drama = getattr(task, "task_mode", "standard_ecom") == "drama_story"
    if is_drama:
        task = await load_drama_task_full(db, task_id)
        if not task:
            return
    provider = GenAIProvider()

    try:
        active_states = ("SCRIPTING", "CASTING_GEN", "KEYFRAME_GEN", "VIDEO_GEN", "POST_PROCESS")
        while task.status in active_states:
            current = task.status
            if is_drama:
                if current == "SCRIPTING":
                    await run_drama_scripting_stage(db, task, provider)
                elif current == "CASTING_GEN":
                    await run_drama_casting_stage(db, task, provider)
                elif current == "KEYFRAME_GEN":
                    await run_drama_audio_and_keyframe_stage(db, task, provider)
                elif current == "VIDEO_GEN":
                    await run_drama_video_stage(db, task, provider)
                elif current == "POST_PROCESS":
                    await run_drama_post_process_stage(db, task)
                task = await load_drama_task_full(db, task_id)
            else:
                if current == "SCRIPTING":
                    await run_scripting_stage(db, task, provider)
                elif current == "KEYFRAME_GEN":
                    await run_keyframe_stage(db, task, provider)
                elif current == "VIDEO_GEN":
                    await run_video_stage(db, task, provider)
                elif current == "POST_PROCESS":
                    await run_post_process_stage(db, task)
                task = await _load_task_full(db, task_id)

            if not task or task.status == current:
                break
    except Exception as exc:
        logger.exception("任务 %s 在阶段 %s 执行失败: %s", task_id, task.status if task else "UNKNOWN", exc)
        task = await _load_task_full(db, task_id)
        if task:
            task.retry_count += 1
            task.status = "FAILED"
            task.error_message = str(exc)[:2000]
            task.progress_message = f"执行失败：{str(exc)[:120]}"
            await _sync_batch_counters(db, task.batch_job_id)
            await db.commit()
    finally:
        task = await db.scalar(select(VideoTask).where(VideoTask.id == task_id))
        if task:
            task.locked_by = None
            task.locked_at = None
            await db.commit()


async def redraw_single_keyframe(
    db: AsyncSession,
    task_id: int,
    shot_id: int,
    frame_type: str,
    instruction: str,
) -> VideoShot:
    """
    人工审片墙：单帧低成本微调重抽（仅重花 1 张图费用，不动其他已完成帧）。
    剧情模式下严格使用带编号的角色定妆照 + 固定场景定景照（+ 尾帧自动锚定首帧），绝不丢失人物/服装/场景一致性，也不串入无关商品图！
    """
    from app.services.drama_pipeline import build_drama_shot_reference_bundle, load_drama_task_full

    task = await load_drama_task_full(db, task_id)
    if not task:
        raise ValueError("任务不存在")
    shot = next((s for s in task.shots if s.id == shot_id), None)
    if not shot:
        raise ValueError("分镜不存在")

    provider = GenAIProvider()
    storage = get_storage()
    unit_cost = keyframe_unit_cost_usd(task.resolution, task.billing_tier)
    is_drama = getattr(task, "task_mode", "standard_ecom") == "drama_story"

    if is_drama:
        if shot.include_product:
            from app.services.product_consistency_service import ensure_product_visual_dna

            await ensure_product_visual_dna(task, provider)
            await db.commit()
        # 剧情模式：严格按本镜绑定角色定妆照 + 卧室定景照 + 商品视觉DNA锁 + (尾帧锚定首帧) 构建参考包
        ref_paths, continuity_block = build_drama_shot_reference_bundle(
            task,
            shot,
            frame_type=frame_type,
            anchor_first_frame=(frame_type == "last"),
        )
        raw_scene = (
            shot.first_frame_prompt
            if frame_type == "first"
            else (shot.last_frame_prompt or shot.first_frame_prompt)
        ) or shot.scene_summary
        full_prompt = (
            continuity_block
            + ("SCENE TO RENDER (STARTING FRAME):\n" if frame_type == "first" else "ENDING STATE TO RENDER (CONTINUE DIRECTLY FROM IMAGE 1):\n")
            + raw_scene
        )
        img_ov_drama_r = str((task.voice_config_json or {}).get("image_provider") or "auto")
        img_bytes, meta = await provider.generate_keyframe(
            prompt=full_prompt,
            ref_image_paths=ref_paths,
            aspect_ratio=task.aspect_ratio,
            resolution=task.resolution,
            refine_instruction=instruction,
            base_frame_path=None,  # 尾帧锚点已作为 Image 1 精确编号放入 ref_paths
            prompt_mode="drama",
            image_provider_override=img_ov_drama_r,
        )
    else:
        ref_paths = _resolve_shot_ref_paths(task, shot)
        # 单品电商模式重抽时：始终直接锚定用户上传的真实商品实拍图 (ref_paths)；
        # 若为女主播手持口播 A-Roll 镜，同时保留 Image 1=锁定女主播定妆照，绝不换脸！
        vc_redraw = task.voice_config_json or {}
        is_host_ugc_redraw = str(vc_redraw.get("presentation_mode") or "") == "female_host_ugc"
        host_rel_redraw = str(vc_redraw.get("host_portrait_path") or "").strip()
        host_abs_redraw = storage.resolve_local_path(host_rel_redraw) if host_rel_redraw else None
        prompt = shot.first_frame_prompt if frame_type == "first" else (shot.last_frame_prompt or shot.first_frame_prompt)
        img_override = str(vc_redraw.get("image_provider") or "auto")
        if is_host_ugc_redraw and host_abs_redraw and host_abs_redraw.exists():
            from app.services.host_anchor_service import (
                build_host_ugc_keyframe_request,
                is_aroll_host_shot,
                select_clean_product_photo_paths,
            )

            is_aroll_redraw = is_aroll_host_shot(shot.shot_index, len(task.shots))
            clean_photo_redraw = select_clean_product_photo_paths(task, fallback_paths=ref_paths, max_count=4)
            ff_abs_redraw = (
                storage.resolve_local_path(shot.first_frame_path)
                if (frame_type == "last" and shot.first_frame_path)
                else None
            )
            if ff_abs_redraw and not ff_abs_redraw.exists():
                ff_abs_redraw = None

            kf_prompt, kf_refs, kf_mode = build_host_ugc_keyframe_request(
                task=task,
                shot=shot,
                total_shots=len(task.shots),
                host_portrait_path=host_abs_redraw,
                product_ref_paths=clean_photo_redraw if is_aroll_redraw else ref_paths,
                usage_hint=str(vc_redraw.get("reference_video_usage") or ""),
                frame_type=frame_type,
                first_frame_path=ff_abs_redraw,
            )
            img_bytes, meta = await provider.generate_keyframe(
                prompt=kf_prompt,
                ref_image_paths=kf_refs,
                aspect_ratio=task.aspect_ratio,
                resolution=task.resolution,
                refine_instruction=instruction,
                base_frame_path=None,
                prompt_mode=kf_mode,
                image_provider_override=img_override,
            )
        else:
            redraw_prompt = prompt or shot.scene_summary
            if frame_type == "last" and shot.first_frame_path:
                ff_abs = storage.resolve_local_path(shot.first_frame_path)
                if ff_abs.exists():
                    # 首帧必须排在 Image 1，防止超过 8 图时被截断
                    dedup_refs = [ff_abs]
                    seen_r = {str(ff_abs.resolve())}
                    for p in ref_paths:
                        if p.exists() and str(p.resolve()) not in seen_r:
                            seen_r.add(str(p.resolve()))
                            dedup_refs.append(p)
                        if len(dedup_refs) >= 6:
                            break
                    ref_paths = dedup_refs
                    redraw_prompt = (
                        "ENDING FRAME CONTINUING DIRECTLY FROM IMAGE 1 (SAME SINGLE SHOT): "
                        "Keep the EXACT scene, lighting, background, and exact uploaded product from Image 1; "
                        f"ending state: {redraw_prompt}"
                    )
            img_bytes, meta = await provider.generate_keyframe(
                prompt=redraw_prompt,
                ref_image_paths=ref_paths,
                aspect_ratio=task.aspect_ratio,
                resolution=task.resolution,
                refine_instruction=instruction,
                base_frame_path=None,
                prompt_mode="product",
                image_provider_override=img_override,
            )
    rel_path, cloud_uri = storage.save_bytes(
        "keyframes",
        f"task_{task.id}",
        unique_filename(f"shot{shot.shot_index}_{frame_type}_v", ".jpg"),
        img_bytes,
    )
    if frame_type == "first":
        shot.first_frame_path = rel_path
        shot.first_frame_cloud_uri = cloud_uri
    else:
        shot.last_frame_path = rel_path
        shot.last_frame_cloud_uri = cloud_uri
    # 重抽关键帧后清空旧视频片段，确保放行后按新帧重渲染
    shot.clip_video_path = None
    shot.status = "FRAME_READY"
    shot.cost_usd = Decimal(str(shot.cost_usd)) + Decimal(f"{unit_cost:.4f}")

    await _record_usage(
        db, task=task, shot_id=shot.id, stage="keyframe",
        model_id=meta.model_id, cost_usd=unit_cost,
        input_tokens=meta.input_tokens, output_tokens=meta.output_tokens,
        latency_ms=meta.latency_ms,
    )
    await db.commit()
    await db.refresh(shot)
    return shot
