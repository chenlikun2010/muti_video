"""
音画零漂移四步同步引擎（对应四条音画对齐铁律 + 方案A原声VAD智能口型对齐 + 方案B原生人声0ms模式）：
1. 先确定声音：裁切 TTS 前后冗余静音，ffprobe 实测净时长，显式标记说话人、开场停顿(lead_pause_sec)与句尾留白(tail_pause_sec)；
2. 按声音安排镜头：由 `lead_pause + audio_dur + tail_pause` 反推目标镜长，请求视频时长严格覆盖完整台词；
3. 逐镜对齐再拼全片：
   - 方案 A（auto_lip_align，默认）：在丢弃原声前先探测视频原生人声频段(300~3400Hz)真实开口窗口 `[native_start, native_end]`，
     自动裁掉开头闭嘴死帧 + 在自然无感区间 `[0.85x, 1.18x]` 内微调画面语速(`setpts`)，使“张嘴即出声、闭嘴即收音”精准对齐固定声线 TTS；
   - 方案 B（native_audio）：若视频自带原生人声（如 Gemini Omni Flash 1.2），直接保留视频原声并做响度规范化，实现 0ms 像素级对口型（遇到无声视频自动平滑回退到方案 A）；
   - 方案 C/手动（tts_fixed）：100% 尊重用户手动滑块设定的 `video_trim_start_sec / lead_pause_sec / tail_pause_sec`；
4. 局部返工支持：支持单镜时间剪辑微调（¥0）、单镜口型同步重对齐、单镜动作重生成，且其余合格镜头 100% 复用。
"""

from __future__ import annotations

import array
import math
import os
import subprocess
from pathlib import Path
from typing import Any


def _run_ffmpeg(cmd: list[str], err_prefix: str = "FFmpeg 执行失败") -> None:
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"{err_prefix}: {res.stderr[-400:]}")


def probe_stream_duration(file_path: Path, stream: str | None = None) -> float:
    cmd = ["ffprobe", "-v", "error"]
    if stream:
        cmd += ["-select_streams", stream, "-show_entries", "stream=duration"]
    else:
        cmd += ["-show_entries", "format=duration"]
    cmd += ["-of", "default=nw=1:nk=1", str(file_path)]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode == 0 and res.stdout.strip():
        for line in res.stdout.strip().splitlines():
            try:
                val = float(line)
                if val > 0:
                    return val
            except ValueError:
                continue
    if stream is not None:
        return probe_stream_duration(file_path, None)
    return 0.0


def has_audio_stream(file_path: Path) -> bool:
    cmd = [
        "ffprobe", "-v", "error",
        "-select_streams", "a:0",
        "-show_entries", "stream=codec_type",
        "-of", "default=nw=1:nk=1",
        str(file_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    return res.returncode == 0 and "audio" in (res.stdout or "")


def detect_native_speech_window(video_path: Path, frame_ms: int = 50) -> dict[str, Any]:
    """
    方案 A 核心探测器：对原始生成视频自带音轨提取 300~3400Hz 人声频段能量包络（50ms 分辨率），
    自适应抗雨声/环境底噪，精准定位人物真正张嘴开口的 [speech_start_sec, speech_end_sec]。
    """
    empty: dict[str, Any] = {
        "has_native_audio": False,
        "speech_detected": False,
        "speech_start_sec": None,
        "speech_end_sec": None,
        "speech_duration_sec": 0.0,
        "peak_rms": 0.0,
        "noise_floor_rms": 0.0,
    }
    if not video_path.exists() or not has_audio_stream(video_path):
        return empty

    sample_rate = 8000
    proc = subprocess.run(
        [
            "ffmpeg", "-v", "error", "-i", str(video_path),
            "-vn", "-af", "highpass=f=300,lowpass=f=3400",
            "-ac", "1", "-ar", str(sample_rate), "-f", "s16le", "-",
        ],
        capture_output=True,
    )
    if proc.returncode != 0 or len(proc.stdout) < 400:
        return {**empty, "has_native_audio": True}

    raw = proc.stdout[: (len(proc.stdout) // 2) * 2]
    samples = array.array("h")
    samples.frombytes(raw)
    step = max(80, int(sample_rate * frame_ms / 1000))
    rms_frames: list[float] = []
    for i in range(0, len(samples), step):
        chunk = samples[i : i + step]
        if len(chunk) < step // 2:
            break
        rms = math.sqrt(sum(int(x) * int(x) for x in chunk) / len(chunk))
        rms_frames.append(rms)

    if not rms_frames:
        return {**empty, "has_native_audio": True}

    sorted_rms = sorted(rms_frames)
    # 5% 分位作为环境底噪估计（既抗雨声底噪，又避免说话占比 >80% 的紧凑口播镜把人声误算成底噪）
    noise_floor = sorted_rms[max(0, int(len(sorted_rms) * 0.05))]
    median_rms = sorted_rms[len(sorted_rms) // 2]
    peak_rms = sorted_rms[-1]

    # 连续高能量人声镜（例如 4 秒带货口播从头讲到尾，中位 RMS >= 900 且显著非静音）同样视为有效人声
    is_continuous_speech = median_rms >= 900.0 and peak_rms >= 900.0

    # 需显著高于底噪且具备有效语音能量（避免纯环境噪声误判）
    if not is_continuous_speech and (peak_rms < 450.0 or peak_rms < noise_floor * 1.6):
        return {
            **empty,
            "has_native_audio": True,
            "peak_rms": round(peak_rms, 1),
            "noise_floor_rms": round(noise_floor, 1),
        }

    if is_continuous_speech and noise_floor * 2.1 > peak_rms * 0.65:
        thresh = max(peak_rms * 0.30, 350.0)
    else:
        thresh = max(noise_floor * 2.1, peak_rms * 0.28, 350.0)
    active_flags = [r >= thresh for r in rms_frames]

    # 过滤掉孤立 <100ms (2帧) 的突发杂音脉冲
    min_run = max(2, int(100 / frame_ms))
    valid_indices: list[int] = []
    run_start: int | None = None
    for idx, flag in enumerate(active_flags):
        if flag and run_start is None:
            run_start = idx
        elif not flag and run_start is not None:
            if idx - run_start >= min_run:
                valid_indices.extend(range(run_start, idx))
            run_start = None
    if run_start is not None and len(active_flags) - run_start >= min_run:
        valid_indices.extend(range(run_start, len(active_flags)))

    if not valid_indices:
        return {
            **empty,
            "has_native_audio": True,
            "peak_rms": round(peak_rms, 1),
            "noise_floor_rms": round(noise_floor, 1),
        }

    frame_sec = frame_ms / 1000.0
    s_start = round(valid_indices[0] * frame_sec, 3)
    s_end = round((valid_indices[-1] + 1) * frame_sec, 3)
    s_dur = round(max(0.0, s_end - s_start), 3)
    if s_dur < 0.35:
        return {
            **empty,
            "has_native_audio": True,
            "peak_rms": round(peak_rms, 1),
            "noise_floor_rms": round(noise_floor, 1),
        }

    return {
        "has_native_audio": True,
        "speech_detected": True,
        "speech_start_sec": s_start,
        "speech_end_sec": s_end,
        "speech_duration_sec": s_dur,
        "peak_rms": round(peak_rms, 1),
        "noise_floor_rms": round(noise_floor, 1),
    }


def compute_lip_sync_warp_plan(
    raw_vid_dur: float,
    audio_dur: float,
    lead_pause_sec: float,
    tail_pause_sec: float,
    native_window: dict[str, Any] | None,
    manual_trim_start_sec: float = 0.0,
    auto_lip_align: bool = True,
) -> dict[str, Any]:
    """
    方案 A 数学对齐器：
    已知视频中人物真实张嘴区间 [native_start, native_end] 与目标 TTS 净时长 audio_dur：
    1) 计算自然无感变速系数 pts_multiplier = clamp(audio_dur / native_dur, 0.85, 1.18)，让张嘴时长与配音净时长严密贴合；
    2) 计算精准裁头点 trim_start = max(0, native_start - lead_pause / pts_multiplier)，
       使得经过 `-ss trim_start` 与 `setpts=pts_multiplier*PTS` 变换后，人物恰好在 `lead_pause_sec` 处张嘴、在 `lead_pause_sec + audio_dur` 处闭嘴！
    """
    default_plan = {
        "applied": False,
        "trim_start_sec": max(0.0, round(float(manual_trim_start_sec), 3)),
        "effective_lead_pause_sec": round(max(0.0, float(lead_pause_sec)), 2),
        "pts_multiplier": 1.0,
        "native_speech_start_sec": native_window.get("speech_start_sec") if native_window else None,
        "native_speech_end_sec": native_window.get("speech_end_sec") if native_window else None,
    }
    if (
        not auto_lip_align
        or manual_trim_start_sec > 0.01
        or audio_dur <= 0.3
        or not native_window
        or not native_window.get("speech_detected")
    ):
        return default_plan

    n_start = float(native_window["speech_start_sec"])
    n_end = float(native_window["speech_end_sec"])
    n_dur = max(0.35, n_end - n_start)

    # 自然无感变速区间 [0.85, 1.18]（>1 略放慢画面以匹配较长配音，<1 略加快画面以匹配较短配音）
    pts_mult = round(max(0.85, min(1.18, audio_dur / n_dur)), 4)

    desired_lead = max(0.10, float(lead_pause_sec))
    raw_lead_needed = desired_lead / pts_mult

    if n_start >= raw_lead_needed:
        trim_start = n_start - raw_lead_needed
        # 安全保护：至少保留 1.2s 原视频，避免极端短片被裁空
        max_trim = max(0.0, raw_vid_dur - 1.2)
        trim_start = min(trim_start, max_trim)
        effective_lead = round(max(0.05, (n_start - trim_start) * pts_mult), 2)
    else:
        # 人物开口比预设停顿更早（例如 0.15s 就开口）-> 提前让配音跟上开口，绝不干等！
        trim_start = 0.0
        effective_lead = round(max(0.05, n_start * pts_mult), 2)

    return {
        "applied": True,
        "trim_start_sec": round(trim_start, 3),
        "effective_lead_pause_sec": effective_lead,
        "pts_multiplier": pts_mult,
        "native_speech_start_sec": round(n_start, 3),
        "native_speech_end_sec": round(n_end, 3),
    }


def trim_audio_dead_silence(src_wav: Path, dst_wav: Path) -> float:
    """
    裁切 TTS 音频开头与结尾的冗余死寂静音（保留 40ms 柔和护边），
    消除“开口延迟 0.5 秒导致声音慢半拍”的隐形错位，返回裁切后实测真实时长（秒）。
    """
    dst_wav.parent.mkdir(parents=True, exist_ok=True)
    raw_dur = probe_stream_duration(src_wav)
    if raw_dur <= 0.35:
        _run_ffmpeg(
            ["ffmpeg", "-v", "error", "-y", "-i", str(src_wav), "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le", str(dst_wav)],
            "规范化短音频失败",
        )
        return round(probe_stream_duration(dst_wav) or raw_dur, 3)

    af = (
        "silenceremove=start_periods=1:start_duration=0.02:start_threshold=-42dB,"
        "areverse,"
        "silenceremove=start_periods=1:start_duration=0.02:start_threshold=-42dB,"
        "areverse,"
        "adelay=40|40,apad=pad_dur=0.04,"
        "aresample=44100,aformat=sample_fmts=s16:channel_layouts=stereo"
    )
    res = subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", str(src_wav), "-af", af, "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le", str(dst_wav)],
        capture_output=True,
        text=True,
    )
    trimmed_dur = probe_stream_duration(dst_wav) if (res.returncode == 0 and dst_wav.exists()) else 0.0

    if trimmed_dur < 0.30:
        _run_ffmpeg(
            ["ffmpeg", "-v", "error", "-y", "-i", str(src_wav), "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le", str(dst_wav)],
            "回退规范化音频失败",
        )
        trimmed_dur = probe_stream_duration(dst_wav) or raw_dur

    return round(trimmed_dur, 3)


def compute_audio_first_timing(
    audio_duration_sec: float,
    lead_pause_sec: float = 0.35,
    tail_pause_sec: float = 0.55,
) -> dict[str, Any]:
    """
    规则 1 & 2 核心计算器：根据实测台词净时长反推镜头精确时长与向视频模型请求的时长档位。
    - target_clip_duration_sec = lead_pause_sec + audio_duration_sec + tail_pause_sec
    - request_video_duration_sec 严格 >= target_clip_duration_sec（夹在模型合法区间 [4, 10] 秒内）
    """
    aud = round(max(0.0, float(audio_duration_sec)), 2)
    lead = round(max(0.05, min(2.0, float(lead_pause_sec))), 2)
    tail = round(max(0.15, min(2.5, float(tail_pause_sec))), 2)
    if aud <= 0.0:
        target = 3.0
    else:
        target = round(lead + aud + tail, 2)
    req_sec = max(4, min(10, int(math.ceil(target))))
    return {
        "lead_pause_sec": lead,
        "audio_duration_sec": aud,
        "tail_pause_sec": tail,
        "target_clip_duration_sec": target,
        "request_video_duration_sec": req_sec,
    }


def align_single_shot(
    raw_video_path: Path,
    audio_path: Path | None,
    shot_work_dir: Path,
    shot_index: int,
    width: int,
    height: int,
    lead_pause_sec: float = 0.35,
    tail_pause_sec: float = 0.55,
    video_trim_start_sec: float = 0.0,
    fps: int = 25,
    audio_sync_mode: str = "native_audio",
) -> dict[str, Any]:
    """
    规则 3 + 方案 A/B 升级：单镜独立校正对齐（视频精剪/微变速/补帧 + 逐句 loudnorm I=-19 + 采样级 PCM 锁定）：
    - `auto_lip_align`（方案 A，默认）：自动探测原声真实开口窗口 -> 自动裁掉多余闭嘴开头 + 无感微变速贴合固定声线 TTS；
    - `native_audio`（方案 B）：若视频含原生人声（如 Gemini Omni Flash），直接保留原生音画 0ms 锁定（无声视频自动平滑回退方案 A）；
    - `tts_fixed`：按手动参数精确剪辑。
    """
    shot_work_dir.mkdir(parents=True, exist_ok=True)
    raw_vid_dur = probe_stream_duration(raw_video_path, "v:0")
    if raw_vid_dur <= 0:
        raw_vid_dur = 4.0

    has_tts_audio = bool(audio_path and audio_path.exists())
    tts_dur = probe_stream_duration(audio_path) if has_tts_audio and audio_path else 0.0
    native_win = detect_native_speech_window(raw_video_path)

    mode = (audio_sync_mode or "auto_lip_align").strip().lower()
    if mode not in ("auto_lip_align", "native_audio", "tts_fixed"):
        mode = "auto_lip_align"

    lead = max(0.0, float(lead_pause_sec))
    tail = max(0.15, float(tail_pause_sec))
    manual_trim = max(0.0, float(video_trim_start_sec))
    if manual_trim >= max(0.0, raw_vid_dur - 0.5):
        manual_trim = 0.0

    norm_vid = shot_work_dir / f"norm_vid_{shot_index:02d}.mp4"
    norm_aud = shot_work_dir / f"norm_aud_{shot_index:02d}.wav"

    # =========================================================================
    # 方案 B：原生人声 0ms 对口型模式（要求原视频真实含有效人声，否则自动平滑回退至 TTS）
    # =========================================================================
    if mode == "native_audio" and native_win.get("has_native_audio") and native_win.get("speech_detected"):
        n_start = float(native_win["speech_start_sec"])
        n_end = float(native_win["speech_end_sec"])
        # 裁掉过长死寂开头（保留约 lead_pause 的自然引入）与过长发呆尾段（保留 tail_pause）
        cut_start = manual_trim if manual_trim > 0.01 else max(0.0, round(n_start - max(0.25, lead), 3))
        cut_end = min(raw_vid_dur, round(n_end + max(0.35, tail), 3))
        clip_span = round(max(1.2, cut_end - cut_start), 3)

        vf_parts = [
            f"scale={width}:{height}:force_original_aspect_ratio=increase",
            f"crop={width}:{height}",
            "setsar=1",
            f"fps={fps}",
            "format=yuv420p",
        ]
        cmd_v = ["ffmpeg", "-v", "error", "-y"]
        if cut_start > 0.01:
            cmd_v += ["-ss", f"{cut_start:.3f}"]
        cmd_v += [
            "-i", str(raw_video_path),
            "-vf", ",".join(vf_parts),
            "-an",
            "-t", f"{clip_span:.3f}",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            str(norm_vid),
        ]
        _run_ffmpeg(cmd_v, f"第 {shot_index} 镜原生模式视频规范化失败")

        exact_vid_dur = probe_stream_duration(norm_vid, "v:0") or clip_span
        cmd_a = ["ffmpeg", "-v", "error", "-y"]
        if cut_start > 0.01:
            cmd_a += ["-ss", f"{cut_start:.3f}"]
        af_native = (
            f"loudnorm=I=-19:TP=-2:LRA=7,aresample=44100,aformat=sample_fmts=s16:channel_layouts=stereo,"
            f"apad,atrim=0:{exact_vid_dur:.6f}"
        )
        res_a = subprocess.run(
            cmd_a + ["-i", str(raw_video_path), "-vn", "-af", af_native, "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le", str(norm_aud)],
            capture_output=True,
            text=True,
        )
        if res_a.returncode != 0:
            af_fb = f"aresample=44100,aformat=sample_fmts=s16:channel_layouts=stereo,apad,atrim=0:{exact_vid_dur:.6f}"
            _run_ffmpeg(
                cmd_a + ["-i", str(raw_video_path), "-vn", "-af", af_fb, "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le", str(norm_aud)],
                f"第 {shot_index} 镜原生人声提取失败",
            )

        aligned_preview = shot_work_dir / f"aligned_seg_{shot_index:02d}.mp4"
        _run_ffmpeg(
            [
                "ffmpeg", "-v", "error", "-y",
                "-i", str(norm_vid), "-i", str(norm_aud),
                "-c:v", "copy", "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "192k",
                "-shortest", "-movflags", "+faststart",
                str(aligned_preview),
            ],
            f"第 {shot_index} 镜原生预览封装失败",
        )
        pv_dur = probe_stream_duration(aligned_preview, "v:0")
        pa_dur = probe_stream_duration(aligned_preview, "a:0")
        shot_drift = round(abs(pv_dur - pa_dur), 4)
        eff_lead = round(max(0.0, n_start - cut_start), 2)
        eff_speech = round(max(0.0, n_end - n_start), 2)
        return {
            "shot_index": shot_index,
            "norm_video_path": str(norm_vid),
            "norm_audio_path": str(norm_aud),
            "aligned_preview_path": str(aligned_preview),
            "audio_path": str(norm_aud),
            "audio_sync_mode": "native_audio",
            "used_native_audio": True,
            "native_speech_start_sec": round(n_start, 3),
            "native_speech_end_sec": round(n_end, 3),
            "auto_trim_start_sec": round(cut_start, 3),
            "video_pts_multiplier": 1.0,
            "lead_pause_sec": eff_lead,
            "tail_pause_sec": round(max(0.0, exact_vid_dur - eff_lead - eff_speech), 2),
            "video_trim_start_sec": round(cut_start, 2),
            "audio_duration_sec": eff_speech,
            "exact_duration_sec": round(exact_vid_dur, 3),
            "shot_av_drift_sec": shot_drift,
            "speech_coverage_ok": True,
            "sync_status": "aligned" if shot_drift < 0.08 else "needs_rework",
        }

    # =========================================================================
    # 方案 A（auto_lip_align）与手动模式（tts_fixed）：TTS 固定声线 + 智能裁头/微变速对齐
    # =========================================================================
    warp = compute_lip_sync_warp_plan(
        raw_vid_dur=raw_vid_dur,
        audio_dur=tts_dur,
        lead_pause_sec=lead,
        tail_pause_sec=tail,
        native_window=native_win,
        manual_trim_start_sec=manual_trim,
        auto_lip_align=(mode in ("auto_lip_align", "native_audio")),
    )
    trim_start = float(warp["trim_start_sec"])
    effective_lead = float(warp["effective_lead_pause_sec"])
    pts_mult = float(warp["pts_multiplier"])

    target_dur = (
        round(effective_lead + tts_dur + tail, 3)
        if has_tts_audio and tts_dur > 0
        else round(max(2.5, (raw_vid_dur - trim_start) * pts_mult), 3)
    )

    avail_vid_after_warp = max(0.1, (raw_vid_dur - trim_start) * pts_mult)
    pad_tail = max(0.0, target_dur - avail_vid_after_warp + 0.12)

    vf_parts: list[str] = []
    if abs(pts_mult - 1.0) > 0.015:
        vf_parts.append(f"setpts={pts_mult:.4f}*PTS")
    vf_parts.extend([
        f"scale={width}:{height}:force_original_aspect_ratio=increase",
        f"crop={width}:{height}",
        "setsar=1",
        f"fps={fps}",
    ])
    if pad_tail > 0.03:
        vf_parts.append(f"tpad=stop_mode=clone:stop_duration={pad_tail:.3f}")
    vf_parts.append("format=yuv420p")

    cmd_v = ["ffmpeg", "-v", "error", "-y"]
    if trim_start > 0.01:
        cmd_v += ["-ss", f"{trim_start:.3f}"]
    cmd_v += [
        "-i", str(raw_video_path),
        "-vf", ",".join(vf_parts),
        "-an",
        "-t", f"{target_dur:.3f}",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        str(norm_vid),
    ]
    _run_ffmpeg(cmd_v, f"第 {shot_index} 镜视频对齐规范化失败")

    exact_vid_dur = probe_stream_duration(norm_vid, "v:0")
    if exact_vid_dur <= 0:
        exact_vid_dur = target_dur

    if has_tts_audio and audio_path:
        delay_ms = int(round(effective_lead * 1000))
        af_ln = (
            f"loudnorm=I=-19:TP=-2:LRA=7,aresample=44100,aformat=sample_fmts=s16:channel_layouts=stereo,"
            f"adelay={delay_ms}|{delay_ms},apad,atrim=0:{exact_vid_dur:.6f}"
        )
        res_a = subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-i", str(audio_path), "-af", af_ln, "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le", str(norm_aud)],
            capture_output=True,
            text=True,
        )
        if res_a.returncode != 0:
            af_fb = (
                f"aresample=44100,aformat=sample_fmts=s16:channel_layouts=stereo,"
                f"adelay={delay_ms}|{delay_ms},apad,atrim=0:{exact_vid_dur:.6f}"
            )
            _run_ffmpeg(
                ["ffmpeg", "-v", "error", "-y", "-i", str(audio_path), "-af", af_fb, "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le", str(norm_aud)],
                f"第 {shot_index} 镜对白音轨对齐失败",
            )
    else:
        _run_ffmpeg(
            [
                "ffmpeg", "-v", "error", "-y",
                "-f", "lavfi", "-t", f"{exact_vid_dur:.6f}",
                "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
                "-c:a", "pcm_s16le", str(norm_aud),
            ],
            f"第 {shot_index} 镜静音占位音轨生成失败",
        )

    aligned_preview = shot_work_dir / f"aligned_seg_{shot_index:02d}.mp4"
    _run_ffmpeg(
        [
            "ffmpeg", "-v", "error", "-y",
            "-i", str(norm_vid),
            "-i", str(norm_aud),
            "-c:v", "copy",
            "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "192k",
            "-shortest",
            "-movflags", "+faststart",
            str(aligned_preview),
        ],
        f"第 {shot_index} 镜独立预览封装失败",
    )

    pv_dur = probe_stream_duration(aligned_preview, "v:0")
    pa_dur = probe_stream_duration(aligned_preview, "a:0")
    shot_drift = round(abs(pv_dur - pa_dur), 4)
    speech_ok = (exact_vid_dur >= effective_lead + tts_dur - 0.05) if has_tts_audio else True
    sync_status = "aligned" if (shot_drift < 0.08 and speech_ok) else "needs_rework"

    return {
        "shot_index": shot_index,
        "norm_video_path": str(norm_vid),
        "norm_audio_path": str(norm_aud),
        "aligned_preview_path": str(aligned_preview),
        "audio_path": str(audio_path) if has_tts_audio and audio_path else None,
        "audio_sync_mode": "auto_lip_align" if warp["applied"] else mode,
        "used_native_audio": False,
        "native_speech_start_sec": warp["native_speech_start_sec"],
        "native_speech_end_sec": warp["native_speech_end_sec"],
        "auto_trim_start_sec": round(trim_start, 3),
        "video_pts_multiplier": round(pts_mult, 3),
        "lead_pause_sec": round(effective_lead, 2),
        "tail_pause_sec": round(tail, 2),
        "video_trim_start_sec": round(trim_start, 2),
        "audio_duration_sec": round(tts_dur, 2),
        "exact_duration_sec": round(exact_vid_dur, 3),
        "shot_av_drift_sec": shot_drift,
        "speech_coverage_ok": speech_ok,
        "sync_status": sync_status,
    }


def stitch_aligned_shots(
    aligned_shots: list[dict[str, Any]],
    output_path: Path,
    work_dir: Path,
    bgm_path: Path | None = None,
    bgm_gain_db: float = -22.0,
    final_lufs: float = -16.0,
) -> dict[str, Any]:
    """
    规则 3 终装：将逐镜已对齐的纯视频母带与采样级等长 PCM 音轨母带分别拼接再一次性封装，
    确保跨段 0.000s 累计偏移，并执行母带总线 EBU R128 loudnorm I=-16 与人声闪避 BGM 混音。
    """
    if not aligned_shots:
        raise ValueError("缺少可拼接的已对齐镜头")

    work_dir.mkdir(parents=True, exist_ok=True)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    v_list = work_dir / "concat_video.txt"
    v_list.write_text(
        "".join(f"file '{Path(s['norm_video_path']).resolve().as_posix()}'\n" for s in aligned_shots),
        encoding="utf-8",
    )
    master_v = work_dir / "master_video.mp4"
    _run_ffmpeg(
        ["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(v_list), "-c:v", "copy", str(master_v)],
        "拼接全片视频母带失败",
    )

    a_list = work_dir / "concat_audio.txt"
    a_list.write_text(
        "".join(f"file '{Path(s['norm_audio_path']).resolve().as_posix()}'\n" for s in aligned_shots),
        encoding="utf-8",
    )
    master_voice = work_dir / "master_voice.wav"
    _run_ffmpeg(
        ["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(a_list), "-c:a", "pcm_s16le", str(master_voice)],
        "拼接全片对白 PCM 母带失败",
    )

    total_v = probe_stream_duration(master_v, "v:0")
    if total_v <= 0:
        total_v = sum(float(s["exact_duration_sec"]) for s in aligned_shots)

    master_mix = work_dir / "master_mix.m4a"
    has_bgm = bool(bgm_path and os.path.exists(bgm_path))
    applied_bgm_gain_db = float(bgm_gain_db)
    bgm_loudness_meta: dict[str, Any] = {}
    if has_bgm and bgm_path:
        from app.services.media_qc_service import compute_relative_bgm_gain_db

        applied_bgm_gain_db, bgm_loudness_meta = compute_relative_bgm_gain_db(
            voice_path=master_voice,
            bgm_path=Path(bgm_path),
            target_delta_db=-24.0,
            fallback_gain_db=bgm_gain_db,
        )
        fade_d = min(2.5, max(0.5, total_v * 0.15))
        fade_st = max(0.0, total_v - fade_d)
        fc = (
            f"[0:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo[dlg];"
            f"[1:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"atrim=0:{total_v:.6f},volume={applied_bgm_gain_db}dB,afade=t=out:st={fade_st:.3f}:d={fade_d:.2f}[bg];"
            f"[dlg][bg]amix=inputs=2:normalize=0:dropout_transition=0,"
            f"apad,atrim=0:{total_v:.6f},loudnorm=I={final_lufs}:TP=-1.5:LRA=11[out]"
        )
        _run_ffmpeg(
            [
                "ffmpeg", "-v", "error", "-y",
                "-i", str(master_voice),
                "-stream_loop", "-1", "-i", str(bgm_path),
                "-filter_complex", fc,
                "-map", "[out]",
                "-t", f"{total_v:.6f}",
                "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "192k",
                str(master_mix),
            ],
            "全片总线混音(含BGM)失败",
        )
    else:
        fc = f"[0:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo,apad,atrim=0:{total_v:.6f},loudnorm=I={final_lufs}:TP=-1.5:LRA=11[out]"
        _run_ffmpeg(
            [
                "ffmpeg", "-v", "error", "-y",
                "-i", str(master_voice),
                "-filter_complex", fc,
                "-map", "[out]",
                "-t", f"{total_v:.6f}",
                "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "192k",
                str(master_mix),
            ],
            "全片总线混音失败",
        )

    _run_ffmpeg(
        [
            "ffmpeg", "-v", "error", "-y",
            "-i", str(master_v),
            "-i", str(master_mix),
            "-c:v", "copy", "-c:a", "copy",
            "-movflags", "+faststart",
            str(output_path),
        ],
        "封装最终音画同步成片失败",
    )

    out_v = round(probe_stream_duration(output_path, "v:0"), 3)
    out_a = round(probe_stream_duration(output_path, "a:0"), 3)
    drift = round(abs(out_v - out_a), 4)

    cursor = 0.0
    timeline: list[dict[str, Any]] = []
    for s in aligned_shots:
        seg_dur = float(s["exact_duration_sec"])
        timeline.append({
            "shot_index": s["shot_index"],
            "clip_start": round(cursor, 3),
            "clip_end": round(cursor + seg_dur, 3),
            "speech_start": round(cursor + float(s["lead_pause_sec"]), 3),
            "speech_end": round(cursor + float(s["lead_pause_sec"]) + float(s["audio_duration_sec"]), 3),
            "shot_av_drift_sec": s["shot_av_drift_sec"],
            "used_native_audio": bool(s.get("used_native_audio", False)),
            "auto_trim_start_sec": s.get("auto_trim_start_sec", 0.0),
            "video_pts_multiplier": s.get("video_pts_multiplier", 1.0),
        })
        cursor += seg_dur

    return {
        "output": str(output_path),
        "video_duration_sec": out_v,
        "audio_duration_sec": out_a,
        "av_drift_sec": drift,
        "total_duration_sec": round(cursor, 3),
        "bgm_gain_db": applied_bgm_gain_db,
        "bgm_loudness_meta": bgm_loudness_meta,
        "timeline": timeline,
    }
