"""带货女主播形象库、定妆照锚点锁定与 A-Roll / B-Roll 双轨参考图编排服务。

设计原则：
1. 一次定妆全片锁脸：优先复用用户上传的真人/固定模特照（asset_role='host_portrait'），
   未上传时仅花 1 张图费用锁定唯一女主播定妆照（固定面容、发型、服装与柔和居家/直播间背景）；
2. A-Roll（镜头 1 开场钩子 & 末镜收尾促单）：Image 1 锁女主播定妆照 + Image 2..N 锁真实商品图，
   采用自然中景手持产品展示，避免复杂手指操作导致商品变形；
3. B-Roll（中间产品使用与细节特写镜头）：严禁传入女主播人脸照，只传商品实拍图 + 参考视频操作帧 + 真实用法规范，
   将 100% 算力留给产品外观与真实使用动作，配合同一位女主播的画外音自然衔接。
"""

from __future__ import annotations

import logging
from decimal import Decimal
from pathlib import Path
from typing import Any

from app.models.entities import ProductAsset, VideoShot, VideoTask
from app.services.genai_provider import GenAIProvider
from app.services.storage import get_storage, unique_filename

logger = logging.getLogger(__name__)

FEMALE_HOST_PRESETS: list[dict[str, str]] = [
    {
        "id": "crisp_influencer",
        "name": "活力甜美种草博主",
        "tagline": "24岁清甜元气 · 抖音高转化带货风",
        "default_minimax_voice": "Chinese (Mandarin)_Crisp_Girl",
        "default_gemini_voice": "Zephyr",
        "default_edge_voice": "zh-CN-XiaoxiaoNeural",
        "appearance_prompt": (
            "Charming 24-year-old East Asian female lifestyle influencer, warm bright smile, "
            "soft shoulder-length dark brown wavy hair, light natural commercial makeup, "
            "wearing a clean cream-white ribbed knit cardigan, seated in a bright cozy sunlit modern dressing room "
            "with soft neutral curtains and warm tabletop bokeh background, photorealistic commercial portrait."
        ),
    },
    {
        "id": "gentle_daily",
        "name": "温柔居家小姐姐",
        "tagline": "26岁治愈亲切 · 极简奶油居家风",
        "default_minimax_voice": "Chinese (Mandarin)_Warm_Bestie",
        "default_gemini_voice": "Aoede",
        "default_edge_voice": "zh-CN-XiaoyiNeural",
        "appearance_prompt": (
            "Gentle 26-year-old East Asian woman with warm approachable eyes and natural soft smile, "
            "neat low ponytail with soft side bangs, wearing an oatmeal beige cashmere sweater, "
            "in a minimalist cream-toned sunlit home living area with wooden vanity table and soft warm daylight, "
            "photorealistic lifestyle commercial photography."
        ),
    },
    {
        "id": "chic_office",
        "name": "知性职场轻熟女",
        "tagline": "29岁精致干练 · 专业测评信赖感",
        "default_minimax_voice": "Chinese (Mandarin)_IntellectualGirl",
        "default_gemini_voice": "Leda",
        "default_edge_voice": "zh-CN-XiaoxiaoNeural",
        "appearance_prompt": (
            "Elegant 29-year-old East Asian professional woman, poised confident warm smile, "
            "sleek collarbone-length black hair, minimal pearl stud earrings, wearing a tailored light ivory blazer "
            "over a soft white silk top, clean bright modern studio apartment background with soft diffused key light, "
            "photorealistic high-end commercial video portrait."
        ),
    },
    {
        "id": "warm_mom",
        "name": "亲和精致宝妈",
        "tagline": "31岁温婉真诚 · 家居个护强共鸣",
        "default_minimax_voice": "Chinese (Mandarin)_Warm_Bestie",
        "default_gemini_voice": "Kore",
        "default_edge_voice": "zh-CN-XiaoyiNeural",
        "appearance_prompt": (
            "Warm trustworthy 31-year-old East Asian woman with kind expressive eyes and genuine gentle smile, "
            "soft natural medium-length dark hair loosely tied back, wearing a comfortable soft apricot linen blouse, "
            "bright tidy warm family living room background with soft afternoon window light, "
            "authentic photorealistic commercial UGC portrait."
        ),
    },
]

_PRESET_MAP = {p["id"]: p for p in FEMALE_HOST_PRESETS}


def get_host_preset(preset_id: str | None) -> dict[str, str]:
    pid = (preset_id or "crisp_influencer").strip()
    return _PRESET_MAP.get(pid, FEMALE_HOST_PRESETS[0])


def is_host_ugc_task(task: VideoTask) -> bool:
    vc = task.voice_config_json or {}
    return str(vc.get("presentation_mode") or "product_showcase").strip().lower() == "female_host_ugc"


def is_aroll_host_shot(shot_index: int, total_shots: int) -> bool:
    """黄金 A-Roll / B-Roll 结构：第 1 镜（开场钩子）与最后 1 镜（收尾促单）为女主播手持产品出镜，中间镜为纯锁品使用特写。"""
    if total_shots <= 2:
        return shot_index == 1
    return shot_index == 1 or shot_index == total_shots


def find_uploaded_host_portrait(assets: list[ProductAsset]) -> ProductAsset | None:
    for a in assets:
        if (a.asset_role or "").lower() == "host_portrait":
            return a
    return None


def select_clean_product_photo_paths(
    task: VideoTask,
    fallback_paths: list[Path] | None = None,
    max_count: int = 4,
) -> list[Path]:
    """
    为 A-Roll 女主播手持出镜挑选干净的商品实拍图（排除参考视频、视频抽帧与主播定妆照），
    按 main -> front -> hero -> detail -> 其他 排序，最多返回 max_count 张，
    确保与主播定妆照/首帧合并后总参考图数量 <= 6（绝不触发 CLIProxy 8 图截断或超时）。
    """
    storage = get_storage()
    role_rank = {
        "main": 0,
        "front": 1,
        "hero": 2,
        "detail": 3,
        "gallery": 4,
    }
    candidates = [
        a
        for a in (task.product.assets or [])
        if (a.asset_role or "").lower() not in ("ref_video", "ref_video_frame", "host_portrait")
    ]
    candidates.sort(
        key=lambda a: (
            role_rank.get((a.asset_role or "").lower(), 9),
            int(getattr(a, "sort_order", 0) or 0),
            int(getattr(a, "id", 0) or 0),
        )
    )
    paths: list[Path] = []
    seen: set[str] = set()
    for a in candidates:
        p = storage.resolve_local_path(a.local_path)
        if p.exists():
            key = str(p.resolve())
            if key not in seen:
                seen.add(key)
                paths.append(p)
        if len(paths) >= max_count:
            break
    if not paths and fallback_paths:
        for p in fallback_paths:
            if p and p.exists():
                key = str(p.resolve())
                if key not in seen:
                    seen.add(key)
                    paths.append(p)
            if len(paths) >= max_count:
                break
    return paths


async def ensure_task_host_portrait(
    task: VideoTask,
    provider: GenAIProvider,
    unit_cost: float,
) -> tuple[Path | None, dict[str, Any] | None]:
    """
    Step 1.5：为女主播手持口播任务锁定唯一女主播定妆照。
    - 若用户已上传 host_portrait 照片，直接复用（¥0 额外费用）；
    - 若任务已生成过 host_portrait_path 且文件存在，幂等复用；
    - 否则按所选女主播预设生成 1 张固定面容/服装/场景的半身定妆照。
    返回：(host_portrait_abs_path, usage_meta_dict_or_None)
    """
    storage = get_storage()
    vc = dict(task.voice_config_json or {})

    # 1) 已有生成记录直接幂等复用
    existing_rel = str(vc.get("host_portrait_path") or "").strip()
    if existing_rel:
        existing_abs = storage.resolve_local_path(existing_rel)
        if existing_abs.exists():
            return existing_abs, None

    # 2) 用户上传了固定女模特/本人照片，直接锁定复用
    uploaded = find_uploaded_host_portrait(task.product.assets)
    if uploaded:
        up_abs = storage.resolve_local_path(uploaded.local_path)
        if up_abs.exists():
            vc["host_portrait_path"] = uploaded.local_path
            vc["host_portrait_url"] = storage.to_media_url(uploaded.local_path) or ""
            task.voice_config_json = vc
            return up_abs, None

    # 3) 按所选预设生成唯一固定女主播定妆照（仅 1 张图，后续所有 A-Roll 镜严格锚定）
    preset = get_host_preset(str(vc.get("host_preset_id") or "crisp_influencer"))
    casting_prompt = (
        "COMMERCIAL PRESENTER CASTING ANCHOR (SOLO PORTRAIT, NO PRODUCT IN HANDS YET): "
        f"{preset['appearance_prompt']} "
        "Medium chest-up portrait facing the camera directly with natural relaxed posture, "
        "clean soft studio/home lighting, crisp facial details, realistic skin texture, "
        "no text, no watermark, no split screen."
    )
    img_override = str(vc.get("image_provider") or "auto")
    img_bytes, meta = await provider.generate_keyframe(
        prompt=casting_prompt,
        ref_image_paths=[],
        aspect_ratio=task.aspect_ratio,
        resolution=task.resolution,
        prompt_mode="casting",
        image_provider_override=img_override,
    )
    rel_path, _ = storage.save_bytes(
        "keyframes",
        f"task_{task.id}",
        unique_filename("host_anchor", ".jpg"),
        img_bytes,
    )
    vc["host_portrait_path"] = rel_path
    vc["host_portrait_url"] = storage.to_media_url(rel_path) or ""
    task.voice_config_json = vc
    task.actual_cost_usd = Decimal(str(task.actual_cost_usd)) + Decimal(f"{unit_cost:.4f}")
    logger.info("已锁定女主播定妆锚点: task=%s preset=%s model=%s", task.id, preset["id"], meta.model_id)
    return storage.resolve_local_path(rel_path), {
        "model_id": meta.model_id,
        "cost_usd": unit_cost,
        "input_tokens": meta.input_tokens,
        "output_tokens": meta.output_tokens,
        "latency_ms": meta.latency_ms,
    }


def build_host_ugc_keyframe_request(
    task: VideoTask,
    shot: VideoShot,
    total_shots: int,
    host_portrait_path: Path | None,
    product_ref_paths: list[Path],
    usage_hint: str = "",
    frame_type: str = "first",
    first_frame_path: Path | None = None,
) -> tuple[str, list[Path], str]:
    """
    按 A-Roll / B-Roll 与首尾帧类型构建精准编号的多图参考包与 Prompt：
    - A-Roll 首帧（Shot 1 & Last Shot）：Image 1=固定女主播定妆照 + Image 2..N=干净商品实拍图（<=5 图，prompt_mode='drama'）
    - A-Roll 尾帧（frame_type='last'）：Image 1=本镜首帧（强制连续同一场景与衣着）+ Image 2=固定女主播定妆照 + Image 3..N=干净商品实拍图（<=5 图，prompt_mode='drama'）
    - B-Roll（中间使用与细节镜）：严禁传入女主播人脸照；尾帧以本镜首帧为 Image 1 + 商品实拍图/参考视频帧（<=6 图，prompt_mode='product'）
    返回：(prompt_text, ref_image_paths, prompt_mode)
    """
    aroll = is_aroll_host_shot(shot.shot_index, total_shots)
    is_last = (frame_type or "first").strip().lower() == "last"
    if is_last:
        base_scene = (
            (shot.last_frame_prompt or "").strip()
            or f"Subtle natural ending pose progression of: {(shot.first_frame_prompt or shot.scene_summary or '').strip()} "
               "(gentle warm smile, slight friendly nod, holding the exact product steady toward camera)"
        )
    else:
        base_scene = (shot.first_frame_prompt or shot.scene_summary or "").strip()

    if aroll and host_portrait_path and host_portrait_path.exists():
        # A-Roll 仅使用干净商品实拍图（优先 main 主图，最多 3~4 张），总参考图严格 <= 5 张，杜绝被 8 图上限截断
        prod_refs: list[Path] = []
        seen_keys: set[str] = set()
        host_key = str(host_portrait_path.resolve())
        first_key = str(first_frame_path.resolve()) if (first_frame_path and first_frame_path.exists()) else ""

        max_prod = 3 if (is_last and first_key) else 4
        for p in product_ref_paths:
            if not p or not p.exists():
                continue
            k = str(p.resolve())
            if k in seen_keys or k == host_key or (first_key and k == first_key):
                continue
            seen_keys.add(k)
            prod_refs.append(p)
            if len(prod_refs) >= max_prod:
                break

        usage_clause = (
            f" Respect authentic product orientation & grip: {usage_hint[:220]}."
            if usage_hint
            else ""
        )

        if is_last and first_frame_path and first_frame_path.exists():
            refs = [first_frame_path, host_portrait_path, *prod_refs]
            bindings = [
                "- Image 1: OPENING FRAME OF THIS EXACT SAME VIDEO SHOT. You MUST stay inside the EXACT SAME room, "
                "furniture, window/curtains, lighting, camera distance, vertical framing, and keep the woman's EXACT face, "
                "hairstyle, and EXACT clothing (same sweater/top, same color, same neckline — ZERO wardrobe change!).",
                "- Image 2: FIXED FEMALE PRESENTER ANCHOR. Double-lock her EXACT identity, hairstyle, clothing fabric/color, "
                "and room background 100% identical to Image 1 & Image 2.",
            ]
            for idx in range(3, len(refs) + 1):
                bindings.append(
                    f"- Image {idx}: EXACT UPLOADED PRODUCT '{task.product.name}'. "
                    "Keep the EXACT same intact front/main product view held in her hands as in Image 1 without any distortion."
                )
            prompt = (
                "NUMBERED REFERENCE IMAGES (FOLLOW STRICTLY):\n"
                + "\n".join(bindings)
                + "\nENDING FRAME CONTINUING DIRECTLY FROM IMAGE 1 (SAME CONTINUOUS A-ROLL SHOT):\n"
                + f"Keep the EXACT woman, outfit, hairstyle, room background, furniture, and lighting from Image 1 & Image 2 100% UNCHANGED. "
                + f"Only apply a subtle, natural conversational gesture/expression progression while holding the intact '{task.product.name}' cleanly upright near chest height (closed cover, NO open dust bin or falling debris). "
                + f"Ending moment: {base_scene}.{usage_clause} "
                + "Photorealistic single clean commercial video frame, matching vertical framing of Image 1, no text, no subtitles, no watermark."
            )
            return prompt, refs, "drama"

        refs = [host_portrait_path, *prod_refs]
        bindings = [
            "- Image 1: FIXED FEMALE PRESENTER ANCHOR. Keep her EXACT face, hairstyle, makeup, clothing (exact garment, "
            "color, neckline, fabric), and exact room background (furniture, lamp, mirror, window, lighting) 100% IDENTICAL.",
        ]
        for idx in range(2, len(refs) + 1):
            bindings.append(
                f"- Image {idx}: EXACT UPLOADED PRODUCT '{task.product.name}'. "
                "Preserve the EXACT product shape, size proportion, color, metallic trim, buttons, LED light, and logo without any distortion."
            )
        prompt = (
            "NUMBERED REFERENCE IMAGES (FOLLOW STRICTLY):\n"
            + "\n".join(bindings)
            + "\nCOMMERCIAL UGC PRESENTER SHOT (A-ROLL):\n"
            + "Medium shot (chest-up) of the EXACT woman from Image 1 wearing the EXACT SAME outfit in the EXACT SAME room background (do NOT change her clothes, do NOT add a blazer/jacket, do NOT change the room), "
            + f"naturally and gracefully holding/presenting the EXACT '{task.product.name}' from Image 2 upright near chest height "
            + "showing the intact clean front/main commercial view of the product (closed lid/cover, NO open trash bin or spilling debris), warm friendly conversational smile, looking toward camera. "
            + f"Scene action: {base_scene}.{usage_clause} "
            + "Photorealistic single clean commercial video frame, no text, no subtitles, no watermark."
        )
        return prompt, refs, "drama"

    # B-Roll：纯手部/产品使用与细节特写，严禁切出人脸导致商品变形；尾帧须以首帧作为 Image 1 防场景跳变
    broll_refs: list[Path] = []
    seen_b: set[str] = set()
    if is_last and first_frame_path and first_frame_path.exists():
        broll_refs.append(first_frame_path)
        seen_b.add(str(first_frame_path.resolve()))
    for p in product_ref_paths:
        if p and p.exists():
            k = str(p.resolve())
            if k not in seen_b:
                seen_b.add(k)
                broll_refs.append(p)
        if len(broll_refs) >= (6 if is_last else 8):
            break

    continuity_prefix = (
        "ENDING FRAME CONTINUING DIRECTLY FROM IMAGE 1 (SAME TABLETOP, LIGHTING, AND PRODUCT ANGLE): "
        if (is_last and first_frame_path and first_frame_path.exists())
        else ""
    )
    broll_prompt = (
        f"{continuity_prefix}HANDS-ONLY / MACRO PRODUCT DEMONSTRATION (B-ROLL, NO HUMAN FACE IN FRAME): {base_scene}. "
        f"Strictly preserve the EXACT uploaded '{task.product.name}' appearance, colors, buttons, and structure. "
        + (f"Strictly follow authentic usage from reference video: {usage_hint[:280]}. " if usage_hint else "")
        + "Clean commercial close-up photography only, no face, no text overlays, no watermarks."
    )
    return broll_prompt, broll_refs, "product"
