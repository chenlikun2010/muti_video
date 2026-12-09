import asyncio
import logging
import subprocess
from dataclasses import dataclass
from pathlib import Path
from app.core.config import get_settings
from app.services.genai_provider import _aspect_to_dimensions
from app.services.shot_sync_engine import detect_native_speech_window

logger = logging.getLogger(__name__)


@dataclass
class ShotSubtitleSegment:
    start_sec: float
    end_sec: float
    text: str


def check_ffmpeg_capabilities() -> dict[str, bool]:
    """检测本地 FFmpeg 可用性及字幕滤镜支持情况。"""
    try:
        ver = subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True, timeout=5)
        if ver.returncode != 0:
            return {"available": False, "ass_filter": False}
        flt = subprocess.run(["ffmpeg", "-filters"], capture_output=True, text=True, timeout=5)
        has_ass = " ass " in flt.stdout or " subtitles " in flt.stdout
        return {"available": True, "ass_filter": has_ass}
    except Exception:
        return {"available": False, "ass_filter": False}


def render_ken_burns_clip(
    image_path: Path,
    output_path: Path,
    duration_sec: int,
    aspect_ratio: str,
    resolution: str,
    motion_index: int = 0,
) -> None:
    """
    【核心省钱引擎】将 Nano Banana 2.1 生成的高清商品关键帧通过本地 FFmpeg
    渲染为带平滑推拉/平移运镜的 MP4 片段（0 API 费用）。
    """
    width, height = _aspect_to_dimensions(aspect_ratio, resolution)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fps = 25
    total_frames = max(1, duration_sec * fps)

    # 交替使用缓推进、缓拉远、微平移三种电商高质感运镜
    mode = motion_index % 3
    if mode == 0:
        # 平滑推近（Zoom In）
        zp = f"zoompan=z='min(zoom+0.0015,1.15)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={total_frames}:s={width}x{height}:fps={fps}"
    elif mode == 1:
        # 平滑拉远（Zoom Out）
        zp = f"zoompan=z='if(lte(zoom,1.0),1.15,max(1.0,zoom-0.0015))':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={total_frames}:s={width}x{height}:fps={fps}"
    else:
        # 轻度向右横移（Pan Right）
        zp = f"zoompan=z='1.12':x='(iw-iw/zoom)*(on/{total_frames})':y='ih/2-(ih/zoom/2)':d={total_frames}:s={width}x{height}:fps={fps}"

    cmd = [
        "ffmpeg", "-y",
        "-loop", "1", "-i", str(image_path),
        "-f", "lavfi", "-t", str(duration_sec), "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
        "-vf",
        f"scale={width * 2}:{height * 2}:force_original_aspect_ratio=increase,"
        f"crop={width * 2}:{height * 2},{zp},format=yuv420p",
        "-map", "0:v", "-map", "1:a",
        "-t", str(duration_sec),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
        "-c:a", "aac", "-b:a", "128k",
        str(output_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"FFmpeg 静态运镜渲染失败: {res.stderr[-500:]}")


def probe_media_duration(file_path: Path) -> float:
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(file_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        return 0.0
    try:
        return float(res.stdout.strip())
    except ValueError:
        return 0.0


async def generate_edge_tts(
    text: str,
    output_audio_path: Path,
    voice_name: str = "zh-CN-XiaoxiaoNeural",
    rate: str = "+5%",
) -> bool:
    """使用免费开源 Edge-TTS 生成中/英电商带货配音；断网时优雅降级返回 False。"""
    clean_text = text.strip()
    if not clean_text:
        return False
    output_audio_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        import edge_tts

        communicate = edge_tts.Communicate(text=clean_text, voice=voice_name, rate=rate)
        await asyncio.wait_for(communicate.save(str(output_audio_path)), timeout=25)
        return output_audio_path.exists() and output_audio_path.stat().st_size > 0
    except Exception as exc:
        logger.warning("Edge-TTS 配音生成跳过（可能处于离线环境）: %s", exc)
        return False


def _fmt_ass_time(sec: float) -> str:
    sec = max(0.0, sec)
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = int(sec % 60)
    cs = int(round((sec - int(sec)) * 100))
    if cs >= 100:
        cs = 99
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def build_ass_subtitle(
    segments: list[ShotSubtitleSegment],
    output_ass_path: Path,
    width: int,
    height: int,
    platform: str = "douyin",
) -> Path:
    """
    生成适配抖音 / TikTok 安全区的 ASS 电商花字字幕：
    - 竖屏时底部留白 22%（避开抖音/TikTok 底部商品锚点与文案区）
    - 右侧留白 16%（避开点赞/评论/收藏竖排按钮）
    """
    font_size = max(28, int(width * 0.056))
    margin_v = int(height * 0.22) if height > width else int(height * 0.10)
    margin_r = int(width * 0.15) if height > width else int(width * 0.06)
    margin_l = int(width * 0.06)
    # 抖音倾向亮黄描边爆款字幕，TikTok 倾向干净白字黑描边
    primary_color = "&H0000E5FF" if platform == "douyin" else "&H00FFFFFF"

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 1
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,PingFang SC,{font_size},{primary_color},&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,1,0,1,3,1,2,{margin_l},{margin_r},{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = [header]
    for seg in segments:
        txt = seg.text.replace("\n", "\\N").strip()
        if not txt:
            continue
        lines.append(
            f"Dialogue: 0,{_fmt_ass_time(seg.start_sec)},{_fmt_ass_time(seg.end_sec)},Default,,0,0,0,,{txt}\n"
        )
    output_ass_path.parent.mkdir(parents=True, exist_ok=True)
    output_ass_path.write_text("".join(lines), encoding="utf-8")
    return output_ass_path


async def _synthesize_ecom_line_audio(
    text: str,
    out_audio_path: Path,
    voice_name: str = "zh-CN-XiaoxiaoNeural",
    voice_rate: str = "+5%",
    req_tts_engine: str = "auto",
    language: str = "zh-CN",
) -> bool:
    """
    单品 / 图文工作台多引擎单句配音：
    - minimax_tts：MiniMax 海螺 Speech 2.6 高清拟真音色
    - gemini_tts ：Google Gemini 3.8 Flash-Lite TTS 情感声线
    - edge_tts   ：免费开源 Edge-TTS
    - auto       ：遵循 .env DEFAULT_TTS_ENGINE，失败时平滑自动回退，保障成片不断声
    """
    clean = (text or "").strip()
    if not clean:
        return False
    out_audio_path.parent.mkdir(parents=True, exist_ok=True)
    settings = get_settings()
    engine = (req_tts_engine or "auto").strip().lower()
    if engine == "auto":
        engine = settings.resolve_tts_engine()

    async def _try_minimax() -> bool:
        if settings.mock_ai_mode or not (settings.minimax_api_key or "").strip():
            return False
        try:
            from app.services.language_catalog import get_language_spec
            from app.services.minimax_provider import MiniMaxProvider

            mm = MiniMaxProvider()
            lang_spec = get_language_spec(language)
            mm_voice = (
                voice_name
                if (voice_name or "").startswith(("Chinese (Mandarin)_", "male-", "female-", "Wise_", "Calm_", "audiobook_"))
                else "Chinese (Mandarin)_Crisp_Girl"
            )
            mm_bytes, _ = await mm.synthesize_speech(
                text=clean,
                voice_id=mm_voice,
                speed=1.04,
                pitch=0,
                emotion="happy",
                language_boost=lang_spec.minimax_language_boost,
            )
            out_audio_path.write_bytes(mm_bytes)
            return out_audio_path.exists() and out_audio_path.stat().st_size > 256
        except Exception as exc:
            logger.warning("MiniMax 海螺配音失败，自动尝试回退引擎: %s", exc)
            return False

    async def _try_gemini() -> bool:
        if settings.mock_ai_mode or not (settings.gemini_api_key or "").strip():
            return False
        try:
            from app.services.drama_audio_service import GEMINI_VOICE_CATALOG, _synthesize_gemini_tts_bytes
            from app.services.language_catalog import get_language_spec

            valid_ids = {v["id"] for v in GEMINI_VOICE_CATALOG}
            gem_voice = voice_name if voice_name in valid_ids else "Zephyr"
            lang_spec = get_language_spec(language)
            style_hint = f"warm clear engaging {lang_spec.english_name} e-commerce product showcase narration"
            raw_bytes = await _synthesize_gemini_tts_bytes(clean, gem_voice, style_hint)
            if not raw_bytes or len(raw_bytes) < 256:
                return False
            # 统一转码为目标扩展名，避免 PCM/WAV 与 .mp3 后缀不匹配
            raw_tmp = out_audio_path.with_suffix(".gem_raw")
            raw_tmp.write_bytes(raw_bytes)
            try:
                res = await asyncio.to_thread(
                    subprocess.run,
                    ["ffmpeg", "-v", "error", "-y", "-i", str(raw_tmp), "-ar", "44100", "-ac", "2", str(out_audio_path)],
                    capture_output=True,
                    text=True,
                )
                if res.returncode == 0 and out_audio_path.exists() and out_audio_path.stat().st_size > 256:
                    return True
                out_audio_path.write_bytes(raw_bytes)
                return out_audio_path.exists() and out_audio_path.stat().st_size > 256
            finally:
                raw_tmp.unlink(missing_ok=True)
        except Exception as exc:
            logger.warning("Google Gemini TTS 配音失败，自动尝试回退引擎: %s", exc)
            return False

    async def _try_edge() -> bool:
        from app.services.language_catalog import default_edge_voice_for_language, get_language_spec

        lang_prefix = get_language_spec(language).code.split("-")[0].lower()
        is_matching_edge = (
            bool(voice_name)
            and voice_name.endswith("Neural")
            and voice_name.lower().startswith(f"{lang_prefix}-")
        )
        edge_voice = voice_name if is_matching_edge else default_edge_voice_for_language(language)
        return await generate_edge_tts(clean, out_audio_path, voice_name=edge_voice, rate=voice_rate or "+5%")

    if engine == "minimax_tts":
        if await _try_minimax():
            return True
        if await _try_gemini():
            return True
        return await _try_edge()
    if engine == "gemini_tts":
        if await _try_gemini():
            return True
        if await _try_minimax():
            return True
        return await _try_edge()
    return await _try_edge()


def detect_native_tail_cutoff(video_path: Path, tail_window_sec: float = 0.22) -> bool:
    """
    检测原生人声视频是否在结尾处发生“话没说完就被硬截断”：
    - 采样整段 16kHz 单声道 PCM 能量；
    - 若全段有明确人声（peak_rms >= 1000），且最后 0.22s 内仍有高能量发声
      （tail_rms >= max(1100, peak_rms * 0.22)），说明尾音尚未说完即被硬切。
    """
    import math
    import struct

    if not video_path or not video_path.exists():
        return False
    res = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(video_path),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-f",
            "s16le",
            "-",
        ],
        capture_output=True,
    )
    raw = res.stdout or b""
    if len(raw) < 6400:  # < 0.2s
        return False
    samples = struct.unpack(f"<{len(raw) // 2}h", raw[: (len(raw) // 2) * 2])
    win = 1600  # 0.1s
    rms_list: list[float] = []
    for i in range(0, len(samples), win):
        chunk = samples[i : i + win]
        if len(chunk) < 400:
            continue
        rms_list.append(math.sqrt(sum(x * x for x in chunk) / len(chunk)))
    if len(rms_list) < 3:
        return False
    peak_rms = max(rms_list)
    if peak_rms < 1000.0:
        return False
    tail_samples = samples[-max(800, int(16000 * tail_window_sec)) :]
    tail_rms = math.sqrt(sum(x * x for x in tail_samples) / len(tail_samples))
    return tail_rms >= max(1100.0, peak_rms * 0.22)


async def _build_ecom_sfx_track(
    shot_starts: list[float],
    total_dur: float,
    sfx_by_tag: dict[str, Path],
    sfx_preset: str,
    output_wav: Path,
) -> bool:
    """
    在分镜切点与卖点高光时刻精准排布免费商用 SFX（Mixkit / 内置免费 SFX）：
    - auto   : 镜间转场 Whoosh(-11dB) + 核心卖点镜 Ding(-11dB) + 片尾促单 Pop(-10dB)
    - subtle : 仅镜间转场轻呼啸 Whoosh(-15dB)
    - punchy : 开场重音 Hit(-10dB) + 镜间 Whoosh(-9dB) + 卖点 Ding(-10dB) + 促单 Pop(-9dB)
    """
    if not sfx_by_tag or sfx_preset == "none" or total_dur <= 0.3:
        return False

    events: list[tuple[Path, float, float]] = []  # (path, start_sec, gain_db)
    whoosh = sfx_by_tag.get("sfx_whoosh")
    ding = sfx_by_tag.get("sfx_ding") or sfx_by_tag.get("sfx_click")
    pop = sfx_by_tag.get("sfx_pop") or sfx_by_tag.get("sfx_click")
    hit = sfx_by_tag.get("sfx_hit") or whoosh

    if sfx_preset == "punchy" and hit and hit.exists():
        events.append((hit, 0.06, -10.0))

    # 镜头切换边界：转场呼啸
    if whoosh and whoosh.exists():
        w_db = -15.0 if sfx_preset == "subtle" else (-9.0 if sfx_preset == "punchy" else -11.0)
        for t in shot_starts[1:]:
            events.append((whoosh, max(0.0, t - 0.14), w_db))

    # 卖点高光镜 + 结尾促单镜提示音
    if sfx_preset != "subtle":
        if len(shot_starts) >= 2 and ding and ding.exists():
            events.append((ding, min(total_dur - 0.2, shot_starts[1] + 0.18), -10.5))
        if len(shot_starts) >= 3 and pop and pop.exists():
            events.append((pop, min(total_dur - 0.2, shot_starts[-1] + 0.15), -10.0))
        elif len(shot_starts) == 1 and ding and ding.exists():
            events.append((ding, 0.12, -11.0))

    if not events:
        return False

    cmd: list[str] = [
        "ffmpeg", "-v", "error", "-y",
        "-f", "lavfi", "-t", f"{total_dur:.6f}",
        "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
    ]
    filter_parts: list[str] = []
    mix_labels = ["[0:a]"]
    for i, (spath, st_sec, gain_db) in enumerate(events, start=1):
        cmd.extend(["-i", str(spath)])
        delay_ms = max(0, int(round(st_sec * 1000)))
        lbl = f"[sx{i}]"
        filter_parts.append(
            f"[{i}:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"volume={gain_db:.1f}dB,adelay={delay_ms}|{delay_ms}{lbl}"
        )
        mix_labels.append(lbl)

    filter_parts.append(
        f"{''.join(mix_labels)}amix=inputs={len(mix_labels)}:duration=first:normalize=0:dropout_transition=0,"
        f"apad,atrim=0:{total_dur:.6f}[sxout]"
    )
    cmd.extend([
        "-filter_complex", ";".join(filter_parts),
        "-map", "[sxout]",
        "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le",
        str(output_wav),
    ])
    res = await asyncio.to_thread(subprocess.run, cmd, capture_output=True, text=True)
    return res.returncode == 0 and output_wav.exists() and output_wav.stat().st_size > 1000


async def assemble_final_video(
    clip_paths: list[Path],
    narrations: list[str],
    output_path: Path,
    aspect_ratio: str,
    resolution: str,
    platform: str,
    language: str,
    voice_config: dict,
    bgm_path: Path | None = None,
    sfx_by_tag: dict[str, Path] | None = None,
) -> float:
    """
    Step 4 本地零成本后期总装（零漂移独立视/音母带架构 + 原生人声尾音截断自动抢救）：
    1. 逐镜先规范化输出纯视频流（-an, 25fps H.264）并精确读取真实视频流时长 `exact_dur`；
    2. 按 `exact_dur` 采样级生成纯 PCM WAV 音轨（44.1kHz stereo），彻底根除 `-f concat -c copy` 导致的 AAC 跨镜偏移；
    3. 方案 B（`audio_sync_mode="native_audio"`）：
       - 带完整原生人声的 AI 动态镜直接保留 0ms 原生音画并统一响度；
       - 若检测到原生人声在末尾 0.22s 仍高能量发声（话没说完被硬截断），自动切换完整单镜 TTS 并平滑延长末帧，确保每句话说完再切镜；
       - 静态运镜/无声片段自动补单镜配音并按完整配音时长 + 0.40s 留白锁轴。
    """
    from app.services.shot_sync_engine import probe_stream_duration

    if not clip_paths:
        raise ValueError("缺少可拼接的视频片段")

    width, height = _aspect_to_dimensions(aspect_ratio, resolution)
    work_dir = output_path.parent / f"_work_{output_path.stem}"
    work_dir.mkdir(parents=True, exist_ok=True)

    from app.services.language_catalog import default_edge_voice_for_language

    enable_tts = bool(voice_config.get("enable_tts", True))
    audio_sync_mode = str(voice_config.get("audio_sync_mode") or "native_audio").lower()
    default_voice = default_edge_voice_for_language(language, platform=platform)
    voice_name = str(voice_config.get("voice_name") or default_voice)
    voice_rate = str(voice_config.get("rate") or "+5%")
    req_tts_engine = str(voice_config.get("tts_engine") or "auto").lower()

    video_only_clips: list[Path] = []
    audio_pcm_clips: list[Path] = []
    shot_starts: list[float] = []
    segments: list[ShotSubtitleSegment] = []
    cursor = 0.0

    for idx, src in enumerate(clip_paths):
        text = (narrations[idx] if idx < len(narrations) else "").strip()
        vid_clip = work_dir / f"vid_{idx:02d}.mp4"
        aud_wav = work_dir / f"aud_{idx:02d}.wav"

        raw_v = await asyncio.to_thread(probe_stream_duration, src, "v:0")
        if raw_v <= 0:
            raw_v = await asyncio.to_thread(probe_media_duration, src)
        if raw_v <= 0:
            raw_v = 4.0

        native_win = (
            await asyncio.to_thread(detect_native_speech_window, src)
            if audio_sync_mode == "native_audio"
            else {"speech_detected": False}
        )
        has_native_speech = bool(audio_sync_mode == "native_audio" and native_win.get("speech_detected"))
        tail_clipped = False
        if has_native_speech and enable_tts and text:
            tail_clipped = await asyncio.to_thread(detect_native_tail_cutoff, src)
            if tail_clipped:
                logger.warning(
                    "检测到第 %s 镜原生人声末尾截断（话没说完即切镜），自动启用完整单镜配音 + 平滑延帧抢救",
                    idx + 1,
                )

        use_native_audio = has_native_speech and not tail_clipped
        need_per_shot_tts = (audio_sync_mode == "native_audio") and (not use_native_audio) and enable_tts and bool(text)

        seg_tts = work_dir / f"seg_tts_{idx:02d}.mp3"
        got_tts = False
        target_dur = raw_v
        lead_delay_ms = 0
        if need_per_shot_tts:
            got_tts = await _synthesize_ecom_line_audio(text, seg_tts, voice_name, voice_rate, req_tts_engine)
            if got_tts:
                tts_d = await asyncio.to_thread(probe_media_duration, seg_tts)
                lead_delay_ms = 120
                # 留足 0.12s 开头引入 + 0.42s 句尾自然停顿，确保每句完整说完再切下一镜！
                target_dur = max(raw_v, tts_d + 0.54)

        pad_t = max(0.0, target_dur - raw_v)
        vf = f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},setsar=1,fps=25"
        if pad_t > 0.04:
            vf += f",tpad=stop_mode=clone:stop_duration={pad_t + 0.08:.3f}"
        vf += ",format=yuv420p"

        # Step A: 纯视频流规范化 (-an)
        cmd_v = [
            "ffmpeg", "-v", "error", "-y",
            "-i", str(src),
            "-vf", vf,
            "-an",
            "-t", f"{target_dur:.3f}",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
            str(vid_clip),
        ]
        res_v = await asyncio.to_thread(subprocess.run, cmd_v, capture_output=True, text=True)
        if res_v.returncode != 0:
            raise RuntimeError(f"规范化分镜视频 {idx + 1} 失败: {res_v.stderr[-500:]}")

        exact_dur = await asyncio.to_thread(probe_stream_duration, vid_clip, "v:0")
        if exact_dur <= 0:
            exact_dur = target_dur

        # Step B: 严格按 exact_dur 生成采样级等长 PCM WAV（杜绝任何跨镜漂移或串声）
        if use_native_audio:
            af_nv = (
                f"loudnorm=I=-19:TP=-2:LRA=7,aresample=44100,"
                f"aformat=sample_fmts=s16:channel_layouts=stereo,apad,atrim=0:{exact_dur:.6f}"
            )
            res_a = await asyncio.to_thread(
                subprocess.run,
                [
                    "ffmpeg", "-v", "error", "-y", "-i", str(src), "-vn",
                    "-af", af_nv, "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le",
                    str(aud_wav),
                ],
                capture_output=True,
                text=True,
            )
            if res_a.returncode != 0:
                res_a = await asyncio.to_thread(
                    subprocess.run,
                    [
                        "ffmpeg", "-v", "error", "-y", "-i", str(src), "-vn",
                        "-af", f"aresample=44100,aformat=sample_fmts=s16:channel_layouts=stereo,apad,atrim=0:{exact_dur:.6f}",
                        "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le",
                        str(aud_wav),
                    ],
                    capture_output=True,
                    text=True,
                )
        elif got_tts and seg_tts.exists():
            delay_part = f"adelay={lead_delay_ms}|{lead_delay_ms}," if lead_delay_ms > 0 else ""
            af_tts = (
                f"loudnorm=I=-19:TP=-2:LRA=7,aresample=44100,"
                f"aformat=sample_fmts=s16:channel_layouts=stereo,{delay_part}apad,atrim=0:{exact_dur:.6f}"
            )
            res_a = await asyncio.to_thread(
                subprocess.run,
                [
                    "ffmpeg", "-v", "error", "-y", "-i", str(seg_tts),
                    "-af", af_tts, "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le",
                    str(aud_wav),
                ],
                capture_output=True,
                text=True,
            )
            if res_a.returncode != 0:
                res_a = await asyncio.to_thread(
                    subprocess.run,
                    [
                        "ffmpeg", "-v", "error", "-y", "-i", str(seg_tts),
                        "-af", f"aresample=44100,aformat=sample_fmts=s16:channel_layouts=stereo,{delay_part}apad,atrim=0:{exact_dur:.6f}",
                        "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le",
                        str(aud_wav),
                    ],
                    capture_output=True,
                    text=True,
                )
        else:
            # 尝试保留原视频环境音；若原视频无音轨则生成精确静音占位
            res_a = await asyncio.to_thread(
                subprocess.run,
                [
                    "ffmpeg", "-v", "error", "-y", "-i", str(src), "-vn",
                    "-af", f"aresample=44100,aformat=sample_fmts=s16:channel_layouts=stereo,apad,atrim=0:{exact_dur:.6f}",
                    "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le",
                    str(aud_wav),
                ],
                capture_output=True,
                text=True,
            )
            if res_a.returncode != 0 or not aud_wav.exists():
                res_a = await asyncio.to_thread(
                    subprocess.run,
                    [
                        "ffmpeg", "-v", "error", "-y",
                        "-f", "lavfi", "-t", f"{exact_dur:.6f}",
                        "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
                        "-c:a", "pcm_s16le",
                        str(aud_wav),
                    ],
                    capture_output=True,
                    text=True,
                )
        if res_a.returncode != 0:
            raise RuntimeError(f"规范化分镜音轨 {idx + 1} 失败: {res_a.stderr[-400:]}")

        video_only_clips.append(vid_clip)
        audio_pcm_clips.append(aud_wav)
        shot_starts.append(cursor)
        if text:
            segments.append(ShotSubtitleSegment(start_sec=cursor, end_sec=cursor + exact_dur, text=text))
        cursor += exact_dur

    # 2) 分别无缝拼接纯视频母带 & 纯 PCM 音频母带（跨镜 0.000s 累计偏移！）
    concat_v = work_dir / "concat_video.txt"
    concat_v.write_text(
        "".join(f"file '{p.resolve().as_posix()}'\n" for p in video_only_clips),
        encoding="utf-8",
    )
    master_v = work_dir / "master_video.mp4"
    res = await asyncio.to_thread(
        subprocess.run,
        ["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_v), "-c:v", "copy", str(master_v)],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        raise RuntimeError(f"拼接视频母带失败: {res.stderr[-500:]}")

    concat_a = work_dir / "concat_audio.txt"
    concat_a.write_text(
        "".join(f"file '{p.resolve().as_posix()}'\n" for p in audio_pcm_clips),
        encoding="utf-8",
    )
    master_a = work_dir / "master_audio.wav"
    res_ma = await asyncio.to_thread(
        subprocess.run,
        ["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_a), "-c:a", "pcm_s16le", str(master_a)],
        capture_output=True,
        text=True,
    )
    if res_ma.returncode != 0:
        raise RuntimeError(f"拼接音频母带失败: {res_ma.stderr[-500:]}")

    # 3) 仅当选择全片统一 TTS 模式（tts_voiceover）时生成全局口播音轨
    full_narration = " ".join(s.text for s in segments)
    tts_audio = work_dir / "tts.mp3"
    has_tts = False
    if audio_sync_mode != "native_audio" and enable_tts and full_narration.strip():
        has_tts = await _synthesize_ecom_line_audio(full_narration, tts_audio, voice_name, voice_rate, req_tts_engine)

    # 4) 准备背景音乐 BGM 母带（动态 -24dB 相对人声闪避）+ Mixkit/内置免费商用 SFX 卡点音轨
    total_dur = max(0.5, cursor)
    bgm_mode = str(voice_config.get("bgm_mode") or "mood_auto").lower()
    bgm_master = work_dir / "master_bgm.wav"
    has_bgm = False
    dyn_bgm_db = -18.0
    if bgm_mode != "none" and bgm_path and bgm_path.exists():
        fade_in = min(0.6, total_dur * 0.12)
        fade_out = min(1.6, max(0.4, total_dur * 0.16))
        fade_out_st = max(0.0, total_dur - fade_out)
        r_bgm = await asyncio.to_thread(
            subprocess.run,
            [
                "ffmpeg", "-v", "error", "-y",
                "-stream_loop", "-1", "-i", str(bgm_path),
                "-af", (
                    f"aresample=44100,aformat=sample_fmts=s16:channel_layouts=stereo,"
                    f"atrim=0:{total_dur:.6f},afade=t=in:st=0:d={fade_in:.2f},afade=t=out:st={fade_out_st:.3f}:d={fade_out:.2f}"
                ),
                "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le",
                str(bgm_master),
            ],
            capture_output=True,
            text=True,
        )
        has_bgm = r_bgm.returncode == 0 and bgm_master.exists() and bgm_master.stat().st_size > 1000
        if has_bgm:
            from app.services.media_qc_service import compute_relative_bgm_gain_db

            voice_ref_for_lufs = tts_audio if (has_tts and tts_audio.exists()) else master_a
            dyn_bgm_db, _ = await asyncio.to_thread(
                compute_relative_bgm_gain_db,
                voice_ref_for_lufs,
                bgm_master,
                -20.0,
                -18.0,
            )

    enable_sfx = bool(voice_config.get("enable_sfx", True))
    sfx_preset = str(voice_config.get("sfx_preset") or "auto").lower()
    sfx_master = work_dir / "master_sfx.wav"
    has_sfx = False
    if enable_sfx and sfx_preset != "none" and sfx_by_tag:
        has_sfx = await _build_ecom_sfx_track(
            shot_starts=shot_starts,
            total_dur=total_dur,
            sfx_by_tag=sfx_by_tag,
            sfx_preset=sfx_preset,
            output_wav=sfx_master,
        )

    # 5) 可选生成安全区字幕
    caps = check_ffmpeg_capabilities()
    enable_subs = bool(voice_config.get("enable_subtitles", True)) and bool(segments) and caps.get("ass_filter", False)
    ass_path = work_dir / "subtitles.ass"
    if enable_subs:
        build_ass_subtitle(segments, ass_path, width, height, platform=platform)

    # 6) 单次终混封装（人声 + 免费商用 SFX + 动态 -24dB 闪避 BGM + 安全区字幕）
    output_path.parent.mkdir(parents=True, exist_ok=True)
    cmd_final = ["ffmpeg", "-v", "error", "-y", "-i", str(master_v), "-i", str(master_a)]
    next_idx = 2
    tts_idx: int | None = None
    bgm_idx: int | None = None
    sfx_idx: int | None = None
    if has_tts:
        cmd_final.extend(["-i", str(tts_audio)])
        tts_idx = next_idx
        next_idx += 1
    if has_bgm:
        cmd_final.extend(["-i", str(bgm_master)])
        bgm_idx = next_idx
        next_idx += 1
    if has_sfx:
        cmd_final.extend(["-i", str(sfx_master)])
        sfx_idx = next_idx
        next_idx += 1

    if enable_subs:
        escaped_ass = ass_path.resolve().as_posix().replace(":", "\\:")
        cmd_final.extend(["-vf", f"ass='{escaped_ass}'", "-c:v", "libx264", "-preset", "veryfast", "-crf", "21"])
    else:
        cmd_final.extend(["-c:v", "copy"])

    fc_parts: list[str] = []
    if has_tts and tts_idx is not None:
        keep_sfx = bool(voice_config.get("keep_native_sfx", True))
        if keep_sfx:
            fc_parts.append(
                f"[1:a]volume=0.35[a0];[{tts_idx}:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"loudnorm=I=-19:TP=-2:LRA=7,apad,atrim=0:{total_dur:.6f}[a1];"
                f"[a0][a1]amix=inputs=2:duration=first:normalize=0:dropout_transition=0[vbus]"
            )
        else:
            fc_parts.append(
                f"[{tts_idx}:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"loudnorm=I=-19:TP=-2:LRA=7,apad,atrim=0:{total_dur:.6f}[vbus]"
            )
    else:
        fc_parts.append("[1:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo[vbus]")

    mix_inputs: list[str] = []
    if has_bgm and bgm_idx is not None:
        fc_parts.append("[vbus]asplit=2[v_main][v_sc]")
        fc_parts.append(f"[{bgm_idx}:a]volume={dyn_bgm_db:.2f}dB[bg_lvl]")
        fc_parts.append("[bg_lvl][v_sc]sidechaincompress=threshold=0.025:ratio=5:attack=30:release=380[bg_duck]")
        mix_inputs.extend(["[v_main]", "[bg_duck]"])
    else:
        mix_inputs.append("[vbus]")

    if has_sfx and sfx_idx is not None:
        fc_parts.append(f"[{sfx_idx}:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo[sx_bus]")
        mix_inputs.append("[sx_bus]")

    if len(mix_inputs) > 1:
        fc_parts.append(
            f"{''.join(mix_inputs)}amix=inputs={len(mix_inputs)}:duration=first:normalize=0:dropout_transition=0,"
            f"loudnorm=I=-16:TP=-1.5:LRA=11,alimiter=limit=0.95[aout]"
        )
    else:
        fc_parts.append(f"{mix_inputs[0]}loudnorm=I=-16:TP=-1.5:LRA=11,alimiter=limit=0.95[aout]")

    cmd_final.extend([
        "-filter_complex", ";".join(fc_parts),
        "-map", "0:v", "-map", "[aout]",
        "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "160k",
    ])

    cmd_final.extend(["-shortest", "-movflags", "+faststart", str(output_path)])
    res = await asyncio.to_thread(subprocess.run, cmd_final, capture_output=True, text=True)
    if res.returncode != 0:
        logger.warning("带字幕/BGM/SFX 总装失败，自动降级为简洁输出: %s", res.stderr[-300:])
        fallback_cmd = [
            "ffmpeg", "-v", "error", "-y",
            "-i", str(master_v), "-i", str(master_a),
            "-map", "0:v", "-map", "1:a",
            "-c:v", "copy", "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "160k",
            "-shortest", "-movflags", "+faststart", str(output_path),
        ]
        res2 = await asyncio.to_thread(subprocess.run, fallback_cmd, capture_output=True, text=True)
        if res2.returncode != 0:
            raise RuntimeError(f"最终成片输出失败: {res2.stderr[-500:]}")

    final_dur = await asyncio.to_thread(probe_media_duration, output_path)
    return round(final_dur if final_dur > 0 else cursor, 2)


async def assemble_slideshow_video(
    clip_paths: list[Path],
    narrations: list[str],
    output_path: Path,
    aspect_ratio: str,
    resolution: str,
    platform: str,
    language: str,
    voice_config: dict,
    bgm_path: Path | None = None,
    sfx_by_tag: dict[str, Path] | None = None,
    native_audio_flags: list[bool] | None = None,
) -> float:
    """
    【图文轮播与单品女主播混合总装引擎】
    将图生图生成的多张高清产品介绍卡片（Ken Burns 柔缓运镜）或 AI 动态口播主镜用 FFmpeg `xfade` 柔和转场无缝衔接，
    对启用原生人声的 AI 口播镜头严格无损提取原视频音轨（0ms 精准对口型，绝不用 TTS 覆盖），
    对静态 B-Roll 镜头按需合成统一旁白，叠加舒缓背景音乐 + 轻柔翻页 SFX。
    """
    from app.services.shot_sync_engine import detect_native_speech_window, probe_stream_duration

    if not clip_paths:
        raise ValueError("缺少可合成的图文卡片片段")

    width, height = _aspect_to_dimensions(aspect_ratio, resolution)
    work_dir = output_path.parent / f"_slide_work_{output_path.stem}"
    work_dir.mkdir(parents=True, exist_ok=True)

    vc = voice_config or {}
    enable_tts = bool(vc.get("enable_tts", False))
    audio_sync_mode = str(vc.get("audio_sync_mode") or "native_audio").strip().lower()
    transition_style = str(vc.get("transition_style") or "fade").lower()
    if transition_style not in ("fade", "slideleft", "dissolve", "cut"):
        transition_style = "fade"
    from app.services.language_catalog import default_edge_voice_for_language

    default_voice = default_edge_voice_for_language(language, platform=platform)
    voice_name = str(vc.get("voice_name") or default_voice)
    voice_rate = str(vc.get("rate") or "+0%")
    req_tts_engine = str(vc.get("tts_engine") or "auto").lower()

    # 1) 逐卡规范化（纯视频流 25fps + 原生人声 0ms 提取 / 可选单卡轻柔旁白 PCM）
    vid_clips: list[Path] = []
    vid_durs: list[float] = []
    voice_wavs: list[Path] = []
    has_any_voice = False

    for idx, src in enumerate(clip_paths):
        text = (narrations[idx] if idx < len(narrations) else "").strip()
        raw_v = await asyncio.to_thread(probe_stream_duration, src, "v:0")
        if raw_v <= 0:
            raw_v = await asyncio.to_thread(probe_media_duration, src)
        if raw_v <= 0:
            raw_v = 3.0

        want_native = bool(
            native_audio_flags is not None
            and idx < len(native_audio_flags)
            and native_audio_flags[idx]
            and audio_sync_mode == "native_audio"
        )
        use_native_audio = False
        if want_native:
            native_info = await asyncio.to_thread(detect_native_speech_window, src)
            if native_info.get("has_native_audio") and (
                native_info.get("speech_detected") or float(native_info.get("peak_rms") or 0.0) > 0.005
            ):
                use_native_audio = True
                has_any_voice = True

        seg_tts = work_dir / f"slide_tts_{idx:02d}.mp3"
        got_tts = False
        target_dur = raw_v
        if (not use_native_audio) and enable_tts and text:
            got_tts = await _synthesize_ecom_line_audio(
                text, seg_tts, voice_name, voice_rate, req_tts_engine, language=language
            )
            if got_tts:
                tts_d = await asyncio.to_thread(probe_media_duration, seg_tts)
                target_dur = max(raw_v, tts_d + 0.55)
                has_any_voice = True

        pad_t = 0.0 if use_native_audio else max(0.0, target_dur - raw_v)
        vf = f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},setsar=1,fps=25"
        if pad_t > 0.04:
            vf += f",tpad=stop_mode=clone:stop_duration={pad_t + 0.08:.3f}"
        vf += ",format=yuv420p"

        v_out = work_dir / f"svid_{idx:02d}.mp4"
        res_v = await asyncio.to_thread(
            subprocess.run,
            [
                "ffmpeg", "-v", "error", "-y", "-i", str(src),
                "-vf", vf, "-an", "-t", f"{target_dur:.3f}",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
                str(v_out),
            ],
            capture_output=True,
            text=True,
        )
        if res_v.returncode != 0:
            raise RuntimeError(f"图文卡片 {idx + 1} 规范化失败: {res_v.stderr[-400:]}")
        exact_d = await asyncio.to_thread(probe_stream_duration, v_out, "v:0") or target_dur
        vid_clips.append(v_out)
        vid_durs.append(exact_d)

        a_out = work_dir / f"saud_{idx:02d}.wav"
        if use_native_audio:
            # 严格 0ms 保留原视频原生人声（aresample=async=1:first_pts=0 对齐容器时间轴，不加延迟、不用 TTS 覆盖）
            res_na = await asyncio.to_thread(
                subprocess.run,
                [
                    "ffmpeg", "-v", "error", "-y", "-i", str(src),
                    "-vn",
                    "-af", (
                        f"aresample=async=1:first_pts=0,aresample=44100,"
                        f"aformat=sample_fmts=s16:channel_layouts=stereo,"
                        f"alimiter=limit=0.95,apad,atrim=0:{exact_d:.6f}"
                    ),
                    "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le",
                    str(a_out),
                ],
                capture_output=True,
                text=True,
            )
            if res_na.returncode != 0 or not a_out.exists() or a_out.stat().st_size <= 4096:
                use_native_audio = False
        if (not use_native_audio) and got_tts and seg_tts.exists():
            await asyncio.to_thread(
                subprocess.run,
                [
                    "ffmpeg", "-v", "error", "-y", "-i", str(seg_tts),
                    "-af", f"loudnorm=I=-19:TP=-2:LRA=7,aresample=44100,aformat=sample_fmts=s16:channel_layouts=stereo,adelay=150|150,apad,atrim=0:{exact_d:.6f}",
                    "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le",
                    str(a_out),
                ],
                capture_output=True,
                text=True,
            )
        elif not use_native_audio:
            await asyncio.to_thread(
                subprocess.run,
                [
                    "ffmpeg", "-v", "error", "-y",
                    "-f", "lavfi", "-t", f"{exact_d:.6f}",
                    "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
                    "-c:a", "pcm_s16le", str(a_out),
                ],
                capture_output=True,
                text=True,
            )
        voice_wavs.append(a_out)

    # 2) 视频合成：多张卡片支持柔和 xfade 转场（fade / slideleft / dissolve），单张或 cut 直接拼接
    master_v = work_dir / "slide_master_video.mp4"
    fade_d = 0.45 if (transition_style != "cut" and len(vid_clips) > 1 and min(vid_durs) >= 1.5) else 0.0
    shot_starts: list[float] = []
    cur = 0.0
    for i, d in enumerate(vid_durs):
        shot_starts.append(cur)
        cur += d - (fade_d if i < len(vid_durs) - 1 else 0.0)
    total_dur = max(0.5, cur)

    if fade_d > 0 and len(vid_clips) > 1:
        cmd_xf: list[str] = ["ffmpeg", "-v", "error", "-y"]
        for vp in vid_clips:
            cmd_xf.extend(["-i", str(vp)])
        fc_v: list[str] = []
        prev_lbl = "[0:v]"
        acc_offset = vid_durs[0] - fade_d
        for i in range(1, len(vid_clips)):
            out_lbl = "[vout]" if i == len(vid_clips) - 1 else f"[vx{i}]"
            fc_v.append(
                f"{prev_lbl}[{i}:v]xfade=transition={transition_style}:duration={fade_d:.2f}:offset={max(0.0, acc_offset):.3f}{out_lbl}"
            )
            prev_lbl = out_lbl
            acc_offset += vid_durs[i] - fade_d
        cmd_xf.extend([
            "-filter_complex", ";".join(fc_v),
            "-map", "[vout]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
            "-pix_fmt", "yuv420p",
            str(master_v),
        ])
        res_xf = await asyncio.to_thread(subprocess.run, cmd_xf, capture_output=True, text=True)
        if res_xf.returncode != 0 or not master_v.exists():
            logger.warning("图文 xfade 转场降级为直接拼接: %s", res_xf.stderr[-300:])
            fade_d = 0.0

    if fade_d == 0.0:
        concat_v = work_dir / "slide_concat_v.txt"
        concat_v.write_text("".join(f"file '{p.resolve().as_posix()}'\n" for p in vid_clips), encoding="utf-8")
        res_cv = await asyncio.to_thread(
            subprocess.run,
            ["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_v), "-c:v", "copy", str(master_v)],
            capture_output=True,
            text=True,
        )
        if res_cv.returncode != 0:
            raise RuntimeError(f"图文视频拼接失败: {res_cv.stderr[-400:]}")
        shot_starts = []
        cur = 0.0
        for d in vid_durs:
            shot_starts.append(cur)
            cur += d
        total_dur = max(0.5, cur)

    exact_v_dur = await asyncio.to_thread(probe_stream_duration, master_v, "v:0")
    if exact_v_dur > 0:
        total_dur = exact_v_dur

    # 3) 构建卖点花字字幕（ASS 安全区）
    segments: list[ShotSubtitleSegment] = []
    for idx, st_t in enumerate(shot_starts):
        txt = (narrations[idx] if idx < len(narrations) else "").strip()
        if not txt:
            continue
        ed_t = shot_starts[idx + 1] if idx + 1 < len(shot_starts) else total_dur
        segments.append(ShotSubtitleSegment(start_sec=st_t + 0.08, end_sec=max(st_t + 0.5, ed_t - 0.08), text=txt))

    caps = check_ffmpeg_capabilities()
    enable_subs = bool(vc.get("enable_subtitles", True)) and bool(segments) and caps.get("ass_filter", False)
    ass_path = work_dir / "slide_subtitles.ass"
    if enable_subs:
        build_ass_subtitle(segments, ass_path, width, height, platform=platform)

    # 4) 音轨准备：舒缓背景音乐 + 可选轻柔旁白 + 可选翻页 SFX
    master_voice = work_dir / "slide_master_voice.wav"
    if has_any_voice:
        # 若使用 xfade，将各卡旁白按 shot_starts 精准定位
        cmd_va: list[str] = [
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-t", f"{total_dur:.6f}",
            "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
        ]
        vf_a: list[str] = []
        ml = ["[0:a]"]
        for i, (w_p, st_t) in enumerate(zip(voice_wavs, shot_starts), start=1):
            cmd_va.extend(["-i", str(w_p)])
            ms = max(0, int(round(st_t * 1000)))
            vf_a.append(f"[{i}:a]adelay={ms}|{ms}[va{i}]")
            ml.append(f"[va{i}]")
        vf_a.append(f"{''.join(ml)}amix=inputs={len(ml)}:duration=first:normalize=0,apad,atrim=0:{total_dur:.6f}[vaout]")
        cmd_va.extend(["-filter_complex", ";".join(vf_a), "-map", "[vaout]", "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le", str(master_voice)])
        await asyncio.to_thread(subprocess.run, cmd_va, capture_output=True, text=True)
    else:
        await asyncio.to_thread(
            subprocess.run,
            [
                "ffmpeg", "-v", "error", "-y",
                "-f", "lavfi", "-t", f"{total_dur:.6f}",
                "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
                "-c:a", "pcm_s16le", str(master_voice),
            ],
            capture_output=True,
            text=True,
        )

    bgm_mode = str(vc.get("bgm_mode") or "mood_auto").lower()
    bgm_master = work_dir / "slide_master_bgm.wav"
    has_bgm = False
    if bgm_mode != "none" and bgm_path and bgm_path.exists():
        f_in = min(1.0, total_dur * 0.12)
        f_out = min(2.0, max(0.5, total_dur * 0.18))
        f_out_st = max(0.0, total_dur - f_out)
        r_b = await asyncio.to_thread(
            subprocess.run,
            [
                "ffmpeg", "-v", "error", "-y",
                "-stream_loop", "-1", "-i", str(bgm_path),
                "-af", (
                    f"aresample=44100,aformat=sample_fmts=s16:channel_layouts=stereo,"
                    f"atrim=0:{total_dur:.6f},afade=t=in:st=0:d={f_in:.2f},afade=t=out:st={f_out_st:.3f}:d={f_out:.2f}"
                ),
                "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le",
                str(bgm_master),
            ],
            capture_output=True,
            text=True,
        )
        has_bgm = r_b.returncode == 0 and bgm_master.exists() and bgm_master.stat().st_size > 1000

    enable_sfx = bool(vc.get("enable_sfx", True))
    sfx_preset = str(vc.get("sfx_preset") or "subtle").lower()
    sfx_master = work_dir / "slide_master_sfx.wav"
    has_sfx = False
    if enable_sfx and sfx_preset != "none" and sfx_by_tag:
        has_sfx = await _build_ecom_sfx_track(
            shot_starts=shot_starts,
            total_dur=total_dur,
            sfx_by_tag=sfx_by_tag,
            sfx_preset=sfx_preset,
            output_wav=sfx_master,
        )

    # 5) 最终混音封装（纯舒缓 BGM 时响度温润饱满 -16 LUFS；带旁白时自动闪避 BGM）
    output_path.parent.mkdir(parents=True, exist_ok=True)
    cmd_f: list[str] = ["ffmpeg", "-v", "error", "-y", "-i", str(master_v), "-i", str(master_voice)]
    n_in = 2
    bgm_i: int | None = None
    sfx_i: int | None = None
    if has_bgm:
        cmd_f.extend(["-i", str(bgm_master)])
        bgm_i = n_in
        n_in += 1
    if has_sfx:
        cmd_f.extend(["-i", str(sfx_master)])
        sfx_i = n_in
        n_in += 1

    if enable_subs:
        escaped_ass = ass_path.resolve().as_posix().replace(":", "\\:")
        cmd_f.extend(["-vf", f"ass='{escaped_ass}'", "-c:v", "libx264", "-preset", "veryfast", "-crf", "21"])
    else:
        cmd_f.extend(["-c:v", "copy"])

    fc_a: list[str] = []
    mix_in: list[str] = []
    if has_any_voice:
        if has_bgm and bgm_i is not None:
            from app.services.media_qc_service import compute_relative_bgm_gain_db

            dyn_db, _ = await asyncio.to_thread(compute_relative_bgm_gain_db, master_voice, bgm_master, -20.0, -18.0)
            fc_a.append("[1:a]asplit=2[v_m][v_sc]")
            fc_a.append(f"[{bgm_i}:a]volume={dyn_db:.2f}dB[bg_l]")
            fc_a.append("[bg_l][v_sc]sidechaincompress=threshold=0.025:ratio=5:attack=30:release=380[bg_d]")
            mix_in.extend(["[v_m]", "[bg_d]"])
        else:
            mix_in.append("[1:a]")
    elif has_bgm and bgm_i is not None:
        # 纯图文舒缓音乐模式：BGM 作为主听觉轨，保持饱满温和响度，再由总线 loudnorm 定标 -16 LUFS
        fc_a.append(f"[{bgm_i}:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo[bg_full]")
        mix_in.append("[bg_full]")
    else:
        mix_in.append("[1:a]")

    if has_sfx and sfx_i is not None:
        fc_a.append(f"[{sfx_i}:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo,volume=-3dB[sx_s]")
        mix_in.append("[sx_s]")

    if len(mix_in) > 1:
        fc_a.append(
            f"{''.join(mix_in)}amix=inputs={len(mix_in)}:duration=first:normalize=0:dropout_transition=0,"
            f"loudnorm=I=-16:TP=-1.5:LRA=11,alimiter=limit=0.95[aout]"
        )
    else:
        fc_a.append(f"{mix_in[0]}loudnorm=I=-16:TP=-1.5:LRA=11,alimiter=limit=0.95[aout]")

    cmd_f.extend([
        "-filter_complex", ";".join(fc_a),
        "-map", "0:v", "-map", "[aout]",
        "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "160k",
        "-shortest", "-movflags", "+faststart", str(output_path),
    ])
    res_f = await asyncio.to_thread(subprocess.run, cmd_f, capture_output=True, text=True)
    if res_f.returncode != 0:
        logger.warning("图文视频字幕混音降级为简洁输出: %s", res_f.stderr[-300:])
        fb_in = str(bgm_master) if has_bgm else str(master_voice)
        res_fb = await asyncio.to_thread(
            subprocess.run,
            [
                "ffmpeg", "-v", "error", "-y", "-i", str(master_v), "-i", fb_in,
                "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "-b:a", "160k",
                "-shortest", "-movflags", "+faststart", str(output_path),
            ],
            capture_output=True,
            text=True,
        )
        if res_fb.returncode != 0:
            raise RuntimeError(f"图文视频最终输出失败: {res_fb.stderr[-400:]}")

    final_dur = await asyncio.to_thread(probe_media_duration, output_path)
    return round(final_dur if final_dur > 0 else total_dur, 2)
