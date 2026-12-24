"""Real-asset TikTok English cuts integrated with AgentRun conversations."""
from __future__ import annotations

import asyncio
import copy
import json
import logging
import os
import re
import signal
import subprocess
import sys
import unicodedata
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import ROOT_DIR
from app.core.database import get_session_factory
from app.models.entities import AgentRun, Product
from app.services.ffmpeg_service import generate_edge_tts, probe_media_duration
from app.services.genai_provider import GenAIProvider, _extract_json_payload
from app.services.skill_loader import SkillRegistry
from app.services.storage import get_storage

MODE = "tiktok_real_product"
SKILL = "tiktok-product-video"
logger = logging.getLogger(__name__)
_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
_VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".webm", ".mkv"}


class TikTokDraftUnavailable(RuntimeError):
    """The script provider could not return a usable draft."""


async def command(*args: str, timeout: float = 600) -> None:
    process = await asyncio.create_subprocess_exec(
        *args, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    try:
        _, stderr = await asyncio.wait_for(process.communicate(), timeout)
    except (asyncio.CancelledError, TimeoutError):
        if process.returncode is None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await process.wait()
        raise
    if process.returncode:
        raise RuntimeError(f"视频处理失败：{stderr.decode(errors='replace')[-800:]}")


def safe_asset(rel: str) -> Path:
    storage = get_storage()
    p = storage.resolve_local_path(rel).resolve()
    if not p.is_relative_to(storage.root_dir.resolve()) or not p.is_file():
        raise ValueError("素材不存在或不属于本地素材目录")
    return p


def probe(path: Path) -> dict:
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
        capture_output=True, text=True, timeout=20, check=True,
    )
    return json.loads(result.stdout)


def validate_video(path: Path, duration: float | None = None, width: int = 1080) -> dict:
    meta = probe(path)
    video = next((s for s in meta["streams"] if s["codec_type"] == "video"), None)
    audio = next((s for s in meta["streams"] if s["codec_type"] == "audio"), None)
    actual = float(meta["format"]["duration"])
    if not video or not audio or video["width"] != width or video["height"] != round(width * 16 / 9):
        raise ValueError("成片未通过竖屏画幅/音视频轨检查")
    if duration is not None and abs(actual - duration) > .3:
        raise ValueError("成片时长与剪辑计划不符")
    return {"duration_sec": round(actual, 3), "width": video["width"], "height": video["height"], "has_audio": True}


def allocate_times(scenes: list[dict], target: float) -> None:
    weights = [max(1, len(s["narration"].split())) for s in scenes[:-1]]
    cta_hold = min(3.5, max(2.0, round(target * 0.22, 2)))
    remainder = max(1.0, target - cta_hold)
    total_w = sum(weights) or 1
    for scene, weight in zip(scenes[:-1], weights):
        scene["duration"] = round(remainder * weight / total_w, 3)
    scenes[-1]["duration"] = round(max(1.2, target - sum(s["duration"] for s in scenes[:-1])), 3)


def estimate_cut_duration(scenes: list[dict], kind: str, requested_sec: Any = None) -> float:
    """根据英文旁白字数与自然语速自适应计算最佳视频时长（不再强制写死 37s / 15s）。"""
    words = sum(len(s["narration"].split()) for s in scenes)
    wps = 2.85 if kind == "ad" else 2.65
    min_sec, max_sec = (8.0, 30.0) if kind == "ad" else (12.0, 65.0)
    natural_sec = round(max(min_sec, min(max_sec, words / wps + 1.4)), 1)
    if requested_sec is not None:
        try:
            req = float(requested_sec)
            if min_sec <= req <= max_sec and abs(req - natural_sec) <= max(6.0, natural_sec * 0.35):
                return round(req, 1)
        except (TypeError, ValueError):
            pass
    return natural_sec


_NUMBER_PATTERN = re.compile(r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?")


def claim_numbers(text: str) -> set[str]:
    return {number.replace(",", "") for number in _NUMBER_PATTERN.findall(unicodedata.normalize("NFKC", text))}


def validate_english_claims(text: str, listing: str) -> None:
    if not text.strip() or re.search(r"[\u4e00-\u9fff]", text):
        raise ValueError("视频文字和发布文案必须填写英文")
    if re.search(r"[$€£¥]|\b(?:price|sale|discount|usd|sold out|limited stock)\b|\d+%\s*off", text, re.I):
        raise ValueError("英文脚本不得加入价格、折扣或稀缺承诺")
    unsupported = claim_numbers(text) - claim_numbers(listing)
    if unsupported:
        raise ValueError(f"脚本参数 {', '.join(sorted(unsupported))} 在商品资料中没有依据")


def normalize_plan(raw: dict, assets: list[dict], listing: str) -> dict:
    by_id = {a["id"]: a for a in assets}
    cuts = {}
    for kind, max_words in (("organic", 170), ("ad", 85)):
        raw_cut = raw.get("cuts", {}).get(kind) or {}
        rows = raw_cut.get("scenes") or []
        if not 2 <= len(rows) <= 14:
            raise ValueError("每个版本需要 2–14 个有原素材依据的场景")
        clean = []
        for i, row in enumerate(rows):
            asset = by_id.get(str(row.get("asset_id")))
            if not asset:
                raise ValueError("脚本引用了不存在的商品素材")
            text = {k: str(row.get(k) or "").strip() for k in ("headline", "caption", "narration")}
            if not all(text.values()) or any(re.search(r"[\u4e00-\u9fff]", t) for t in text.values()):
                raise ValueError("标题、字幕和旁白必须填写英文")
            combined = " ".join(text.values())
            validate_english_claims(combined, listing)
            scene = {**text, "asset_id": asset["id"], "type": asset["type"], "rotate180": bool(row.get("rotate180", False)), "cta": i == len(rows)-1}
            if len(text["headline"]) > 100 or len(text["caption"]) > 110:
                raise ValueError("标题或字幕过长，请精简后再生成")
            if asset["type"] == "video":
                scene["start"] = max(0, float(row.get("start") or 0))
            clean.append(scene)
        if sum(len(s["narration"].split()) for s in clean) > max_words:
            raise ValueError(f"{kind} 版本旁白过长，请精简")
        if clean[-1]["type"] != "still":
            raise ValueError("结尾 CTA 请使用真实商品图，以便展示按钮与商品链接提示")
        seconds = estimate_cut_duration(clean, kind, raw_cut.get("duration_sec"))
        allocate_times(clean, seconds)
        for s in clean:
            if s["type"] == "video" and s["start"] + s["duration"] > by_id[s["asset_id"]]["duration_sec"] + .05:
                raise ValueError("使用视频选段超出原片时长，请缩短选段或改用商品图")
        cuts[kind] = {"duration_sec": seconds, "scenes": clean}
    accent = raw.get("accent", [255, 46, 136])
    if not isinstance(accent, list) or len(accent) != 3 or any(type(n) is not int or not 0 <= n <= 255 for n in accent):
        accent = [255, 46, 136]
    pack = raw.get("posting_pack") or {}
    if not isinstance(pack, dict):
        pack = {}
    captions = pack.get("captions")
    if not isinstance(captions, list) or len(captions) != 3:
        pack["captions"] = ["See the real product details. #TikTokShop #ProductFinds", "A closer look at an everyday find. #TikTokShop #GiftIdeas", "Explore the product linked here. #TikTokShop #DailyFinds"]
    pack.setdefault("pinned_comment", "Which detail would you like to see next?")
    for text in [*pack["captions"], pack["pinned_comment"]]:
        validate_english_claims(str(text), listing)
    badge = str(raw.get("badge") or "PRODUCT SPOTLIGHT")[:64]
    validate_english_claims(badge, listing)
    return {"title": str(raw.get("title") or "TikTok Product Video")[:160],
            "badge": badge, "accent": accent,
            "cuts": cuts, "posting_pack": pack,
            "warnings": list(raw.get("warnings") or [])[:12]}


class TikTokProductEngine:
    def __init__(self):
        self.storage = get_storage()
        self.provider = GenAIProvider()

    def rel(self, path: Path) -> str:
        return str(path.resolve().relative_to(self.storage.root_dir.resolve()))

    async def collect(self, db, product_id, images, videos):
        listing, name, refs = "", "", list(images or []) + list(videos or [])
        if product_id:
            product = await db.scalar(select(Product).options(selectinload(Product.assets)).where(Product.id == product_id))
            if not product:
                raise ValueError("商品不存在")
            name, listing = product.name, product.description or ""
            refs += [{"rel_path": a.local_path, "label": a.original_filename} for a in product.assets if a.asset_role not in ("ref_video_frame", "host_portrait")]
        assets, seen = [], set()
        for ref in refs[:40]:
            rel = str(ref.get("rel_path") or "")
            if not rel or rel in seen:
                continue
            p = safe_asset(rel)
            if p.suffix.lower() in _IMAGE_EXTS:
                with Image.open(p) as image:
                    image.verify()
                kind, duration = "still", None
            elif p.suffix.lower() in _VIDEO_EXTS:
                meta = await asyncio.to_thread(probe, p)
                if not any(s["codec_type"] == "video" for s in meta["streams"]):
                    raise ValueError("使用视频没有有效画面轨")
                kind, duration = "video", float(meta["format"]["duration"])
            else:
                continue
            seen.add(rel)
            assets.append({"id": f"asset_{len(assets)+1}", "type": kind, "rel_path": rel,
                           "url": self.storage.to_media_url(rel), "label": str(ref.get("label") or p.name)[:128], "duration_sec": duration})
        if not any(a["type"] == "still" for a in assets):
            raise ValueError("TK 英文实拍视频至少需要一张真实商品图；请上传图片或选择含图片的商品")
        return name, listing, assets

    async def draft(self, request: str, listing: str, assets: list[dict]) -> dict:
        skill = SkillRegistry().get_skill(SKILL)
        stills = [asset for asset in assets if asset["type"] == "still"]
        has_video = any(asset["type"] == "video" for asset in assets)
        asset_instruction = (
            "Use supplied footage when it fits the scene duration and verified content. "
            "Use a product photo for scenes with no suitable footage."
            if has_video else
            "No usage video was supplied. Use only still photos for every scene, with slow zoom and hard cuts. "
            "You may reuse a photo, including when there is only one. Do not describe unseen footage."
        )
        contract = {"title": "English title", "badge": "Brand / product", "accent": [255,46,136],
                    "cuts": {k: {"duration_sec": 30 if k == "organic" else 16, "scenes": [{"asset_id": stills[0]["id"], "headline": "English headline", "caption": "Short benefit", "narration": "English spoken sentence", "start": 0, "rotate180": False}]} for k in ("organic", "ad")},
                    "posting_pack": {"captions": ["3 English captions with hashtags"], "pinned_comment": "English question"}, "warnings": []}
        prompt = (skill.instructions + "\nSystem task: Draft BOTH cuts. Return only JSON using this schema: " + json.dumps(contract) +
                  "\nDo NOT force rigid 37s or 15s lengths. Choose the best content-driven duration and pacing for maximum conversion quality "
                  "(typically ~20–55s / 55–145 words for organic, ~10–25s / 25–65 words for ad, or follow any explicit user-requested duration). "
                  "Each cut needs 2–14 scenes. End with a still-photo product-link CTA. "
                  "Select only supplied asset IDs. No fabricated specs, results, scarcity, prices or discounts. "
                  "Omit all numerical claims unless the value and unit are explicitly supported by this product's listing or user-supplied facts. "
                  "Never borrow specs from a workflow example. " + asset_instruction + " "
                  "English for all headlines, captions, narration and posting text. Put caveats in warnings. "
                  "Never generate product pictures. No Chinese text inside the video.\n" +
                  json.dumps({"request": request, "verified_listing": listing, "assets": assets}, ensure_ascii=False))
        if self.provider.is_mock:
            scenes = [{"asset_id": a["id"], "headline": "Take a closer look", "caption": "See the real product details", "narration": "Take a closer look at the product details."} for a in [stills[0], stills[min(1, len(stills) - 1)]]]
            raw = {"cuts": {k: {"scenes": copy.deepcopy(scenes)} for k in ("organic", "ad")}}
        else:
            photo_paths = [safe_asset(a["rel_path"]) for a in assets if a["type"] == "still"][:6]
            model = self.provider.settings.tiktok_cliproxy_script_model.strip()
            for attempt in range(2):
                try:
                    raw_text, _ = await self.provider.generate_multimodal_text(
                        prompt=prompt, ref_image_paths=photo_paths,
                        **({"cliproxy_model": model} if model else {}),
                    )
                except Exception as exc:
                    logger.warning("TK 英文剧本服务调用失败: %s", exc)
                    raise TikTokDraftUnavailable("英文剧本服务暂不可用，请稍后重试。") from exc
                try:
                    return normalize_plan(_extract_json_payload(raw_text), assets, listing + " " + request)
                except (ValueError, TypeError, AttributeError, KeyError) as exc:
                    logger.warning("TK 英文剧本校验失败（第 %s 次）: %s", attempt + 1, exc)
                    if attempt:
                        detail = str(exc) if type(exc) is ValueError else "脚本格式有误"
                        raise TikTokDraftUnavailable(f"英文脚本未通过校验：{detail}。") from exc
                    prompt += (
                        f"\nValidation rejected the previous draft: {exc}. Redraft both cuts as a complete JSON object. "
                        "Remove unsupported numbers from every field. If footage does not fit, use a supplied photo."
                    )
        return normalize_plan(raw, assets, listing + " " + request)

    def message(self, run, content, *, artifacts=None):
        msgs = list(run.messages_json or [])
        msgs.append({"id": f"msg_{len(msgs)+1}", "role": "assistant", "content": content,
                     "artifacts": artifacts or [], "created_at": ""})
        run.messages_json = msgs

    async def start_session(self, db, user_prompt, product_id=None, company_name="", product_name="", reference_images=None, reference_videos=None, **kwargs):
        name, listing, assets = await self.collect(db, product_id, reference_images, reference_videos)
        request = " ".join(x for x in (user_prompt, company_name, product_name or name) if x)
        plan = await self.draft(request, listing, assets)
        plan.update({"assets": assets, "listing": listing, "request": request, "version": 1, "language": "en-US", "aspect_ratio": "9:16"})
        run = AgentRun(user_prompt=request, selected_skill=SKILL, skill_mode=MODE, product_id=product_id,
                       status="WAITING_CONFIRM", current_stage="awaiting_tiktok_confirm", plan_json=plan,
                       messages_json=[{"id": "msg_1", "role": "user", "content": request, "created_at": ""}],
                       steps_trace_json=[], consistency_audit_json={"real_assets_only": True}, pending_questions_json=[], qa_report_json={})
        db.add(run)
        await db.flush()
        self.show_plan(run)
        await db.commit()
        await db.refresh(run)
        return run

    def show_plan(self, run):
        run.status, run.current_stage = "WAITING_CONFIRM", "awaiting_tiktok_confirm"
        cuts = (run.plan_json or {}).get("cuts") or {}
        org_s = int(round(float((cuts.get("organic") or {}).get("duration_sec") or 30)))
        ad_s = int(round(float((cuts.get("ad") or {}).get("duration_sec") or 16)))
        run.pending_questions_json = [{"id": "tiktok_cuts", "question": "选择要生成的英文视频版本（时长按内容与自然语速自适应）", "options": [
            {"value": "both", "label": f"两版都做：自然流量版（约 {org_s} 秒）+ 广告版（约 {ad_s} 秒）", "recommended": True},
            {"value": "organic", "label": f"只做自然流量版（约 {org_s} 秒）"},
            {"value": "ad", "label": f"只做快节奏广告版（约 {ad_s} 秒）"}]}]
        self.message(run, "已根据商品卖点与实拍素材拟好两版自适应时长英文脚本（以内容节奏与成片效果为优先，不再强卡固定秒数）。请检查画面对应关系、商品规格及图片方向；可直接输入修改意见（含自定义目标时长），确认后生成。全程使用原图/原片，价格默认不上屏。", artifacts=[
            {"type": "tiktok_product_plan", "title": run.plan_json["title"], "data": run.plan_json}])

    async def handle_reply(self, db, run_id, message="", answers=None, reference_images=None, reference_videos=None, sync=False):
        run = await db.get(AgentRun, run_id)
        if run.status in ("RUNNING", "RENDERING"):
            raise ValueError("该任务正在生成，请等待或先结束任务")
        plan = copy.deepcopy(run.plan_json)
        if message.strip() or reference_images or reference_videos:
            refs = [{"rel_path": a["rel_path"], "label": a["label"]} for a in plan["assets"]]
            _, _, assets = await self.collect(db, None, refs + list(reference_images or []), reference_videos)
            request = plan["request"] + "\n修改要求：" + message.strip()
            revised = await self.draft(request, plan["listing"], assets)
            revised.update({**{k: plan[k] for k in ("listing", "language", "aspect_ratio")}, "request": request, "assets": assets, "version": plan["version"]+1})
            run.plan_json = revised
            run.messages_json = list(run.messages_json) + [{"id": f"user_{len(run.messages_json)}", "role": "user", "content": message or "追加实拍素材", "created_at": ""}]
            self.show_plan(run)
        elif answers and answers.get("tiktok_cuts") in ("both", "organic", "ad"):
            plan["selected_cuts"] = ["organic", "ad"] if answers["tiktok_cuts"] == "both" else [answers["tiktok_cuts"]]
            run.plan_json = plan
            run.status, run.current_stage = "RENDERING", "rendering_tiktok_product"
            run.pending_questions_json = []
            self.message(run, "开始英文配音与实拍剪辑，保留原商品素材；完成后会在本对话交付视频、封面及发布文案。")
            await db.commit()
            if sync:
                return await self.render(db, run_id)
            from app.services.short_drama_skill_engine import _register_bg_task
            _register_bg_task(run_id, self.background(run_id))
        else:
            raise ValueError("请选择视频版本确认生成，或输入脚本修改要求")
        await db.commit()
        await db.refresh(run)
        return run

    async def background(self, run_id):
        async with get_session_factory()() as db:
            try:
                await self.render(db, run_id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                await db.rollback()
                run = await db.get(AgentRun, run_id)
                if run and run.status != "CANCELLED":
                    run.status, run.current_stage = "FAILED", "tiktok_render_failed"
                    self.message(run, f"实拍视频制作未完成：{str(exc)[:600]}。已完成版本和素材会保留，可断点续跑。")
                    await db.commit()

    async def resume(self, db, run_id, sync=False):
        run = await db.get(AgentRun, run_id)
        if run.status in ("RUNNING", "RENDERING"):
            raise ValueError("正在生成中")
        if not run.plan_json.get("selected_cuts"):
            self.show_plan(run)
        else:
            run.status, run.current_stage = "RENDERING", "rendering_tiktok_product"
            await db.commit()
            if sync:
                return await self.render(db, run_id)
            from app.services.short_drama_skill_engine import _register_bg_task
            _register_bg_task(run_id, self.background(run_id))
        await db.commit()
        await db.refresh(run)
        return run

    async def render(self, db, run_id):
        run = await db.get(AgentRun, run_id)
        plan = copy.deepcopy(run.plan_json)
        folder = self.storage.resolve_local_path(f"agent_sessions/run_{run_id}/tiktok_v{plan['version']}")
        folder.mkdir(parents=True, exist_ok=True)
        outputs = []
        for kind in plan["selected_cuts"]:
            cut = copy.deepcopy(plan["cuts"][kind])
            out, preview, cover = folder/f"{kind}.mp4", folder/f"{kind}-720p.mp4", folder/f"{kind}-cover.jpg"
            timing = "word_weighted"
            cfg = folder/f"{kind}.json"
            if out.exists():
                try:
                    await asyncio.to_thread(validate_video, out, cut["duration_sec"])
                except (ValueError, subprocess.SubprocessError, KeyError):
                    out.unlink()  # interrupted FFmpeg may leave an incomplete MP4
            if out.exists() and cfg.exists():
                cached = json.loads(cfg.read_text())
                cut["scenes"] = cached["scenes"]
                cut["duration_sec"] = round(sum(float(s.get("duration") or 0) for s in cut["scenes"]), 3) or cut["duration_sec"]
                timing = cached.get("timing_method", timing)
            if not out.exists():
                raw_audio, voice = folder/f"{kind}-raw.mp3", folder/f"{kind}-voice.wav"
                narration = " ".join(s["narration"] for s in cut["scenes"])
                if not raw_audio.exists() and not await generate_edge_tts(narration, raw_audio, voice_name="en-US-JennyNeural", rate="+8%" if kind == "ad" else "+4%"):
                    raise RuntimeError("英文配音暂不可用，请检查 Edge TTS 网络后续跑")
                raw_duration = await asyncio.to_thread(probe_media_duration, raw_audio)
                if raw_duration <= 1.0:
                    raise ValueError("英文配音生成异常，时长过短")
                # 以自然英文配音真实时长驱动成片时长（保留结尾 0.65s 呼吸留白，不强行变速扭曲人声）
                actual_target = round(max(6.0, min(75.0, raw_duration + 0.65)), 2)
                cut["duration_sec"] = actual_target
                await command("ffmpeg", "-y", "-v", "error", "-i", str(raw_audio), "-af", "loudnorm=I=-18:TP=-2", str(voice))
                assets = {a["id"]: a for a in plan["assets"]}
                reviewed_scenes = copy.deepcopy(cut["scenes"])
                allocate_times(reviewed_scenes, actual_target)
                timing = await asyncio.to_thread(align_scenes, voice, cut["scenes"], actual_target)
                if any(
                    s["type"] == "video" and s["start"] + s["duration"] > assets[s["asset_id"]]["duration_sec"]
                    for s in cut["scenes"]
                ):
                    cut["scenes"] = reviewed_scenes
                    timing = "reviewed_timing (preserves source footage range)"
                for s in cut["scenes"]:
                    a = assets[s["asset_id"]]
                    s["photo" if s["type"] == "still" else "source"] = str(safe_asset(a["rel_path"]))
                    if s["type"] == "video" and s["start"] + s["duration"] > a["duration_sec"]:
                        s["start"] = max(0, a["duration_sec"] - s["duration"])
                config = {"badge": plan["badge"], "accent": plan["accent"], "scenes": cut["scenes"], "timing_method": timing,
                          "voiceover": str(voice), "music": "synth", "output": str(out), "cover": str(cover)}
                cfg.write_text(json.dumps(config, ensure_ascii=False))
                await command(sys.executable, str(ROOT_DIR/".agents/skills/tiktok-product-video/scripts/render.py"), str(cfg))
            qc = await asyncio.to_thread(validate_video, out, cut["duration_sec"])
            if not preview.exists():
                await command("ffmpeg", "-y", "-v", "error", "-i", str(out), "-vf", "scale=720:1280", "-c:v", "libx264", "-threads", "2", "-preset", "veryfast", "-c:a", "aac", "-movflags", "+faststart", str(preview))
            if not cover.exists():
                await command("ffmpeg", "-y", "-v", "error", "-i", str(out), "-frames:v", "1", str(cover))
            contact = folder/f"{kind}-contact.jpg"
            await asyncio.to_thread(contact_sheet, out, cut["scenes"], contact)
            actual_sec_label = int(round(qc["duration_sec"]))
            outputs.append({"kind": kind, "label": f"自然流量版（{actual_sec_label}s）" if kind == "organic" else f"快节奏广告版（{actual_sec_label}s）",
                            **qc, "timing_method": timing,
                            **{k: self.storage.to_media_url(self.rel(p)) for k,p in (("video_url",out),("preview_url",preview),("cover_url",cover),("contact_sheet_url",contact))}})
        pack = folder/"posting-pack.txt"
        pack.write_text(posting_text(plan), encoding="utf-8")
        qa = {"real_assets_only": True, "deliverables": outputs, "posting_pack_url": self.storage.to_media_url(self.rel(pack)),
              "visual_review_required": True, "warnings": plan.get("warnings", []) + ["请复核接触表中的商品/标题对应及 Logo 方向，并试听品牌读音。", "价格未写入成片；发布前核对商品链接、SKU 和实时价格。"]}
        run = await db.get(AgentRun, run_id, populate_existing=True)
        if run.status == "CANCELLED":
            return run
        run.qa_report_json = qa
        run.status, run.current_stage = "COMPLETED", "completed"
        self.message(run, "英文实拍视频已完成，音视频轨、竖屏尺寸和时长检查通过。请查看逐场景接触表并试听配音后发布；系统未代替人工核验图片方向与卖点对应。", artifacts=[{"type": "tiktok_product_delivery", "title": plan["title"], "data": qa}])
        await db.commit()
        await db.refresh(run)
        return run


def align_scenes(voice: Path, scenes: list[dict], total: float) -> str:
    result = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(voice), "-af", "silencedetect=noise=-35dB:d=0.18", "-f", "null", "-"], capture_output=True, text=True, timeout=30, check=True)
    intervals = re.findall(r"silence_start: ([\d.]+).*?silence_end: ([\d.]+)", result.stderr, re.S)
    points = [(float(a)+float(b))/2 for a,b in intervals if .3 < float(a) < total-3.5]
    # Exact pause matching only when each internal sentence pause is identifiable.
    if len(points) == len(scenes)-1:
        points = [0, *points, total]
        if all(b-a >= .35 for a,b in zip(points, points[1:])):
            for s,a,b in zip(scenes, points, points[1:]):
                s["duration"] = round(b-a, 3)
            return "detected_sentence_pauses"
    allocate_times(scenes, total)
    return "word_weighted (pause count differed; review timing)"


def contact_sheet(video: Path, scenes: list[dict], output: Path):
    sheet = Image.new("RGB", (720, ((len(scenes)+2)//3)*450), "#eeeeee")
    draw = ImageDraw.Draw(sheet)
    elapsed = 0
    for i,s in enumerate(scenes):
        frame = output.parent/f"{output.stem}-{i}.jpg"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", str(elapsed+min(.4,s["duration"]/2)), "-i", str(video), "-frames:v", "1", "-vf", "scale=225:400", str(frame)], check=True, timeout=30)
        with Image.open(frame) as image:
            sheet.paste(image, ((i%3)*240, (i//3)*450))
        draw.text(((i%3)*240+5, (i//3)*450+405), f"Scene {i+1} / {elapsed:.1f}s", fill="black")
        elapsed += s["duration"]
    sheet.save(output, quality=88)


def posting_text(plan):
    return ("TikTok English posting pack\n\n" + json.dumps(plan.get("posting_pack", {}), ensure_ascii=False, indent=2) +
            "\n\nVoiceover scripts\n" + "\n\n".join(k+": "+" ".join(s["narration"] for s in v["scenes"]) for k,v in plan["cuts"].items()) +
            "\n\nBefore posting: check the product link / SKU and today's price. Review cover, product orientation, claims and brand pronunciation. No price was intentionally included.\n" +
            "\n".join(str(w) for w in plan.get("warnings", [])))
