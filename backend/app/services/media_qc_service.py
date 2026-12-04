"""动态相对响度（-24 dB）混音测算 + FFmpeg 自动成片质检服务。

借鉴开源项目 claude-video-editing 的核心剪辑工程规范：
1. 相对响度差动态计算：不再硬编码固定 BGM 衰减值，而是用 FFmpeg ebur128 实测人声与 BGM 响度，
   自动算出精确增益让 BGM 始终稳稳落在人声下方 target_delta_db（默认 -24 dB）；
2. 自动物理质检（QC）：交付前自动执行 blackdetect（黑屏检测）、silencedetect（>3秒异常静音检测）、
   ebur128（整体响度检测），并生成帧缩略图总览表（contact sheet）方便一眼排雷。
"""

import json
import logging
import re
import subprocess
from pathlib import Path
from typing import Any

from app.services.ffmpeg_service import probe_media_duration

logger = logging.getLogger(__name__)

_LUFS_RE = re.compile(r"\bI:\s*(-?\d+(?:\.\d+)?)\s*LUFS")
_BLACK_RE = re.compile(
    r"black_start:(\d+(?:\.\d+)?)\s+black_end:(\d+(?:\.\d+)?)\s+black_duration:(\d+(?:\.\d+)?)"
)
_FREEZE_START_RE = re.compile(r"freeze_start:\s*(\d+(?:\.\d+)?)")
_FREEZE_END_RE = re.compile(r"freeze_end:\s*(\d+(?:\.\d+)?)")
_FREEZE_DUR_RE = re.compile(r"freeze_duration:\s*(\d+(?:\.\d+)?)")
_SILENCE_START_RE = re.compile(r"silence_start:\s*(-?\d+(?:\.\d+)?)")
_SILENCE_END_RE = re.compile(
    r"silence_end:\s*(-?\d+(?:\.\d+)?)\s*\|\s*silence_duration:\s*(\d+(?:\.\d+)?)"
)


def probe_video_stream_metadata(video_path: Path) -> dict[str, Any]:
    """使用 ffprobe 核验成片分辨率、帧率、编码与音视频流完整性（claude-video-editing 规范）。"""
    if not video_path or not video_path.exists():
        return {"has_video": False, "has_audio": False, "width": 0, "height": 0, "fps": 0.0, "video_codec": ""}
    res = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_streams",
            "-of",
            "json",
            str(video_path),
        ],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0 or not (res.stdout or "").strip():
        return {"has_video": False, "has_audio": False, "width": 0, "height": 0, "fps": 0.0, "video_codec": ""}
    try:
        streams = json.loads(res.stdout).get("streams") or []
    except Exception:
        return {"has_video": False, "has_audio": False, "width": 0, "height": 0, "fps": 0.0, "video_codec": ""}

    v_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    a_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    fps = 0.0
    if v_stream:
        rate_str = str(v_stream.get("avg_frame_rate") or v_stream.get("r_frame_rate") or "0/1")
        try:
            num, den = rate_str.split("/")
            fps = round(float(num) / max(1.0, float(den)), 2)
        except Exception:
            fps = 0.0
    return {
        "has_video": v_stream is not None,
        "has_audio": a_stream is not None,
        "width": int(v_stream.get("width") or 0) if v_stream else 0,
        "height": int(v_stream.get("height") or 0) if v_stream else 0,
        "fps": fps,
        "video_codec": str(v_stream.get("codec_name") or "") if v_stream else "",
        "audio_codec": str(a_stream.get("codec_name") or "") if a_stream else "",
    }


def measure_integrated_lufs(audio_or_video_path: Path) -> float | None:
    """使用 FFmpeg ebur128 滤镜精确测量音频/视频文件的综合响度（Integrated LUFS）。"""
    if not audio_or_video_path or not audio_or_video_path.exists():
        return None
    cmd = [
        "ffmpeg",
        "-nostats",
        "-i",
        str(audio_or_video_path),
        "-filter_complex",
        "ebur128=peak=true",
        "-f",
        "null",
        "-",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    stderr = res.stderr or ""
    # 优先解析 Summary: 之后的最终综合响度 I:
    summary_idx = stderr.rfind("Summary:")
    search_text = stderr[summary_idx:] if summary_idx != -1 else stderr
    matches = _LUFS_RE.findall(search_text)
    if not matches:
        matches = _LUFS_RE.findall(stderr)
    if not matches:
        return None
    try:
        val = float(matches[-1])
        if val <= -69.9:
            return val
        return round(val, 2)
    except ValueError:
        return None


def compute_relative_bgm_gain_db(
    voice_path: Path,
    bgm_path: Path,
    target_delta_db: float = -24.0,
    fallback_gain_db: float = -22.0,
    min_gain_db: float = -40.0,
    max_gain_db: float = -6.0,
) -> tuple[float, dict[str, Any]]:
    """根据实测人声与 BGM 的 LUFS 差值，动态计算 BGM 所需增益（默认锁在人声下方 -24 dB）。

    举例：
    - 若人声实测 -19 LUFS，某首 YouTube BGM 实测 -10 LUFS（偏响），
      目标 BGM = -19 + (-24) = -43 LUFS -> 需衰减 -33 dB；
    - 若另一首柔和 BGM 实测 -28 LUFS（偏轻），
      目标 BGM = -43 LUFS -> 仅需衰减 -15 dB；
    彻底避免换歌后 BGM 忽大忽小或盖过台词。
    """
    voice_lufs = measure_integrated_lufs(voice_path)
    bgm_lufs = measure_integrated_lufs(bgm_path)

    meta: dict[str, Any] = {
        "voice_lufs": voice_lufs,
        "bgm_lufs": bgm_lufs,
        "target_delta_db": target_delta_db,
        "dynamic_applied": False,
        "gain_db": fallback_gain_db,
    }
    if voice_lufs is None or bgm_lufs is None or voice_lufs <= -55.0 or bgm_lufs <= -65.0:
        return fallback_gain_db, meta

    raw_gain = (voice_lufs + target_delta_db) - bgm_lufs
    clamped = round(max(min_gain_db, min(max_gain_db, raw_gain)), 2)
    meta["dynamic_applied"] = True
    meta["raw_gain_db"] = round(raw_gain, 2)
    meta["gain_db"] = clamped
    return clamped, meta


def generate_contact_sheet(
    video_path: Path,
    output_jpg: Path,
    cols: int = 4,
    rows: int = 2,
    thumb_width: int = 240,
) -> Path | None:
    """从成片按等距时间抽取缩略图并拼合为单张总览接触表（Contact Sheet），便于快速核验首尾/黑帧。"""
    if not video_path or not video_path.exists():
        return None
    output_jpg.parent.mkdir(parents=True, exist_ok=True)
    dur = probe_media_duration(video_path)
    total_slots = max(2, cols * rows)
    fps_val = max(0.08, total_slots / max(1.0, dur))
    vf = (
        f"fps={fps_val:.4f},"
        f"scale={thumb_width}:-2:force_original_aspect_ratio=decrease,"
        f"tile={cols}x{rows}:margin=4:padding=4:color=0x1e293b"
    )
    res = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-i",
            str(video_path),
            "-vf",
            vf,
            "-frames:v",
            "1",
            "-q:v",
            "4",
            str(output_jpg),
        ],
        capture_output=True,
        text=True,
    )
    if res.returncode == 0 and output_jpg.exists() and output_jpg.stat().st_size > 200:
        return output_jpg
    # 极短视频回退抽单帧
    res_fb = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-i",
            str(video_path),
            "-frames:v",
            "1",
            "-vf",
            f"scale={thumb_width}:-2",
            "-q:v",
            "4",
            str(output_jpg),
        ],
        capture_output=True,
        text=True,
    )
    if res_fb.returncode == 0 and output_jpg.exists() and output_jpg.stat().st_size > 200:
        return output_jpg
    return None


def run_ffmpeg_video_qc(
    video_path: Path,
    output_dir: Path | None = None,
    silence_threshold_sec: float = 3.0,
    black_min_duration_sec: float = 0.3,
    freeze_min_duration_sec: float = 4.5,
) -> dict[str, Any]:
    """对成片执行零成本 FFmpeg 自动化物理质检：ffprobe 流校验 + 黑屏检测 + 画面定格检测 + 长静音检测 + EBU R128 响度 + 缩略图总览表。"""
    if not video_path or not video_path.exists():
        return {
            "passed": False,
            "black_frames_detected": False,
            "black_segments": [],
            "freeze_detected": False,
            "freeze_segments": [],
            "long_silence_detected": False,
            "silence_segments": [],
            "integrated_lufs": None,
            "contact_sheet_path": None,
            "stream_info": {},
            "summary_notes": ["待质检视频文件不存在"],
        }

    dur = probe_media_duration(video_path)
    stream_info = probe_video_stream_metadata(video_path)

    # 1) 黑屏帧检测 (blackdetect)
    res_black = subprocess.run(
        [
            "ffmpeg",
            "-nostats",
            "-i",
            str(video_path),
            "-vf",
            f"blackdetect=d={black_min_duration_sec}:pix_th=0.10",
            "-an",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
    )
    black_segments: list[dict[str, float]] = []
    for m in _BLACK_RE.finditer(res_black.stderr or ""):
        black_segments.append(
            {
                "start_sec": round(float(m.group(1)), 2),
                "end_sec": round(float(m.group(2)), 2),
                "duration_sec": round(float(m.group(3)), 2),
            }
        )

    # 1.5) 画面异常定格/卡死检测 (freezedetect)
    res_freeze = subprocess.run(
        [
            "ffmpeg",
            "-nostats",
            "-i",
            str(video_path),
            "-vf",
            f"freezedetect=n=-60dB:d={freeze_min_duration_sec}",
            "-an",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
    )
    freeze_segments: list[dict[str, float]] = []
    f_start: float | None = None
    f_end: float | None = None
    for line in (res_freeze.stderr or "").splitlines():
        ms = _FREEZE_START_RE.search(line)
        if ms:
            f_start = float(ms.group(1))
            continue
        md = _FREEZE_DUR_RE.search(line)
        if md and f_start is not None:
            fdur = float(md.group(1))
            freeze_segments.append(
                {
                    "start_sec": round(f_start, 2),
                    "end_sec": round(f_start + fdur, 2),
                    "duration_sec": round(fdur, 2),
                }
            )
            f_start = None
            f_end = None
            continue
        me = _FREEZE_END_RE.search(line)
        if me:
            f_end = float(me.group(1))
            if f_start is not None:
                freeze_segments.append(
                    {
                        "start_sec": round(f_start, 2),
                        "end_sec": round(f_end, 2),
                        "duration_sec": round(max(0.0, f_end - f_start), 2),
                    }
                )
                f_start = None

    # 2) 长静音检测 (silencedetect)
    res_sil = subprocess.run(
        [
            "ffmpeg",
            "-nostats",
            "-i",
            str(video_path),
            "-af",
            f"silencedetect=n=-45dB:d={silence_threshold_sec}",
            "-vn",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
    )
    sil_stderr = res_sil.stderr or ""
    silence_segments: list[dict[str, float]] = []
    pending_start: float | None = None
    for line in sil_stderr.splitlines():
        ms = _SILENCE_START_RE.search(line)
        if ms:
            pending_start = float(ms.group(1))
            continue
        me = _SILENCE_END_RE.search(line)
        if me:
            end_val = float(me.group(1))
            dur_val = float(me.group(2))
            st_val = pending_start if pending_start is not None else max(0.0, end_val - dur_val)
            silence_segments.append(
                {
                    "start_sec": round(st_val, 2),
                    "end_sec": round(end_val, 2),
                    "duration_sec": round(dur_val, 2),
                }
            )
            pending_start = None
    # 若静音一直持续到片尾（未输出 silence_end），补齐一条到片尾的记录
    if pending_start is not None and dur > 0 and (dur - pending_start) >= silence_threshold_sec - 0.05:
        silence_segments.append(
            {
                "start_sec": round(pending_start, 2),
                "end_sec": round(dur, 2),
                "duration_sec": round(dur - pending_start, 2),
            }
        )

    # 3) 综合响度测算 (ebur128)
    lufs = measure_integrated_lufs(video_path)

    # 4) 生成视觉核验缩略图总览表 (contact sheet)
    sheet_dir = output_dir or video_path.parent
    sheet_path = generate_contact_sheet(video_path, sheet_dir / f"{video_path.stem}_qc_sheet.jpg")

    black_found = len(black_segments) > 0
    freeze_found = len(freeze_segments) > 0
    silence_found = len(silence_segments) > 0
    stream_ok = bool(stream_info.get("has_video")) and stream_info.get("width", 0) > 0 and stream_info.get("height", 0) > 0
    notes: list[str] = []
    if stream_ok:
        notes.append(
            f"封装校验通过：{stream_info['width']}×{stream_info['height']} @ {stream_info.get('fps', 0)} fps "
            f"({stream_info.get('video_codec', 'h264')}/{stream_info.get('audio_codec', 'aac') or 'no-audio'})"
        )
    else:
        notes.append("封装校验失败：未检测到有效视频流或分辨率异常")
    if black_found:
        notes.append(f"检出 {len(black_segments)} 处黑屏片段（建议检查对应转场或重抽首帧）")
    else:
        notes.append("黑屏检测通过（0 处异常黑帧）")
    if freeze_found:
        notes.append(f"检出 {len(freeze_segments)} 处超过 {freeze_min_duration_sec:.1f}s 的静止定格画面")
    else:
        notes.append("动态流畅度通过（0 处异常定格卡死）")
    if silence_found:
        notes.append(f"检出 {len(silence_segments)} 处超过 {silence_threshold_sec:.1f}s 的连续静音段")
    else:
        notes.append(f"静音检测通过（无超过 {silence_threshold_sec:.1f}s 的异常断声）")
    if lufs is not None:
        notes.append(f"成片综合响度：{lufs:.1f} LUFS（短视频推荐目标 -16 LUFS）")

    return {
        "passed": stream_ok and (not black_found) and (not freeze_found) and (not silence_found),
        "duration_sec": round(dur, 2),
        "stream_info": stream_info,
        "black_frames_detected": black_found,
        "black_segments": black_segments,
        "freeze_detected": freeze_found,
        "freeze_segments": freeze_segments,
        "long_silence_detected": silence_found,
        "silence_segments": silence_segments,
        "integrated_lufs": lufs,
        "contact_sheet_path": str(sheet_path) if sheet_path else None,
        "summary_notes": notes,
    }
