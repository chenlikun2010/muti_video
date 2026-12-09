import asyncio
import base64
import io
import json
import logging
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter
from app.core.config import get_settings

logger = logging.getLogger(__name__)


@dataclass
class GenerationMeta:
    model_id: str
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    latency_ms: int = 0
    has_native_audio: bool = False


def _aspect_to_dimensions(aspect_ratio: str, resolution: str) -> tuple[int, int]:
    """根据画幅与清晰度档位返回像素尺寸（保证偶数满足 H.264 要求）。"""
    base_short = {"720p": 720, "1080p": 1080, "4k": 2160}.get(resolution, 720)
    if aspect_ratio == "16:9":
        w = int(round(base_short * 16 / 9 / 2) * 2)
        return w, base_short
    if aspect_ratio == "1:1":
        return base_short, base_short
    # 默认 9:16 抖音 / TikTok 竖屏
    h = int(round(base_short * 16 / 9 / 2) * 2)
    return base_short, h


def _resolution_to_image_size(resolution: str) -> str:
    return {"720p": "1K", "1080p": "2K", "4k": "4K"}.get(resolution.lower(), "1K")


def _extract_json_payload(raw_text: str) -> Any:
    text = (raw_text or "").strip()
    m = re.search(r"```(?:json)?\s*([\s\S]*?)```", text)
    if m:
        text = m.group(1).strip()
    return json.loads(text)


def _sanitize_commercial_video_prompt(text: str) -> str:
    """清洗容易触发视频模型安全风控误报（prohibited_content）的歧义英文词汇。"""
    replacements = {
        r"\bseductive\b": "warm affectionate",
        r"\bsensual\b": "gentle warm",
        r"\bfriction\b": "polishing",
        r"\bkiss(ing)?\b": "warm affectionate smile",
        r"\bblood(y)?\b": "red mark",
        r"\bcut(ting)?\s+(flesh|skin|meat)\b": "pinching discomfort",
        r"\btracking\s+the\s+finger\s+movement\b": "smooth close-up product showcase",
        r"\bhigh-speed\s+motor\b": "whisper-quiet electric grooming device",
    }
    out = text or ""
    for pattern, repl in replacements.items():
        out = re.sub(pattern, repl, out, flags=re.IGNORECASE)
    return out


class GenAIProvider:
    """
    Google GenAI 官方 Interactions API 统一适配层（google-genai >= 3.2.0）：
    - Day 1 (GEMINI_ENTERPRISE=false): API Key 直连 Gemini API
    - Day 2 (GEMINI_ENTERPRISE=true): enterprise=True 切 Vertex AI / Agent Platform + GCS gs:// 零拷贝
    - 离线演练 (MOCK_AI_MODE=true): 零费用本地模拟分镜/锁帧/视频，用于全流程验真
    """

    def __init__(self) -> None:
        self.settings = get_settings()
        self._clients: dict[str, Any] = {}

    @property
    def is_mock(self) -> bool:
        return self.settings.mock_ai_mode

    def _get_client(self, api_version: str | None = None):
        cache_key = api_version or "default"
        if cache_key in self._clients:
            return self._clients[cache_key]
        from google import genai
        from google.genai import types

        http_kwargs: dict[str, Any] = {"timeout": 600_000}
        if api_version:
            http_kwargs["api_version"] = api_version
        http_opts = types.HttpOptions(**http_kwargs)

        if self.settings.gemini_enterprise:
            client = genai.Client(
                enterprise=True,
                project=self.settings.gcp_project_id or None,
                location=self.settings.gcp_location or "global",
                api_key=self.settings.gemini_api_key or None,
                http_options=http_opts,
            )
        else:
            if not self.settings.gemini_api_key:
                raise RuntimeError(
                    "未配置 GEMINI_API_KEY。请在项目根目录 .env 中填入你的 API Key，"
                    "或临时设置 MOCK_AI_MODE=true 进行零成本离线演练。"
                )
            client = genai.Client(
                api_key=self.settings.gemini_api_key,
                http_options=http_opts,
            )
        self._clients[cache_key] = client
        return client

    def _upload_file_and_wait(self, client: Any, file_path: Path, mime_type: str = "image/jpeg") -> tuple[str, str]:
        """上传本地素材至 Gemini Files API 并轮询至 ACTIVE，返回 (uri, mime_type)。"""
        uploaded = client.files.upload(file=str(file_path))
        file_name = uploaded.name
        for _ in range(60):
            info = client.files.get(name=file_name)
            state_str = str(getattr(info, "state", "")).upper()
            if "ACTIVE" in state_str or not state_str:
                uri = getattr(info, "uri", None) or getattr(uploaded, "uri", None)
                ret_mime = getattr(info, "mime_type", None) or mime_type
                if not uri:
                    raise RuntimeError(f"Files API 上传成功但未返回 URI: {file_name}")
                return uri, ret_mime
            if "FAILED" in state_str:
                raise RuntimeError(f"Files API 处理文件失败: {file_name}")
            time.sleep(1.5)
        raise TimeoutError(f"等待文件 {file_name} 变为 ACTIVE 超时")

    # ------------------------------------------------------------------
    # Step 1: 智能分镜拆解（优先 CLIProxy 多模态文本模型，平滑回退 Google Interactions API）
    # ------------------------------------------------------------------
    async def generate_multimodal_text(
        self,
        prompt: str,
        ref_image_paths: list[Path] | None = None,
    ) -> tuple[str, GenerationMeta]:
        """通用多模态文本/JSON 剧本生成：优先走本地 CLIProxy（绕过 AI Studio 额度限制），失败时回退直连 Gemini。"""
        t0 = time.perf_counter()
        from app.services.edge_rpc_hub import edge_rpc_hub

        cliproxy_ready = bool(
            (
                (self.settings.cliproxy_api_base or "").strip()
                and (self.settings.cliproxy_api_key or "").strip()
            )
            or edge_rpc_hub.has_online_session()
        )
        if bool(self.settings.prefer_cliproxy_script) and cliproxy_ready:
            from app.services.cliproxy_provider import CLIProxyImageProvider

            cli_provider = CLIProxyImageProvider()
            try:
                raw_text, cli_model, in_tok, out_tok = await cli_provider.generate_text(
                    prompt=prompt,
                    ref_image_paths=ref_image_paths or [],
                )
                return raw_text, GenerationMeta(
                    model_id=f"cliproxy:{cli_model}",
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    latency_ms=int((time.perf_counter() - t0) * 1000),
                )
            except Exception as exc:
                if self.settings.disable_ai_studio_fallback:
                    raise RuntimeError(f"CLIProxy 剧本/多模态文本生成失败（已禁用 AI Studio 回退）: {exc}") from exc
                logger.warning("CLIProxy 剧本/分镜生成失败，自动平滑回退至直连 Google Gemini: %s", exc)

        def _call():
            client = self._get_client()
            inputs: list[Any] = []
            for p in (ref_image_paths or [])[:4]:
                if p.exists():
                    inputs.append(
                        {
                            "type": "image",
                            "data": base64.b64encode(p.read_bytes()).decode("ascii"),
                            "mime_type": "image/jpeg",
                        }
                    )
            inputs.append({"type": "text", "text": prompt})
            return client.interactions.create(
                model=self.settings.gemini_script_model,
                input=inputs,
            )

        interaction = await asyncio.to_thread(_call)
        raw_text = interaction.output_text or ""
        usage = getattr(interaction, "usage", None)
        meta = GenerationMeta(
            model_id=self.settings.gemini_script_model,
            input_tokens=getattr(usage, "total_input_tokens", 0) or 0,
            output_tokens=getattr(usage, "total_output_tokens", 0) or 0,
            cached_tokens=getattr(usage, "total_cached_tokens", 0) or 0,
            latency_ms=int((time.perf_counter() - t0) * 1000),
        )
        return raw_text, meta

    async def generate_storyboard(
        self,
        product_name: str,
        product_description: str,
        brand_guidelines: str,
        platform: str,
        language: str,
        render_strategy: str,
        input_mode: str,
        user_script: str,
        template_system_prompt: str,
        ref_image_paths: list[Path],
        shot_count: int = 3,
    ) -> tuple[list[dict[str, Any]], GenerationMeta]:
        t0 = time.perf_counter()
        if self.is_mock:
            shots = self._mock_storyboard(
                product_name=product_name,
                product_description=product_description,
                platform=platform,
                language=language,
                render_strategy=render_strategy,
                input_mode=input_mode,
                user_script=user_script,
                shot_count=shot_count,
            )
            return shots, GenerationMeta(
                model_id=f"mock:{self.settings.gemini_script_model}",
                input_tokens=450,
                output_tokens=620,
                latency_ms=int((time.perf_counter() - t0) * 1000),
            )

        prompt = self._build_storyboard_prompt(
            product_name=product_name,
            product_description=product_description,
            brand_guidelines=brand_guidelines,
            platform=platform,
            language=language,
            render_strategy=render_strategy,
            input_mode=input_mode,
            user_script=user_script,
            template_system_prompt=template_system_prompt,
            shot_count=shot_count,
        )

        raw_text, meta = await self.generate_multimodal_text(
            prompt=prompt,
            ref_image_paths=ref_image_paths[:4],
        )
        data = _extract_json_payload(raw_text)
        shots = data["shots"] if isinstance(data, dict) and "shots" in data else data
        return self._normalize_shots(shots, render_strategy), meta

    # ------------------------------------------------------------------
    # Step 2: Nano Banana 2.1 首尾关键帧锁定（最多 14 图融合，Interactions API）
    # ------------------------------------------------------------------
    async def generate_keyframe(
        self,
        prompt: str,
        ref_image_paths: list[Path],
        aspect_ratio: str,
        resolution: str,
        refine_instruction: str = "",
        base_frame_path: Path | None = None,
        prompt_mode: str = "product",
        image_provider_override: str | None = None,
    ) -> tuple[bytes, GenerationMeta]:
        t0 = time.perf_counter()
        width, height = _aspect_to_dimensions(aspect_ratio, resolution)
        if self.is_mock:
            img_bytes = self._mock_keyframe_image(
                prompt=prompt,
                refine_instruction=refine_instruction,
                ref_image_paths=ref_image_paths,
                width=width,
                height=height,
            )
            return img_bytes, GenerationMeta(
                model_id=f"mock:{self.settings.gemini_image_model}",
                input_tokens=800,
                output_tokens=1120,
                latency_ms=int((time.perf_counter() - t0) * 1000),
            )

        if prompt_mode == "casting":
            full_prompt = prompt
        elif prompt_mode == "drama":
            full_prompt = (
                "Cinematic photorealistic film still with STRICT visual continuity. "
                "Follow every numbered Image reference binding below literally. "
                "NEVER change any character's face, hairstyle, clothing color, or pajama fabric; "
                "NEVER change the room architecture, bed/headboard, wall color, window, or lamp layout; "
                "NEVER add extra people or unrequested products.\n"
                f"{prompt}"
            )
        else:
            full_prompt = (
                "High-end commercial e-commerce product photography, photorealistic studio shot. "
                "STRICTLY preserve the EXACT product shape, contour, color, button, LED light, "
                "logo text, label typography, packaging, and material shown in the provided reference product images without any distortion. "
                f"Scene: {prompt}. "
                "Clean photograph only, no text overlays, no watermarks, no diagrams, no captions."
            )
        if refine_instruction.strip():
            if prompt_mode == "product":
                full_prompt += (
                    f" Additional visual adjustment: {refine_instruction.strip()}. "
                    "Keep the exact uploaded product appearance from the reference images. "
                    "Output a single clean commercial photo with no text or diagrams."
                )
            elif prompt_mode == "drama":
                full_prompt += (
                    f"\nVisual adjustment (keep exact character faces, outfits, and scene layout): "
                    f"{refine_instruction.strip()}"
                )
            else:
                full_prompt += f"\nVisual adjustment: {refine_instruction.strip()}"

        image_size = _resolution_to_image_size(resolution)

        # 0. 支持显式优先走 Google Flow 生图（gflow_first / gflow_only -> Nano Banana 2.1，零 AI Studio 费用！）
        raw_img_override = (image_provider_override or "").strip().lower()
        gflow_img_tried = False
        gflow_img_err = ""
        if raw_img_override in ("gflow_first", "gflow_only"):
            from app.services.gflow_provider import GFlowAPIError, GFlowProvider

            gflow_img_tried = True
            gf_img = GFlowProvider()
            try:
                gf_bytes, gf_model = await gf_img.generate_image(
                    prompt=full_prompt,
                    ref_image_paths=ref_image_paths,
                    aspect_ratio=aspect_ratio,
                    base_frame_path=base_frame_path,
                    model="nano2.1",
                )
                return gf_bytes, GenerationMeta(
                    model_id=f"gflow:{gf_model}",
                    input_tokens=0,
                    output_tokens=0,
                    latency_ms=int((time.perf_counter() - t0) * 1000),
                )
            except (GFlowAPIError, Exception) as exc:
                gflow_img_err = str(exc)[:240]
                if raw_img_override == "gflow_only":
                    raise
                logger.warning("Google Flow 生图失败，自动尝试 CLIProxy/备选生图模型: %s", exc)

        # 1. 优先支持 CLIProxy 本地代理文生图/图生图模型（gemini-3.1-flash-image / gpt-image-2）
        from app.services.edge_rpc_hub import edge_rpc_hub

        cliproxy_ready = bool(
            (
                (self.settings.cliproxy_api_base or "").strip()
                and (self.settings.cliproxy_api_key or "").strip()
            )
            or edge_rpc_hub.has_online_session()
        )
        explicit_cliproxy = raw_img_override in ("cliproxy_auto", "cliproxy_gemini", "cliproxy_gpt")
        auto_use_cliproxy = (
            raw_img_override in ("", "auto", "gflow_first")
            and bool(self.settings.prefer_cliproxy_image)
            and cliproxy_ready
        )
        cliproxy_img_err = ""
        if (explicit_cliproxy or auto_use_cliproxy) and cliproxy_ready:
            from app.services.cliproxy_provider import CLIProxyImageProvider

            cli_provider = CLIProxyImageProvider()
            cli_model_override: str | None = None
            if raw_img_override == "cliproxy_gemini":
                cli_model_override = self.settings.cliproxy_image_model or "gemini-3.1-flash-image"
            elif raw_img_override == "cliproxy_gpt":
                cli_model_override = self.settings.cliproxy_fallback_image_model or "gpt-image-2"
            try:
                cli_bytes, cli_model = await cli_provider.generate_image(
                    prompt=full_prompt,
                    ref_image_paths=ref_image_paths,
                    aspect_ratio=aspect_ratio,
                    base_frame_path=base_frame_path,
                    model_override=cli_model_override,
                )
                return cli_bytes, GenerationMeta(
                    model_id=f"cliproxy:{cli_model}",
                    input_tokens=800,
                    output_tokens=1120,
                    latency_ms=int((time.perf_counter() - t0) * 1000),
                )
            except Exception as exc:
                cliproxy_img_err = str(exc)[:240]
                logger.warning("CLIProxy 图片生成失败，自动平滑回退至 Google Flow/备选模型: %s", exc)

        # 1.5 当 CLIProxy 限流(429)/超时或未配置时，若本地 Google Flow 已登录，自动回退至 Google Flow Nano Banana 2.1（绝不直接撞无余额的 AI Studio 402！）
        if (
            not gflow_img_tried
            and raw_img_override not in ("gemini_nano", "gemini_only", "minimax_h3", "minimax_only")
        ):
            from app.services.gflow_provider import GFlowAPIError, GFlowProvider, get_gflow_status_cached

            gflow_st = get_gflow_status_cached()
            if gflow_st.get("auth_ok"):
                gf_img = GFlowProvider()
                try:
                    gf_bytes, gf_model = await gf_img.generate_image(
                        prompt=full_prompt,
                        ref_image_paths=ref_image_paths,
                        aspect_ratio=aspect_ratio,
                        base_frame_path=base_frame_path,
                        model="nano2.1",
                    )
                    return gf_bytes, GenerationMeta(
                        model_id=f"gflow:{gf_model}",
                        input_tokens=0,
                        output_tokens=0,
                        latency_ms=int((time.perf_counter() - t0) * 1000),
                    )
                except (GFlowAPIError, Exception) as exc:
                    gflow_img_err = str(exc)[:240]
                    logger.warning("Google Flow 兜底生图失败，继续尝试 MiniMax/Gemini: %s", exc)

        # 2. 支持显式指定直连图生图引擎（gemini_nano / minimax_h3），否则严格跟随 .env MEDIA_PROVIDER_PRIORITY
        if raw_img_override in ("gemini_nano", "gemini_only"):
            priority = "gemini_only"
        elif raw_img_override in ("minimax_h3", "minimax_only"):
            priority = "minimax_only"
        elif raw_img_override == "minimax_first":
            priority = "minimax_first"
        else:
            priority = (self.settings.media_provider_priority or "minimax_first").lower()
        fallback_from_minimax = False
        if priority in ("minimax_first", "minimax_only") and (self.settings.minimax_api_key or "").strip():
            from app.services.minimax_provider import MiniMaxAPIError, MiniMaxProvider, MiniMaxQuotaError

            mm = MiniMaxProvider()
            try:
                mm_bytes, mm_model = await mm.generate_image(
                    prompt=full_prompt,
                    ref_image_paths=ref_image_paths,
                    aspect_ratio=aspect_ratio,
                    resolution=resolution,
                    refine_instruction=refine_instruction,
                    base_frame_path=base_frame_path,
                    prompt_mode=prompt_mode,
                )
                return mm_bytes, GenerationMeta(
                    model_id=f"minimax:{mm_model}",
                    input_tokens=800,
                    output_tokens=1120,
                    latency_ms=int((time.perf_counter() - t0) * 1000),
                )
            except (MiniMaxQuotaError, MiniMaxAPIError, Exception) as exc:
                if priority == "minimax_only":
                    raise
                fallback_from_minimax = True
                logger.warning("MiniMax 图片生成额度不足或调用失败，自动平滑回退至 Google Gemini (%s): %s", self.settings.gemini_image_model, exc)

        if self.settings.disable_ai_studio_fallback:
            parts: list[str] = []
            if cliproxy_img_err:
                parts.append(f"[1] CLIProxy({self.settings.cliproxy_image_model}): {cliproxy_img_err}")
            if gflow_img_err:
                parts.append(f"[2] Google Flow(nano2.1): {gflow_img_err}")
            raise RuntimeError(
                "图片生成失败（已禁用 AI Studio 回退，仅走 CLIProxy + Google Flow） -> "
                + (" | ".join(parts) or "未配置可用的 CLIProxy/Flow 图片通道")
            )

        try:
            img_bytes, in_tok, out_tok = await self._generate_keyframe_gemini(
                full_prompt=full_prompt,
                ref_image_paths=ref_image_paths,
                aspect_ratio=aspect_ratio,
                image_size=image_size,
                base_frame_path=base_frame_path,
            )
        except Exception as exc:
            if cliproxy_img_err or gflow_img_err:
                parts: list[str] = []
                if cliproxy_img_err:
                    parts.append(f"[1] CLIProxy({self.settings.cliproxy_image_model}): {cliproxy_img_err}")
                if gflow_img_err:
                    parts.append(f"[2] Google Flow(nano2.1): {gflow_img_err}")
                parts.append(f"[3] Google AI Studio 回退: {str(exc)[:220]}")
                raise RuntimeError("图片生成多级路由均失败 -> " + " | ".join(parts)) from exc
            raise
        model_tag = (
            f"fallback:{self.settings.gemini_image_model}"
            if fallback_from_minimax
            else self.settings.gemini_image_model
        )
        return img_bytes, GenerationMeta(
            model_id=model_tag,
            input_tokens=in_tok,
            output_tokens=out_tok,
            latency_ms=int((time.perf_counter() - t0) * 1000),
        )

    async def _generate_keyframe_gemini(
        self,
        full_prompt: str,
        ref_image_paths: list[Path],
        aspect_ratio: str,
        image_size: str,
        base_frame_path: Path | None = None,
    ) -> tuple[bytes, int, int]:
        def _call() -> tuple[bytes, int, int]:
            client = self._get_client()
            inputs: list[Any] = []
            # 最多融合 14 张参考图锁角色与商品（去重保持精确编号顺序）
            ordered_refs: list[Path] = []
            seen: set[str] = set()
            if base_frame_path and base_frame_path.exists():
                key = str(base_frame_path.resolve())
                seen.add(key)
                ordered_refs.append(base_frame_path)
            for p in ref_image_paths:
                if p.exists():
                    key = str(p.resolve())
                    if key not in seen:
                        seen.add(key)
                        ordered_refs.append(p)
                if len(ordered_refs) >= 14:
                    break

            for p in ordered_refs:
                inputs.append(
                    {
                        "type": "image",
                        "data": base64.b64encode(p.read_bytes()).decode("ascii"),
                        "mime_type": "image/jpeg",
                    }
                )
            inputs.append({"type": "text", "text": full_prompt})

            interaction = client.interactions.create(
                model=self.settings.gemini_image_model,
                input=inputs,
                response_format={
                    "type": "image",
                    "aspect_ratio": aspect_ratio,
                    "image_size": image_size,
                },
            )
            out_img = getattr(interaction, "output_image", None)
            if not out_img or not getattr(out_img, "data", None):
                raise RuntimeError("Nano Banana 2.1 未返回有效图像数据，请检查 API 配额或 Prompt 内容。")
            raw_data = out_img.data
            img_data = base64.b64decode(raw_data) if isinstance(raw_data, str) else bytes(raw_data)
            usage = getattr(interaction, "usage", None)
            return (
                img_data,
                getattr(usage, "total_input_tokens", 0) or 1000,
                getattr(usage, "total_output_tokens", 0) or 1120,
            )

        return await asyncio.to_thread(_call)

    # ------------------------------------------------------------------
    # Step 3: Omni Flash 1.2 锚定首尾帧 + 运镜 + 原生音效（官方 Interactions API）
    # ------------------------------------------------------------------
    async def generate_video_clip(
        self,
        first_frame_path: Path,
        last_frame_path: Path | None,
        camera_motion_prompt: str,
        audio_sfx_prompt: str,
        duration_sec: int,
        aspect_ratio: str,
        resolution: str,
        output_video_path: Path,
        first_frame_cloud_uri: str | None = None,
        last_frame_cloud_uri: str | None = None,
        dialogue_context: dict[str, Any] | None = None,
        video_provider_override: str | None = None,
        prefer_gflow_omni: bool = False,
    ) -> GenerationMeta:
        t0 = time.perf_counter()
        width, height = _aspect_to_dimensions(aspect_ratio, resolution)
        output_video_path.parent.mkdir(parents=True, exist_ok=True)

        if self.is_mock:
            await asyncio.to_thread(
                self._mock_video_clip,
                first_frame_path,
                last_frame_path,
                output_video_path,
                duration_sec,
                width,
                height,
            )
            return GenerationMeta(
                model_id=f"mock:{self.settings.gemini_video_model}",
                input_tokens=1500,
                output_tokens=duration_sec * 5792,
                latency_ms=int((time.perf_counter() - t0) * 1000),
            )

        # 官方约束：双帧首尾插值支持 3s~10s；单首帧支持 3s~15s；支持 16:9 / 9:16（1:1 自动按 9:16 后由 FFmpeg 裁剪）
        has_last = bool(last_frame_path and last_frame_path.exists())
        clamped_sec = max(3, min(10 if has_last else 15, int(duration_sec)))
        omni_ratio = aspect_ratio if aspect_ratio in ("16:9", "9:16") else "9:16"
        omni_res = resolution.lower() if resolution.lower() in ("360p", "720p", "1080p", "4k") else "720p"

        if has_last:
            role_hint = "Use the first image as the starting frame and the second image as the final frame."
        else:
            role_hint = "Use this image as the starting frame."

        clean_motion = _sanitize_commercial_video_prompt(camera_motion_prompt)
        clean_sfx = _sanitize_commercial_video_prompt(audio_sfx_prompt)

        if dialogue_context and (dialogue_context.get("line_text") or dialogue_context.get("speaker")):
            # 规则 2 + 方案 B/D：按声音安排镜头——注入说话人声线质感、景别反打调度与精确开口窗口，兼顾自然对口型与原生人声质感！
            spk = str(dialogue_context.get("speaker") or "the speaker").strip()
            line_txt = str(dialogue_context.get("line_text") or "").strip()
            emo = _sanitize_commercial_video_prompt(str(dialogue_context.get("emotion_tag") or "natural expressive"))
            action_desc = _sanitize_commercial_video_prompt(str(dialogue_context.get("scene_action") or ""))
            voice_desc = _sanitize_commercial_video_prompt(str(dialogue_context.get("voice_desc") or ""))
            shot_framing = str(dialogue_context.get("shot_framing") or "front_talking").strip().lower()
            lead_p = float(dialogue_context.get("lead_pause_sec") or 0.35)
            aud_d = float(dialogue_context.get("audio_duration_sec") or max(2.0, clamped_sec - 1.0))
            tail_p = float(dialogue_context.get("tail_pause_sec") or 0.5)
            from app.services.language_catalog import get_language_spec

            dlg_lang_spec = get_language_spec(str(dialogue_context.get("language") or "zh-CN"))
            dlg_lang_name = "Mandarin Chinese" if dlg_lang_spec.code == "zh-CN" else dlg_lang_spec.english_name
            voice_clause = f" Voice timbre: {voice_desc}." if voice_desc else ""
            if shot_framing == "product_macro_voiceover":
                video_prompt = (
                    f"{role_hint} STRICT SINGLE-SHOT PRODUCT CONTINUITY LOCK: "
                    f"Keep the camera 100% locked on the EXACT product, hands, tabletop, and lighting shown in the starting and final frames throughout the entire clip. "
                    f"STRICTLY preserve the exact product silhouette, color, metallic trim, buttons, grinding wheel, slot, and PUSH compartment — NEVER morph, redesign, or substitute the product. "
                    f"FORBIDDEN: NEVER cut to a talking head, NEVER invent or reveal a human face or presenter, NEVER insert scene jump cuts. "
                    f"Smooth continuous hand demonstration: {action_desc or clean_motion}. Camera motion: {clean_motion}. "
                    f"OFF-SCREEN STUDIO VOICEOVER ONLY (画外音，画面中不要出现说话人脸): "
                    f"[{0.0:.1f}-{lead_p:.2f}s] brief natural beat, "
                    f"[{lead_p:.2f}-{lead_p + aud_d:.2f}s] ({aud_d:.2f}s) clear off-screen {spk} speaks the {dlg_lang_name} voiceover「{line_txt}」with {emo} tone,{voice_clause} "
                    f"[{lead_p + aud_d:.2f}-{lead_p + aud_d + tail_p:.2f}s] calm silent visual finish. "
                    f"CRITICAL PACING: Finish speaking the entire off-screen line cleanly before the final {tail_p:.2f}s so the last word is NEVER cut off. "
                    f"Ambient sound: {clean_sfx}."
                )
                safe_fallback_prompt = (
                    f"{role_hint} Single unbroken commercial product macro demonstration smoothly interpolating from the first frame to the final frame. "
                    f"Strictly preserve exact product shape, trim, buttons, and hands. Do NOT show any human face or talking head. Quiet studio ambiance."
                )
            else:
                if shot_framing in ("ots_reaction", "action_cutaway"):
                    framing_clause = (
                        "CINEMATIC FRAMING: Over-the-shoulder / reaction cutaway shot; focus on expressive eyes, "
                        "hand props, and listener reaction rather than a static frontal mouth close-up. "
                    )
                elif dialogue_context.get("is_lip_sync"):
                    framing_clause = (
                        "CRITICAL LIP-SYNC REQUIREMENT: Keep the speaker's face and mouth clearly visible in frame; "
                        f"articulate every {dlg_lang_name} syllable naturally and precisely in sync with the speaking window. "
                    )
                else:
                    framing_clause = ""
                video_prompt = (
                    f"{role_hint} In a single unbroken cinematic narrative shot, preserve exact character identity, outfit, and scene layout. "
                    f"{framing_clause}"
                    f"Action: {action_desc or clean_motion}. Camera motion: {clean_motion}. "
                    f"Speaking timing: [{0.0:.1f}-{lead_p:.2f}s] brief natural beat, "
                    f"[{lead_p:.2f}-{lead_p + aud_d:.2f}s] ({aud_d:.2f}s) {spk} delivers the {dlg_lang_name} line「{line_txt}」with {emo} expression "
                    f"and matching natural mouth movement,{voice_clause} "
                    f"[{lead_p + aud_d:.2f}-{lead_p + aud_d + tail_p:.2f}s] calm silent reaction pause. "
                    f"CRITICAL PACING: Finish speaking the entire line cleanly before the final {tail_p:.2f}s so the last word is NEVER cut off. "
                    f"Ambient sound: {clean_sfx}."
                )
                safe_fallback_prompt = (
                    f"{role_hint} Single unbroken cinematic drama shot strictly preserving opening and ending frame expressions ({emo}) "
                    f"and action ({action_desc or clean_motion}), subtle camera motion, quiet ambient room tone."
                )
        else:
            video_prompt = (
                f"{role_hint} In a single unbroken commercial product shot, smoothly animate the scene "
                f"while strictly preserving product shape, texture, and brand logo. "
                f"Camera motion: {clean_motion}. "
                f"Sound design: {clean_sfx}. No dialogue."
            )
            safe_fallback_prompt = (
                f"{role_hint} Smooth gentle commercial product showcase camera movement between the frames, "
                f"clean household personal care advertisement style, soft quiet ambient room tone. No dialogue."
            )

        # 根据调用方显式指定的视频模型覆盖路由（支持 gflow_first/gflow_only/minimax_first/minimax_only/gemini_omni）
        raw_override = (video_provider_override or "").strip().lower()
        if raw_override in ("gflow_first", "gflow_only"):
            priority = raw_override
        elif raw_override in ("gemini_omni", "gemini_only"):
            priority = "gemini_only"
        elif raw_override in ("minimax_first", "minimax_only"):
            priority = raw_override
        else:
            resolved_vp = self.settings.resolve_video_provider()
            if resolved_vp in ("gflow_first", "gflow_only"):
                priority = resolved_vp
            else:
                priority = (self.settings.media_provider_priority or "minimax_first").lower()

        gflow_err_summary = ""
        minimax_err_summary = ""
        if priority in ("gflow_first", "gflow_only"):
            from app.services.gflow_provider import GFlowAPIError, GFlowProvider

            gf = GFlowProvider()
            gf_ctx = dialogue_context or {}
            gf_spoken_line = str(gf_ctx.get("line_text") or "").strip()
            gf_is_product_only = bool(gf_ctx.get("is_product_only", False))
            gf_is_voiceover = bool(gf_ctx.get("is_voiceover", False))
            gf_strict_omni = bool(gf_ctx.get("strict_omni_only", False))
            want_gf_native = bool(gf_spoken_line and (gf_is_voiceover or gf_ctx.get("is_lip_sync", True)))
            gf_lang = str(gf_ctx.get("language") or "zh-CN")
            gf_emo = str(gf_ctx.get("emotion_tag") or "").strip()
            gf_action = str(gf_ctx.get("scene_action") or "").strip()
            gf_is_drama = bool(prefer_gflow_omni or gf_ctx.get("is_drama", False))
            if gf_is_product_only:
                gflow_visual_prompt = (
                    f"{role_hint} Pure tabletop commercial product beauty shot with NO people. "
                    f"{gf_action + ' ' if gf_action else ''}"
                    f"Keep the solid electric personal-care gadget completely intact, dry, and stationary on the tabletop; "
                    f"STRICTLY NO smoke, NO steam, NO mist, NO morphing. Camera motion: {clean_motion}."
                )
            elif gf_is_drama:
                gflow_visual_prompt = (
                    f"{role_hint} In a single unbroken cinematic narrative shot, strictly preserve exact character identities, "
                    f"outfits, room layout, and the authentic emotional progression from the starting frame to the ending frame. "
                    f"{('Scene action: ' + gf_action + '. ') if gf_action else ''}"
                    f"{('Authentic character emotion: ' + gf_emo + '. ') if gf_emo else ''}"
                    f"Camera motion: {clean_motion}."
                )
            else:
                gflow_visual_prompt = (
                    f"{role_hint} In a single unbroken commercial shot, smoothly animate the scene "
                    f"while strictly preserving exact face, outfit, background, and product shape. "
                    f"Camera motion: {clean_motion}."
                )
            try:
                gf_model = await gf.generate_video(
                    first_frame_path=first_frame_path,
                    last_frame_path=last_frame_path if has_last else None,
                    prompt=gflow_visual_prompt,
                    duration_sec=clamped_sec,
                    aspect_ratio=omni_ratio,
                    output_video_path=output_video_path,
                    prefer_native_audio=want_gf_native,
                    spoken_line=gf_spoken_line,
                    language=gf_lang,
                    prefer_omni_model=prefer_gflow_omni,
                    is_drama=gf_is_drama,
                    emotion_tag=gf_emo,
                    is_product_only=gf_is_product_only,
                    is_voiceover=gf_is_voiceover,
                    strict_omni_only=gf_strict_omni,
                    product_lock_prompt=str(gf_ctx.get("product_lock_prompt") or ""),
                )
                return GenerationMeta(
                    model_id=f"gflow:{gf_model}",
                    input_tokens=0,
                    output_tokens=0,
                    latency_ms=int((time.perf_counter() - t0) * 1000),
                    has_native_audio=bool(gf.last_clip_has_native_audio),
                )
            except (GFlowAPIError, Exception) as exc:
                gflow_err_summary = str(exc)[:320]
                if priority == "gflow_only" or self.settings.disable_ai_studio_fallback:
                    raise RuntimeError(
                        f"Google Flow 视频生成失败（已禁用 MiniMax / AI Studio 回退，仅走 Google Flow）: {gflow_err_summary}"
                    ) from exc
                logger.warning("Google Flow CLI 生成失败或积分不足，自动平滑回退至 MiniMax/Gemini: %s", exc)
                priority = "minimax_first" if (self.settings.minimax_api_key or "").strip() else "gemini_only"

        fallback_from_minimax = False
        if priority in ("minimax_first", "minimax_only") and (self.settings.minimax_api_key or "").strip():
            from app.services.minimax_provider import MiniMaxAPIError, MiniMaxProvider, MiniMaxQuotaError

            mm = MiniMaxProvider()
            try:
                mm_model = await mm.generate_video(
                    first_frame_path=first_frame_path,
                    last_frame_path=last_frame_path if has_last else None,
                    prompt=video_prompt,
                    duration_sec=clamped_sec,
                    resolution=resolution,
                    output_video_path=output_video_path,
                )
                return GenerationMeta(
                    model_id=f"minimax:{mm_model}",
                    input_tokens=1500,
                    output_tokens=clamped_sec * 5792,
                    latency_ms=int((time.perf_counter() - t0) * 1000),
                )
            except (MiniMaxQuotaError, MiniMaxAPIError, Exception) as exc:
                minimax_err_summary = str(exc)[:220]
                if priority == "minimax_only":
                    raise
                fallback_from_minimax = True
                logger.warning(
                    "MiniMax 视频生成额度不足或调用失败，自动平滑回退至 Google Omni Flash (%s): %s",
                    self.settings.gemini_video_model,
                    exc,
                )

        try:
            in_tok, out_tok = await self._generate_video_gemini(
                first_frame_path=first_frame_path,
                last_frame_path=last_frame_path if has_last else None,
                video_prompt=video_prompt,
                safe_fallback_prompt=safe_fallback_prompt,
                clamped_sec=clamped_sec,
                omni_ratio=omni_ratio,
                omni_res=omni_res,
                output_video_path=output_video_path,
                first_frame_cloud_uri=first_frame_cloud_uri,
                last_frame_cloud_uri=last_frame_cloud_uri,
            )
        except Exception as exc:
            if gflow_err_summary or minimax_err_summary:
                chain_parts: list[str] = []
                if gflow_err_summary:
                    chain_parts.append(f"[1] Google Flow: {gflow_err_summary}")
                if minimax_err_summary:
                    chain_parts.append(f"[2] MiniMax 回退: {minimax_err_summary}")
                chain_parts.append(f"[3] Google AI Studio 回退: {str(exc)[:280]}")
                raise RuntimeError("视频生成多级路由均失败 -> " + " | ".join(chain_parts)) from exc
            raise
        model_tag = (
            f"fallback:{self.settings.gemini_video_model}"
            if fallback_from_minimax
            else self.settings.gemini_video_model
        )
        return GenerationMeta(
            model_id=model_tag,
            input_tokens=in_tok,
            output_tokens=out_tok,
            latency_ms=int((time.perf_counter() - t0) * 1000),
        )

    async def _generate_video_gemini(
        self,
        first_frame_path: Path,
        last_frame_path: Path | None,
        video_prompt: str,
        safe_fallback_prompt: str,
        clamped_sec: int,
        omni_ratio: str,
        omni_res: str,
        output_video_path: Path,
        first_frame_cloud_uri: str | None = None,
        last_frame_cloud_uri: str | None = None,
    ) -> tuple[int, int]:
        has_last = bool(last_frame_path and last_frame_path.exists())

        def _call() -> tuple[bytes, int, int]:
            # gemini-omni-1.2-flash 目前位于 v1beta 接口，显式指定 api_version="v1beta"
            client = self._get_client(api_version="v1beta")
            media_parts: list[Any] = []

            if self.settings.gemini_enterprise and first_frame_cloud_uri:
                f1_uri, f1_mime = first_frame_cloud_uri, "image/jpeg"
            else:
                f1_uri, f1_mime = self._upload_file_and_wait(client, first_frame_path, "image/jpeg")
            media_parts.append({"type": "image", "uri": f1_uri, "mime_type": f1_mime})

            if has_last and last_frame_path is not None:
                if last_frame_path == first_frame_path:
                    media_parts.append({"type": "image", "uri": f1_uri, "mime_type": f1_mime})
                elif self.settings.gemini_enterprise and last_frame_cloud_uri:
                    media_parts.append({"type": "image", "uri": last_frame_cloud_uri, "mime_type": "image/jpeg"})
                else:
                    f2_uri, f2_mime = self._upload_file_and_wait(client, last_frame_path, "image/jpeg")
                    media_parts.append({"type": "image", "uri": f2_uri, "mime_type": f2_mime})

            response_fmt = {
                "type": "video",
                "delivery": "uri",
                "aspect_ratio": omni_ratio,
                "duration": f"{clamped_sec}s",
                "resolution": omni_res,
            }

            try:
                interaction = client.interactions.create(
                    model=self.settings.gemini_video_model,
                    input=[*media_parts, {"type": "text", "text": video_prompt}],
                    response_format=response_fmt,
                )
            except Exception as exc:
                # 若因提示词歧义触发 prohibited_content 误报，自动用极简安全商业提示词重试一次
                if "prohibited_content" in str(exc).lower():
                    logger.warning("Omni Flash 触发安全风控误报，自动使用安全净化提示词重试一次: %s", exc)
                    interaction = client.interactions.create(
                        model=self.settings.gemini_video_model,
                        input=[*media_parts, {"type": "text", "text": safe_fallback_prompt}],
                        response_format=response_fmt,
                    )
                else:
                    raise

            out_video = getattr(interaction, "output_video", None)
            if not out_video or not getattr(out_video, "uri", None):
                raise RuntimeError("Omni Flash 1.2 未返回视频输出（请检查网络地区限制、余额或提示词合规性）。")

            video_bytes = client.files.download(file=out_video.uri)
            usage = getattr(interaction, "usage", None)
            return (
                bytes(video_bytes),
                getattr(usage, "total_input_tokens", 0) or 1600,
                getattr(usage, "total_output_tokens", 0) or clamped_sec * 5792,
            )

        vid_bytes, in_tok, out_tok = await asyncio.to_thread(_call)
        output_video_path.write_bytes(vid_bytes)
        return in_tok, out_tok

    # ------------------------------------------------------------------
    # 辅助 Prompt 与离线 Mock 实现
    # ------------------------------------------------------------------
    @staticmethod
    def _build_storyboard_prompt(
        product_name: str,
        product_description: str,
        brand_guidelines: str,
        platform: str,
        language: str,
        render_strategy: str,
        input_mode: str,
        user_script: str,
        template_system_prompt: str,
        shot_count: int,
    ) -> str:
        platform_desc = "中国抖音短视频（强钩子、前3秒吸睛、口语化种草）" if platform == "douyin" else "海外 TikTok 短视频（快节奏、UGC真实感、强CTA）"
        if render_strategy == "slideshow_only":
            strategy_rule = (
                f"必须严格遵循【零视频模型成本 · 图文轮播视频档】：全部 {shot_count} 个镜头必须设为 render_mode='static_ken_burns'，"
                "last_frame_prompt 一律留空（不生成尾帧，不调用任何视频生成模型）；"
                "每张图展示不同角度/场景/核心卖点（如：第1张吸睛主图、第2张核心功能特写、第3张材质细节、第4张生活使用场景、第5张开箱全家福/促单定格），"
                "narration_text 写精炼的 6~14 字卖点短标题（作为卡片花字字幕）。"
            )
        elif render_strategy == "hyperframes_ecom":
            strategy_rule = (
                f"必须严格遵循【HyperFrames 100% 锁品带货动效档 · 零视频模型变形】：全部 {shot_count} 个镜头必须设为 render_mode='static_ken_burns'，"
                "last_frame_prompt 一律留空（跳过视频扩散模型以保证商品外观 100% 不变形跑品）；"
                "全片控制在 15 秒左右，依次安排「痛点/颜值钩子 → 核心功能特写 → 材质细节实拍 → 居家使用与下单促单」，"
                "每镜 narration_text 写 10~18 字高转化口播带货文案（兼作 HyperFrames 毛玻璃卖点大字）。"
            )
        elif render_strategy == "hybrid":
            strategy_rule = (
                "必须严格遵循【15 秒精炼控本混剪档】：全片总时长严格控制在 15 秒左右（13~16 秒）；"
                "仅将最核心的 1 个产品动态展示镜头（建议第 2 镜，duration_sec=5 或 6）设为 render_mode='ai_video'，"
                "其余镜头设为 render_mode='static_ken_burns'（duration_sec=4 或 5），每镜口播精炼在 10~18 字以内以确保从容说完不截断且严控视频生成费用。"
            )
        else:
            strategy_rule = (
                "全动态 15 秒精品档：全片总时长控制在 15 秒左右（约 3 镜 × 5 秒），所有镜头 render_mode 设为 'ai_video'，"
                "且第 2 镜起尽量设 reuse_prev_last_frame=true 以复用上一镜尾帧省成本。"
            )
        script_rule = (
            f"用户提供了自定义脚本，请严格忠实保留其口播文案与卖点节奏，仅做分镜拆解与视觉 Prompt 补全：\n{user_script}"
            if input_mode == "custom_script" and user_script.strip()
            else f"请根据商品信息自动创作爆款分镜脚本。商品描述/卖点：{product_description}"
        )
        from app.services.language_catalog import get_language_spec

        lang_spec = get_language_spec(language, platform=platform)
        return f"""{template_system_prompt}

你是一位顶级电商短视频导演，负责为【{platform_desc}】拆解高精度 JSON 分镜表。
商品名称：{product_name}
品牌规范：{brand_guidelines or '保持商品真实外观、Logo清晰不变形、商业级布光'}
口播与字幕目标语种：{lang_spec.label}（语言代码：{lang_spec.code} / {lang_spec.english_name}，所有 narration_text 必须 100% 使用地道的 {lang_spec.english_name} / {lang_spec.native_name} 撰写，严禁混入中文或错误语种）
目标分镜数量：{shot_count} 个镜头
渲染降本规则：{strategy_rule}
脚本来源要求：{script_rule}
【商品实拍图铁律（必须严格遵守）】：
- 每一镜（包括第 1 镜痛点钩子）的 `first_frame_prompt` 与 `last_frame_prompt` 都必须以用户上传的真实商品参考图为主角，精确还原参考图中的外形轮廓、颜色、指示灯、按键、包装与材质细节；
- 禁止生成与上传参考图完全无关的纯传统竞品空镜（如需痛点对比，可将传统竞品放在一角虚化对比，同时在前景突出展示上传的真实商品本体）；
- 所有画面描述必须是纯摄影场景描述，禁止出现文字排版、标注箭头、流程图或字幕要求。

请仅输出合法 JSON（不要 Markdown 代码块），格式如下：
{{
  "shots": [
    {{
      "shot_index": 1,
      "render_mode": "static_ken_burns 或 ai_video",
      "duration_sec": 3,
      "scene_summary": "中文镜头简述",
      "first_frame_prompt": "英文高精度商业摄影首帧画面描述，明确产品位置、光线、构图、材质细节",
      "last_frame_prompt": "英文高精度尾帧画面描述（static_ken_burns可留空）",
      "camera_motion_prompt": "英文运镜指令，如 slow push-in macro orbit",
      "audio_sfx_prompt": "英文物理音效描述，如 crisp unboxing sound, soft ambient studio hum",
      "narration_text": "该镜头对应的口播与字幕文案（严格 100% 使用 {lang_spec.english_name} / {lang_spec.code}，精炼控制在 {lang_spec.script_length_hint}，确保全片约 15 秒且每句从容说完绝不截断）",
      "reuse_prev_last_frame": false
    }}
  ]
}}
"""

    @staticmethod
    def _normalize_shots(shots: list[dict[str, Any]], render_strategy: str) -> list[dict[str, Any]]:
        is_image_lock_mode = render_strategy in ("slideshow_only", "hyperframes_ecom")
        normalized = []
        for idx, s in enumerate(shots, start=1):
            mode = s.get("render_mode", "static_ken_burns")
            if is_image_lock_mode:
                mode = "static_ken_burns"
            elif render_strategy == "all_ai":
                mode = "ai_video"
            normalized.append(
                {
                    "shot_index": idx,
                    "render_mode": mode if mode in ("ai_video", "static_ken_burns") else "static_ken_burns",
                    "duration_sec": max(2, min(10, int(s.get("duration_sec", 3 if render_strategy == "slideshow_only" else 4)))),
                    "scene_summary": str(s.get("scene_summary", f"镜头 {idx}")),
                    "first_frame_prompt": str(s.get("first_frame_prompt", "")),
                    "last_frame_prompt": "" if is_image_lock_mode else str(s.get("last_frame_prompt", "")),
                    "camera_motion_prompt": str(s.get("camera_motion_prompt", "smooth slow push-in")),
                    "audio_sfx_prompt": str(s.get("audio_sfx_prompt", "clean commercial studio ambiance")),
                    "narration_text": str(s.get("narration_text", "")),
                    "reuse_prev_last_frame": False if is_image_lock_mode else (bool(s.get("reuse_prev_last_frame", False)) if idx > 1 else False),
                }
            )
        if render_strategy == "hybrid" and normalized and not any(x["render_mode"] == "ai_video" for x in normalized):
            hero_idx = 1 if len(normalized) > 1 else 0
            normalized[hero_idx]["render_mode"] = "ai_video"
            normalized[hero_idx]["duration_sec"] = 5
        return normalized

    @staticmethod
    def _mock_storyboard(
        product_name: str,
        product_description: str,
        platform: str,
        language: str,
        render_strategy: str,
        input_mode: str,
        user_script: str,
        shot_count: int,
    ) -> list[dict[str, Any]]:
        from app.services.language_catalog import build_mock_narrations_for_language, get_language_spec

        resolved_lang = get_language_spec(language, platform=platform).code
        custom_lines = [ln.strip() for ln in user_script.splitlines() if ln.strip()] if input_mode == "custom_script" else []
        default_narrations = build_mock_narrations_for_language(product_name, product_description, resolved_lang)

        shots = []
        slide_angles = [
            ("封面主图 · 吸睛颜值展示", "Hero commercial front shot on minimalist cream tabletop, soft morning light"),
            ("卖点特写 · 核心功能近景", "Macro close-up showcasing key functional detail and fine craftsmanship"),
            ("细节材质 · 高级质感展现", "Side macro angle highlighting premium surface finish, buttons and exact design"),
            ("生活场景 · 真实居家体验", "Warm lifestyle scene with hands naturally holding the product on wooden desk"),
            ("全家福定格 · 精致礼赠促单", "Clean top-down flat-lay showcase with soft shadow and warm aesthetic framing"),
        ]
        is_image_lock = render_strategy in ("slideshow_only", "hyperframes_ecom")
        for idx in range(1, max(2, shot_count) + 1):
            is_hero = (not is_image_lock) and ((idx == 2) or (render_strategy == "all_ai"))
            narration = custom_lines[idx - 1] if idx - 1 < len(custom_lines) else default_narrations[(idx - 1) % len(default_narrations)]
            angle_zh, angle_en = slide_angles[(idx - 1) % len(slide_angles)]
            shots.append(
                {
                    "shot_index": idx,
                    "render_mode": "ai_video" if is_hero else "static_ken_burns",
                    "duration_sec": 5 if is_hero else (4 if render_strategy == "hyperframes_ecom" else 3),
                    "scene_summary": (
                        f"图文卡 {idx}：{angle_zh}"
                        if render_strategy == "slideshow_only"
                        else (
                            f"锁品镜 {idx}：{angle_zh}（HyperFrames 零变形）"
                            if render_strategy == "hyperframes_ecom"
                            else f"镜头{idx}：" + ("核心动态卖点演示（AI视频）" if is_hero else "高清产品质感特写（省钱运镜）")
                        )
                    ),
                    "first_frame_prompt": (
                        f"{angle_en}, featuring the exact uploaded {product_name} without distortion, card {idx}."
                        if is_image_lock
                        else f"Studio hero shot of {product_name} on minimalist marble pedestal, crisp rim lighting, ultra sharp brand logo, shot {idx} start."
                    ),
                    "last_frame_prompt": f"Dynamic angle of {product_name} with soft golden light sweep and subtle sparkle, shot {idx} end." if is_hero else "",
                    "camera_motion_prompt": "smooth cinematic 30-degree orbit and gentle macro push-in" if is_hero else "slow gentle zoom-in",
                    "audio_sfx_prompt": "subtle crisp product chime and tactile studio ambiance",
                    "narration_text": narration,
                    "reuse_prev_last_frame": bool(render_strategy == "all_ai" and idx > 1),
                }
            )
        return shots

    @staticmethod
    def _mock_keyframe_image(
        prompt: str,
        refine_instruction: str,
        ref_image_paths: list[Path],
        width: int,
        height: int,
    ) -> bytes:
        canvas = Image.new("RGB", (width, height), (20, 24, 38))
        draw = ImageDraw.Draw(canvas)
        for y in range(0, height, 4):
            ratio = y / max(1, height)
            r = int(24 + 35 * ratio)
            g = int(28 + 30 * (1 - ratio))
            b = int(48 + 50 * ratio)
            draw.rectangle([(0, y), (width, y + 4)], fill=(r, g, b))

        src_path = next((p for p in ref_image_paths if p.exists()), None)
        if src_path:
            with Image.open(src_path) as prod:
                prod = prod.convert("RGB")
                bg_blur = prod.resize((width, height), Image.Resampling.BILINEAR).filter(
                    ImageFilter.GaussianBlur(radius=28)
                )
                bg_blur = ImageEnhance.Brightness(bg_blur).enhance(0.45)
                canvas.paste(bg_blur, (0, 0))
                max_w = int(width * 0.78)
                max_h = int(height * 0.62)
                prod.thumbnail((max_w, max_h), Image.Resampling.LANCZOS)
                pw, ph = prod.size
                px = (width - pw) // 2
                py = (height - ph) // 2 - int(height * 0.04)
                canvas.paste(prod, (px, py))

        draw = ImageDraw.Draw(canvas)
        badge = "MOCK KEYFRAME (REFINE)" if refine_instruction else "MOCK KEYFRAME (NANO BANANA 2.1)"
        draw.rectangle([(24, 24), (min(width - 24, 420), 66)], fill=(15, 23, 42))
        draw.text((38, 38), badge, fill=(96, 165, 250))

        buf = io.BytesIO()
        canvas.save(buf, format="JPEG", quality=92)
        return buf.getvalue()

    @staticmethod
    def _mock_video_clip(
        first_frame_path: Path,
        last_frame_path: Path | None,
        output_video_path: Path,
        duration_sec: int,
        width: int,
        height: int,
    ) -> None:
        fps = 25
        frames = duration_sec * fps
        if last_frame_path and last_frame_path.exists() and last_frame_path != first_frame_path:
            half = max(1.0, duration_sec / 2.0)
            fade_dur = min(0.8, half * 0.5)
            offset = max(0.2, half - fade_dur / 2.0)
            cmd = [
                "ffmpeg", "-y",
                "-loop", "1", "-t", f"{half + fade_dur:.2f}", "-i", str(first_frame_path),
                "-loop", "1", "-t", f"{duration_sec - half + fade_dur:.2f}", "-i", str(last_frame_path),
                "-f", "lavfi", "-t", str(duration_sec), "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
                "-filter_complex",
                f"[0:v]scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},setsar=1,fps={fps}[v0];"
                f"[1:v]scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},setsar=1,fps={fps}[v1];"
                f"[v0][v1]xfade=transition=smoothleft:duration={fade_dur:.2f}:offset={offset:.2f},format=yuv420p[v]",
                "-map", "[v]", "-map", "2:a",
                "-t", str(duration_sec),
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
                "-c:a", "aac", "-b:a", "128k",
                str(output_video_path),
            ]
        else:
            cmd = [
                "ffmpeg", "-y",
                "-loop", "1", "-i", str(first_frame_path),
                "-f", "lavfi", "-t", str(duration_sec), "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
                "-vf",
                f"scale={width * 2}:{height * 2}:force_original_aspect_ratio=increase,"
                f"crop={width * 2}:{height * 2},"
                f"zoompan=z='min(zoom+0.0018,1.18)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={width}x{height}:fps={fps},"
                f"format=yuv420p",
                "-map", "0:v", "-map", "1:a",
                "-t", str(duration_sec),
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
                "-c:a", "aac", "-b:a", "128k",
                str(output_video_path),
            ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(f"Mock FFmpeg 视频生成失败: {res.stderr[-500:]}")
