import asyncio
import base64
import logging
import math
import re
import subprocess
import time
import wave
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.entities import BgmTrack
from app.services.ffmpeg_service import (
    check_ffmpeg_capabilities,
    generate_edge_tts,
    probe_media_duration,
)
from app.services.genai_provider import GenAIProvider, _aspect_to_dimensions
from app.services.minimax_provider import (
    MINIMAX_VOICE_CATALOG,
    MiniMaxAPIError,
    MiniMaxProvider,
    MiniMaxQuotaError,
)
from app.services.storage import get_storage, unique_filename

logger = logging.getLogger(__name__)


# Gemini 3.8 Flash-Lite TTS 官方预置差异化声线池
GEMINI_VOICE_CATALOG = [
    {"id": "Charon", "label": "Charon · 低沉磁性霸总男声", "gender": "male"},
    {"id": "Fenrir", "label": "Fenrir · 沉稳有力男声", "gender": "male"},
    {"id": "Orus", "label": "Orus · 干练播音/旁白男声", "gender": "male"},
    {"id": "Puck", "label": "Puck · 活力风趣青年男声", "gender": "male"},
    {"id": "Kore", "label": "Kore · 清脆灵动都市女主", "gender": "female"},
    {"id": "Aoede", "label": "Aoede · 温柔甜美女声", "gender": "female"},
    {"id": "Leda", "label": "Leda · 知性优雅女声", "gender": "female"},
    {"id": "Zephyr", "label": "Zephyr · 明快种草带货女声", "gender": "female"},
]

EDGE_VOICE_FALLBACK = {
    "male_zh": ["zh-CN-YunxiNeural", "zh-CN-YunjianNeural", "zh-CN-YunyangNeural"],
    "female_zh": ["zh-CN-XiaoxiaoNeural", "zh-CN-XiaoyiNeural", "zh-CN-liaoning-XiaobeiNeural"],
    "male_en": ["en-US-GuyNeural", "en-US-ChristopherNeural"],
    "female_en": ["en-US-JennyNeural", "en-US-AriaNeural"],
}

MOOD_BGM_PRESETS = {
    "tense_comedy": {
        "name": "内置·深夜紧张尴尬节奏",
        "lyria_prompt": "Instrumental lighthearted suspense comedy background music, subtle ticking clock rhythm, playful pizzicato strings, humorous tension, no vocals, clean studio mix.",
        "ffmpeg_expr": "0.14*sin(2*PI*220*t)*exp(-3*mod(t,0.5))+0.08*sin(2*PI*261.6*t)*exp(-4*mod(t,1.0))+0.05*sin(2*PI*110*t)",
    },
    "quirky_twist": {
        "name": "内置·俏皮反转轻快铺垫",
        "lyria_prompt": "Instrumental quirky witty plot-twist background music, upbeat plucked strings, marimba bounce, clever comedic reveal mood, no vocals.",
        "ffmpeg_expr": "0.12*sin(2*PI*329.6*t)*exp(-4*mod(t,0.375))+0.10*sin(2*PI*392*t)*exp(-3*mod(t,0.75))+0.06*sin(2*PI*164.8*t)",
    },
    "tech_upbeat": {
        "name": "内置·科技神器高燃卡点",
        "lyria_prompt": "Instrumental modern sleek tech product showcase music, crisp electronic beat, shimmering synth arpeggio, energetic e-commerce commercial vibe, no vocals.",
        "ffmpeg_expr": "0.13*sin(2*PI*440*t)*exp(-5*mod(t,0.25))+0.11*sin(2*PI*554.4*t)*exp(-3*mod(t,0.5))+0.09*sin(2*PI*110*t)*exp(-2*mod(t,0.5))",
    },
    "romantic_sweet": {
        "name": "内置·甜宠暖心浪漫结尾",
        "lyria_prompt": "Instrumental warm romantic sweet drama ending background music, gentle acoustic piano and soft string pad, cozy loving atmosphere, no vocals.",
        "ffmpeg_expr": "0.11*sin(2*PI*261.6*t)+0.09*sin(2*PI*329.6*t)+0.08*sin(2*PI*392.0*t)+0.05*sin(2*PI*493.9*t)*exp(-0.4*mod(t,2.0))",
    },
    "warm_daily": {
        "name": "内置·轻松日常治愈轻音乐",
        "lyria_prompt": "Instrumental warm daily lifestyle background music, soft acoustic guitar and light Rhodes electric piano, cozy inviting vibe, no vocals.",
        "ffmpeg_expr": "0.10*sin(2*PI*293.7*t)+0.08*sin(2*PI*369.9*t)+0.07*sin(2*PI*440.0*t)*exp(-0.5*mod(t,1.5))",
    },
}


def _is_elder_hint(hint: str) -> bool:
    return any(k in (hint or "") for k in ("婆婆", "奶奶", "爷爷", "老人", "老年", "花甲", "60", "65", "70", "苍老", "沙哑"))


def _map_minimax_emotion(emotion_tag: str) -> str:
    low = (emotion_tag or "").lower()
    if any(k in low for k in ("angry", "scold", "stern", "furious", "annoy", "生", "怒", "质问", "不悦", "严厉", "控诉")):
        return "angry"
    if any(k in low for k in ("happy", "sweet", "delight", "warm", "smile", "joy", "开心", "甜", "笑", "温柔")):
        return "happy"
    if any(k in low for k in ("sad", "cry", "sigh", "sorry", "悲", "委屈", "难过")):
        return "sad"
    if any(k in low for k in ("surpris", "shock", "amaze", "惊", "意外")):
        return "surprised"
    if any(k in low for k in ("fear", "nervous", "worried", "紧张", "害怕")):
        return "fearful"
    return "neutral"


def resolve_minimax_voice(
    voice_id: str,
    gender: str,
    role_type: str,
    character_hint: str = "",
) -> str:
    """将已有 voice_id（含兼容的 Gemini/Edge 声线名）映射为合法的 MiniMax 海螺音色 ID。"""
    vid = (voice_id or "").strip()
    if vid.startswith(("Chinese (Mandarin)_", "male-", "female-", "Wise_", "Calm_", "audiobook_")):
        return vid
    if _is_elder_hint(character_hint):
        return "Chinese (Mandarin)_Kind-hearted_Elder" if gender != "male" else "Chinese (Mandarin)_Gentleman"
    if role_type == "narrator":
        return "Chinese (Mandarin)_News_Anchor" if gender == "male" else "Chinese (Mandarin)_IntellectualGirl"
    if gender == "neutral":
        return "Chinese (Mandarin)_Cute_Spirit"
    if gender == "male":
        return "male-qn-badao" if vid in ("Charon", "Fenrir") else "Chinese (Mandarin)_Gentleman"
    return "Chinese (Mandarin)_Crisp_Girl" if vid in ("Kore", "Zephyr", "") else "Chinese (Mandarin)_Warm_Bestie"


def pick_default_voice(
    gender: str,
    role_type: str,
    index: int,
    provider: str = "minimax_tts",
    language: str = "zh-CN",
    character_hint: str = "",
) -> str:
    """按性别、年龄段与角色类型自动分配互不重复的专属音色。"""
    if provider == "minimax_tts":
        if _is_elder_hint(character_hint) and index == 0:
            return "Chinese (Mandarin)_Kind-hearted_Elder" if gender != "male" else "Chinese (Mandarin)_Gentleman"
        if role_type == "narrator":
            return "Chinese (Mandarin)_News_Anchor" if gender == "male" else "Chinese (Mandarin)_IntellectualGirl"
        if gender == "neutral":
            return "Chinese (Mandarin)_Cute_Spirit"
        if gender == "male":
            male_pool = [
                "male-qn-badao",
                "Chinese (Mandarin)_Gentleman",
                "male-qn-qingse",
                "Chinese (Mandarin)_News_Anchor",
            ]
            return male_pool[index % len(male_pool)]
        female_pool = [
            "Chinese (Mandarin)_Crisp_Girl",
            "Chinese (Mandarin)_Kind-hearted_Elder",
            "Chinese (Mandarin)_Warm_Bestie",
            "Chinese (Mandarin)_IntellectualGirl",
        ]
        return female_pool[index % len(female_pool)]

    if provider == "edge_tts":
        lang_key = "en" if language.lower().startswith("en") else "zh"
        g_key = "male" if gender == "male" else "female"
        pool = EDGE_VOICE_FALLBACK[f"{g_key}_{lang_key}"]
        return pool[index % len(pool)]

    if role_type == "narrator":
        return "Orus" if gender == "male" else "Zephyr"
    if gender == "male":
        male_pool = ["Charon", "Fenrir", "Puck", "Orus"]
        return male_pool[index % len(male_pool)]
    female_pool = ["Kore", "Aoede", "Leda", "Zephyr"]
    return female_pool[index % len(female_pool)]


async def _synthesize_gemini_tts_bytes(clean_text: str, voice_id: str, style_str: str) -> bytes:
    """调用 Google Gemini 3.8 Flash-Lite TTS (v1beta) 返回原始音频字节。"""
    settings = get_settings()

    def _call() -> bytes:
        provider = GenAIProvider()
        client = provider._get_client(api_version="v1beta")
        # 若传进来的是 MiniMax/Edge 声线名，自动映射回合法 Gemini 声线
        gemini_valid = {v["id"] for v in GEMINI_VOICE_CATALOG}
        gem_voice = voice_id if voice_id in gemini_valid else "Kore"
        interaction = client.interactions.create(
            model=settings.gemini_tts_model,
            input=[
                {
                    "type": "user_input",
                    "content": [
                        {
                            "type": "text",
                            "text": clean_text,
                            "annotations": [
                                {
                                    "type": "speech_metadata",
                                    "style": style_str,
                                }
                            ],
                        }
                    ],
                }
            ],
            response_format={"type": "audio"},
            generation_config={
                "speech_config": [{"voice": gem_voice}],
            },
        )
        out_audio = getattr(interaction, "output_audio", None)
        if not out_audio or not getattr(out_audio, "data", None):
            raise RuntimeError("Gemini 3.8 Flash-Lite TTS 未返回音频数据")
        raw = out_audio.data
        return base64.b64decode(raw) if isinstance(raw, str) else bytes(raw)

    return await asyncio.to_thread(_call)


async def _generate_lyria_bytes(final_prompt: str) -> bytes:
    """调用 Google Lyria 3.5 (v1beta) 生成 30 秒原创音乐字节。"""
    settings = get_settings()

    def _call() -> bytes:
        provider = GenAIProvider()
        client = provider._get_client(api_version="v1beta")
        interaction = client.interactions.create(
            model=settings.gemini_music_model,
            input=final_prompt,
        )
        out_audio = getattr(interaction, "output_audio", None)
        if not out_audio or not getattr(out_audio, "data", None):
            raise RuntimeError("Lyria 3.5 未返回音频数据")
        raw = out_audio.data
        return base64.b64decode(raw) if isinstance(raw, str) else bytes(raw)

    return await asyncio.to_thread(_call)


def _write_mock_speech_wav(output_path: Path, duration_sec: float, freq_hz: float = 240.0) -> None:
    """离线演练模式生成对应时长的柔和占位语音 WAV（¥0 费用）。"""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    sample_rate = 24000
    n_samples = max(12000, int(duration_sec * sample_rate))
    with wave.open(str(output_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        frames = bytearray()
        for i in range(n_samples):
            t = i / sample_rate
            env = 0.5 * (1.0 - math.cos(2.0 * math.pi * min(1.0, (i % 6000) / 6000.0)))
            val = int(1800 * env * math.sin(2.0 * math.pi * freq_hz * t))
            frames.extend(val.to_bytes(2, byteorder="little", signed=True))
        wf.writeframes(bytes(frames))


async def synthesize_character_line(
    text: str,
    voice_provider: str,
    voice_id: str,
    voice_style: str,
    emotion_tag: str,
    output_path: Path,
    language: str = "zh-CN",
    gender: str = "female",
    speed: float | None = None,
    pitch: int | None = None,
) -> tuple[float, float, str]:
    """
    合成单句角色对白音频，返回 (duration_sec, cost_usd, actual_model_id)。
    支持三级智能路由：
    1) MiniMax 海螺语音（minimax_tts -> POST /v1/t2a_v2, speech-2.6-hd，支持原生 speed/pitch/emotion）；
       额度不足(1008/402)或异常时自动平滑回退 Google Gemini 3.8 TTS；
    2) Google Gemini 3.8 Flash-Lite TTS (v1beta, 约 $0.0015 / 10s)；
    3) 免费 Edge-TTS 保底。
    """
    settings = get_settings()
    clean_text = text.strip()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if not clean_text:
        return 0.0, 0.0, "none"

    is_elder = _is_elder_hint(f"{voice_id} {voice_style} {emotion_tag}")
    if settings.mock_ai_mode:
        est_dur = round(max(1.8, min(7.5, len(clean_text) * 0.21)), 2)
        if is_elder:
            freq = 172.0
        elif gender == "male":
            freq = 185.0
        else:
            freq = 310.0
        await asyncio.to_thread(_write_mock_speech_wav, output_path, est_dur, freq)
        mock_tag = f"mock:minimax:{settings.minimax_speech_model}" if voice_provider == "minimax_tts" else f"mock:{settings.gemini_tts_model}"
        return est_dur, 0.0005, mock_tag

    fallback_from_minimax = False

    # 1) MiniMax 海螺语音主通道（minimax_tts，或 minimax_first 且用户未强制选 edge/gemini）
    if voice_provider == "minimax_tts":
        mm = MiniMaxProvider()
        if mm.is_configured:
            mm_voice = resolve_minimax_voice(voice_id, gender, "protagonist", f"{voice_id} {voice_style}")
            mm_speed = speed if speed is not None else (0.88 if is_elder else 1.0)
            mm_pitch = pitch if pitch is not None else (-4 if is_elder else 0)
            mm_emotion = _map_minimax_emotion(emotion_tag)
            try:
                audio_bytes, mm_model = await mm.synthesize_speech(
                    text=clean_text,
                    voice_id=mm_voice,
                    speed=mm_speed,
                    pitch=mm_pitch,
                    emotion=mm_emotion,
                    audio_format="mp3",
                )
                mp3_tmp = output_path.with_suffix(".mm.mp3")
                mp3_tmp.write_bytes(audio_bytes)
                res_conv = await asyncio.to_thread(
                    subprocess.run,
                    ["ffmpeg", "-v", "error", "-y", "-i", str(mp3_tmp), "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le", str(output_path)],
                    capture_output=True,
                    text=True,
                )
                if res_conv.returncode != 0:
                    output_path.write_bytes(audio_bytes)
                dur = await asyncio.to_thread(probe_media_duration, output_path)
                if dur <= 0:
                    dur = max(1.8, len(clean_text) * 0.22)
                cost_usd = round((len(clean_text) / 1000.0) * 0.03, 6)
                return round(dur, 2), cost_usd, f"minimax:{mm_model}"
            except (MiniMaxQuotaError, MiniMaxAPIError, Exception) as exc:
                fallback_from_minimax = True
                logger.warning("MiniMax 海螺语音额度不足或调用失败，自动平滑回退至 Google Gemini TTS: %s", exc)
        else:
            fallback_from_minimax = True

    # 2) Google Gemini 3.8 Flash-Lite TTS（直选或 MiniMax 自动回退；若已禁用 AI Studio 回退则直接走免费 Edge-TTS）
    if (voice_provider == "gemini_tts" or fallback_from_minimax) and not settings.disable_ai_studio_fallback:
        style_parts = [p for p in (voice_style, emotion_tag) if p and p.strip()]
        style_str = ", ".join(style_parts) or "expressive natural short drama acting"
        gem_voice = voice_id if voice_id in {v["id"] for v in GEMINI_VOICE_CATALOG} else pick_default_voice(gender, "protagonist", 1 if is_elder else 0, "gemini_tts", language)
        try:
            audio_bytes = await _synthesize_gemini_tts_bytes(clean_text, gem_voice, style_str)
            output_path.write_bytes(audio_bytes)
            dur = await asyncio.to_thread(probe_media_duration, output_path)
            if dur <= 0:
                dur = max(1.8, len(clean_text) * 0.22)
            cost_usd = round((dur / 10.0) * 0.0015, 6)
            tag = f"fallback:{settings.gemini_tts_model}" if fallback_from_minimax else settings.gemini_tts_model
            return round(dur, 2), cost_usd, tag
        except Exception as exc:
            logger.warning("Gemini 3.8 TTS 调用失败，自动回退至免费 Edge-TTS: %s", exc)

    # 3) 免费 Edge-TTS（直选或兜底回退）
    edge_voice = voice_id if ("-" in voice_id and voice_id.endswith("Neural")) else pick_default_voice(gender, "protagonist", 0, "edge_tts", language)
    mp3_tmp = output_path.with_suffix(".mp3")
    ok = await generate_edge_tts(clean_text, mp3_tmp, voice_name=edge_voice, rate="-8%" if is_elder else "+5%")
    if ok:
        cmd = ["ffmpeg", "-y", "-i", str(mp3_tmp), "-ar", "44100", "-ac", "2", str(output_path)]
        await asyncio.to_thread(subprocess.run, cmd, capture_output=True, text=True)
        dur = await asyncio.to_thread(probe_media_duration, output_path)
        tag = f"fallback:edge-tts:{edge_voice}" if fallback_from_minimax else f"edge-tts:{edge_voice}"
        return round(max(1.5, dur), 2), 0.0, tag

    est_dur = round(max(2.0, len(clean_text) * 0.22), 2)
    await asyncio.to_thread(_write_mock_speech_wav, output_path, est_dur, 220.0)
    return est_dur, 0.0, "fallback:silence"


async def merge_shot_dialogue_audios(
    line_paths: list[Path],
    output_wav: Path,
    gap_sec: float = 0.25,
) -> tuple[float, list[tuple[float, float]]]:
    """
    将同一镜头内的多句对白按顺序拼接为单条 WAV，并精确记录每句的 (start_offset, end_offset)。
    """
    output_wav.parent.mkdir(parents=True, exist_ok=True)
    valid_paths = [p for p in line_paths if p.exists()]
    if not valid_paths:
        return 0.0, []

    offsets: list[tuple[float, float]] = []
    work_dir = output_wav.parent
    silence_file = work_dir / f"_gap_{output_wav.stem}.wav"
    if len(valid_paths) > 1:
        cmd_sil = [
            "ffmpeg", "-y",
            "-f", "lavfi", "-t", f"{gap_sec:.2f}",
            "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
            "-c:a", "pcm_s16le", str(silence_file),
        ]
        await asyncio.to_thread(subprocess.run, cmd_sil, capture_output=True, text=True)

    norm_files: list[Path] = []
    cursor = 0.15  # 开头留 0.15s 呼吸感，让画面切换先落稳再开口
    lead_sil = work_dir / f"_lead_{output_wav.stem}.wav"
    await asyncio.to_thread(
        subprocess.run,
        [
            "ffmpeg", "-y", "-f", "lavfi", "-t", "0.15",
            "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
            "-c:a", "pcm_s16le", str(lead_sil),
        ],
        capture_output=True,
        text=True,
    )
    norm_files.append(lead_sil)

    for idx, src in enumerate(valid_paths):
        norm = work_dir / f"_norm_{output_wav.stem}_{idx}.wav"
        # P0-1：逐句独立 EBU R128 响度归一化 (I=-19 LUFS)，消除不同角色/情绪间 8~10dB 音量落差
        res = await asyncio.to_thread(
            subprocess.run,
            [
                "ffmpeg", "-y", "-i", str(src),
                "-af", "loudnorm=I=-19:TP=-2:LRA=7,aresample=44100,aformat=sample_fmts=s16:channel_layouts=stereo",
                "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le",
                str(norm),
            ],
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            # 极短音频(<0.2s)若触发 loudnorm 边界异常则退回普通规范化
            res = await asyncio.to_thread(
                subprocess.run,
                ["ffmpeg", "-y", "-i", str(src), "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le", str(norm)],
                capture_output=True,
                text=True,
            )
        if res.returncode != 0:
            raise RuntimeError(f"规范化对白音频失败: {res.stderr[-300:]}")
        dur = await asyncio.to_thread(probe_media_duration, norm)
        offsets.append((round(cursor, 2), round(cursor + dur, 2)))
        norm_files.append(norm)
        cursor += dur
        if idx < len(valid_paths) - 1 and silence_file.exists():
            norm_files.append(silence_file)
            cursor += gap_sec

    concat_txt = work_dir / f"_concat_{output_wav.stem}.txt"
    concat_txt.write_text(
        "".join(f"file '{p.resolve().as_posix()}'\n" for p in norm_files),
        encoding="utf-8",
    )
    res = await asyncio.to_thread(
        subprocess.run,
        ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_txt), "-c:a", "pcm_s16le", str(output_wav)],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        raise RuntimeError(f"拼接分镜对白失败: {res.stderr[-300:]}")

    total_dur = await asyncio.to_thread(probe_media_duration, output_wav)
    return round(total_dur if total_dur > 0 else cursor, 2), offsets


async def generate_lyria_bgm_track(
    name: str,
    mood_tag: str,
    prompt: str,
) -> tuple[str, float]:
    """
    生成免版权原创情绪配乐（优先 MiniMax 海螺音乐 music-2.5，额度不足自动回退 Google Lyria 3.5），
    保存至本地 storage/bgm/ 供后续所有剧情视频永久免费复用。
    """
    settings = get_settings()
    storage = get_storage()
    preset = MOOD_BGM_PRESETS.get(mood_tag, MOOD_BGM_PRESETS["warm_daily"])
    final_prompt = prompt.strip() or preset["lyria_prompt"]

    if settings.mock_ai_mode:
        out_abs, out_rel = storage.allocate_path("bgm", mood_tag, unique_filename(f"bgm_{mood_tag}", ".mp3"))
        await asyncio.to_thread(_generate_procedural_bgm_mp3, out_abs, preset["ffmpeg_expr"], 30)
        return out_rel, 30.0

    audio_bytes: bytes | None = None
    prefix = "lyria"
    priority = (settings.media_provider_priority or "minimax_first").lower()
    if priority in ("minimax_first", "minimax_only") and (settings.minimax_api_key or "").strip():
        mm = MiniMaxProvider()
        try:
            audio_bytes, _ = await mm.generate_music(prompt=final_prompt, is_instrumental=True)
            prefix = "minimax_bgm"
        except (MiniMaxQuotaError, MiniMaxAPIError, Exception) as exc:
            if priority == "minimax_only":
                raise
            logger.warning("MiniMax 海螺配乐额度不足或调用失败，自动平滑回退至 Google Lyria 3.5: %s", exc)

    if audio_bytes is None:
        audio_bytes = await _generate_lyria_bytes(final_prompt)

    rel_path, _ = storage.save_bytes("bgm", mood_tag, unique_filename(f"{prefix}_{mood_tag}", ".mp3"), audio_bytes)
    abs_path = storage.resolve_local_path(rel_path)
    dur = await asyncio.to_thread(probe_media_duration, abs_path)
    return rel_path, round(dur if dur > 0 else 30.0, 2)


def _generate_procedural_bgm_mp3(output_path: Path, expr: str, duration_sec: int = 30) -> None:
    """使用 FFmpeg 免费生成柔和的免版权内置情绪背景音（用于开箱即用零成本启动）。"""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-y",
        "-f", "lavfi",
        "-i", f"aevalsrc='{expr}':s=44100:d={duration_sec}",
        "-af", "lowpass=f=1800,afade=t=in:st=0:d=1.2,afade=t=out:st=28.5:d=1.5,volume=0.8",
        "-c:a", "libmp3lame", "-b:a", "128k",
        str(output_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        # 若缺少 libmp3lame 则回退 AAC/WAV
        fallback_wav = output_path.with_suffix(".wav")
        subprocess.run(
            [
                "ffmpeg", "-y", "-f", "lavfi",
                "-i", f"aevalsrc='{expr}':s=44100:d={duration_sec}",
                "-af", "lowpass=f=1800,volume=0.8",
                str(fallback_wav),
            ],
            capture_output=True,
            text=True,
        )
        if fallback_wav.exists():
            fallback_wav.replace(output_path)


async def seed_builtin_bgm_tracks(db: AsyncSession) -> None:
    """首次启动自动预置 5 首情绪分类内置免版权 BGM（¥0 开箱即用）。"""
    cnt = await db.scalar(select(func.count(BgmTrack.id))) or 0
    if cnt > 0:
        return
    storage = get_storage()
    for mood_tag, cfg in MOOD_BGM_PRESETS.items():
        out_abs, out_rel = storage.allocate_path("bgm", "builtin", f"builtin_{mood_tag}.mp3")
        if not out_abs.exists():
            await asyncio.to_thread(_generate_procedural_bgm_mp3, out_abs, cfg["ffmpeg_expr"], 30)
        if out_abs.exists():
            db.add(
                BgmTrack(
                    name=cfg["name"],
                    mood_tag=mood_tag,
                    source_type="builtin",
                    prompt=cfg["lyria_prompt"],
                    file_path=out_rel,
                    duration_sec=Decimal("30.00"),
                    is_active=True,
                )
            )
    await db.commit()


def _hex_to_ass_bgr(hex_color: str) -> str:
    """将 #RRGGBB 转为 ASS 字幕颜色 &H00BBGGRR。"""
    c = (hex_color or "#FFE500").lstrip("#")
    if len(c) != 6:
        c = "FFE500"
    r, g, b = c[0:2], c[2:4], c[4:6]
    return f"&H00{b}{g}{r}".upper()


def _fmt_ass_ts(sec: float) -> str:
    sec = max(0.0, sec)
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = int(sec % 60)
    cs = min(99, int(round((sec - int(sec)) * 100)))
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


@dataclass
class DramaShotAssemblyItem:
    shot_index: int
    clip_path: Path
    dialogue_audio_path: Path | None
    use_native_omni_dialogue: bool
    bgm_mood: str
    overlay_badge_text: str
    subtitle_lines: list[dict]  # [{speaker, text, color, start_offset, end_offset}]


def _probe_stream_duration(file_path: Path, stream_selector: str = "v:0") -> float:
    """精确探测单个视频流或音频流的真实时长（秒）。"""
    cmd = [
        "ffprobe", "-v", "error",
        "-select_streams", stream_selector,
        "-show_entries", "stream=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(file_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode == 0:
        try:
            val = float(res.stdout.strip().splitlines()[0])
            if val > 0:
                return val
        except (ValueError, IndexError):
            pass
    return probe_media_duration(file_path)


async def assemble_drama_final_video(
    shots: list[DramaShotAssemblyItem],
    bgm_by_mood: dict[str, Path],
    bgm_mode: str,
    output_path: Path,
    aspect_ratio: str,
    resolution: str,
    platform: str,
    enable_subtitles: bool = True,
    sfx_by_tag: dict[str, Path] | None = None,
    sfx_preset: str = "auto",
    pure_native_audio_only: bool = False,
) -> float:
    """
    剧情短剧【零漂移母带级】总装：
    - 当 `pure_native_audio_only=True`（Google Flow `omni-1.2-flash` 全程原生音画模式）：
      100% 保留每镜 Flow Omni 原生视频与原声音轨（不叠加外挂 TTS、不混额外 BGM/SFX、不二次叠加环境轨），
      彻底杜绝多轨串音、声音乱套与口型错位，同时按 VAD 实测开口区间精准同步字幕！
    - 当单镜使用外挂 TTS 时：严格静音原视频音轨（绝不再以 volume=0.32 混入原视频杂音/乱语），彻底杜绝双声道打架！
    """
    if not shots:
        raise ValueError("缺少可总装的剧情镜头片段")

    if pure_native_audio_only:
        bgm_mode = "none"
        bgm_by_mood = {}
        sfx_preset = "none"
        sfx_by_tag = {}

    width, height = _aspect_to_dimensions(aspect_ratio, resolution)
    work_dir = output_path.parent / f"_drama_work_{output_path.stem}"
    work_dir.mkdir(parents=True, exist_ok=True)

    video_only_clips: list[Path] = []
    voice_track_wavs: list[Path] = []
    sfx_track_wavs: list[Path] = []
    mood_segments: list[tuple[str, float]] = []
    shot_starts: list[float] = []
    ass_events: list[tuple[float, float, str, str, str]] = []  # (start, end, style, speaker, text)
    speaker_styles: dict[str, str] = {}  # style_name -> hex_color

    cursor = 0.0
    from app.services.shot_sync_engine import detect_native_speech_window

    for idx, item in enumerate(shots):
        raw_vid_dur = await asyncio.to_thread(_probe_stream_duration, item.clip_path, "v:0")
        if raw_vid_dur <= 0:
            raw_vid_dur = 4.0

        # 探测片段是否包含原生音轨及人声开口窗口（用于字幕精准对齐）
        native_win = (
            await asyncio.to_thread(detect_native_speech_window, item.clip_path)
            if (pure_native_audio_only or item.use_native_omni_dialogue)
            else {"speech_detected": False}
        )
        has_native_stream = await asyncio.to_thread(_probe_stream_duration, item.clip_path, "a:0") > 0.05
        if pure_native_audio_only:
            # 纯 Flow Omni 原生音画模式：始终保留原片声音，绝不切去外挂 TTS！
            use_actual_native = has_native_stream
        else:
            use_actual_native = bool(
                item.use_native_omni_dialogue and (native_win.get("speech_detected") or has_native_stream)
            )

        has_ext_dialogue = bool(
            not pure_native_audio_only
            and item.dialogue_audio_path
            and item.dialogue_audio_path.exists()
            and not use_actual_native
        )
        aud_dur = 0.0
        if has_ext_dialogue and item.dialogue_audio_path:
            aud_dur = await asyncio.to_thread(probe_media_duration, item.dialogue_audio_path)

        # 若本镜对白比视频略长，平滑延长/定格末帧保证绝不吞字
        target_dur = max(raw_vid_dur, aud_dur + 0.25) if has_ext_dialogue else raw_vid_dur
        pad_tail = max(0.0, target_dur - raw_vid_dur)

        # Step A: 仅导出纯视频流（-an, 统一 25fps），随后精确读取其真实帧时长 exact_dur
        vf_parts = [
            f"scale={width}:{height}:force_original_aspect_ratio=increase",
            f"crop={width}:{height}",
            "setsar=1",
            "fps=25",
        ]
        if pad_tail > 0.05:
            vf_parts.append(f"tpad=stop_mode=clone:stop_duration={pad_tail:.2f}")
        vf_parts.append("format=yuv420p")
        vf_str = ",".join(vf_parts)

        vid_clip = work_dir / f"vid_{idx:02d}.mp4"
        cmd_vid = [
            "ffmpeg", "-y",
            "-i", str(item.clip_path),
            "-vf", vf_str,
            "-an",
            "-t", f"{target_dur:.3f}",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "22",
            str(vid_clip),
        ]
        res_v = await asyncio.to_thread(subprocess.run, cmd_vid, capture_output=True, text=True)
        if res_v.returncode != 0:
            raise RuntimeError(f"剧情镜头 {item.shot_index} 视频规范化失败: {res_v.stderr[-400:]}")

        exact_dur = await asyncio.to_thread(_probe_stream_duration, vid_clip, "v:0")
        if exact_dur <= 0:
            exact_dur = target_dur

        # Step B: 按 exact_dur 采样级精确对齐本镜对白 PCM WAV（原生人声直接进主语音轨以触发 BGM 闪避！）
        shot_voice_wav = work_dir / f"voice_{idx:02d}.wav"
        if use_actual_native:
            res_nv = await asyncio.to_thread(
                subprocess.run,
                [
                    "ffmpeg", "-y", "-i", str(item.clip_path), "-vn",
                    "-af", f"loudnorm=I=-19:TP=-2:LRA=7,aresample=44100,aformat=sample_fmts=s16:channel_layouts=stereo,apad,atrim=0:{exact_dur:.6f}",
                    "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le",
                    str(shot_voice_wav),
                ],
                capture_output=True,
                text=True,
            )
            if res_nv.returncode != 0:
                res_voice = await asyncio.to_thread(
                    subprocess.run,
                    [
                        "ffmpeg", "-y", "-i", str(item.clip_path), "-vn",
                        "-af", f"aresample=44100,aformat=sample_fmts=s16:channel_layouts=stereo,apad,atrim=0:{exact_dur:.6f}",
                        "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le",
                        str(shot_voice_wav),
                    ],
                    capture_output=True,
                    text=True,
                )
            else:
                res_voice = res_nv
        elif has_ext_dialogue and item.dialogue_audio_path:
            cmd_voice = [
                "ffmpeg", "-y",
                "-i", str(item.dialogue_audio_path),
                "-af", f"aresample=44100,aformat=sample_fmts=s16:channel_layouts=stereo,apad,atrim=0:{exact_dur:.6f}",
                "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le",
                str(shot_voice_wav),
            ]
            res_voice = await asyncio.to_thread(subprocess.run, cmd_voice, capture_output=True, text=True)
        else:
            cmd_voice = [
                "ffmpeg", "-y",
                "-f", "lavfi", "-t", f"{exact_dur:.6f}",
                "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
                "-c:a", "pcm_s16le",
                str(shot_voice_wav),
            ]
            res_voice = await asyncio.to_thread(subprocess.run, cmd_voice, capture_output=True, text=True)
        if res_voice.returncode != 0:
            raise RuntimeError(f"剧情镜头 {item.shot_index} 对白音轨对齐失败: {res_voice.stderr[-300:]}")

        # Step C: 按 exact_dur 生成环境音效轨
        # 铁律：凡已启用原生人声（use_actual_native）或已启用外挂 TTS 对白（has_ext_dialogue）的镜头，
        # 严禁再把原视频音轨以 volume=0.32 二次混入 sfx 轨（彻底根治任务 #27 “双声道乱套/背景乱说话” Bug）！
        shot_sfx_wav = work_dir / f"sfx_{idx:02d}.wav"
        if pure_native_audio_only or use_actual_native or has_ext_dialogue:
            await asyncio.to_thread(
                subprocess.run,
                [
                    "ffmpeg", "-y", "-f", "lavfi", "-t", f"{exact_dur:.6f}",
                    "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
                    "-c:a", "pcm_s16le", str(shot_sfx_wav),
                ],
                capture_output=True,
                text=True,
            )
        else:
            cmd_sfx = [
                "ffmpeg", "-y",
                "-i", str(item.clip_path),
                "-vn",
                "-af", f"aresample=44100,aformat=sample_fmts=s16:channel_layouts=stereo,volume=0.32,apad,atrim=0:{exact_dur:.6f}",
                "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le",
                str(shot_sfx_wav),
            ]
            res_sfx = await asyncio.to_thread(subprocess.run, cmd_sfx, capture_output=True, text=True)
            if res_sfx.returncode != 0 or not shot_sfx_wav.exists():
                await asyncio.to_thread(
                    subprocess.run,
                    [
                        "ffmpeg", "-y", "-f", "lavfi", "-t", f"{exact_dur:.6f}",
                        "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
                        "-c:a", "pcm_s16le", str(shot_sfx_wav),
                    ],
                    capture_output=True,
                    text=True,
                )

        video_only_clips.append(vid_clip)
        voice_track_wavs.append(shot_voice_wav)
        sfx_track_wavs.append(shot_sfx_wav)
        mood_segments.append((item.bgm_mood or "warm_daily", exact_dur))
        shot_starts.append(cursor)

        # 收集本镜角色分色字幕事件（原生音频镜按 VAD 实测人声区间对齐，确保字幕出现时间与角色实际开口同步！）
        non_empty_lines = [ln for ln in item.subtitle_lines if (ln.get("text") or "").strip()]
        nat_st = float(native_win.get("speech_start_sec") or 0.2) if use_actual_native else 0.0
        nat_ed = float(native_win.get("speech_end_sec") or max(0.5, exact_dur - 0.2)) if use_actual_native else exact_dur
        if use_actual_native and (nat_ed - nat_st) < 0.8:
            nat_st = 0.2
            nat_ed = max(0.8, exact_dur - 0.2)
        n_lines = max(1, len(non_empty_lines))
        for l_idx, line in enumerate(non_empty_lines):
            txt = (line.get("text") or "").strip()
            speaker = (line.get("speaker") or "旁白").strip()
            style_key = f"Spk_{abs(hash(speaker)) % 9999}"
            speaker_styles[style_key] = line.get("color") or "#FFE500"
            if use_actual_native:
                seg_span = (nat_ed - nat_st) / n_lines
                st = cursor + nat_st + l_idx * seg_span
                ed = min(cursor + exact_dur, cursor + nat_st + (l_idx + 1) * seg_span)
            else:
                st = cursor + float(line.get("start_offset", 0.0))
                ed = min(cursor + exact_dur, cursor + float(line.get("end_offset", exact_dur)))
            if ed <= st:
                ed = cursor + exact_dur
            prefix = f"【{speaker}】" if speaker not in ("旁白", "画外音", "") else ""
            ass_events.append((st, ed, style_key, speaker, f"{prefix}{txt}"))

        if item.overlay_badge_text.strip():
            ass_events.append((cursor + 0.1, cursor + exact_dur - 0.1, "BadgeTop", "Badge", item.overlay_badge_text.strip()))

        cursor += exact_dur

    # 2) 分别拼接纯视频母带 & 纯 PCM 对白/音效母带（0 累积误差！）
    concat_v = work_dir / "concat_video.txt"
    concat_v.write_text("".join(f"file '{p.resolve().as_posix()}'\n" for p in video_only_clips), encoding="utf-8")
    master_video = work_dir / "master_video.mp4"
    res = await asyncio.to_thread(
        subprocess.run,
        ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_v), "-c:v", "copy", str(master_video)],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        raise RuntimeError(f"拼接剧情视频母带失败: {res.stderr[-400:]}")

    concat_voice = work_dir / "concat_voice.txt"
    concat_voice.write_text("".join(f"file '{p.resolve().as_posix()}'\n" for p in voice_track_wavs), encoding="utf-8")
    master_voice = work_dir / "master_voice.wav"
    res_mv = await asyncio.to_thread(
        subprocess.run,
        ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_voice), "-c:a", "pcm_s16le", str(master_voice)],
        capture_output=True,
        text=True,
    )
    if res_mv.returncode != 0:
        raise RuntimeError(f"拼接对白母带失败: {res_mv.stderr[-300:]}")

    concat_sfx = work_dir / "concat_sfx.txt"
    concat_sfx.write_text("".join(f"file '{p.resolve().as_posix()}'\n" for p in sfx_track_wavs), encoding="utf-8")
    master_sfx = work_dir / "master_sfx.wav"
    await asyncio.to_thread(
        subprocess.run,
        ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_sfx), "-c:a", "pcm_s16le", str(master_sfx)],
        capture_output=True,
        text=True,
    )

    # 3) 构建按幕情绪自动切歌 BGM 音轨（精确匹配每段 exact_dur）
    bgm_master = work_dir / "master_bgm.wav"
    has_bgm = False
    if bgm_mode != "none" and bgm_by_mood:
        grouped: list[tuple[str, float]] = []
        for mood, dur in mood_segments:
            if bgm_mode == "single_track" and grouped:
                grouped[0] = (grouped[0][0], grouped[0][1] + dur)
            elif grouped and grouped[-1][0] == mood:
                grouped[-1] = (mood, grouped[-1][1] + dur)
            else:
                grouped.append((mood, dur))

        seg_wavs: list[Path] = []
        fallback_bgm = next(iter(bgm_by_mood.values()), None)
        for s_idx, (mood, seg_dur) in enumerate(grouped):
            src_bgm = bgm_by_mood.get(mood) or fallback_bgm
            if not src_bgm or not src_bgm.exists():
                continue
            seg_out = work_dir / f"bgm_seg_{s_idx:02d}.wav"
            fade_in = 0.6 if s_idx > 0 else 0.4
            fade_out = 0.8 if s_idx < len(grouped) - 1 else 1.5
            fade_out_st = max(0.0, seg_dur - fade_out)
            cmd_seg = [
                "ffmpeg", "-y",
                "-stream_loop", "-1", "-i", str(src_bgm),
                "-af", f"aresample=44100,aformat=sample_fmts=s16:channel_layouts=stereo,atrim=0:{seg_dur:.6f},afade=t=in:st=0:d={fade_in:.2f},afade=t=out:st={fade_out_st:.2f}:d={fade_out:.2f}",
                "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le",
                str(seg_out),
            ]
            r_seg = await asyncio.to_thread(subprocess.run, cmd_seg, capture_output=True, text=True)
            if r_seg.returncode == 0 and seg_out.exists():
                seg_wavs.append(seg_out)

        if seg_wavs:
            bgm_list = work_dir / "bgm_list.txt"
            bgm_list.write_text("".join(f"file '{p.resolve().as_posix()}'\n" for p in seg_wavs), encoding="utf-8")
            r_bgm = await asyncio.to_thread(
                subprocess.run,
                ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(bgm_list), "-c:a", "pcm_s16le", str(bgm_master)],
                capture_output=True,
                text=True,
            )
            has_bgm = r_bgm.returncode == 0 and bgm_master.exists()

    # 4) 生成角色分色 ASS 字幕 + 卖点盖章贴纸
    caps = check_ffmpeg_capabilities()
    use_ass = enable_subtitles and bool(ass_events) and caps.get("ass_filter", False)
    ass_path = work_dir / "drama_subtitles.ass"
    if use_ass:
        font_size = max(28, int(width * 0.052))
        badge_size = max(32, int(width * 0.062))
        margin_v = int(height * 0.22) if height > width else int(height * 0.10)
        margin_r = int(width * 0.14) if height > width else int(width * 0.06)
        margin_l = int(width * 0.06)
        top_margin_v = int(height * 0.10)

        style_lines = [
            f"Style: BadgeTop,PingFang SC,{badge_size},&H00FFFFFF,&H000000FF,&H001818DC,&H80000000,-1,0,0,0,100,100,2,0,3,6,2,8,{margin_l},{margin_l},{top_margin_v},1"
        ]
        for st_name, hex_c in speaker_styles.items():
            ass_c = _hex_to_ass_bgr(hex_c)
            style_lines.append(
                f"Style: {st_name},PingFang SC,{font_size},{ass_c},&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,1,0,1,3,1,2,{margin_l},{margin_r},{margin_v},1"
            )

        header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 1
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
{chr(10).join(style_lines)}

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
        ev_lines = [header]
        for st, ed, style_key, spk, txt in ass_events:
            clean = txt.replace("\n", "\\N")
            ev_lines.append(
                f"Dialogue: 0,{_fmt_ass_ts(st)},{_fmt_ass_ts(ed)},{style_key},{spk},0,0,0,,{clean}\n"
            )
        ass_path.write_text("".join(ev_lines), encoding="utf-8")

    # 4.5) 叠加 Mixkit / 内置免费商用剪辑音效（转场 Whoosh / 卖点 Ding / 促单 Pop），精准卡在镜间切点，绝不干扰 Omni 原生人声
    commercial_sfx_master = work_dir / "master_commercial_sfx.wav"
    has_commercial_sfx = False
    if sfx_by_tag and sfx_preset and sfx_preset != "none":
        from app.services.ffmpeg_service import _build_ecom_sfx_track

        has_commercial_sfx = await _build_ecom_sfx_track(
            shot_starts=shot_starts,
            total_dur=max(0.5, cursor),
            sfx_by_tag=sfx_by_tag,
            sfx_preset=sfx_preset,
            output_wav=commercial_sfx_master,
        )

    # 5) 单次终混封装：纯视频母带 + 对白(1.0) + 原生环境音(0.32) + Mixkit免费商用SFX + 动态-24dB闪避BGM + 角色分色字幕
    # 注意：FFmpeg 5.x 的单趟 loudnorm 在全静音输入（<3s EBU R128 窗）上会触发除零放大成 -0.5dB 满幅直流噪声，故先探测是否含有效音频能量
    def _has_non_silent_signal(p: Path | None) -> bool:
        if not p or not p.exists() or p.stat().st_size < 128:
            return False
        rv = subprocess.run(
            ["ffmpeg", "-i", str(p), "-af", "volumedetect", "-f", "null", "-"],
            capture_output=True,
            text=True,
        )
        m_v = re.search(r"max_volume:\s*([-\d.]+)\s*dB", rv.stderr or "")
        if not m_v:
            return False
        try:
            return float(m_v.group(1)) > -65.0
        except ValueError:
            return False

    output_path.parent.mkdir(parents=True, exist_ok=True)
    if pure_native_audio_only:
        has_sig = await asyncio.to_thread(_has_non_silent_signal, master_voice)
        norm_chain = "loudnorm=I=-16:TP=-1.5:LRA=11,alimiter=limit=0.95" if has_sig else "acopy"
        # 全程纯 Flow Omni 1.2 Flash 原生音画直出：直接单轨响度归一化，严禁 amix 叠加额外任何音频轨！
        cmd_final = [
            "ffmpeg", "-y",
            "-i", str(master_video),   # 0:v
            "-i", str(master_voice),   # 1:a (纯 Flow Omni 原生音轨)
        ]
        if use_ass:
            escaped = ass_path.resolve().as_posix().replace(":", "\\:")
            cmd_final.extend(["-vf", f"ass='{escaped}'", "-c:v", "libx264", "-preset", "veryfast", "-crf", "21"])
        else:
            cmd_final.extend(["-c:v", "copy"])
        cmd_final.extend([
            "-filter_complex", f"[1:a]{norm_chain}[aout]",
            "-map", "0:v", "-map", "[aout]",
            "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "128k",
            "-movflags", "+faststart", str(output_path),
        ])
    else:
        any_sig = (
            await asyncio.to_thread(_has_non_silent_signal, master_voice)
            or await asyncio.to_thread(_has_non_silent_signal, master_sfx)
            or (has_bgm and await asyncio.to_thread(_has_non_silent_signal, bgm_master))
            or (has_commercial_sfx and await asyncio.to_thread(_has_non_silent_signal, commercial_sfx_master))
        )
        norm_tail = ",loudnorm=I=-16:TP=-1.5:LRA=11,alimiter=limit=0.95" if any_sig else ""
        cmd_final = [
            "ffmpeg", "-y",
            "-i", str(master_video),   # 0:v
            "-i", str(master_voice),   # 1:a (主对白)
            "-i", str(master_sfx),     # 2:a (原生环境音效，若启用对白轨已静音防串音)
        ]
        next_in = 3
        bgm_idx: int | None = None
        csfx_idx: int | None = None
        if has_bgm:
            cmd_final.extend(["-i", str(bgm_master)])
            bgm_idx = next_in
            next_in += 1
        if has_commercial_sfx:
            cmd_final.extend(["-i", str(commercial_sfx_master)])
            csfx_idx = next_in
            next_in += 1

        if use_ass:
            escaped = ass_path.resolve().as_posix().replace(":", "\\:")
            cmd_final.extend(["-vf", f"ass='{escaped}'", "-c:v", "libx264", "-preset", "veryfast", "-crf", "21"])
        else:
            cmd_final.extend(["-c:v", "copy"])

        fc_parts: list[str] = []
        mix_inputs: list[str] = ["[v_main]", "[2:a]"]
        if has_bgm and bgm_idx is not None:
            from app.services.media_qc_service import compute_relative_bgm_gain_db

            # 动态相对响度混音：按实测人声与 BGM 的 LUFS 差值自动定标，配合 sidechaincompress 闪避确保人声下方 -24 dB 清晰不抢词
            dyn_bgm_db, _ = await asyncio.to_thread(
                compute_relative_bgm_gain_db,
                master_voice,
                bgm_master,
                -18.0,
                -12.0,
            )
            fc_parts.append("[1:a]asplit=2[v_main][v_sc]")
            fc_parts.append(f"[{bgm_idx}:a]volume={dyn_bgm_db}dB[bg]")
            fc_parts.append("[bg][v_sc]sidechaincompress=threshold=0.02:ratio=6:attack=30:release=420[bg_ducked]")
            mix_inputs.append("[bg_ducked]")
        else:
            fc_parts.append("[1:a]acopy[v_main]")

        if has_commercial_sfx and csfx_idx is not None:
            fc_parts.append(f"[{csfx_idx}:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo[csfx]")
            mix_inputs.append("[csfx]")

        fc_parts.append(
            f"{''.join(mix_inputs)}amix=inputs={len(mix_inputs)}:duration=first:normalize=0:dropout_transition=0"
            f"{norm_tail}[aout]"
        )
        cmd_final.extend([
            "-filter_complex", ";".join(fc_parts),
            "-map", "0:v", "-map", "[aout]",
            "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "128k",
            "-movflags", "+faststart", str(output_path),
        ])
    res = await asyncio.to_thread(subprocess.run, cmd_final, capture_output=True, text=True)
    if res.returncode != 0:
        logger.warning("三轨闪避+字幕总装降级为简洁混音模式: %s", res.stderr[-300:])
        fb_cmd = [
            "ffmpeg", "-y",
            "-i", str(master_video),
            "-i", str(master_voice),
            "-i", str(master_sfx),
        ]
        if has_bgm:
            fb_cmd.extend([
                "-i", str(bgm_master),
                "-filter_complex", "[3:a]volume=0.22[bg];[1:a][2:a][bg]amix=inputs=3:duration=first:normalize=0[aout]",
                "-map", "0:v", "-map", "[aout]",
            ])
        else:
            fb_cmd.extend([
                "-filter_complex", "[1:a][2:a]amix=inputs=2:duration=first:normalize=0[aout]",
                "-map", "0:v", "-map", "[aout]",
            ])
        fb_cmd.extend(["-c:v", "copy", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(output_path)])
        res2 = await asyncio.to_thread(subprocess.run, fb_cmd, capture_output=True, text=True)
        if res2.returncode != 0:
            raise RuntimeError(f"剧情成片最终输出失败: {res2.stderr[-400:]}")

    final_dur = await asyncio.to_thread(probe_media_duration, output_path)
    return round(final_dur if final_dur > 0 else cursor, 2)
