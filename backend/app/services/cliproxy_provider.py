"""CLIProxy 本地代理图片生成适配层（支持 gemini-3.1-flash-image 与 gpt-image-2 文生图/多图锁品图生图）。"""

from __future__ import annotations

import asyncio
import base64
import io
import logging
import mimetypes
import re
import time
from pathlib import Path
from typing import Any

import httpx
from PIL import Image

from app.core.config import get_settings
from app.services.edge_rpc_hub import edge_rpc_hub

logger = logging.getLogger(__name__)

# 进程级模型短暂熔断冷却表（单位：monotonic 秒）：
# 当 CLIProxy 某生图模型返回 429 冷却 / 503 无算力 / 连续读超时后，短暂冷却 300 秒，
# 避免同一短剧任务的后续 10+ 张图反复白等 60~75s 才切换到 Google Flow；冷却到期后自动恢复优先 CLIProxy！
_MODEL_COOLDOWN_UNTIL: dict[str, float] = {}
_TRANSIENT_COOLDOWN_SEC = 120.0
_TIMEOUT_COOLDOWN_SEC = 45.0


def _prepare_ref_image_bytes(path: Path, max_side: int = 1024) -> tuple[bytes, str]:
    """将超大参考图压缩为 ≤1024px RGB JPEG，避免 6~7 张多图融合上传体积过大导致 CLIProxy ReadTimeout。"""
    raw = path.read_bytes()
    try:
        with Image.open(io.BytesIO(raw)) as img:
            rgb = img.convert("RGB")
            w, h = rgb.size
            if max(w, h) > max_side or len(raw) > 350_000:
                rgb.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                rgb.save(buf, format="JPEG", quality=88)
                return buf.getvalue(), "image/jpeg"
    except Exception:
        pass
    mime = mimetypes.guess_type(str(path))[0] or "image/jpeg"
    return raw, mime


def reset_cliproxy_image_cooldown() -> None:
    """清空 CLIProxy 模型冷却缓存（供测试或手动恢复调用）。"""
    _MODEL_COOLDOWN_UNTIL.clear()


class CLIProxyAPIError(RuntimeError):
    """CLIProxy 图片接口调用失败。"""


def _is_openai_images_model(model: str) -> bool:
    """判断模型是否走 OpenAI /v1/images/generations & /v1/images/edits 协议。"""
    m = (model or "").strip().lower()
    return m.startswith(("gpt-image", "grok-imagine", "dall-e"))


def _aspect_to_openai_size(aspect_ratio: str) -> str:
    """将画幅比例映射为 gpt-image-2 支持的标准分辨率。"""
    ar = (aspect_ratio or "9:16").strip()
    if ar == "16:9":
        return "1536x1024"
    if ar == "1:1":
        return "1024x1024"
    return "1024x1536"


def _aspect_to_prompt_hint(aspect_ratio: str) -> str:
    ar = (aspect_ratio or "9:16").strip()
    if ar == "16:9":
        return "Output a 16:9 horizontal widescreen photograph."
    if ar == "1:1":
        return "Output a 1:1 square photograph."
    return "Output a 9:16 vertical portrait photograph."


def _normalize_to_jpeg(raw_bytes: bytes, aspect_ratio: str | None = None) -> bytes:
    """将 PNG / WebP / RGBA 图像统一转换为标准 RGB JPEG，并在备选模型方向完全反转时自动居中裁切对齐目标画幅。"""
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            rgb = img.convert("RGB")
            ar = (aspect_ratio or "").strip()
            w, h = rgb.size
            if ar == "9:16" and w > h * 1.1:
                # 备选模型（如 gpt-image-2 编辑接口）偶发返回横屏图时，自动居中裁切回 9:16 竖屏，避免竖屏视频出现横图变形
                target_w = max(1, int(round(h * 9 / 16)))
                left = max(0, (w - target_w) // 2)
                rgb = rgb.crop((left, 0, left + target_w, h))
            elif ar == "16:9" and h > w * 1.1:
                target_h = max(1, int(round(w * 9 / 16)))
                top = max(0, (h - target_h) // 2)
                rgb = rgb.crop((0, top, w, top + target_h))
            buf = io.BytesIO()
            rgb.save(buf, format="JPEG", quality=93)
            return buf.getvalue()
    except Exception:
        return raw_bytes


def _decode_data_uri(uri: str) -> bytes | None:
    m = re.search(r"data:image/[a-zA-Z0-9.+-]+;base64,([A-Za-z0-9+/=\s]+)", uri or "")
    if not m:
        return None
    b64_clean = re.sub(r"\s+", "", m.group(1))
    return base64.b64decode(b64_clean)


class CLIProxyImageProvider:
    """
    通过本地 CLIProxy（默认 http://127.0.0.1:8317/v1）优先调用文生图/图生图模型：
    - gemini-3.1-flash-image：走 OpenAI 兼容 /chat/completions（多图 image_url 输入，返回 choices[0].message.images）
    - gpt-image-2（及 gpt-image-*）：有参考图走 /images/edits（multipart image[]），纯文生图走 /images/generations
    支持主模型失败时自动切换备选模型（如 gemini-3.1-flash-image <-> gpt-image-2）。
    """

    def __init__(self) -> None:
        self.settings = get_settings()
        self.api_base = (self.settings.cliproxy_api_base or "").strip().rstrip("/")
        self.api_key = (self.settings.cliproxy_api_key or "").strip()
        self.primary_model = (self.settings.cliproxy_image_model or "gemini-3.1-flash-image").strip()
        self.fallback_model = (self.settings.cliproxy_fallback_image_model or "gpt-image-2").strip()

    @property
    def is_configured(self) -> bool:
        return bool((self.api_base and self.api_key) or edge_rpc_hub.has_online_session())

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"}

    async def _post_cliproxy(
        self,
        client: httpx.AsyncClient,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        form_data: dict[str, Any] | None = None,
        files_spec: list[tuple[str, str, bytes, str]] | None = None,
        timeout_sec: float = 150.0,
    ) -> tuple[int, dict[str, Any] | None, str]:
        """统一 CLIProxy POST 调用：
        - 若当前客户有在线 Mac mini WSS 轻节点，优先路由到该客户 Mac mini 本机 CLIProxy（使用客户自己的 Google One 账号）；
        - 若客户 Mac mini 本机 CLIProxy 尚未登录谷歌模型返回 4xx/5xx 或调用失败，且云端自身也配置了 CLIPROXY_API_BASE，
          则自动平滑回退到云端 CLIProxy 兜底，避免阻塞国内测试；
        - 否则直连本地/云端配置的 CLIPROXY_API_BASE。
        返回 (status_code, json_payload_or_none, raw_text)。
        """
        cloud_configured = bool(self.api_base and self.api_key)
        if edge_rpc_hub.has_online_session():
            rpc_payload: dict[str, Any] = {
                "method": "POST",
                "path": path,
                "timeout_sec": timeout_sec,
            }
            if json_body is not None:
                rpc_payload["json"] = json_body
            if form_data is not None:
                rpc_payload["data"] = form_data
            if files_spec:
                rpc_payload["files"] = [
                    {
                        "field": field,
                        "filename": fname,
                        "content_type": mime,
                        "content_b64": base64.b64encode(raw).decode("ascii"),
                    }
                    for field, fname, raw, mime in files_spec
                ]
            try:
                res = await edge_rpc_hub.call_edge("cliproxy_http", rpc_payload, timeout_sec=timeout_sec + 10.0)
                status_code = int(res.get("status_code") or 502)
                body_json = res.get("json") if isinstance(res.get("json"), dict) else None
                body_text = str(res.get("text") or "")
                if status_code < 400 or not cloud_configured:
                    return status_code, body_json, body_text
                logger.warning(
                    "客户 Mac mini 本机 CLIProxy(%s) 返回 HTTP %s，自动回退云端 CLIProxy(%s) 兜底",
                    path,
                    status_code,
                    self.api_base,
                )
            except Exception as edge_exc:
                if not cloud_configured:
                    raise
                logger.warning("客户 Mac mini 本机 CLIProxy(%s) 异常(%s)，自动回退云端 CLIProxy 兜底", path, edge_exc)

        url = f"{self.api_base}{path}"
        if files_spec:
            httpx_files = [(field, (fname, raw, mime)) for field, fname, raw, mime in files_spec]
            resp = await client.post(url, headers=self._headers(), data=form_data or {}, files=httpx_files)
        else:
            resp = await client.post(url, headers=self._headers(), json=json_body or {})
        try:
            parsed = resp.json()
            body_json = parsed if isinstance(parsed, dict) else None
        except Exception:
            body_json = None
        return resp.status_code, body_json, resp.text

    @staticmethod
    def _collect_refs(
        ref_image_paths: list[Path],
        base_frame_path: Path | None = None,
        max_refs: int = 8,
    ) -> list[Path]:
        ordered: list[Path] = []
        seen: set[str] = set()
        if base_frame_path and base_frame_path.exists():
            key = str(base_frame_path.resolve())
            seen.add(key)
            ordered.append(base_frame_path)
        for p in ref_image_paths:
            if p and p.exists():
                key = str(p.resolve())
                if key not in seen:
                    seen.add(key)
                    ordered.append(p)
            if len(ordered) >= max_refs:
                break
        return ordered

    async def _download_or_decode(self, client: httpx.AsyncClient, url_or_data: str) -> bytes:
        decoded = _decode_data_uri(url_or_data)
        if decoded:
            return decoded
        if url_or_data.startswith(("http://", "https://")):
            resp = await client.get(url_or_data)
            resp.raise_for_status()
            return resp.content
        raise CLIProxyAPIError(f"无法解析 CLIProxy 返回的图片地址: {url_or_data[:120]}")

    async def _call_chat_image_model(
        self,
        client: httpx.AsyncClient,
        model: str,
        prompt: str,
        ordered_refs: list[Path],
        aspect_ratio: str,
    ) -> bytes:
        content_parts: list[dict[str, Any]] = []
        for p in ordered_refs:
            ref_bytes, mime = _prepare_ref_image_bytes(p)
            b64 = base64.b64encode(ref_bytes).decode("ascii")
            content_parts.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{mime};base64,{b64}"},
                }
            )
        full_text = f"{_aspect_to_prompt_hint(aspect_ratio)} {prompt}".strip()
        content_parts.append({"type": "text", "text": full_text})

        status_code, payload, raw_text = await self._post_cliproxy(
            client,
            "/chat/completions",
            json_body={
                "model": model,
                "messages": [{"role": "user", "content": content_parts}],
            },
            timeout_sec=120.0,
        )
        if status_code >= 400 or payload is None:
            raise CLIProxyAPIError(f"CLIProxy chat/completions({model}) HTTP {status_code}: {raw_text[:300]}")
        choices = payload.get("choices") or []
        if not choices:
            raise CLIProxyAPIError(f"CLIProxy({model}) 返回空 choices")
        msg = choices[0].get("message") or {}

        # 1. 标准 CLIProxy gemini-3.1-flash-image 格式：message.images[].image_url.url
        images_field = msg.get("images") or []
        for item in images_field:
            if isinstance(item, dict):
                img_url = (item.get("image_url") or {}).get("url") or item.get("url")
                if img_url:
                    return _normalize_to_jpeg(await self._download_or_decode(client, img_url), aspect_ratio=aspect_ratio)
                if item.get("b64_json"):
                    return _normalize_to_jpeg(base64.b64decode(item["b64_json"]), aspect_ratio=aspect_ratio)

        # 2. 兼容 content 为列表或 markdown data URI 的返回形式
        content = msg.get("content")
        if isinstance(content, list):
            for part in content:
                if isinstance(part, dict):
                    img_url = (part.get("image_url") or {}).get("url") or part.get("url")
                    if img_url:
                        return _normalize_to_jpeg(await self._download_or_decode(client, img_url), aspect_ratio=aspect_ratio)
                    if part.get("b64_json"):
                        return _normalize_to_jpeg(base64.b64decode(part["b64_json"]), aspect_ratio=aspect_ratio)
        elif isinstance(content, str) and content.strip():
            decoded = _decode_data_uri(content)
            if decoded:
                return _normalize_to_jpeg(decoded, aspect_ratio=aspect_ratio)
            m_url = re.search(r"https?://[^\s)\"']+", content)
            if m_url:
                return _normalize_to_jpeg(await self._download_or_decode(client, m_url.group(0)), aspect_ratio=aspect_ratio)

        raise CLIProxyAPIError(f"CLIProxy({model}) 响应中未找到有效图片数据: {str(payload)[:260]}")

    async def _call_openai_image_model(
        self,
        client: httpx.AsyncClient,
        model: str,
        prompt: str,
        ordered_refs: list[Path],
        aspect_ratio: str,
    ) -> bytes:
        size = _aspect_to_openai_size(aspect_ratio)
        full_prompt = f"{_aspect_to_prompt_hint(aspect_ratio)} {prompt}".strip()
        if ordered_refs:
            files_spec: list[tuple[str, str, bytes, str]] = []
            for p in ordered_refs:
                ref_bytes, mime = _prepare_ref_image_bytes(p)
                fname = p.stem + ".jpg" if mime == "image/jpeg" else p.name
                files_spec.append(("image[]", fname, ref_bytes, mime))
            status_code, payload, raw_text = await self._post_cliproxy(
                client,
                "/images/edits",
                form_data={
                    "model": model,
                    "prompt": full_prompt,
                    "size": size,
                },
                files_spec=files_spec,
                timeout_sec=135.0,
            )
        else:
            status_code, payload, raw_text = await self._post_cliproxy(
                client,
                "/images/generations",
                json_body={
                    "model": model,
                    "prompt": full_prompt,
                    "size": size,
                },
                timeout_sec=120.0,
            )

        if status_code >= 400 or payload is None:
            raise CLIProxyAPIError(f"CLIProxy images({model}) HTTP {status_code}: {raw_text[:300]}")
        data_list = payload.get("data") or []
        if not data_list:
            raise CLIProxyAPIError(f"CLIProxy({model}) 返回空 data 列表")
        first = data_list[0]
        if first.get("b64_json"):
            return _normalize_to_jpeg(base64.b64decode(first["b64_json"]), aspect_ratio=aspect_ratio)
        if first.get("url"):
            return _normalize_to_jpeg(await self._download_or_decode(client, first["url"]), aspect_ratio=aspect_ratio)
        raise CLIProxyAPIError(f"CLIProxy({model}) 未返回 b64_json 或 url")

    async def generate_image(
        self,
        prompt: str,
        ref_image_paths: list[Path],
        aspect_ratio: str = "9:16",
        base_frame_path: Path | None = None,
        model_override: str | None = None,
    ) -> tuple[bytes, str]:
        """
        调用 CLIProxy 生成图片，返回 (jpeg_bytes, actual_model_name)。
        默认按 [primary_model, fallback_model] 顺序尝试，保障稳定性。
        """
        if not self.is_configured:
            raise CLIProxyAPIError("未配置 CLIPROXY_API_BASE 或 CLIPROXY_API_KEY")

        ordered_refs = self._collect_refs(ref_image_paths, base_frame_path=base_frame_path)
        candidates: list[str] = []
        if model_override and model_override.strip():
            candidates.append(model_override.strip())
            if self.primary_model and self.primary_model not in candidates:
                candidates.append(self.primary_model)
            if self.fallback_model and self.fallback_model not in candidates:
                candidates.append(self.fallback_model)
        else:
            if self.primary_model:
                candidates.append(self.primary_model)
            if self.fallback_model and self.fallback_model not in candidates:
                candidates.append(self.fallback_model)

        all_err_texts: list[str] = []
        now = time.monotonic()
        attempted_any = False

        async def _try_one_model(model: str) -> bytes:
            # 多图融合（4~7 张参考图）时给予更充裕读超时，彻底避免 gpt-image-2 / gemini-3.1-flash-image 在 60s 临门一脚被强断
            is_openai_img = _is_openai_images_model(model)
            base_timeout = 120.0 if is_openai_img else 90.0
            model_timeout = base_timeout + (15.0 if len(ordered_refs) >= 4 else 0.0)
            async with httpx.AsyncClient(timeout=model_timeout) as client:
                if is_openai_img:
                    return await self._call_openai_image_model(
                        client, model, prompt, ordered_refs, aspect_ratio
                    )
                return await self._call_chat_image_model(
                    client, model, prompt, ordered_refs, aspect_ratio
                )

        for idx, model in enumerate(candidates):
            # 仅在自动路由（未强制 model_override）时启用短暂冷却跳过，避免 12 镜任务反复白等上游 503/429
            if not (model_override and model_override.strip()):
                cd_until = _MODEL_COOLDOWN_UNTIL.get(model, 0.0)
                if cd_until > now:
                    remain = int(cd_until - now)
                    all_err_texts.append(f"{model}: cooldown({remain}s left)")
                    logger.info("CLIProxy 模型 %s 处于短暂冷却中（剩余 %ds），快速跳过切换下一通道", model, remain)
                    continue

            attempted_any = True
            is_last_candidate = idx == len(candidates) - 1
            max_attempts = 2 if is_last_candidate else 1
            for attempt in range(max_attempts):
                try:
                    img_bytes = await _try_one_model(model)
                    _MODEL_COOLDOWN_UNTIL.pop(model, None)
                    logger.info("CLIProxy 图片生成成功: model=%s refs=%d bytes=%d", model, len(ordered_refs), len(img_bytes))
                    return img_bytes, model
                except Exception as exc:
                    is_openai_img = _is_openai_images_model(model)
                    eff_timeout = int((120.0 if is_openai_img else 90.0) + (15.0 if len(ordered_refs) >= 4 else 0.0))
                    detail = str(exc).strip() or f"{type(exc).__name__} (timeout={eff_timeout}s)"
                    low_d = detail.lower()
                    is_transient = any(k in low_d for k in ("429", "502", "503", "504", "cooldown", "no capacity"))
                    if attempt + 1 < max_attempts and is_transient:
                        logger.warning("CLIProxy 兜底模型 %s 遇瞬时网关波动，等待 5s 后自动重试 1 次: %s", model, detail[:180])
                        await asyncio.sleep(5.0)
                        continue
                    if any(k in low_d for k in ("429", "503", "cooldown", "no capacity")) and not is_last_candidate:
                        _MODEL_COOLDOWN_UNTIL[model] = time.monotonic() + _TRANSIENT_COOLDOWN_SEC
                    elif any(k in low_d for k in ("timeout", "timed out")) and not is_last_candidate:
                        _MODEL_COOLDOWN_UNTIL[model] = time.monotonic() + _TIMEOUT_COOLDOWN_SEC
                    all_err_texts.append(f"{model}: {detail}")
                    logger.warning("CLIProxy 模型 %s 生图失败，尝试下一候选模型: %s", model, detail)

        # 若全部候选模型都仅因短暂冷却被跳过（本次未发任何请求），兜底用最快到期模型探活 1 次，避免因历史超时连带饿死
        if not attempted_any and candidates:
            probe_model = min(candidates, key=lambda m: _MODEL_COOLDOWN_UNTIL.get(m, 0.0))
            try:
                img_bytes = await _try_one_model(probe_model)
                _MODEL_COOLDOWN_UNTIL.pop(probe_model, None)
                logger.info("CLIProxy 冷却探活生图成功: model=%s refs=%d bytes=%d", probe_model, len(ordered_refs), len(img_bytes))
                return img_bytes, probe_model
            except Exception as exc:
                detail = str(exc).strip() or type(exc).__name__
                all_err_texts.append(f"{probe_model}: {detail}")

        raise CLIProxyAPIError(f"CLIProxy 全部候选生图模型失败 ({', '.join(candidates)}): {' ; '.join(all_err_texts)}")

    async def generate_text(
        self,
        prompt: str,
        ref_image_paths: list[Path] | None = None,
        model_override: str | None = None,
    ) -> tuple[str, str, int, int]:
        """
        通过 CLIProxy /chat/completions 生成多模态文本/JSON 分镜剧本，
        返回 (raw_text, actual_model, input_tokens, output_tokens)。
        """
        if not self.is_configured:
            raise CLIProxyAPIError("未配置 CLIPROXY_API_BASE 或 CLIPROXY_API_KEY")

        primary = (model_override or self.settings.cliproxy_script_model or "gemini-3.5-flash-lite").strip()
        fallback = (self.settings.cliproxy_fallback_script_model or "gemini-3.8-flash-high").strip()
        candidates: list[str] = [primary]
        if fallback and fallback not in candidates:
            candidates.append(fallback)

        ordered_refs = self._collect_refs(ref_image_paths or [], max_refs=4)
        content_parts: list[dict[str, Any]] = []
        for p in ordered_refs:
            ref_bytes, mime = _prepare_ref_image_bytes(p)
            b64 = base64.b64encode(ref_bytes).decode("ascii")
            content_parts.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{mime};base64,{b64}"},
                }
            )
        content_parts.append({"type": "text", "text": prompt})

        last_err: Exception | None = None
        async with httpx.AsyncClient(timeout=150.0) as client:
            for model in candidates:
                try:
                    status_code, payload, raw_text = await self._post_cliproxy(
                        client,
                        "/chat/completions",
                        json_body={
                            "model": model,
                            "messages": [{"role": "user", "content": content_parts}],
                            "temperature": 0.6,
                        },
                        timeout_sec=150.0,
                    )
                    if status_code >= 400 or payload is None:
                        raise CLIProxyAPIError(
                            f"CLIProxy chat/completions({model}) HTTP {status_code}: {raw_text[:300]}"
                        )
                    choices = payload.get("choices") or []
                    if not choices:
                        raise CLIProxyAPIError(f"CLIProxy({model}) 返回空 choices")
                    msg = choices[0].get("message") or {}
                    content = msg.get("content")
                    if isinstance(content, list):
                        text_out = "\n".join(
                            str(part.get("text") or "")
                            for part in content
                            if isinstance(part, dict) and part.get("text")
                        ).strip()
                    else:
                        text_out = str(content or "").strip()
                    if not text_out:
                        raise CLIProxyAPIError(f"CLIProxy({model}) 返回空文本内容")
                    usage = payload.get("usage") or {}
                    in_tok = int(usage.get("prompt_tokens") or 0)
                    out_tok = int(usage.get("completion_tokens") or 0)
                    logger.info("CLIProxy 剧本/文本生成成功: model=%s chars=%d", model, len(text_out))
                    return text_out, model, in_tok, out_tok
                except Exception as exc:
                    last_err = exc
                    logger.warning("CLIProxy 文本模型 %s 调用失败，尝试下一候选模型: %s", model, exc)

        raise CLIProxyAPIError(f"CLIProxy 全部候选文本模型失败 ({', '.join(candidates)}): {last_err}")
