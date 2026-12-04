import asyncio
import base64
import io
import logging
import time
from pathlib import Path
from typing import Any

import httpx
from PIL import Image

from app.core.config import get_settings

logger = logging.getLogger(__name__)


class MiniMaxAPIError(RuntimeError):
    """MiniMax API 调用通用异常。"""

    def __init__(self, message: str, status_code: int | None = None, http_status: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.http_status = http_status


class MiniMaxQuotaError(MiniMaxAPIError):
    """MiniMax 账户余额/套餐额度/限流不足异常（触发自动回退 Google Gemini）。"""


# MiniMax 官方海螺语音（T2A v2）高反差中文/英文系统音色池
MINIMAX_VOICE_CATALOG = [
    {"id": "Chinese (Mandarin)_Crisp_Girl", "label": "海螺 · 清脆少女（年轻明亮女声）", "gender": "female"},
    {"id": "Chinese (Mandarin)_Kind-hearted_Elder", "label": "海螺 · 花甲奶奶（苍老沙哑长辈女声）", "gender": "female"},
    {"id": "Chinese (Mandarin)_Warm_Bestie", "label": "海螺 · 温柔闺蜜（甜美亲切女声）", "gender": "female"},
    {"id": "Chinese (Mandarin)_IntellectualGirl", "label": "海螺 · 知性御姐（干练优雅女声）", "gender": "female"},
    {"id": "Chinese (Mandarin)_Gentleman", "label": "海螺 · 温润绅士（低沉磁性男声）", "gender": "male"},
    {"id": "male-qn-badao", "label": "海螺 · 磁性霸总（威严低沉男声）", "gender": "male"},
    {"id": "male-qn-qingse", "label": "海螺 · 清朗青年（阳光自然男声）", "gender": "male"},
    {"id": "Chinese (Mandarin)_News_Anchor", "label": "海螺 · 沉稳播音（专业旁白男声）", "gender": "male"},
    {"id": "Chinese (Mandarin)_Cute_Spirit", "label": "海螺 · 萌趣童声（萌宠/俏皮音效）", "gender": "neutral"},
]


# MiniMax 官方文档中与余额/额度/套餐限额/鉴权相关的错误码
QUOTA_ERROR_CODES = {1002, 1008, 1039, 1041, 2049, 2056}
QUOTA_KEYWORDS = (
    "insufficient balance",
    "insufficient credit",
    "quota",
    "balance",
    "rate limit",
    "credit",
    "余额不足",
    "额度",
    "积分不足",
    "usage limit",
)


def is_quota_error(status_code: int | None, http_status: int | None, message: str) -> bool:
    if http_status in (402, 429):
        return True
    if status_code in QUOTA_ERROR_CODES:
        return True
    low = (message or "").lower()
    return any(kw in low for kw in QUOTA_KEYWORDS)


def _encode_image_to_data_uri(image_path: Path, max_side: int = 1280) -> str:
    """将本地参考图安全压缩并编码为 MiniMax 支持的 Base64 Data URI。"""
    with Image.open(image_path) as im:
        rgb = im.convert("RGB")
        w, h = rgb.size
        # 保证短边 > 300px 且长边不过大，兼顾清晰度与上传速度
        if max(w, h) > max_side:
            scale = max_side / float(max(w, h))
            rgb = rgb.resize((max(320, int(w * scale)), max(320, int(h * scale))), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=90)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"data:image/jpeg;base64,{b64}"


def _normalize_minimax_aspect(aspect_ratio: str) -> str:
    allowed = {"1:1", "16:9", "4:3", "3:2", "2:3", "3:4", "9:16", "21:9"}
    return aspect_ratio if aspect_ratio in allowed else "9:16"


def _map_minimax_video_resolution(resolution: str) -> str:
    low = (resolution or "720p").lower()
    if low in ("1080p", "4k"):
        return "1080P"
    return "768P"


def _map_minimax_video_duration(duration_sec: int, mm_resolution: str) -> int:
    # Hailuo 2.3 / 02: 768P 支持 6 或 10 秒；1080P 支持 6 秒
    if mm_resolution == "1080P":
        return 6
    return 10 if int(duration_sec) >= 8 else 6


class MiniMaxProvider:
    """
    MiniMax 官方 Open Platform 图像 & 视频生成适配器（platform.minimax.cn）：
    - 图像生成: POST /v1/image_generation (model=image-01, 支持 subject_reference 人物一致性参考)
    - 视频生成: POST /v1/video_generation (MiniMax-Hailuo-2.3 首帧 / MiniMax-Hailuo-02 首尾帧)
               -> GET /v1/query/video_generation?task_id=...
               -> GET /v1/files/retrieve?file_id=... -> 下载 MP4
    - 余额/额度不足（如 status_code=1008 / HTTP 402）时抛出 MiniMaxQuotaError，由上层无缝回退至 Google Gemini。
    """

    def __init__(self) -> None:
        self.settings = get_settings()

    @property
    def is_configured(self) -> bool:
        return bool((self.settings.minimax_api_key or "").strip())

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.settings.minimax_api_key.strip()}",
            "Content-Type": "application/json",
        }

    def _base_url(self) -> str:
        return (self.settings.minimax_api_base or "https://api.minimaxi.com").rstrip("/")

    @staticmethod
    def _check_base_resp(data: dict[str, Any], http_status: int, action: str) -> None:
        base_resp = data.get("base_resp") or {}
        err_obj = data.get("error") if isinstance(data.get("error"), dict) else {}
        code = base_resp.get("status_code")
        msg = str(
            base_resp.get("status_msg")
            or err_obj.get("message")
            or (data.get("error") if isinstance(data.get("error"), str) else "")
            or ""
        )
        err_type = str(err_obj.get("type") or "").lower()
        if http_status >= 400 or (code is not None and int(code) != 0) or err_obj:
            full_msg = f"MiniMax {action} 失败 (http={http_status}, code={code or err_type}): {msg}"
            if "insufficient_balance" in err_type or is_quota_error(
                int(code) if code is not None else None, http_status, msg
            ):
                raise MiniMaxQuotaError(
                    full_msg,
                    status_code=int(code) if code is not None else None,
                    http_status=http_status,
                )
            raise MiniMaxAPIError(
                full_msg,
                status_code=int(code) if code is not None else None,
                http_status=http_status,
            )

    @staticmethod
    def _collect_ordered_refs(
        ref_image_paths: list[Path],
        base_frame_path: Path | None,
        prompt_mode: str,
        max_refs: int = 14,
    ) -> list[Path]:
        """整理去重后的参考图列表（最多 14 张）：
        - product 模式：严格把用户上传的真实商品实拍图放最前面，绝不让旧废帧覆盖真品！
        - drama / casting 模式：存在基准锚定帧时放第 1 位，再跟角色定妆照/固定场景/商品图。
        """
        candidates: list[Path] = []
        if prompt_mode == "product":
            candidates.extend(ref_image_paths or [])
            if base_frame_path:
                candidates.append(base_frame_path)
        else:
            if base_frame_path:
                candidates.append(base_frame_path)
            candidates.extend(ref_image_paths or [])

        ordered: list[Path] = []
        seen: set[str] = set()
        for p in candidates:
            if not p or not p.exists():
                continue
            key = str(p.resolve())
            if key in seen:
                continue
            seen.add(key)
            ordered.append(p)
            if len(ordered) >= max_refs:
                break
        return ordered

    async def _extract_h3_image_bytes(self, client: httpx.AsyncClient, data: dict[str, Any]) -> bytes | None:
        items = data.get("data")
        if isinstance(items, list) and items:
            first = items[0] or {}
            raw_b64 = first.get("b64_json") or ""
            if raw_b64:
                if "," in raw_b64 and raw_b64.startswith("data:"):
                    raw_b64 = raw_b64.split(",", 1)[1]
                return base64.b64decode(raw_b64)
            img_url = first.get("url") or ""
            if img_url:
                dl = await client.get(img_url, timeout=90.0)
                dl.raise_for_status()
                return dl.content
        return None

    async def generate_image(
        self,
        prompt: str,
        ref_image_paths: list[Path],
        aspect_ratio: str,
        resolution: str,
        refine_instruction: str = "",
        base_frame_path: Path | None = None,
        prompt_mode: str = "product",
    ) -> tuple[bytes, str]:
        """
        调用 MiniMax 图像引擎生成高一致性关键帧/定妆照，返回 (image_bytes, model_name)：
        1. 存在参考图时优先调用 MiniMax-H3-Image (`POST /v1/images/edits`)，原生支持 1~16 张多图融合锁品/锁脸；
        2. 无参考图（如首次纯文生角色定妆）优先调用 MiniMax-H3-Image (`POST /v1/images/generations`)；
        3. 若账号套餐暂不支持 H3（非额度耗尽的接口错误），平滑回退至经典 `image-01` (`/v1/image_generation`)。
        """
        if not self.is_configured:
            raise MiniMaxQuotaError("未配置 MINIMAX_API_KEY")

        full_prompt = prompt.strip()
        if refine_instruction.strip() and refine_instruction.strip() not in full_prompt:
            full_prompt = f"{full_prompt}\n{refine_instruction.strip()}"

        ordered_refs = self._collect_ordered_refs(
            ref_image_paths=ref_image_paths,
            base_frame_path=base_frame_path,
            prompt_mode=prompt_mode,
            max_refs=14,
        )
        norm_aspect = _normalize_minimax_aspect(aspect_ratio)
        h3_model = (
            getattr(self.settings, "minimax_image_edit_model", None)
            or self.settings.minimax_image_model
            or "MiniMax-H3-Image"
        )
        # 只要未显式指定旧版 image-01，优先使用原生多图融合的 MiniMax-H3-Image
        use_h3_primary = h3_model.lower().startswith("minimax-h3") or bool(ordered_refs)
        if use_h3_primary and not h3_model.lower().startswith("minimax-h3"):
            h3_model = "MiniMax-H3-Image"

        async with httpx.AsyncClient(timeout=180.0) as client:
            if use_h3_primary:
                try:
                    if ordered_refs:
                        ref_uris = [
                            {"image_url": await asyncio.to_thread(_encode_image_to_data_uri, p, 1024)}
                            for p in ordered_refs
                        ]
                        h3_payload: dict[str, Any] = {
                            "model": h3_model,
                            "prompt": full_prompt[:2500],
                            "images": ref_uris,
                            "aspect_ratio": norm_aspect,
                            "response_format": "b64_json",
                        }
                        h3_url = f"{self._base_url()}/v1/images/edits"
                    else:
                        h3_payload = {
                            "model": h3_model,
                            "prompt": full_prompt[:2500],
                            "aspect_ratio": norm_aspect,
                            "response_format": "b64_json",
                        }
                        h3_url = f"{self._base_url()}/v1/images/generations"

                    resp = await client.post(h3_url, headers=self._headers(), json=h3_payload)
                    # 仅对瞬时 RPM 限流（429 且非 2056 套餐总量上限）做短退避重试
                    if resp.status_code == 429 and "2056" not in resp.text and "用量上限" not in resp.text:
                        for wait_s in (4, 8):
                            await asyncio.sleep(wait_s)
                            resp = await client.post(h3_url, headers=self._headers(), json=h3_payload)
                            if resp.status_code != 429:
                                break
                    try:
                        data = resp.json()
                    except Exception:
                        data = {"error": resp.text[:300]}
                    self._check_base_resp(data, resp.status_code, "H3多图锁品生图")
                    img_bytes = await self._extract_h3_image_bytes(client, data)
                    if img_bytes:
                        return img_bytes, h3_model
                    raise MiniMaxAPIError("MiniMax-H3-Image 未返回有效图像数据")
                except MiniMaxQuotaError:
                    # 若当前套餐不支持 H3 某档位(如 2068) 且还有经典 image-01 可用，不在此处吞掉余额不足错误
                    raise
                except Exception as exc:
                    logger.warning("MiniMax-H3-Image 调用失败，回退至经典 image-01: %s", exc)

            # 兜底经典 image-01 (/v1/image_generation)
            legacy_model = "image-01"
            payload: dict[str, Any] = {
                "model": legacy_model,
                "prompt": full_prompt[:1480],
                "aspect_ratio": norm_aspect,
                "response_format": "base64",
                "n": 1,
                "prompt_optimizer": False,
            }
            if ordered_refs and prompt_mode in ("drama", "casting"):
                data_uri = await asyncio.to_thread(_encode_image_to_data_uri, ordered_refs[0])
                payload["subject_reference"] = [{"type": "character", "image_file": data_uri}]

            url = f"{self._base_url()}/v1/image_generation"
            resp = await client.post(url, headers=self._headers(), json=payload)
            try:
                data = resp.json()
            except Exception:
                data = {"error": resp.text[:300]}
            self._check_base_resp(data, resp.status_code, "图像生成")

            img_data_block = data.get("data") or {}
            if isinstance(img_data_block, dict):
                b64_list = img_data_block.get("image_base64") or []
                if b64_list:
                    raw_b64 = b64_list[0]
                    if "," in raw_b64 and raw_b64.startswith("data:"):
                        raw_b64 = raw_b64.split(",", 1)[1]
                    return base64.b64decode(raw_b64), legacy_model

                url_list = img_data_block.get("image_urls") or []
                if url_list:
                    dl = await client.get(url_list[0], timeout=90.0)
                    dl.raise_for_status()
                    return dl.content, legacy_model

        raise MiniMaxAPIError("MiniMax 图像生成未返回有效图片数据")

    async def generate_video(
        self,
        first_frame_path: Path,
        last_frame_path: Path | None,
        prompt: str,
        duration_sec: int,
        resolution: str,
        output_video_path: Path,
        poll_interval_sec: float = 5.0,
        max_wait_sec: float = 420.0,
    ) -> str:
        """
        调用 MiniMax /v1/video_generation 生成动态视频片段并下载到 output_video_path，返回实际模型名。
        - 若存在独立尾帧图，优先尝试 MiniMax-Hailuo-02（原生首尾帧 FL2V）；若不支持则自动改用 MiniMax-Hailuo-2.3 首帧模式。
        - 遇到 1008/402 等额度不足错误立即抛出 MiniMaxQuotaError，不再无意义重试。
        """
        if not self.is_configured:
            raise MiniMaxQuotaError("未配置 MINIMAX_API_KEY")

        has_distinct_last = bool(
            last_frame_path
            and last_frame_path.exists()
            and last_frame_path.resolve() != first_frame_path.resolve()
        )
        mm_res = _map_minimax_video_resolution(resolution)
        mm_dur = _map_minimax_video_duration(duration_sec, mm_res)

        first_uri = await asyncio.to_thread(_encode_image_to_data_uri, first_frame_path)
        last_uri = (
            await asyncio.to_thread(_encode_image_to_data_uri, last_frame_path)
            if has_distinct_last and last_frame_path is not None
            else None
        )

        # 构建候选提交列表：双帧时先试 Hailuo-02，不行再试 Hailuo-2.3 单首帧
        attempts: list[tuple[str, dict[str, Any]]] = []
        base_prompt = (prompt or "Smooth cinematic camera motion, high consistency.")[:1900]
        if has_distinct_last and last_uri:
            fl2v_model = self.settings.minimax_fl2v_video_model or "MiniMax-Hailuo-02"
            attempts.append((
                fl2v_model,
                {
                    "model": fl2v_model,
                    "prompt": base_prompt,
                    "first_frame_image": first_uri,
                    "last_frame_image": last_uri,
                    "duration": mm_dur,
                    "resolution": mm_res,
                    "prompt_optimizer": True,
                },
            ))
        primary_model = self.settings.minimax_video_model or "MiniMax-Hailuo-2.3"
        attempts.append((
            primary_model,
            {
                "model": primary_model,
                "prompt": base_prompt,
                "first_frame_image": first_uri,
                "duration": mm_dur,
                "resolution": mm_res,
                "prompt_optimizer": True,
            },
        ))

        base_url = self._base_url()
        task_id = ""
        used_model = primary_model

        async with httpx.AsyncClient(timeout=120.0) as client:
            last_err: Exception | None = None
            for idx, (model_name, payload) in enumerate(attempts):
                resp = await client.post(
                    f"{base_url}/v1/video_generation",
                    headers=self._headers(),
                    json=payload,
                )
                try:
                    data = resp.json()
                except Exception:
                    data = {"error": resp.text[:300]}
                try:
                    self._check_base_resp(data, resp.status_code, f"视频创建({model_name})")
                    task_id = str(data.get("task_id") or "")
                    if not task_id:
                        raise MiniMaxAPIError(f"MiniMax 视频创建未返回 task_id: {data}")
                    used_model = model_name
                    break
                except MiniMaxQuotaError:
                    # 余额/额度不足直接向上抛出，立刻切 Google Gemini，不浪费请求
                    raise
                except MiniMaxAPIError as exc:
                    last_err = exc
                    if idx + 1 < len(attempts):
                        logger.warning("MiniMax %s 创建失败，尝试切换 %s: %s", model_name, attempts[idx + 1][0], exc)
                        continue
                    raise

            if not task_id:
                raise last_err or MiniMaxAPIError("MiniMax 未返回有效 task_id")

            # 轮询任务状态
            deadline = time.monotonic() + max_wait_sec
            file_id = ""
            while time.monotonic() < deadline:
                await asyncio.sleep(poll_interval_sec)
                q_resp = await client.get(
                    f"{base_url}/v1/query/video_generation",
                    headers=self._headers(),
                    params={"task_id": task_id},
                )
                try:
                    q_data = q_resp.json()
                except Exception:
                    q_data = {"error": q_resp.text[:300]}
                self._check_base_resp(q_data, q_resp.status_code, "视频轮询")
                st = str(q_data.get("status") or "").lower()
                if st == "success":
                    file_id = str(q_data.get("file_id") or "")
                    break
                if st in ("fail", "failed", "error"):
                    raise MiniMaxAPIError(f"MiniMax 视频任务失败 (task_id={task_id}): {q_data}")

            if not file_id:
                raise MiniMaxAPIError(f"MiniMax 视频任务超时或未返回 file_id (task_id={task_id})")

            # 获取下载链接并下载 MP4
            f_resp = await client.get(
                f"{base_url}/v1/files/retrieve",
                headers=self._headers(),
                params={"file_id": file_id},
            )
            try:
                f_data = f_resp.json()
            except Exception:
                f_data = {"error": f_resp.text[:300]}
            self._check_base_resp(f_data, f_resp.status_code, "获取视频文件链接")
            dl_url = str((f_data.get("file") or {}).get("download_url") or "")
            if not dl_url:
                raise MiniMaxAPIError(f"MiniMax files/retrieve 未返回 download_url (file_id={file_id})")

            vid_resp = await client.get(dl_url, timeout=180.0)
            vid_resp.raise_for_status()
            output_video_path.parent.mkdir(parents=True, exist_ok=True)
            output_video_path.write_bytes(vid_resp.content)
            return used_model

    async def synthesize_speech(
        self,
        text: str,
        voice_id: str,
        speed: float = 1.0,
        pitch: int = 0,
        vol: float = 1.0,
        emotion: str = "neutral",
        audio_format: str = "mp3",
        language_boost: str = "auto",
    ) -> tuple[bytes, str]:
        """
        调用 MiniMax 海螺语音合成 API（POST /v1/t2a_v2, speech-2.6-hd / speech-02-hd），
        返回 (audio_bytes, actual_model_name)。余额/额度不足立即抛出 MiniMaxQuotaError。
        """
        if not self.is_configured:
            raise MiniMaxQuotaError("未配置 MINIMAX_API_KEY")

        primary_model = self.settings.minimax_speech_model or "speech-2.6-hd"
        candidate_models = [primary_model]
        if primary_model != "speech-02-hd":
            candidate_models.append("speech-02-hd")

        clamped_speed = round(max(0.5, min(2.0, float(speed))), 2)
        clamped_pitch = max(-12, min(12, int(pitch)))
        clamped_vol = round(max(0.1, min(10.0, float(vol))), 2)
        allowed_emotions = {"happy", "sad", "angry", "fearful", "disgusted", "surprised", "neutral"}
        safe_emotion = emotion if emotion in allowed_emotions else "neutral"

        url = f"{self._base_url()}/v1/t2a_v2"
        last_err: Exception | None = None
        async with httpx.AsyncClient(timeout=90.0) as client:
            for idx, model_name in enumerate(candidate_models):
                payload: dict[str, Any] = {
                    "model": model_name,
                    "text": text.strip()[:4800],
                    "stream": False,
                    "output_format": "hex",
                    "language_boost": language_boost or "auto",
                    "voice_setting": {
                        "voice_id": voice_id or "Chinese (Mandarin)_Crisp_Girl",
                        "speed": clamped_speed,
                        "vol": clamped_vol,
                        "pitch": clamped_pitch,
                        "emotion": safe_emotion,
                    },
                    "audio_setting": {
                        "sample_rate": 32000,
                        "bitrate": 128000,
                        "format": audio_format,
                        "channel": 1,
                    },
                }
                resp = await client.post(url, headers=self._headers(), json=payload)
                try:
                    data = resp.json()
                except Exception:
                    data = {"error": resp.text[:300]}
                try:
                    self._check_base_resp(data, resp.status_code, f"语音合成({model_name})")
                except MiniMaxQuotaError:
                    raise
                except MiniMaxAPIError as exc:
                    last_err = exc
                    if idx + 1 < len(candidate_models):
                        logger.warning("MiniMax 语音 %s 调用失败，尝试切换 %s: %s", model_name, candidate_models[idx + 1], exc)
                        continue
                    raise

                audio_val = str((data.get("data") or {}).get("audio") or "").strip()
                if not audio_val:
                    raise MiniMaxAPIError(f"MiniMax t2a_v2 未返回音频数据: {data}")
                if audio_val.startswith("http://") or audio_val.startswith("https://"):
                    dl = await client.get(audio_val, timeout=60.0)
                    dl.raise_for_status()
                    return dl.content, model_name
                return bytes.fromhex(audio_val), model_name

        raise last_err or MiniMaxAPIError("MiniMax 语音合成失败")

    async def generate_music(
        self,
        prompt: str,
        is_instrumental: bool = True,
    ) -> tuple[bytes, str]:
        """
        调用 MiniMax 海螺音乐生成 API（POST /v1/music_generation, music-2.5），
        生成免版权纯音乐 BGM，返回 (mp3_bytes, model_name)。
        """
        if not self.is_configured:
            raise MiniMaxQuotaError("未配置 MINIMAX_API_KEY")

        model_name = self.settings.minimax_music_model or "music-2.5"
        payload: dict[str, Any] = {
            "model": model_name,
            "prompt": prompt.strip()[:1900],
            "is_instrumental": bool(is_instrumental),
            "output_format": "hex",
            "audio_setting": {
                "sample_rate": 44100,
                "bitrate": 128000,
                "format": "mp3",
            },
        }
        url = f"{self._base_url()}/v1/music_generation"
        async with httpx.AsyncClient(timeout=180.0) as client:
            resp = await client.post(url, headers=self._headers(), json=payload)
            try:
                data = resp.json()
            except Exception:
                data = {"error": resp.text[:300]}
            self._check_base_resp(data, resp.status_code, f"音乐生成({model_name})")

            audio_val = str((data.get("data") or {}).get("audio") or "").strip()
            if not audio_val:
                raise MiniMaxAPIError(f"MiniMax music_generation 未返回音频数据: {data}")
            if audio_val.startswith("http://") or audio_val.startswith("https://"):
                dl = await client.get(audio_val, timeout=90.0)
                dl.raise_for_status()
                return dl.content, model_name
            return bytes.fromhex(audio_val), model_name
