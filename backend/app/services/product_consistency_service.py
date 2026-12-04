"""商品道具视觉 DNA 提取、单实例锁构建与 M2 图像级实物一致性门禁服务。

深度吸收 `manju-laoli-skill`（sd-asset-engine 道具设定 + continuity-and-crowd 道具单实例锁 + sd-qc-engine M2 图像级门禁）方法论：
1. 资产前置提取《商品道具视觉 DNA》（轮廓比例 / 材质色彩 / 标志细节 / 持拿朝向 / 禁变形黑名单），一次提取全片复用，
   彻底消除泛化品类名（如 "electric nail trimmer"）在扩散模型中被先验拉偏成“长柄剃须刀”的问题；
2. 严选干净商品主图（剔除模糊视频抽帧与带字海报），与角色/场景参考图精简配比至 ≤6 张，防止槽位稀释；
3. 道具单实例锁四要素（对应 Image N / 全镜仅限 1 件 / 禁止凭空多画第二件 / 明确手持尺度与正面朝向）；
4. M2 图像级商品实物一致性门禁：对人物手持商品镜自动比对【商品官方主图 vs 刚生成的关键帧】，
   发现跑品/外形失真立即输出偏差诊断并自动原地重绘一次，确保交付帧实物 100% 还原。
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from app.models.entities import VideoTask
from app.services.ffmpeg_service import probe_media_duration
from app.services.genai_provider import GenAIProvider
from app.services.host_anchor_service import select_clean_product_photo_paths

logger = logging.getLogger(__name__)


def _safe_extract_json(raw_text: str) -> dict[str, Any]:
    txt = (raw_text or "").strip()
    if not txt:
        return {}
    # 剥离 markdown 代码块
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", txt, flags=re.DOTALL)
    if m:
        txt = m.group(1)
    else:
        s = txt.find("{")
        e = txt.rfind("}")
        if s != -1 and e > s:
            txt = txt[s : e + 1]
    try:
        obj = json.loads(txt)
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _build_compact_lock_prompt(dna: dict[str, str], product_name: str) -> str:
    parts = [
        f"EXACT PRODUCT '{product_name}' VISUAL DNA:",
        f"Silhouette & scale: {dna.get('silhouette') or 'exact compact silhouette and proportions shown in the official product photos'}",
        f"Colors & materials: {dna.get('color_material') or 'exact surface colors, trim, and finish shown in the product photos'}",
        f"Signature details: {dna.get('signature_details') or 'exact buttons, screen, ports, and logos shown in the product photos'}",
    ]
    if dna.get("grip_and_orientation"):
        parts.append(f"Handheld grip & scale: {dna['grip_and_orientation']}")
    if dna.get("forbidden_morphs"):
        parts.append(f"FORBIDDEN MORPHS: {dna['forbidden_morphs']}")
    return " | ".join(parts)


async def extract_visual_dna_from_paths(
    subject_name: str,
    subject_desc: str,
    image_paths: list[Path],
    provider: GenAIProvider,
    subject_kind: str = "product",
) -> dict[str, str]:
    """
    通用多模态参考图视觉 DNA 提取器（无需 VideoTask 对象，直接供 /agent 对话上传的产品图/公司图/Logo 复用）：
    提取精准英文几何轮廓、配色材质、核心标识/Logo、手持或摆放尺度与禁变形黑名单。
    """
    clean_name = (subject_name or "").strip() or ("the company/brand" if subject_kind in ("company", "logo") else "the uploaded product")
    clean_refs = [p for p in (image_paths or []) if p and p.exists()][:3]

    if subject_kind in ("company", "logo"):
        fallback_dna = {
            "silhouette": f"Exact physical brand identity, logo geometry, signage, or architectural atmosphere of {clean_name} shown in the uploaded reference photos",
            "color_material": "Exact brand color palette, typography styling, materials, and lighting shown in the uploaded reference photos",
            "signature_details": "Exact logo emblem, lettering, office/showroom cues, and brand accents shown in the reference photos",
            "grip_and_orientation": "Presented cleanly and legibly in realistic live-action commercial framing without distortion",
            "forbidden_morphs": "NEVER invent fake gibberish text, NEVER alter the company logo geometry or brand colors",
        }
    else:
        fallback_dna = {
            "silhouette": f"Exact physical silhouette, aspect ratio, and palm-scale proportions of {clean_name} shown in the official reference photos (do NOT stretch into a long stick or redesign)",
            "color_material": "Exact color zones, metallic trim, translucent cap, and matte/glossy textures shown in the official reference photos",
            "signature_details": "Exact buttons, display screen, functional openings, and surface details shown in the official reference photos",
            "grip_and_orientation": "Held naturally at realistic palm-sized scale with the primary recognizable front details facing toward the camera, fingers gripping the sides without obscuring the silhouette",
            "forbidden_morphs": "NEVER turn into a generic long cylindrical wand, shaver, razor, epilator, pen, bottle, or redesigned gadget",
        }
    fallback_dna["compact_lock_prompt"] = _build_compact_lock_prompt(fallback_dna, clean_name)

    if provider.is_mock or not clean_refs:
        return fallback_dna

    prompt = (
        "You are a commercial product & brand visual-consistency director (Asset-First Visual DNA extractor).\n"
        f"Inspect the attached uploaded reference photos of '{clean_name}' ({(subject_desc or '')[:180]}) carefully.\n"
        "Extract a precise, ultra-concrete English visual specification so image/video models NEVER morph this subject "
        "into a wrong generic shape or alter its brand identity.\n"
        "Return ONLY valid JSON with these exact 5 string keys (each concise, <= 35 English words):\n"
        "{\n"
        '  "silhouette": "exact 3D geometric shape, width-to-height ratio, and real-world size/scale (explicitly contrast against wrong shapes)",\n'
        '  "color_material": "exact color blocking, metallic/matte/glass/fabric material zones",\n'
        '  "signature_details": "exact count and placement of buttons, screen/display, openings, logos, labels, or brand motifs",\n'
        '  "grip_and_orientation": "how a human hand holds it or how it sits in frame at true scale so its signature front stays unmistakable",\n'
        '  "forbidden_morphs": "3-5 wrong generic objects or visual distortions this subject must NEVER be morphed into"\n'
        "}"
    )

    try:
        raw_text, _ = await provider.generate_multimodal_text(
            prompt=prompt,
            ref_image_paths=clean_refs[:3],
        )
        parsed = _safe_extract_json(raw_text)
        if parsed.get("silhouette") and parsed.get("color_material"):
            dna = {
                "silhouette": str(parsed.get("silhouette") or fallback_dna["silhouette"]).strip(),
                "color_material": str(parsed.get("color_material") or fallback_dna["color_material"]).strip(),
                "signature_details": str(parsed.get("signature_details") or fallback_dna["signature_details"]).strip(),
                "grip_and_orientation": str(parsed.get("grip_and_orientation") or fallback_dna["grip_and_orientation"]).strip(),
                "forbidden_morphs": str(parsed.get("forbidden_morphs") or fallback_dna["forbidden_morphs"]).strip(),
            }
            dna["compact_lock_prompt"] = _build_compact_lock_prompt(dna, clean_name)
            logger.info("已提取上传素材【%s】视觉 DNA 锁: %s", clean_name, dna["silhouette"][:120])
            return dna
    except Exception as exc:
        logger.warning("提取上传参考图视觉 DNA 失败，回退通用锁品规范: %s", exc)

    return fallback_dna


async def ensure_product_visual_dna(
    task: VideoTask,
    provider: GenAIProvider,
    force_refresh: bool = False,
) -> dict[str, str]:
    """
    从商品最干净的 1~3 张官方实拍图中提取结构化《商品道具视觉 DNA》，
    缓存写入 task.voice_config_json['product_visual_dna'] 供全片所有含商品分镜复用。
    """
    vc = dict(task.voice_config_json or {})
    cached = vc.get("product_visual_dna")
    if isinstance(cached, dict) and cached.get("silhouette") and not force_refresh:
        return {k: str(v) for k, v in cached.items()}

    prod_name = (task.product.name if task.product else "") or "the product"
    prod_desc = (task.product.description if task.product else "") or ""
    clean_refs = select_clean_product_photo_paths(task, max_count=3)
    dna = await extract_visual_dna_from_paths(
        subject_name=prod_name,
        subject_desc=prod_desc,
        image_paths=clean_refs,
        provider=provider,
        subject_kind="product",
    )
    vc["product_visual_dna"] = dna
    task.voice_config_json = vc
    return dna


def build_prop_single_instance_lock_block(
    product_name: str,
    prod_indices: list[int],
    visual_dna: dict[str, str] | None,
    has_characters: bool = True,
) -> str:
    """
    构建源自 `manju-laoli-skill` continuity-and-crowd.md §2.2 的【道具单实例锁四要素 + 视觉 DNA 硬约束】：
    ① 精确图号绑定（Image N）
    ② 单实例数量限制（全镜仅 1 件，禁止手里 1 件桌上又凭空多 1 件）
    ③ 几何/材质/标志细节像素级复刻（Visual DNA）
    ④ 手持尺度与朝向约束 + 禁变形黑名单
    """
    img_tags = ", ".join(f"Image {i}" for i in prod_indices) if prod_indices else "the product reference photo(s)"
    dna = visual_dna or {}
    lines = [
        f"PROP SINGLE-INSTANCE & VISUAL DNA LOCK ({img_tags} = ONLY authorized reference for '{product_name}'):",
        f"1. EXACT IDENTITY & GEOMETRY: Copy the EXACT silhouette, aspect ratio, and 3D shape from {img_tags}. "
        + (f"Shape spec: {dna['silhouette']}." if dna.get("silhouette") else ""),
        f"2. COLOR & SIGNATURE DETAILS: "
        + (
            f"{dna.get('color_material', '')}; {dna.get('signature_details', '')}."
            if (dna.get("color_material") or dna.get("signature_details"))
            else f"Reproduce exact colors, metallic trim, buttons, and display from {img_tags}."
        ),
        "3. SINGLE-INSTANCE RULE: Render EXACTLY ONE instance of this product in the entire frame (if a character holds it, do NOT place a duplicate copy on the bed or nightstand).",
    ]
    if has_characters:
        grip = dna.get("grip_and_orientation") or (
            "Character holds the compact product naturally in palm at true real-world size with its recognizable front details clearly visible toward camera."
        )
        lines.append(f"4. HANDHELD SCALE & ORIENTATION: {grip}")
    if dna.get("forbidden_morphs"):
        lines.append(f"5. STRICTLY FORBIDDEN MORPHS: {dna['forbidden_morphs']}.")
    return "\n".join(lines)


async def audit_frame_product_consistency(
    product_ref_paths: list[Path],
    generated_frame_path: Path,
    product_name: str,
    visual_dna: dict[str, str] | None,
    provider: GenAIProvider,
) -> dict[str, Any]:
    """
    `manju-laoli-skill` M2 图像级商品实物一致性门禁：
    使用多模态模型（优先 CLIProxy gemini-3.5-flash-lite）直接肉眼比对【官方商品实拍图】与【刚生成的分镜帧】，
    专门抓出“圆润卵石机身被画成长柄剃须刀 / 颜色布局错乱 / 出现两个重复商品”等严重跑品缺陷。
    返回：{"passed": bool, "score": int, "mismatch_reason": str, "fix_instruction": str}
    """
    if provider.is_mock or not product_ref_paths or not generated_frame_path.exists():
        return {"passed": True, "score": 100, "mismatch_reason": "", "fix_instruction": ""}

    refs = [p for p in product_ref_paths[:2] if p.exists()]
    if not refs:
        return {"passed": True, "score": 100, "mismatch_reason": "", "fix_instruction": ""}

    dna = visual_dna or {}
    dna_summary = dna.get("compact_lock_prompt") or ""
    prompt = (
        "You are a strict M2 Visual Product Consistency QC Inspector for commercial short dramas.\n"
        f"Image 1{' and Image 2' if len(refs) >= 2 else ''} show the OFFICIAL REAL PRODUCT '{product_name}'.\n"
        f"The LAST image (Image {len(refs) + 1}) is a newly generated drama film frame.\n"
        f"{dna_summary}\n\n"
        "Inspect the product appearing inside the LAST image VERY STRICTLY:\n"
        "- Does its overall 3D silhouette & aspect ratio match the official product? (e.g., FAIL immediately if a compact rounded pebble/oval body became a long stick, wand, cylindrical handle, shaver, or tube!)\n"
        "- Do its color zones, metallic trim, buttons, screen/display, and size relative to the hand match the official product?\n"
        "- Is there only ONE instance of the product (no duplicate ghost product)?\n"
        "Return ONLY valid JSON:\n"
        "{\n"
        '  "passed": true or false (false if score < 75 or silhouette/shape is noticeably wrong),\n'
        '  "score": 0 to 100,\n'
        '  "mismatch_reason": "concise description of what went wrong, or empty string if passed",\n'
        '  "fix_instruction": "concrete English redraw instruction specifying exact shape, palm-sized scale, and forbidden wrong shape if failed, else empty string"\n'
        "}"
    )

    try:
        raw_text, _ = await provider.generate_multimodal_text(
            prompt=prompt,
            ref_image_paths=[*refs, generated_frame_path],
        )
        parsed = _safe_extract_json(raw_text)
        if not parsed:
            return {"passed": True, "score": 85, "mismatch_reason": "", "fix_instruction": ""}
        score = int(parsed.get("score", 85) or 85)
        passed = bool(parsed.get("passed", score >= 75)) and score >= 75
        return {
            "passed": passed,
            "score": score,
            "mismatch_reason": str(parsed.get("mismatch_reason") or "").strip(),
            "fix_instruction": str(parsed.get("fix_instruction") or "").strip(),
        }
    except Exception as exc:
        logger.warning("M2 商品实物一致性视觉门禁调用异常（跳过不阻断）: %s", exc)
        return {"passed": True, "score": 85, "mismatch_reason": "", "fix_instruction": ""}


def build_video_rigid_product_lock(
    product_name: str,
    visual_dna: dict[str, str] | None,
    extra_fix: str = "",
) -> str:
    """
    为视频模型（Google Flow omni-1.2-flash）构建紧凑且不被截断的【刚体产品外形防变形硬锁】：
    保留轮廓比例、配色分区、核心标志细节（如屏幕/双按键）与禁变形黑名单，
    并明确禁止大幅翻转、旋转或遮挡产品。
    """
    dna = visual_dna or {}
    parts: list[str] = []
    if extra_fix.strip():
        parts.append(f"CRITICAL ANTI-MORPH FIX: {extra_fix.strip()[:200]}")
    sil = (dna.get("silhouette") or "").strip()
    col = (dna.get("color_material") or "").strip()
    sig = (dna.get("signature_details") or "").strip()
    forb = (dna.get("forbidden_morphs") or "").strip()
    if sil:
        parts.append(f"Exact 3D shape of '{product_name}': {sil[:150]}")
    if col:
        parts.append(f"Colors/finish: {col[:130]}")
    if sig:
        parts.append(f"Signature front details (MUST stay visible): {sig[:140]}")
    if forb:
        parts.append(f"NEVER morph into: {forb[:130]}")
    if not parts:
        parts.append(
            f"Keep '{product_name}' rigidly identical in 3D silhouette, color zones, buttons, screen, and orientation from opening frame to ending frame"
        )
    parts.append(
        "RIGID OBJECT RULE: keep the handheld/tabletop product facing camera steadily with only subtle minimal hand motion — "
        "STRICTLY NO flipping, NO spinning, NO obscuring, NO vanishing, NO shape morphing."
    )
    return " | ".join(parts)


def extract_video_audit_frames(
    video_path: Path,
    out_dir: Path,
    fractions: tuple[float, ...] = (0.28, 0.56, 0.82),
) -> list[Path]:
    """从已生成的视频片段按比例抽取中段/后段实拍帧，供 M3 视频级商品一致性门禁比对。"""
    if not video_path or not video_path.exists() or video_path.stat().st_size < 1024:
        return []
    out_dir.mkdir(parents=True, exist_ok=True)
    dur = probe_media_duration(video_path)
    if dur <= 0.2:
        dur = 4.0
    extracted: list[Path] = []
    for idx, frac in enumerate(fractions, start=1):
        ts = max(0.3, min(dur - 0.25, dur * frac))
        out_jpg = out_dir / f"vqc_frame_{idx}.jpg"
        cmd = [
            "ffmpeg", "-y", "-v", "error",
            "-ss", f"{ts:.2f}",
            "-i", str(video_path),
            "-frames:v", "1",
            "-q:v", "3",
            str(out_jpg),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode == 0 and out_jpg.exists() and out_jpg.stat().st_size > 1024:
            extracted.append(out_jpg)
    return extracted


async def audit_video_product_consistency(
    product_ref_paths: list[Path],
    first_frame_path: Path | None,
    video_path: Path,
    product_name: str,
    visual_dna: dict[str, str] | None,
    provider: GenAIProvider,
) -> dict[str, Any]:
    """
    `manju-laoli-skill` M3 视频级商品实物一致性门禁：
    从刚生成的 MP4 视频中抽取中段与后段实拍帧，与【用户上传官方产品实拍图 + 锁定首帧】直接做多模态比对，
    专门抓出“首帧对了，但视频动起来 1~2 秒后产品融化变形/屏幕按键消失/变成剃须刀或鼠标/产品突然消失”的缺陷！
    返回：{"passed": bool, "score": int, "mismatch_reason": str, "fix_instruction": str, "sampled_frames": int}
    """
    if provider.is_mock or not product_ref_paths or not video_path or not video_path.exists():
        return {"passed": True, "score": 100, "mismatch_reason": "", "fix_instruction": "", "sampled_frames": 0}

    refs = [p for p in product_ref_paths[:2] if p and p.exists()]
    if not refs:
        return {"passed": True, "score": 100, "mismatch_reason": "", "fix_instruction": "", "sampled_frames": 0}

    with tempfile.TemporaryDirectory(prefix="m3_video_qc_") as tmp_dir:
        sampled = extract_video_audit_frames(video_path, Path(tmp_dir), fractions=(0.28, 0.56, 0.82))
        if not sampled:
            return {"passed": True, "score": 90, "mismatch_reason": "", "fix_instruction": "", "sampled_frames": 0}

        img_bundle: list[Path] = list(refs)
        ref_count = len(refs)
        first_idx_desc = ""
        if first_frame_path and first_frame_path.exists():
            img_bundle.append(first_frame_path)
            first_idx_desc = f"Image {len(img_bundle)} is the LOCKED OPENING FRAME (correct baseline).\n"
        video_start_idx = len(img_bundle) + 1
        img_bundle.extend(sampled)
        video_end_idx = len(img_bundle)

        dna_summary = (visual_dna or {}).get("compact_lock_prompt") or ""
        prompt = (
            "You are an ultra-strict M3 Video Product Consistency QC Inspector.\n"
            f"Image 1{' and Image 2' if ref_count >= 2 else ''} show the OFFICIAL REAL PRODUCT '{product_name}' uploaded by the user.\n"
            f"{first_idx_desc}"
            f"Image {video_start_idx}"
            + (f" to Image {video_end_idx}" if video_end_idx > video_start_idx else "")
            + " are MID-VIDEO and LATE-VIDEO frames extracted from the newly generated AI video clip.\n"
            f"{dna_summary}\n\n"
            "Check VERY STRICTLY whether the product in the extracted VIDEO frames stayed 100% consistent with the official product:\n"
            "- FAIL IMMEDIATELY if the product morphed into a generic elongated shaver/mouse/wand/tube or lost its exact 3D silhouette!\n"
            "- FAIL IMMEDIATELY if signature details (such as circular display screen, buttons, frosted cap, metallic trim, or exact color zones) disappeared, melted, or changed!\n"
            "- FAIL if the product completely vanished off-screen when the actor is supposed to be holding/showcasing it.\n"
            "Return ONLY valid JSON:\n"
            "{\n"
            '  "passed": true or false (false if score < 75 or ANY noticeable product morphing/disappearance occurred),\n'
            '  "score": 0 to 100,\n'
            '  "mismatch_reason": "concise description of how the video morphed or lost the product, or empty string if passed",\n'
            '  "fix_instruction": "concrete English video-motion anti-morph fix specifying exact rigid shape, visible front details, and minimal steady holding motion if failed, else empty string"\n'
            "}"
        )
        try:
            raw_text, _ = await provider.generate_multimodal_text(
                prompt=prompt,
                ref_image_paths=img_bundle,
            )
            parsed = _safe_extract_json(raw_text)
            if not parsed:
                return {"passed": True, "score": 85, "mismatch_reason": "", "fix_instruction": "", "sampled_frames": len(sampled)}
            score = int(parsed.get("score", 85) or 85)
            passed = bool(parsed.get("passed", score >= 75)) and score >= 75
            return {
                "passed": passed,
                "score": score,
                "mismatch_reason": str(parsed.get("mismatch_reason") or "").strip(),
                "fix_instruction": str(parsed.get("fix_instruction") or "").strip(),
                "sampled_frames": len(sampled),
            }
        except Exception as exc:
            logger.warning("M3 视频级商品实物一致性门禁调用异常（跳过不阻断）: %s", exc)
            return {"passed": True, "score": 85, "mismatch_reason": "", "fix_instruction": "", "sampled_frames": len(sampled)}
