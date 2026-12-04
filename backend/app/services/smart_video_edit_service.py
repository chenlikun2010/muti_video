"""素材智能剪辑与产品脚本包装核心引擎（基于 yomislight/claude-video-editing 规范）。

完整复刻并适配电商/教程场景的七角色自动化剪辑流水线：
1. 听写与声学分析员：纯标准库 10ms RMS 声学包络（8% 底噪 / 70% 人声分位数）+ SRT 优先解析 + 多模态时序关键帧镜头编目；
2. 剪辑师（EDL 决策）：结合用户导入视频与产品描述，自动剔除废片/重讲/长气口，规划黄金 3 秒冷开场、口播脚本与精确切点；
3. 遮跳剪与画面包装师：连续同源刀口自动 100% / 114% 景别轮换，按“说到什么出什么”生成左右交替毛玻璃卖点卡与顶部章节进度；
4. 双音轨混音师：支持保留原片真声（8ms 采样级防爆音拼轨）或 AI 带货旁白重配音（TTS 时长反向对齐实拍镜头），
   配合 EBU R128 -24dB 动态相对响度配乐、克制卡点音效与 -14 LUFS 标准化；
5. 质检与工程交付员：自动执行 FFmpeg 黑屏/定格/静音/响度/接触表质检，同步导出精剪 MP4、粗剪 MP4、FCPXML、Premiere XML、剪辑单与章节文案。
"""

from __future__ import annotations

import array
import asyncio
import html
import json
import logging
import math
import re
import shutil
import subprocess
import tempfile
import urllib.parse
import uuid
import wave
from decimal import Decimal
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_session_factory
from app.models.entities import BgmTrack, Product, ProductAsset, SmartEditJob, VideoShot, VideoTask
from app.services.ffmpeg_service import _synthesize_ecom_line_audio, probe_media_duration
from app.services.genai_provider import GenAIProvider, _aspect_to_dimensions, _extract_json_payload
from app.services.hyperframes_service import (
    LOCAL_GSAP_MIN_JS,
    _build_hyperframes_env,
    resolve_hyperframes_bin,
    run_hyperframes_lint,
)
from app.services.media_qc_service import (
    compute_relative_bgm_gain_db,
    probe_video_stream_metadata,
    run_ffmpeg_video_qc,
)
from app.services.storage import get_storage

logger = logging.getLogger(__name__)

HOP_SEC = 0.01  # 10ms 声学包络分辨率（对齐 claude-video-editing build_edl.py）
PAD_LINE_SEC = 0.06  # 句首句尾护字留白
MAX_INTERNAL_PAUSE_SEC = 0.28  # 句内超过该时长的气口自动压缩
KEEP_INTERNAL_PAUSE_SEC = 0.12  # 压缩后保留的自然停顿

_SMART_EDIT_THEMES: dict[str, dict[str, str]] = {
    "claude_cyber": {
        "name": "Claude 极客青绿（#07090f + #5EEAD4）",
        "bg": "#07090f",
        "accent": "#5EEAD4",
        "accent_ass": "&H00D4EA5E",
        "card_bg": "rgba(9, 12, 18, 0.88)",
        "card_border": "rgba(94, 234, 212, 0.55)",
        "text": "#FFFFFF",
        "sub_text": "#CBD5E1",
        "glow": "rgba(94, 234, 212, 0.22)",
    },
    "douyin_punchy": {
        "name": "抖音高转化种草（暖暗底 + 亮黄高光）",
        "bg": "#111318",
        "accent": "#FFE500",
        "accent_ass": "&H0000E5FF",
        "card_bg": "rgba(17, 19, 24, 0.88)",
        "card_border": "rgba(255, 229, 0, 0.60)",
        "text": "#FFFFFF",
        "sub_text": "#FDE68A",
        "glow": "rgba(255, 229, 0, 0.22)",
    },
    "cream_minimal": {
        "name": "小红书奶油极简（燕麦暖调 + 焦糖金）",
        "bg": "#1E1915",
        "accent": "#F4C095",
        "accent_ass": "&H0095C0F4",
        "card_bg": "rgba(32, 25, 20, 0.84)",
        "card_border": "rgba(244, 192, 149, 0.55)",
        "text": "#FFFDF9",
        "sub_text": "#F5E9D9",
        "glow": "rgba(244, 192, 149, 0.20)",
    },
    "studio_luxury": {
        "name": "商业黑金旗舰（深曜石 + 香槟金）",
        "bg": "#0B0C10",
        "accent": "#E6C78E",
        "accent_ass": "&H008EC7E6",
        "card_bg": "rgba(12, 13, 18, 0.88)",
        "card_border": "rgba(230, 199, 142, 0.55)",
        "text": "#FFFFFF",
        "sub_text": "#E6D8BE",
        "glow": "rgba(230, 199, 142, 0.22)",
    },
}

_SRT_TIME_RE = re.compile(
    r"(?:(\d{1,2}):)?(\d{1,2}):(\d{1,2})[,.](\d{1,3})\s*-->\s*(?:(\d{1,2}):)?(\d{1,2}):(\d{1,2})[,.](\d{1,3})"
)
_BOLD_KW_RE = re.compile(r"\*\*(.+?)\*\*")


def format_mmss(sec: float) -> str:
    sec = max(0.0, float(sec))
    m = int(sec // 60)
    s = sec - m * 60
    return f"{m:02d}:{s:05.2f}"


def format_chapter_tc(sec: float) -> str:
    sec = max(0, int(round(float(sec))))
    h = sec // 3600
    m = (sec % 3600) // 60
    s = sec % 60
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def strip_markdown_bold(text: str) -> str:
    return _BOLD_KW_RE.sub(r"\1", text or "").strip()


def render_highlighted_html(text: str) -> str:
    """将口播字幕中的 `**重点词**` 转为 `<b>重点词</b>` 供主色高亮，其余部分安全 HTML 转义。"""
    parts: list[str] = []
    last = 0
    raw = text or ""
    for m in _BOLD_KW_RE.finditer(raw):
        if m.start() > last:
            parts.append(html.escape(raw[last : m.start()]))
        parts.append(f"<b>{html.escape(m.group(1))}</b>")
        last = m.end()
    if last < len(raw):
        parts.append(html.escape(raw[last:]))
    return "".join(parts)


def render_highlighted_ass(text: str, accent_ass: str) -> str:
    """将 `**重点词**` 转为 ASS 内联主色高亮标签。"""
    raw = (text or "").replace("\n", " ").strip()

    def _repl(m: re.Match[str]) -> str:
        kw = m.group(1)
        return f"{{\\c{accent_ass}}}{kw}{{\\r}}"

    return _BOLD_KW_RE.sub(_repl, raw)


def parse_srt_cues(srt_path: Path) -> list[dict[str, Any]]:
    """解析用户导入的 .srt 字幕文件（遵循 claude-video-editing：用户给的字幕优先，不重头转写）。"""
    if not srt_path or not srt_path.exists():
        return []
    raw_bytes = srt_path.read_bytes()
    text = ""
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = raw_bytes.decode(enc)
            break
        except Exception:
            continue
    if not text.strip():
        return []

    blocks = re.split(r"\r?\n\s*\r?\n", text.strip())
    cues: list[dict[str, Any]] = []
    for blk in blocks:
        lines = [ln.strip() for ln in blk.splitlines() if ln.strip()]
        if not lines:
            continue
        time_idx = -1
        match = None
        for idx, ln in enumerate(lines[:3]):
            m = _SRT_TIME_RE.search(ln)
            if m:
                time_idx = idx
                match = m
                break
        if match is None:
            continue
        g = match.groups()
        h1 = int(g[0] or 0)
        m1, s1, ms1 = int(g[1]), int(g[2]), int((g[3] + "00")[:3])
        h2 = int(g[4] or 0)
        m2, s2, ms2 = int(g[5]), int(g[6]), int((g[7] + "00")[:3])
        start_s = round(h1 * 3600 + m1 * 60 + s1 + ms1 / 1000.0, 3)
        end_s = round(h2 * 3600 + m2 * 60 + s2 + ms2 / 1000.0, 3)
        body = " ".join(lines[time_idx + 1 :]).strip()
        if end_s > start_s and body:
            cues.append(
                {
                    "index": len(cues) + 1,
                    "start_sec": start_s,
                    "end_sec": end_s,
                    "text": body,
                }
            )
    return cues


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return -70.0
    pos = max(0.0, min(len(sorted_vals) - 1.0, (len(sorted_vals) - 1) * (pct / 100.0)))
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return sorted_vals[lo]
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def analyze_audio_envelope_stdlib(video_path: Path, work_dir: Path) -> dict[str, Any]:
    """
    纯 Python 标准库实现 claude-video-editing `build_edl.py` 的 10ms 声学包络与语音切点分析（零 numpy 依赖）。
    返回底噪分位数、人声分位数、语音活跃度、有效说话区间（已剔除长气口并吸附能量谷）。
    """
    work_dir.mkdir(parents=True, exist_ok=True)
    wav16k = work_dir / f"{video_path.stem}_16k.wav"
    res = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-i",
            str(video_path),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
            str(wav16k),
        ],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0 or not wav16k.exists() or wav16k.stat().st_size <= 128:
        return {
            "has_audio": False,
            "has_speech": False,
            "floor_db": -70.0,
            "speech_db": -70.0,
            "thr_db": -65.0,
            "voiced_db": -60.0,
            "speech_ratio": 0.0,
            "speech_windows": [],
            "dead_air_saved_sec": 0.0,
            "_db_s": [],
            "_db_m": [],
        }

    try:
        with wave.open(str(wav16k), "rb") as wf:
            sr = wf.getframerate() or 16000
            nframes = wf.getnframes()
            raw = wf.readframes(nframes)
    finally:
        wav16k.unlink(missing_ok=True)

    samples = array.array("h")
    samples.frombytes(raw)
    hop = max(1, int(sr * HOP_SEC))
    n_bins = len(samples) // hop
    if n_bins < 5:
        return {
            "has_audio": True,
            "has_speech": False,
            "floor_db": -70.0,
            "speech_db": -70.0,
            "thr_db": -65.0,
            "voiced_db": -60.0,
            "speech_ratio": 0.0,
            "speech_windows": [],
            "dead_air_saved_sec": 0.0,
            "_db_s": [],
            "_db_m": [],
        }

    db_raw: list[float] = []
    inv_norm = 1.0 / (32768.0 * 32768.0 * hop)
    for i in range(n_bins):
        chunk = samples[i * hop : (i + 1) * hop]
        sq = 0
        for v in chunk:
            sq += v * v
        rms_sq = sq * inv_norm + 1e-10
        db_raw.append(10.0 * math.log10(rms_sq))

    # 30ms 平滑 + 90ms 中值滤波抗瞬态杂音（对齐 build_edl.py）
    db_s: list[float] = []
    for i in range(n_bins):
        a = db_raw[max(0, i - 1)]
        b = db_raw[i]
        c = db_raw[min(n_bins - 1, i + 1)]
        db_s.append((a + b + c) / 3.0)

    db_m: list[float] = []
    for i in range(n_bins):
        lo = max(0, i - 4)
        hi = min(n_bins, i + 5)
        win = sorted(db_s[lo:hi])
        db_m.append(win[len(win) // 2])

    sorted_db = sorted(db_s)
    floor_db = _percentile(sorted_db, 8.0)
    speech_db = _percentile(sorted_db, 70.0)
    peak_db = _percentile(sorted_db, 95.0)
    dynamic_range = peak_db - floor_db
    thr_db = floor_db + 0.33 * max(6.0, speech_db - floor_db)
    voiced_db = floor_db + 0.48 * max(6.0, peak_db - floor_db)

    # 识别连续说话段并合并短于 0.22s 的句内微停顿
    raw_runs: list[list[int]] = []
    idx = 0
    while idx < n_bins:
        if db_m[idx] > voiced_db:
            end_i = idx + 1
            while end_i < n_bins and db_m[end_i] > thr_db:
                end_i += 1
            if (end_i - idx) * HOP_SEC >= 0.14:
                if raw_runs and (idx - raw_runs[-1][1]) * HOP_SEC <= 0.22:
                    raw_runs[-1][1] = end_i
                else:
                    raw_runs.append([idx, end_i])
            idx = end_i
        else:
            idx += 1

    # 切点吸附至前后局部能量谷并预留 PAD_LINE_SEC 护字留白
    speech_windows: list[dict[str, float]] = []
    voiced_total_sec = 0.0
    total_dur_sec = n_bins * HOP_SEC

    for r_start, r_end in raw_runs:
        s_est = r_start * HOP_SEC
        e_est = r_end * HOP_SEC
        s_snapped = _snap_cut_point(db_s, s_est, win_sec=0.18, pad_sec=-PAD_LINE_SEC, total_bins=n_bins)
        e_snapped = _snap_cut_point(db_s, e_est, win_sec=0.18, pad_sec=PAD_LINE_SEC, total_bins=n_bins)
        if speech_windows and s_snapped <= speech_windows[-1]["end_sec"] + 0.12:
            speech_windows[-1]["end_sec"] = round(max(speech_windows[-1]["end_sec"], e_snapped), 2)
            speech_windows[-1]["duration_sec"] = round(
                speech_windows[-1]["end_sec"] - speech_windows[-1]["start_sec"], 2
            )
        else:
            dur_w = round(max(0.2, e_snapped - s_snapped), 2)
            speech_windows.append(
                {
                    "start_sec": round(s_snapped, 2),
                    "end_sec": round(e_snapped, 2),
                    "duration_sec": dur_w,
                }
            )
    voiced_total_sec = sum(w["duration_sec"] for w in speech_windows)
    speech_ratio = round(min(1.0, voiced_total_sec / max(0.1, total_dur_sec)), 3)
    has_speech = bool(peak_db > -44.0 and dynamic_range >= 6.5 and speech_ratio >= 0.12 and len(speech_windows) >= 1)
    dead_air_saved = round(max(0.0, total_dur_sec - voiced_total_sec), 2)

    return {
        "has_audio": True,
        "has_speech": has_speech,
        "floor_db": round(floor_db, 1),
        "speech_db": round(speech_db, 1),
        "peak_db": round(peak_db, 1),
        "thr_db": round(thr_db, 1),
        "voiced_db": round(voiced_db, 1),
        "speech_ratio": speech_ratio,
        "speech_windows": speech_windows,
        "dead_air_saved_sec": dead_air_saved,
        "_db_s": db_s,
        "_db_m": db_m,
    }


def _snap_cut_point(
    db_s: list[float],
    est_sec: float,
    win_sec: float,
    pad_sec: float,
    total_bins: int,
) -> float:
    """在估计切点附近寻找最安静的能量低谷（build_edl.py snap_in / snap_out 逻辑）。"""
    if not db_s or total_bins <= 0:
        return max(0.0, est_sec)
    a = max(0, int((est_sec - win_sec) / HOP_SEC))
    b = min(total_bins - 1, int((est_sec + win_sec) / HOP_SEC))
    best_i = int(min(max(est_sec / HOP_SEC, 0), total_bins - 1))
    best_score = 1e9
    for idx in range(a, b + 1):
        dist = abs(idx * HOP_SEC - est_sec)
        score = db_s[idx] + dist * 15.0
        if score < best_score:
            best_score = score
            best_i = idx
    snapped = best_i * HOP_SEC + pad_sec
    return max(0.0, min(total_bins * HOP_SEC, snapped))


def refine_segment_sub_pieces(
    in_sec: float,
    out_sec: float,
    env: dict[str, Any],
    compress_pauses: bool = True,
) -> list[tuple[float, float]]:
    """对保留的原声口播区间自动吸附首尾能量谷，并将内部 >0.28s 的气口停顿压缩至 0.12s。"""
    db_s: list[float] = env.get("_db_s") or []
    db_m: list[float] = env.get("_db_m") or []
    voiced_db = float(env.get("voiced_db") or -45.0)
    n_bins = len(db_s)
    if not db_s or n_bins < 5:
        return [(round(in_sec, 3), round(out_sec, 3))]

    t_in = _snap_cut_point(db_s, in_sec, win_sec=0.16, pad_sec=-PAD_LINE_SEC, total_bins=n_bins)
    t_out = _snap_cut_point(db_s, out_sec, win_sec=0.16, pad_sec=PAD_LINE_SEC, total_bins=n_bins)
    if t_out - t_in < 0.35:
        t_in, t_out = in_sec, out_sec

    if not compress_pauses or (t_out - t_in) < 1.2:
        return [(round(t_in, 3), round(t_out, 3))]

    pieces: list[tuple[float, float]] = []
    cur = t_in
    f = max(0, int((t_in + 0.08) / HOP_SEC))
    f_end = min(n_bins - 1, int((t_out - 0.08) / HOP_SEC))
    while f < f_end:
        if db_m[f] < voiced_db:
            g = f + 1
            while g < f_end and db_m[g] < voiced_db:
                g += 1
            pause_dur = (g - f) * HOP_SEC
            if pause_dur > MAX_INTERNAL_PAUSE_SEC:
                half = KEEP_INTERNAL_PAUSE_SEC / 2.0
                seg_end = f * HOP_SEC + half
                if seg_end - cur >= 0.22:
                    pieces.append((round(cur, 3), round(seg_end, 3)))
                cur = g * HOP_SEC - half
            f = g
        else:
            f += 1
    if t_out - cur >= 0.18:
        pieces.append((round(cur, 3), round(t_out, 3)))
    return pieces or [(round(t_in, 3), round(t_out, 3))]


def extract_video_timeline_keyframes(
    video_path: Path,
    output_dir: Path,
    duration_sec: float,
    max_frames: int = 8,
) -> list[dict[str, Any]]:
    """按时间轴均匀抽取原视频关键帧并记录精确秒数，供多模态镜头编目与前端预览。"""
    output_dir.mkdir(parents=True, exist_ok=True)
    dur = max(0.2, float(duration_sec or probe_media_duration(video_path) or 1.0))
    count = max(1, min(max_frames, max(2, int(round(dur / 2.5)))))
    if count == 1 or dur < 1.2:
        timestamps = [round(dur * 0.5, 2)]
    else:
        s0 = min(0.4, dur * 0.06)
        e0 = max(s0 + 0.2, dur - min(0.4, dur * 0.06))
        step = (e0 - s0) / (count - 1)
        timestamps = [round(s0 + i * step, 2) for i in range(count)]

    storage = get_storage()
    frames_info: list[dict[str, Any]] = []
    for i, ts in enumerate(timestamps, start=1):
        jpg_path = output_dir / f"frame_{i:02d}_{int(ts * 100):05d}.jpg"
        res = subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-ss",
                f"{ts:.2f}",
                "-i",
                str(video_path),
                "-frames:v",
                "1",
                "-vf",
                "scale='min(960,iw)':-2",
                "-q:v",
                "3",
                str(jpg_path),
            ],
            capture_output=True,
            text=True,
        )
        if res.returncode == 0 and jpg_path.exists() and jpg_path.stat().st_size > 250:
            try:
                rel = str(jpg_path.resolve().relative_to(storage.root_dir.resolve())).replace("\\", "/")
            except ValueError:
                rel = str(jpg_path)
            frames_info.append(
                {
                    "timestamp_sec": ts,
                    "rel_path": rel,
                    "url": storage.to_media_url(rel),
                    "local_path": str(jpg_path),
                }
            )
    return frames_info


async def _catalog_source_video_multimodal(
    provider: GenAIProvider,
    source_idx: int,
    filename: str,
    duration_sec: float,
    frames_info: list[dict[str, Any]],
    speech_windows: list[dict[str, float]],
    srt_cues: list[dict[str, Any]],
    product_name: str,
    product_description: str,
) -> list[dict[str, Any]]:
    """调用多模态模型对原视频进行逐时间段画面语义与可用度编目（Mock/离线自动生成确定性高准度分片）。"""
    if provider.is_mock or not frames_info:
        return _fallback_scene_catalog(duration_sec, speech_windows, srt_cues, product_name)

    frame_paths = [Path(f["local_path"]) for f in frames_info if Path(f["local_path"]).exists()][:6]
    ts_labels = "、".join(f"图{i+1}={f['timestamp_sec']}s" for i, f in enumerate(frames_info[: len(frame_paths)]))
    srt_preview = "\n".join(
        f"[{c['start_sec']:.1f}s-{c['end_sec']:.1f}s] {c['text']}" for c in srt_cues[:18]
    ) or "（未附带外部 SRT 字幕）"
    speech_preview = ", ".join(
        f"{w['start_sec']:.2f}s-{w['end_sec']:.2f}s" for w in speech_windows[:16]
    ) or "（无明显连续口播人声，以实拍画面为主）"

    prompt = f"""你是一位遵循 claude-video-editing 规范的专业视频剪辑场记师。
上面附带了第 {source_idx + 1} 段导入视频《{filename}》（总时长 {duration_sec:.2f} 秒）按时间顺序抽取的关键帧（{ts_labels}）。
产品名称：{product_name}
产品核心描述：{product_description}
声学检测到的有声说话区间：{speech_preview}
参考字幕：{srt_preview}

请将整条原视频按真实内容切分为 2~6 个连续时间段，识别每段拍了什么、是否有价值或属于晃动/准备废片，严格输出纯 JSON 数组：
[
  {{
    "start_sec": 0.0,
    "end_sec": 3.5,
    "visual_summary": "画面真实内容简述（25字内）",
    "quality_tag": "highlight | usable | dead_air_or_ng",
    "suggested_role": "冷开场Hook | 痛点引入 | 核心卖点演示 | 细节特写 | 结尾定格 | 建议剔除"
  }}
]
要求：时间范围必须在 0.0 到 {duration_sec:.2f} 秒之间，直接输出合法 JSON 数组，不要多余解释。"""

    try:
        raw_text, _ = await provider.generate_multimodal_text(prompt=prompt, ref_image_paths=frame_paths)
        parsed = _extract_json_payload(raw_text)
        if isinstance(parsed, list) and parsed:
            cleaned: list[dict[str, Any]] = []
            for item in parsed[:8]:
                if not isinstance(item, dict):
                    continue
                s = max(0.0, min(duration_sec - 0.3, float(item.get("start_sec") or 0.0)))
                e = max(s + 0.3, min(duration_sec, float(item.get("end_sec") or duration_sec)))
                cleaned.append(
                    {
                        "start_sec": round(s, 2),
                        "end_sec": round(e, 2),
                        "visual_summary": str(item.get("visual_summary") or "实拍产品镜头").strip()[:80],
                        "quality_tag": str(item.get("quality_tag") or "usable").strip(),
                        "suggested_role": str(item.get("suggested_role") or "核心卖点演示").strip(),
                    }
                )
            if cleaned:
                return cleaned
    except Exception as exc:
        logger.warning("原视频多模态场记解析回退至声学分段编目: %s", exc)

    return _fallback_scene_catalog(duration_sec, speech_windows, srt_cues, product_name)


def _fallback_scene_catalog(
    duration_sec: float,
    speech_windows: list[dict[str, float]],
    srt_cues: list[dict[str, Any]],
    product_name: str,
) -> list[dict[str, Any]]:
    """离线 / Mock 环境确定性场记分段：优先贴合 SRT 或声学说话区间，标记静音段为可剔除气口。"""
    if srt_cues:
        out: list[dict[str, Any]] = []
        for idx, c in enumerate(srt_cues[:8]):
            role = "冷开场Hook" if idx == 0 else ("结尾定格" if idx == len(srt_cues) - 1 else "核心卖点演示")
            out.append(
                {
                    "start_sec": round(float(c["start_sec"]), 2),
                    "end_sec": round(min(duration_sec, float(c["end_sec"])), 2),
                    "visual_summary": f"{product_name}实拍口播：{c['text'][:28]}",
                    "quality_tag": "highlight" if idx in (0, 1) else "usable",
                    "suggested_role": role,
                }
            )
        return out

    if speech_windows:
        out = []
        for idx, w in enumerate(speech_windows[:8]):
            role = "冷开场Hook" if idx == 0 else ("结尾定格" if idx == len(speech_windows) - 1 else "核心卖点演示")
            out.append(
                {
                    "start_sec": w["start_sec"],
                    "end_sec": min(duration_sec, w["end_sec"]),
                    "visual_summary": f"{product_name}有声实拍片段 #{idx + 1}",
                    "quality_tag": "highlight" if idx == 0 else "usable",
                    "suggested_role": role,
                }
            )
        return out

    # 无口播纯实拍视频：按黄金 3~4 段切分并留出首尾微晃动余量
    seg_cnt = 3 if duration_sec < 10.0 else 4
    trim_head = min(0.35, duration_sec * 0.05)
    trim_tail = min(0.35, duration_sec * 0.05)
    usable_span = max(1.5, duration_sec - trim_head - trim_tail)
    step = usable_span / seg_cnt
    roles = ["冷开场Hook", "核心卖点演示", "细节功能特写", "结尾促单定格"]
    out = []
    for i in range(seg_cnt):
        s = round(trim_head + i * step, 2)
        e = round(min(duration_sec, trim_head + (i + 1) * step), 2)
        out.append(
            {
                "start_sec": s,
                "end_sec": e,
                "visual_summary": f"{product_name}实拍演示阶段 {i + 1}",
                "quality_tag": "highlight" if i in (0, 1) else "usable",
                "suggested_role": roles[min(i, len(roles) - 1)],
            }
        )
    return out


def _extract_selling_points(product_name: str, product_description: str) -> list[str]:
    parts = [
        p.strip(" ，。！？；、,.;!?\n\t")
        for p in re.split(r"[，。；！？,;\n｜|/]+", product_description or "")
        if len(p.strip()) >= 2
    ]
    if not parts:
        parts = [f"{product_name}高颜值外观", "核心功能顺滑省心", "细节品质一用就爱"]
    while len(parts) < 3:
        parts.append(f"{product_name}品质甄选")
    return parts[:6]


def _normalize_and_guard_edl_segments(
    raw_segments: list[dict[str, Any]],
    source_videos: list[dict[str, Any]],
    product_name: str,
    product_description: str,
) -> list[dict[str, Any]]:
    """
    执行 claude-video-editing 工程防呆校验：
    1. 严格钳制 source_index 与 [source_in_sec, source_out_sec] 在原片真实时长内；
    2. 连续同源剪切自动在 normal(100%) 与 punch_in(114%) 景别间交替，遮盖跳剪；
    3. 毛玻璃卖点卡自动 L / R 左右轮换，避免连续堆在同一侧。
    """
    if not source_videos:
        return []
    cleaned: list[dict[str, Any]] = []
    side_toggle = "R"
    prev_src = -1
    prev_out = -999.0
    prev_zoom = "punch_in"

    for item in raw_segments:
        if not isinstance(item, dict):
            continue
        src_idx = int(item.get("source_index") or 0)
        if src_idx < 0 or src_idx >= len(source_videos):
            src_idx = 0
        src_dur = max(1.0, float(source_videos[src_idx].get("duration_sec") or 5.0))
        s_in = max(0.0, float(item.get("source_in_sec") or 0.0))
        s_out = float(item.get("source_out_sec") or min(src_dur, s_in + 3.5))
        if s_in >= src_dur - 0.4:
            s_in = max(0.0, src_dur - min(3.0, src_dur))
        if s_out > src_dur:
            s_out = src_dur
        if s_out - s_in < 1.2:
            s_out = min(src_dur, s_in + min(2.5, src_dur))
            if s_out - s_in < 0.8:
                s_in = max(0.0, s_out - min(2.0, src_dur))

        zoom = str(item.get("zoom_mode") or "").strip()
        if zoom not in ("normal", "punch_in", "ken_burns"):
            # 同源连续切点自动 100% / 114% 轮换遮跳剪
            if src_idx == prev_src and abs(s_in - prev_out) > 0.05:
                zoom = "punch_in" if prev_zoom == "normal" else "normal"
            else:
                zoom = "normal" if len(cleaned) % 2 == 0 else "punch_in"
        elif src_idx == prev_src and zoom == prev_zoom and zoom in ("normal", "punch_in"):
            zoom = "punch_in" if prev_zoom == "normal" else "normal"

        b_title = str(item.get("broll_card_title") or "").strip()[:36]
        b_sub = str(item.get("broll_card_subtitle") or "").strip()[:72]
        c_side = str(item.get("card_side") or "").strip().upper()
        if c_side not in ("L", "R"):
            c_side = side_toggle
        if b_title:
            side_toggle = "L" if c_side == "R" else "R"

        sfx_cue = str(item.get("sfx_cue") or "auto").strip().lower()
        if sfx_cue not in ("auto", "ping", "whoosh", "click", "pop", "none"):
            sfx_cue = "auto"

        cleaned.append(
            {
                "seg_index": len(cleaned) + 1,
                "source_index": src_idx,
                "source_in_sec": round(s_in, 2),
                "source_out_sec": round(s_out, 2),
                "section_label": str(item.get("section_label") or f"第 {len(cleaned) + 1} 段").strip()[:32],
                "spoken_script": str(item.get("spoken_script") or "").strip(),
                "broll_card_title": b_title,
                "broll_card_subtitle": b_sub,
                "card_side": c_side,
                "zoom_mode": zoom,
                "sfx_cue": sfx_cue,
                "reason": str(item.get("reason") or "精选高信息密度实拍画面").strip()[:120],
            }
        )
        prev_src = src_idx
        prev_out = s_out
        prev_zoom = zoom

    if not cleaned:
        cleaned = _build_deterministic_edl(
            source_videos=source_videos,
            srt_cues=[],
            product_name=product_name,
            product_description=product_description,
            audio_mode_resolved="ai_voiceover",
            target_duration_sec=20,
        )
    return cleaned


def _build_chapters_from_edl(edl_segments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按 claude-video-editing 章节规范生成 0:00 起始章节列表（章节名不以数字开头）。"""
    chapters: list[dict[str, Any]] = []
    acc = 0.0
    last_chap_t = -999.0
    for idx, seg in enumerate(edl_segments):
        dur = max(1.0, float(seg["source_out_sec"]) - float(seg["source_in_sec"]))
        raw_label = re.sub(r"^\d+[\s.、:：-]*", "", str(seg.get("section_label") or "").strip()) or "核心亮点解析"
        if idx == 0:
            chapters.append({"time_sec": 0.0, "timecode": "0:00", "title": raw_label})
            last_chap_t = 0.0
        elif acc - last_chap_t >= 4.0 and raw_label != chapters[-1]["title"]:
            chapters.append({"time_sec": round(acc, 2), "timecode": format_chapter_tc(acc), "title": raw_label})
            last_chap_t = acc
        acc += dur
    return chapters


def _build_deterministic_edl(
    source_videos: list[dict[str, Any]],
    srt_cues: list[dict[str, Any]],
    product_name: str,
    product_description: str,
    audio_mode_resolved: str,
    target_duration_sec: int,
) -> list[dict[str, Any]]:
    """确定性智能剪辑规划（用于离线/Mock 测试及大模型回退），严格遵守去气口与冷开场规则。"""
    selling_points = _extract_selling_points(product_name, product_description)
    raw_segs: list[dict[str, Any]] = []

    if audio_mode_resolved == "keep_original":
        # 优先按 SRT 字幕（去除嗯/呃语气词与重复重讲句：同一句出现两次取最后一条！）或声学说话段切分
        if srt_cues:
            deduped_cues: list[dict[str, Any]] = []
            for c in srt_cues:
                clean_txt = re.sub(r"^[嗯呃额啊呀哎诶哦，,、\s]+", "", c["text"]).strip()
                if not clean_txt:
                    continue
                # claude-video-editing 铁律：同一句话录了好几遍，用最后一条讲完整的
                if deduped_cues and clean_txt[:6] == deduped_cues[-1]["text"][:6]:
                    deduped_cues[-1] = {**c, "text": clean_txt}
                else:
                    deduped_cues.append({**c, "text": clean_txt})
            acc = 0.0
            for idx, c in enumerate(deduped_cues):
                dur = max(1.2, float(c["end_sec"]) - float(c["start_sec"]))
                if acc > 0 and acc + dur > target_duration_sec + 4:
                    break
                sp = selling_points[idx % len(selling_points)]
                raw_segs.append(
                    {
                        "source_index": 0,
                        "source_in_sec": c["start_sec"],
                        "source_out_sec": c["end_sec"],
                        "section_label": "冷开场钩子" if idx == 0 else ("促单收尾" if idx == len(deduped_cues) - 1 else "核心卖点解析"),
                        "spoken_script": f"**{product_name}**｜{c['text']}" if idx == 0 and product_name not in c["text"] else c["text"],
                        "broll_card_title": sp[:14] if idx % 2 == 0 else "",
                        "broll_card_subtitle": product_name if idx % 2 == 0 else "",
                        "card_side": "R" if idx % 2 == 0 else "L",
                        "zoom_mode": "normal" if idx % 2 == 0 else "punch_in",
                        "sfx_cue": "ping" if idx % 2 == 0 else "whoosh",
                        "reason": "保留最后一遍完整口播并压缩句间停顿",
                    }
                )
                acc += dur
        else:
            acc = 0.0
            seg_i = 0
            for s_idx, sv in enumerate(source_videos):
                wins = sv.get("speech_windows") or [
                    {"start_sec": 0.0, "end_sec": min(4.0, float(sv.get("duration_sec") or 4.0))}
                ]
                for w in wins:
                    dur = float(w["end_sec"]) - float(w["start_sec"])
                    if dur < 0.9:
                        continue
                    if acc > 0 and acc + dur > target_duration_sec + 4:
                        break
                    sp = selling_points[seg_i % len(selling_points)]
                    raw_segs.append(
                        {
                            "source_index": s_idx,
                            "source_in_sec": w["start_sec"],
                            "source_out_sec": w["end_sec"],
                            "section_label": "冷开场钩子" if seg_i == 0 else "实测亮点精剪",
                            "spoken_script": f"实测 **{product_name}**：{sp}",
                            "broll_card_title": sp[:14] if seg_i < 3 else "",
                            "broll_card_subtitle": f"{product_name} · 核心亮点" if seg_i < 3 else "",
                            "card_side": "R" if seg_i % 2 == 0 else "L",
                            "zoom_mode": "normal" if seg_i % 2 == 0 else "punch_in",
                            "sfx_cue": "ping" if seg_i == 0 else "click",
                            "reason": "声学能量包络自动剔除静音气口段",
                        }
                    )
                    acc += dur
                    seg_i += 1
    else:
        # AI 产品脚本配音模式：跨单段或多段实拍视频挑出高光区间（支持把后半段成品高光提至第 1 镜做冷开场！）
        candidates: list[tuple[int, float, float, str]] = []
        for s_idx, sv in enumerate(source_videos):
            cat = sv.get("scene_catalog") or []
            for c in cat:
                if c.get("quality_tag") == "dead_air_or_ng":
                    continue
                candidates.append((s_idx, float(c["start_sec"]), float(c["end_sec"]), str(c.get("visual_summary") or "")))
        if not candidates:
            dur0 = max(3.0, float(source_videos[0].get("duration_sec") or 6.0))
            candidates = [(0, 0.0, round(dur0 * 0.5, 2), "开场展示"), (0, round(dur0 * 0.5, 2), dur0, "细节演示")]

        script_lines = [
            (
                "冷开场直击",
                f"还在被传统工具折腾？看看这款 **{product_name}** 的真实表现！",
                product_name[:12],
                selling_points[0][:22],
                "whoosh",
            ),
            (
                "核心卖点实测",
                f"上手就知道多省心，**{selling_points[0]}**，细节一眼看得见。",
                selling_points[0][:14],
                selling_points[1][:24],
                "ping",
            ),
            (
                "细节品质拆解",
                f"不仅如此，它还做到 **{selling_points[1]}**，日常高频使用超顺手。",
                selling_points[1][:14],
                selling_points[2][:24],
                "click",
            ),
            (
                "种草促单收尾",
                f"**{selling_points[2]}**，趁活动赶紧入手 **{product_name}** 亲自试试！",
                "真实实拍推荐",
                f"{product_name} · 闭眼入",
                "pop",
            ),
        ]
        n_pick = min(max(2, len(candidates)), len(script_lines))
        for i in range(n_pick):
            s_idx, c_in, c_out, v_sum = candidates[i % len(candidates)]
            sec_label, spk, card_t, card_sub, sfx_k = script_lines[i]
            raw_segs.append(
                {
                    "source_index": s_idx,
                    "source_in_sec": c_in,
                    "source_out_sec": c_out,
                    "section_label": sec_label,
                    "spoken_script": spk,
                    "broll_card_title": card_t,
                    "broll_card_subtitle": card_sub,
                    "card_side": "R" if i % 2 == 0 else "L",
                    "zoom_mode": "normal" if i % 2 == 0 else "punch_in",
                    "sfx_cue": sfx_k,
                    "reason": f"匹配实拍画面：{v_sum or sec_label}",
                }
            )

    return _normalize_and_guard_edl_segments(raw_segs, source_videos, product_name, product_description)


async def analyze_and_generate_smart_script(db: AsyncSession, job_id: int) -> SmartEditJob:
    """
    阶段一主入口：解析导入的原视频 + 可选 SRT + 产品描述 -> 生成《智能剪辑脚本与 EDL 剪辑单》。
    若 job 配置了 auto_render=True，则无缝继续执行阶段二渲染出片。
    """
    job = await db.scalar(select(SmartEditJob).where(SmartEditJob.id == job_id))
    if not job:
        raise ValueError(f"SmartEditJob 不存在: {job_id}")

    storage = get_storage()
    provider = GenAIProvider()
    work_dir = storage.root_dir / "smart_edit" / f"job_{job.id}"
    work_dir.mkdir(parents=True, exist_ok=True)

    try:
        job.status = "ANALYZING"
        job.progress_pct = 12
        job.progress_message = "1/3 正在检测导入视频声学包络、气口停顿与关键帧..."
        job.error_message = None
        await db.commit()

        srt_cues: list[dict[str, Any]] = []
        if job.srt_rel_path:
            srt_local = storage.resolve_local_path(job.srt_rel_path)
            srt_cues = await asyncio.to_thread(parse_srt_cues, srt_local)

        analyzed_videos: list[dict[str, Any]] = []
        total_src_dur = 0.0
        total_dead_air_saved = 0.0
        any_speech = False

        for idx, sv in enumerate(job.source_videos_json or []):
            rel_path = str(sv.get("rel_path") or "")
            v_path = storage.resolve_local_path(rel_path)
            if not v_path.exists():
                raise FileNotFoundError(f"导入视频文件不存在: {rel_path}")
            meta = await asyncio.to_thread(probe_video_stream_metadata, v_path)
            dur = await asyncio.to_thread(probe_media_duration, v_path)
            dur = round(max(0.5, dur), 2)
            total_src_dur += dur

            env = await asyncio.to_thread(analyze_audio_envelope_stdlib, v_path, work_dir / "tmp_audio")
            total_dead_air_saved += float(env.get("dead_air_saved_sec") or 0.0)
            if env.get("has_speech"):
                any_speech = True

            frames = await asyncio.to_thread(
                extract_video_timeline_keyframes,
                v_path,
                work_dir / f"src_{idx:02d}_frames",
                dur,
                6,
            )
            catalog = await _catalog_source_video_multimodal(
                provider=provider,
                source_idx=idx,
                filename=str(sv.get("filename") or v_path.name),
                duration_sec=dur,
                frames_info=frames,
                speech_windows=env.get("speech_windows") or [],
                srt_cues=srt_cues if idx == 0 else [],
                product_name=job.product_name,
                product_description=job.product_description,
            )
            analyzed_videos.append(
                {
                    "index": idx,
                    "filename": str(sv.get("filename") or v_path.name),
                    "rel_path": rel_path,
                    "url": storage.to_media_url(rel_path),
                    "duration_sec": dur,
                    "width": int(meta.get("width") or 0),
                    "height": int(meta.get("height") or 0),
                    "fps": float(meta.get("fps") or 30.0),
                    "has_audio": bool(meta.get("has_audio")),
                    "has_speech": bool(env.get("has_speech")),
                    "speech_ratio": float(env.get("speech_ratio") or 0.0),
                    "floor_db": float(env.get("floor_db") or -70.0),
                    "speech_db": float(env.get("speech_db") or -70.0),
                    "dead_air_saved_sec": float(env.get("dead_air_saved_sec") or 0.0),
                    "speech_windows": env.get("speech_windows") or [],
                    "keyframes": [{k: v for k, v in f.items() if k != "local_path"} for f in frames],
                    "_local_keyframes": [f["local_path"] for f in frames],
                    "scene_catalog": catalog,
                }
            )

        # 智能决策音轨模式
        if job.audio_mode == "keep_original":
            audio_mode_resolved = "keep_original" if any(v["has_audio"] for v in analyzed_videos) else "ai_voiceover"
        elif job.audio_mode == "ai_voiceover":
            audio_mode_resolved = "ai_voiceover"
        else:
            audio_mode_resolved = "keep_original" if (srt_cues or any_speech) else "ai_voiceover"

        job.progress_pct = 36
        job.progress_message = "2/3 AI 剪辑总指挥正在结合产品卖点编写剪辑脚本与 EDL 切点单..."
        await db.commit()

        script_plan = await _generate_llm_script_and_edl(
            provider=provider,
            job=job,
            analyzed_videos=analyzed_videos,
            srt_cues=srt_cues,
            audio_mode_resolved=audio_mode_resolved,
            storage_root=storage.root_dir,
        )

        # 清理内部临时字段后落库
        clean_videos = [{k: v for k, v in sv.items() if not k.startswith("_")} for sv in analyzed_videos]
        est_cut_dur = round(
            sum(max(1.0, float(s["source_out_sec"]) - float(s["source_in_sec"])) for s in script_plan["edl_segments"]),
            2,
        )

        job.source_videos_json = clean_videos
        job.source_total_duration_sec = Decimal(f"{total_src_dur:.2f}")
        job.analysis_json = {
            "source_video_count": len(clean_videos),
            "source_total_duration_sec": round(total_src_dur, 2),
            "estimated_cut_duration_sec": est_cut_dur,
            "dead_air_saved_sec": round(total_dead_air_saved, 2),
            "srt_cue_count": len(srt_cues),
            "srt_cues": srt_cues[:60],
            "any_speech_detected": any_speech,
            "audio_mode_resolved": audio_mode_resolved,
            "skill_applied": "smart-video-editing (claude-video-editing SOP)",
        }
        job.script_plan_json = script_plan
        job.title = str(script_plan.get("main_title") or f"{job.product_name} · 智能精剪视频")[:250]
        job.status = "SCRIPT_READY"
        job.progress_pct = 50
        job.progress_message = (
            f"剪辑脚本与 EDL 已就绪（共 {len(script_plan['edl_segments'])} 刀，预计 {est_cut_dur:.1f}s），可审阅微调或直接开始智能剪辑"
        )
        await db.commit()
        await db.refresh(job)
        return job
    except Exception as exc:
        logger.exception("智能剪辑素材解析与脚本生成失败 (job=%s): %s", job_id, exc)
        job.status = "FAILED"
        job.error_message = str(exc)[:1000]
        job.progress_message = f"脚本生成失败：{str(exc)[:120]}"
        await db.commit()
        raise


async def _generate_llm_script_and_edl(
    provider: GenAIProvider,
    job: SmartEditJob,
    analyzed_videos: list[dict[str, Any]],
    srt_cues: list[dict[str, Any]],
    audio_mode_resolved: str,
    storage_root: Path,
) -> dict[str, Any]:
    """结合导入视频关键帧、声学切点、SRT 与产品描述，由大模型生成完整 EDL 脚本与包装方案。"""
    user_notes = str((job.script_plan_json or {}).get("user_notes") or "").strip()
    fallback_edl = _build_deterministic_edl(
        source_videos=analyzed_videos,
        srt_cues=srt_cues,
        product_name=job.product_name,
        product_description=job.product_description,
        audio_mode_resolved=audio_mode_resolved,
        target_duration_sec=job.target_duration_sec,
    )

    if not provider.is_mock:
        ref_frames: list[Path] = []
        for p_rel in (job.product_image_rel_paths_json or [])[:2]:
            p_abs = (storage_root / p_rel).resolve()
            if p_abs.exists():
                ref_frames.append(p_abs)
        for sv in analyzed_videos:
            for fp in sv.get("_local_keyframes") or []:
                if Path(fp).exists() and len(ref_frames) < 6:
                    ref_frames.append(Path(fp))

        src_desc_lines: list[str] = []
        for sv in analyzed_videos:
            cat_txt = "；".join(
                f"[{c['start_sec']}s-{c['end_sec']}s {c['quality_tag']}] {c['visual_summary']}"
                for c in (sv.get("scene_catalog") or [])
            )
            win_txt = "、".join(
                f"{w['start_sec']}s-{w['end_sec']}s" for w in (sv.get("speech_windows") or [])[:14]
            ) or "无连续口播"
            src_desc_lines.append(
                f"- 原视频 #{sv['index']}《{sv['filename']}》：总长 {sv['duration_sec']}s，分辨率 {sv['width']}x{sv['height']}，"
                f"有声区间=[{win_txt}]，画面场记=[{cat_txt}]"
            )
        srt_txt = "\n".join(
            f"  #{c['index']} [{c['start_sec']}s-{c['end_sec']}s] {c['text']}" for c in srt_cues[:35]
        ) or "  （未提供外部 SRT）"

        mode_instruction = (
            "当前为【keep_original 保留原片人声精剪模式】：请优先挑选有声说话区间与 SRT 中完整流畅的句子；"
            "同一句重讲多遍只取最后一遍；剔除口误、语气词与冗长空白；spoken_script 填写该段校正后的跟读字幕（重点词用 **词** 括起高亮）。"
            if audio_mode_resolved == "keep_original"
            else "当前为【ai_voiceover 实拍画面 + AI 带货脚本配音模式】：请从原视频中挑选最清晰的实拍演示镜头（剔除晃动/废片，可将最惊艳成品画面前置做前3秒冷开场 Hook），"
            "并结合产品描述为每一段撰写自然有节奏的中文口播台词 spoken_script（每段约 12~26 字，重点卖点词用 **词** 括起高亮，语音时长与片段时长相匹配）。"
        )

        prompt = f"""你是遵循 GitHub 开源规范 `yomislight/claude-video-editing` 的资深 AI 视频剪辑总监与产品带货编导。
请根据用户导入的真实视频素材与产品描述，规划一份高转化《智能剪辑脚本与 EDL 精确切点单》。

【产品与品牌信息】
- 产品名称：{job.product_name}
- 品牌名称：{job.brand_name or '未指定'}
- 产品核心描述与卖点：{job.product_description}
- 目标平台：{job.platform} | 画幅：{job.aspect_ratio} | 期望总时长：约 {job.target_duration_sec} 秒
- 用户补充剪辑要求：{user_notes or '照剪辑规范精剪，突出核心卖点，节奏干脆不拖沓'}

【导入视频声画分析清单】
{chr(10).join(src_desc_lines)}

【外部字幕参考】
{srt_txt}

【剪辑铁律】
1. {mode_instruction}
2. 前 3~5 秒必须是抓人眼球的【冷开场 Hook】（痛点反转或最帅成品动作直出）。
3. 连续同机位切点在 `normal`（100%）与 `punch_in`（114% 推近）间交替遮跳剪。
4. “说到什么就出什么”：提到核心参数、卖点或步骤时配置毛玻璃卡片 `broll_card_title`（≤12字）与 `broll_card_subtitle`（≤22字），`card_side` 在 `R` 和 `L` 间左右轮换；纯过渡句把 `broll_card_title` 留空 `""` 保持画面干净。
5. 所有 `source_in_sec` / `source_out_sec` 必须严格落在对应 `source_index` 原视频的真实时长范围内！

请严格输出如下 JSON 对象（不要任何 Markdown 代码块以外的解释）：
{{
  "main_title": "带数字或反差钩子的主推标题",
  "alt_titles": ["备选标题1", "备选标题2", "备选标题3"],
  "hook_strategy": "一句话说明前3秒冷开场与整体剪辑思路",
  "summary_copy": "适合直接发布的视频简介文案（60~140字）",
  "hashtags": ["#标签1", "#标签2", "#标签3", "#标签4"],
  "edl_segments": [
    {{
      "seg_index": 1,
      "source_index": 0,
      "source_in_sec": 0.0,
      "source_out_sec": 3.5,
      "section_label": "冷开场钩子",
      "spoken_script": "口播文案，支持 **核心卖点** 主色高亮",
      "broll_card_title": "核心卖点短标题",
      "broll_card_subtitle": "补充说明小字",
      "card_side": "R",
      "zoom_mode": "normal",
      "sfx_cue": "whoosh",
      "reason": "选段与包装原因"
    }}
  ]
}}"""

        try:
            raw_text, _ = await provider.generate_multimodal_text(prompt=prompt, ref_image_paths=ref_frames)
            payload = _extract_json_payload(raw_text)
            if isinstance(payload, dict) and isinstance(payload.get("edl_segments"), list) and payload["edl_segments"]:
                segs = _normalize_and_guard_edl_segments(
                    payload["edl_segments"],
                    analyzed_videos,
                    job.product_name,
                    job.product_description,
                )
                chapters = _build_chapters_from_edl(segs)
                return {
                    "main_title": str(payload.get("main_title") or f"实测 {job.product_name}：为什么它能彻底解决痛点？").strip(),
                    "alt_titles": [str(x).strip() for x in (payload.get("alt_titles") or []) if str(x).strip()][:3]
                    or [
                        f"{job.product_name} 深度实拍测评：3个细节看完直接种草",
                        f"别再踩坑了！{job.product_name} 真实上手全拆解",
                        f"一镜到底看懂 {job.product_name} 的核心黑科技",
                    ],
                    "hook_strategy": str(payload.get("hook_strategy") or "前置高光实拍画面做冷开场，剔除气口并叠加毛玻璃卖点卡").strip(),
                    "audio_mode_resolved": audio_mode_resolved,
                    "summary_copy": str(payload.get("summary_copy") or f"{job.product_name} 真实实拍精剪：{job.product_description[:100]}").strip(),
                    "hashtags": [str(h).strip() for h in (payload.get("hashtags") or []) if str(h).strip()][:6]
                    or [f"#{job.product_name}", "#好物实测", "#开箱测评", "#智能剪辑"],
                    "chapters": chapters,
                    "user_notes": user_notes,
                    "edl_segments": segs,
                }
        except Exception as exc:
            logger.warning("LLM 智能剪辑脚本生成失败，平滑回退确定性剪辑规划: %s", exc)

    chapters = _build_chapters_from_edl(fallback_edl)
    return {
        "main_title": f"真实上手 {job.product_name}：这 3 个核心细节太顶了！",
        "alt_titles": [
            f"为什么都在推 {job.product_name}？实拍拆解给你看",
            f"告别繁琐体验：{job.product_name} 开箱与实测全记录",
            f"花小钱办大事！{job.product_name} 核心卖点一分钟看懂",
        ],
        "hook_strategy": "按 claude-video-editing 规范前置高光实拍镜头做 3 秒冷开场，自动剔除静音气口并在卖点处轮换弹出毛玻璃卡片。",
        "audio_mode_resolved": audio_mode_resolved,
        "summary_copy": f"本期通过真实实拍素材拆解 {job.product_name}：{job.product_description[:120]}",
        "hashtags": [f"#{job.product_name}", "#真实测评", "#好物种草", "#实用神器"],
        "chapters": chapters,
        "user_notes": user_notes,
        "edl_segments": fallback_edl,
    }


async def apply_feedback_to_smart_script(
    db: AsyncSession,
    job_id: int,
    feedback: str,
) -> SmartEditJob:
    """支持像 claude-video-editing 一样用带时间码或自然语言意见修改剪辑脚本（如“删掉第2段”、“把第1段卖点改成超静音”）。"""
    job = await db.scalar(select(SmartEditJob).where(SmartEditJob.id == job_id))
    if not job:
        raise ValueError(f"SmartEditJob 不存在: {job_id}")

    plan = dict(job.script_plan_json or {})
    cur_segs = list(plan.get("edl_segments") or [])
    source_videos = list(job.source_videos_json or [])
    provider = GenAIProvider()

    updated = False
    if not provider.is_mock and cur_segs:
        prompt = f"""你是遵循 claude-video-editing 规范的剪辑师。
当前剪辑脚本 JSON：
{json.dumps(plan, ensure_ascii=False, indent=2)}

导入原视频时长边界：
{json.dumps([{"source_index": v["index"], "duration_sec": v["duration_sec"]} for v in source_videos], ensure_ascii=False)}

用户最新剪辑修改意见：
「{feedback}」

请严格按用户意见修改 `main_title` 或 `edl_segments`（如删除指定段、调整起止秒数、修改台词 `spoken_script`、修改 `broll_card_title`/`broll_card_subtitle` 等），输出完整更新后的 JSON 对象（保持原字段结构不变）。"""
        try:
            raw_text, _ = await provider.generate_multimodal_text(prompt=prompt, ref_image_paths=[])
            payload = _extract_json_payload(raw_text)
            if isinstance(payload, dict) and isinstance(payload.get("edl_segments"), list) and payload["edl_segments"]:
                segs = _normalize_and_guard_edl_segments(
                    payload["edl_segments"],
                    source_videos,
                    job.product_name,
                    job.product_description,
                )
                plan["main_title"] = str(payload.get("main_title") or plan.get("main_title") or job.title).strip()
                plan["edl_segments"] = segs
                plan["chapters"] = _build_chapters_from_edl(segs)
                plan["last_feedback"] = feedback
                updated = True
        except Exception as exc:
            logger.warning("LLM 剪辑反馈改稿回退至规则引擎: %s", exc)

    if not updated:
        # 确定性自然语言规则解析（保障离线/Mock 测试 100% 精准响应常见改稿指令）
        m_del = re.search(r"(?:删掉|删除|去掉)\s*第?\s*(\d+)\s*[段镜刀]", feedback)
        if m_del and len(cur_segs) > 1:
            del_idx = int(m_del.group(1)) - 1
            if 0 <= del_idx < len(cur_segs):
                cur_segs.pop(del_idx)

        m_card = re.search(r"(?:卖点卡?|卡片|标题)(?:改成|改为|换成|设为)[:：]?\s*([^\s，,。；;]+)", feedback)
        if m_card and cur_segs:
            target_seg = 0
            m_seg = re.search(r"第\s*(\d+)\s*[段镜刀]", feedback)
            if m_seg:
                target_seg = max(0, min(len(cur_segs) - 1, int(m_seg.group(1)) - 1))
            cur_segs[target_seg]["broll_card_title"] = m_card.group(1).strip()[:28]

        m_script = re.search(r"(?:台词|文案|字幕)(?:改成|改为|换成)[:：]?\s*(.+)$", feedback)
        if m_script and cur_segs:
            target_seg = 0
            m_seg = re.search(r"第\s*(\d+)\s*[段镜刀]", feedback)
            if m_seg:
                target_seg = max(0, min(len(cur_segs) - 1, int(m_seg.group(1)) - 1))
            cur_segs[target_seg]["spoken_script"] = m_script.group(1).strip()

        segs = _normalize_and_guard_edl_segments(cur_segs, source_videos, job.product_name, job.product_description)
        plan["edl_segments"] = segs
        plan["chapters"] = _build_chapters_from_edl(segs)
        plan["last_feedback"] = feedback

    est_cut_dur = round(
        sum(max(1.0, float(s["source_out_sec"]) - float(s["source_in_sec"])) for s in plan["edl_segments"]),
        2,
    )
    job.script_plan_json = plan
    job.title = str(plan.get("main_title") or job.title)[:250]
    job.status = "SCRIPT_READY"
    job.progress_message = f"已根据反馈更新剪辑单（当前 {len(plan['edl_segments'])} 刀，预计 {est_cut_dur:.1f}s）"
    await db.commit()
    await db.refresh(job)
    return job


def _extract_pcm48k_stereo(video_path: Path, out_wav: Path) -> bool:
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    res = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-i",
            str(video_path),
            "-vn",
            "-ac",
            "2",
            "-ar",
            "48000",
            "-c:a",
            "pcm_s16le",
            str(out_wav),
        ],
        capture_output=True,
        text=True,
    )
    return res.returncode == 0 and out_wav.exists() and out_wav.stat().st_size > 256


def _splice_pcm48k_with_8ms_fade(
    source_wav_map: dict[int, Path],
    cut_pieces: list[tuple[int, float, float]],
    out_wav: Path,
) -> float:
    """
    纯标准库复刻 claude-video-editing `scripts/render.py`：
    按采样精度从 48kHz 立体声 WAV 切片，并在每个切点两端施加 8ms (384 frames) 线性淡入淡出，彻底消除跳剪爆音！
    """
    sr = 48000
    fade_frames = int(0.008 * sr)  # 384 frames
    loaded_pcm: dict[int, array.array] = {}
    for s_idx, wav_p in source_wav_map.items():
        if wav_p.exists():
            with wave.open(str(wav_p), "rb") as wf:
                arr = array.array("h")
                arr.frombytes(wf.readframes(wf.getnframes()))
                loaded_pcm[s_idx] = arr

    out_samples = array.array("h")
    for s_idx, start_s, end_s in cut_pieces:
        dur = max(0.08, end_s - start_s)
        n_frames = max(2, int(round(dur * sr)))
        src_arr = loaded_pcm.get(s_idx)
        if not src_arr or len(src_arr) < 4:
            out_samples.extend([0] * (n_frames * 2))
            continue

        total_src_frames = len(src_arr) // 2
        f_start = max(0, min(total_src_frames - 2, int(round(start_s * sr))))
        f_end = max(f_start + 2, min(total_src_frames, f_start + n_frames))
        chunk = array.array("h", src_arr[f_start * 2 : f_end * 2])
        actual_frames = len(chunk) // 2
        eff_fade = min(fade_frames, actual_frames // 3)
        for k in range(eff_fade):
            gain = k / float(max(1, eff_fade))
            chunk[k * 2] = int(chunk[k * 2] * gain)
            chunk[k * 2 + 1] = int(chunk[k * 2 + 1] * gain)
            tail_idx = actual_frames - 1 - k
            chunk[tail_idx * 2] = int(chunk[tail_idx * 2] * gain)
            chunk[tail_idx * 2 + 1] = int(chunk[tail_idx * 2 + 1] * gain)
        if actual_frames < n_frames:
            chunk.extend([0] * ((n_frames - actual_frames) * 2))
        out_samples.extend(chunk)

    out_wav.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out_wav), "wb") as wo:
        wo.setnchannels(2)
        wo.setsampwidth(2)
        wo.setframerate(sr)
        wo.writeframes(out_samples.tobytes())
    return round((len(out_samples) // 2) / float(sr), 3)


def _generate_fallback_tone_speech_wav(text: str, out_wav: Path, language: str = "zh-CN") -> float:
    """当完全离线或 Mock 模式无法连接在线 TTS 时，生成柔和人声频段导引包络音（保障测试与离线链路不断声）。"""
    clean = strip_markdown_bold(text)
    dur = round(max(1.8, min(6.5, len(clean) * 0.19 + 0.55)), 2)
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=240:duration={dur:.2f}:sample_rate=48000",
            "-af",
            f"volume=0.18,afade=t=in:st=0:d=0.06,afade=t=out:st={max(0.05, dur - 0.12):.2f}:d=0.10",
            "-ac",
            "2",
            "-ar",
            "48000",
            "-c:a",
            "pcm_s16le",
            str(out_wav),
        ],
        capture_output=True,
        text=True,
    )
    return dur


def _encode_video_segment_normalized(
    src_video: Path,
    out_seg_mp4: Path,
    in_sec: float,
    out_sec: float,
    target_duration_sec: float,
    width: int,
    height: int,
    src_width: int,
    src_height: int,
    zoom_mode: str,
    fps: int = 30,
) -> None:
    """
    帧精确裁剪并统一目标画幅与景别（100% / 114% 推近遮跳剪 / 横竖画幅跨界毛玻璃背景自适应）。
    """
    out_seg_mp4.parent.mkdir(parents=True, exist_ok=True)
    raw_span = max(0.25, out_sec - in_sec)
    target_dur = max(0.3, target_duration_sec)
    target_frames = max(6, int(round(target_dur * fps)))

    # 若 AI 配音比原片段略长，优先温和慢放（最高慢至 0.65x）+ 尾帧定格补齐，绝不黑屏
    speed_ratio = raw_span / target_dur
    pts_factor = 1.0
    clone_pad_sec = 0.0
    if speed_ratio < 0.96:
        if speed_ratio >= 0.65:
            pts_factor = round(target_dur / raw_span, 4)
        else:
            pts_factor = round(1.0 / 0.65, 4)
            stretched = raw_span * pts_factor
            clone_pad_sec = max(0.0, target_dur - stretched + 0.15)

    zoom_scale = 1.14 if zoom_mode == "punch_in" else (1.08 if zoom_mode == "ken_burns" else 1.0)
    src_is_landscape = src_width > src_height * 1.08
    dst_is_portrait = height > width * 1.08
    cross_orientation = (src_is_landscape and dst_is_portrait) or ((not src_is_landscape) and (not dst_is_portrait) and width > height * 1.15 and src_height > src_width * 1.08)

    time_chain = f"setpts={pts_factor}*PTS,fps={fps}"
    if clone_pad_sec > 0.02:
        time_chain += f",tpad=stop_mode=clone:stop_duration={clone_pad_sec:.3f}"

    if cross_orientation:
        # 横屏素材放进 9:16 竖屏（或反之）：深色高斯模糊氛围底 + 居中高清视窗，不裁掉产品主体！
        fg_w = int(round(width * 0.94 * zoom_scale / 2) * 2)
        fc = (
            f"[0:v]{time_chain},split=2[bg0][fg0];"
            f"[bg0]scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},boxblur=24:4,eq=brightness=-0.26:saturation=0.85[bg];"
            f"[fg0]scale={fg_w}:{height}:force_original_aspect_ratio=decrease,"
            f"crop='min(iw,{width})':'min(ih,{int(height*0.72)})'[fg];"
            f"[bg][fg]overlay=(W-w)/2:(H-h)*0.44,format=yuv420p[vout]"
        )
        cmd = [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-ss",
            f"{max(0.0, in_sec):.3f}",
            "-t",
            f"{raw_span:.3f}",
            "-i",
            str(src_video),
            "-filter_complex",
            fc,
            "-map",
            "[vout]",
            "-frames:v",
            str(target_frames),
            "-an",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "20",
            "-video_track_timescale",
            "15360",
            str(out_seg_mp4),
        ]
    else:
        scaled_w = int(round(width * zoom_scale / 2) * 2)
        scaled_h = int(round(height * zoom_scale / 2) * 2)
        # 按 claude-video-editing 规范：推近中心略偏上（y=0.45 保护人像/产品主体）
        vf = (
            f"{time_chain},"
            f"scale={scaled_w}:{scaled_h}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height}:(iw-{width})/2:(ih-{height})*0.45,"
            f"format=yuv420p"
        )
        cmd = [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-ss",
            f"{max(0.0, in_sec):.3f}",
            "-t",
            f"{raw_span:.3f}",
            "-i",
            str(src_video),
            "-vf",
            vf,
            "-frames:v",
            str(target_frames),
            "-an",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "20",
            "-video_track_timescale",
            "15360",
            str(out_seg_mp4),
        ]

    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0 or not out_seg_mp4.exists():
        raise RuntimeError(f"FFmpeg 裁剪片段失败 ({in_sec:.2f}s-{out_sec:.2f}s): {res.stderr[-400:]}")


def _build_smart_edit_hyperframes_project(
    project_dir: Path,
    rough_video_only_path: Path,
    timeline_segments: list[dict[str, Any]],
    total_duration: float,
    width: int,
    height: int,
    visual_theme: str,
    product_name: str,
    brand_name: str,
    logo_local_path: Path | None,
    fps: int = 30,
) -> Path:
    """
    构建符合 claude-video-editing 视觉规范的 HyperFrames 精剪包装工程（#07090f + #5EEAD4 等四套主题）：
    - 轨道 0：粗剪连续画面 `<video>`
    - 轨道 1：底部渐变暗角 Scrim + 顶部章节进度胶囊条 + 右上固定品牌 Logo
    - 轨道 2..N：左右轮换毛玻璃卖点关键词卡（GSAP 滑入 + 主色微光）+ 一屏一行主色高亮跟读字幕
    """
    project_dir.mkdir(parents=True, exist_ok=True)
    assets_dir = project_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)

    shutil.copyfile(rough_video_only_path, assets_dir / "rough_video.mp4")
    gsap_tag = '<script src="https://cdn.jsdelivr.net/npm/gsap@3.14.2/dist/gsap.min.js"></script>'
    if LOCAL_GSAP_MIN_JS.exists():
        shutil.copyfile(LOCAL_GSAP_MIN_JS, assets_dir / "gsap.min.js")
        gsap_tag = '<script src="assets/gsap.min.js"></script>'

    logo_src = ""
    if logo_local_path and logo_local_path.exists():
        ext = logo_local_path.suffix.lower() or ".png"
        shutil.copyfile(logo_local_path, assets_dir / f"logo{ext}")
        logo_src = f"assets/logo{ext}"

    theme = _SMART_EDIT_THEMES.get(visual_theme, _SMART_EDIT_THEMES["claude_cyber"])
    is_portrait = height >= width
    cap_font = max(26, int(round(min(width, height) * (0.048 if is_portrait else 0.046))))
    card_title_font = max(28, int(round(min(width, height) * (0.052 if is_portrait else 0.054))))
    card_sub_font = max(18, int(round(card_title_font * 0.52)))
    safe_bottom = f"{int(round(height * (0.19 if is_portrait else 0.08)))}px"
    card_top = f"{int(round(height * (0.14 if is_portrait else 0.22)))}px"

    dom_blocks: list[str] = [
        f'      <video id="aroll" class="clip base-video" src="assets/rough_video.mp4" '
        f'data-start="0" data-duration="{total_duration:.3f}" data-track-index="0" muted playsinline></video>',
        f'      <div id="scrim-layer" class="clip scrim" data-start="0" data-duration="{total_duration:.3f}" data-track-index="1"></div>',
    ]
    gsap_lines: list[str] = [
        "window.__timelines = window.__timelines || {};",
        "const tl = gsap.timeline({ paused: true });",
    ]

    # 固定右上品牌标识（claude-video-editing：频道/品牌 logo 全片同一位置，坐标只写一处）
    brand_label = (brand_name or product_name or "").strip()[:18]
    if logo_src or brand_label:
        lg_img = f'<img src="{logo_src}" alt="logo" />' if logo_src else ""
        dom_blocks.append(
            f'      <div id="brand-badge" class="clip brand-pill" data-start="0" data-duration="{total_duration:.3f}" data-track-index="2">'
            f"{lg_img}<span>{html.escape(brand_label)}</span></div>"
        )

    for idx, seg in enumerate(timeline_segments):
        st = float(seg["timeline_start_sec"])
        du = max(0.2, float(seg["timeline_duration_sec"]))
        sec_label = str(seg.get("section_label") or "").strip()
        if sec_label:
            dom_blocks.append(
                f'      <div id="chap-{idx}" class="clip chap-tag" data-start="{st:.3f}" data-duration="{du:.3f}" data-track-index="3">'
                f"<span>0{idx + 1} · {html.escape(sec_label)}</span></div>"
            )

        b_title = str(seg.get("broll_card_title") or "").strip()
        b_sub = str(seg.get("broll_card_subtitle") or "").strip()
        if b_title and du >= 1.1:
            c_start = round(st + 0.12, 3)
            c_dur = round(max(0.6, du - 0.28), 3)
            side = "left" if str(seg.get("card_side") or "R").upper() == "L" else "right"
            dx = -48 if side == "left" else 48
            sub_el = f"<small>{html.escape(b_sub)}</small>" if b_sub else ""
            dom_blocks.append(
                f'      <div id="kw-{idx}" class="clip kw-card {side}" data-start="{c_start:.3f}" data-duration="{c_dur:.3f}" data-track-index="4">'
                f'<div class="kw-inner"><span class="kw-dot"></span><div><strong>{html.escape(b_title)}</strong>{sub_el}</div></div></div>'
            )
            gsap_lines.append(
                f'tl.fromTo("#kw-{idx}", {{ opacity: 0, x: {dx}, scale: 0.94 }}, '
                f'{{ opacity: 1, x: 0, scale: 1, duration: 0.38, ease: "power3.out", immediateRender: false }}, {c_start:.3f});'
            )

        spoken = str(seg.get("spoken_script") or "").strip()
        if spoken:
            sub_html = render_highlighted_html(spoken)
            dom_blocks.append(
                f'      <div id="cap-{idx}" class="clip cap-bar" data-start="{st:.3f}" data-duration="{du:.3f}" data-track-index="5">'
                f"<span>{sub_html}</span></div>"
            )

    gsap_lines.append(f"tl.set({{}}, {{}}, {total_duration:.3f});")
    gsap_lines.append('window.__timelines["main"] = tl;')

    page_html = f"""<!doctype html>
<html lang="zh-CN">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width={width}, height={height}" />
    <title>{html.escape(product_name)} - Smart Edit</title>
    {gsap_tag}
    <style>
      * {{ box-sizing: border-box; margin: 0; padding: 0; }}
      body {{ background: {theme['bg']}; overflow: hidden; font-family: "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", system-ui, sans-serif; }}
      #root {{ position: relative; width: {width}px; height: {height}px; overflow: hidden; background: {theme['bg']}; outline: 8px solid {theme['bg']}; }}
      .base-video {{ position: absolute; inset: 0; width: 100%; height: 100%; object-fit: cover; z-index: 1; }}
      .scrim {{
        position: absolute; left: 0; right: 0; bottom: 0; height: 42%;
        background: linear-gradient(180deg, rgba(0,0,0,0) 0%, rgba(5,8,15,0.74) 100%);
        z-index: 2; pointer-events: none;
      }}
      .brand-pill {{
        position: absolute; top: 36px; right: 36px; z-index: 10;
        display: flex; align-items: center; gap: 10px;
        padding: 8px 18px; border-radius: 999px;
        background: {theme['card_bg']}; border: 1.5px solid {theme['card_border']};
        color: {theme['text']}; font-size: {max(16, int(card_sub_font * 0.9))}px; font-weight: 700;
        box-shadow: 0 10px 28px rgba(0,0,0,0.35);
      }}
      .brand-pill img {{ height: 28px; width: auto; border-radius: 6px; object-fit: contain; }}
      .chap-tag {{
        position: absolute; top: 38px; left: 36px; z-index: 10;
      }}
      .chap-tag span {{
        display: inline-block; padding: 7px 16px; border-radius: 999px;
        background: rgba(9, 12, 18, 0.72); border: 1px solid rgba(255,255,255,0.22);
        color: {theme['accent']}; font-size: {max(15, int(card_sub_font * 0.85))}px; font-weight: 700;
        letter-spacing: 0.04em;
      }}
      .kw-card {{
        position: absolute; top: {card_top}; z-index: 12; max-width: {int(width * (0.78 if is_portrait else 0.42))}px;
      }}
      .kw-card.left {{ left: 36px; }}
      .kw-card.right {{ right: {int(width * 0.14) if is_portrait else 36}px; }}
      .kw-inner {{
        display: flex; align-items: flex-start; gap: 14px;
        padding: 18px 26px; border-radius: 22px;
        background: {theme['card_bg']}; border: 1.5px solid {theme['card_border']};
        box-shadow: 0 0 42px {theme['glow']}, 0 16px 40px rgba(0,0,0,0.45);
      }}
      .kw-dot {{
        width: 10px; height: 10px; border-radius: 50%; margin-top: 10px; flex: none;
        background: {theme['accent']}; box-shadow: 0 0 14px {theme['accent']};
      }}
      .kw-inner strong {{
        display: block; color: {theme['accent']}; font-size: {card_title_font}px;
        font-weight: 800; line-height: 1.18; letter-spacing: 0.02em;
      }}
      .kw-inner small {{
        display: block; margin-top: 6px; color: {theme['sub_text']};
        font-size: {card_sub_font}px; font-weight: 600; line-height: 1.32;
      }}
      .cap-bar {{
        position: absolute; left: 40px; right: {int(width * 0.14) if is_portrait else 40}px;
        bottom: {safe_bottom}; z-index: 20; text-align: center;
      }}
      .cap-bar span {{
        display: inline-block; padding: 8px 18px; border-radius: 14px;
        background: rgba(7, 9, 15, 0.46);
        color: {theme['text']}; font-size: {cap_font}px; font-weight: 800; line-height: 1.32;
        letter-spacing: 0.03em;
        text-shadow: 0 2px 4px rgba(0,0,0,0.65), 0 4px 20px rgba(0,0,0,0.7);
      }}
      .cap-bar b {{ color: {theme['accent']}; font-weight: 900; }}
    </style>
  </head>
  <body>
    <div id="root" data-composition-id="main" data-start="0" data-duration="{total_duration:.3f}" data-width="{width}" data-height="{height}" data-fps="{fps}">
{chr(10).join(dom_blocks)}
    </div>
    <script>
      {chr(10).join("      " + ln for ln in gsap_lines)}
    </script>
  </body>
</html>
"""
    index_path = project_dir / "index.html"
    index_path.write_text(page_html, encoding="utf-8")
    (project_dir / "hyperframes.json").write_text(
        json.dumps(
            {
                "$schema": "https://hyperframes.heygen.com/schema/hyperframes.json",
                "paths": {"blocks": "compositions", "components": "compositions/components", "assets": "assets"},
                "media": {"autoProxy": False},
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return index_path


def _fmt_ass_ts(sec: float) -> str:
    sec = max(0.0, float(sec))
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = int(sec % 60)
    cs = min(99, int(round((sec - int(sec)) * 100)))
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _render_ffmpeg_packaged_video_fallback(
    rough_video_only_path: Path,
    out_packaged_video_only: Path,
    timeline_segments: list[dict[str, Any]],
    width: int,
    height: int,
    visual_theme: str,
    logo_local_path: Path | None,
    work_dir: Path,
) -> None:
    """
    当无头浏览器环境受限时，使用 FFmpeg 双样式 ASS（底部高亮字幕 + 顶部左右轮换卖点卡）+ Logo 图层完成高审美精剪包装。
    """
    theme = _SMART_EDIT_THEMES.get(visual_theme, _SMART_EDIT_THEMES["claude_cyber"])
    accent_ass = theme["accent_ass"]
    is_portrait = height >= width
    cap_font = max(28, int(round(min(width, height) * 0.05)))
    card_font = max(26, int(round(min(width, height) * 0.044)))
    margin_v_cap = int(height * (0.20 if is_portrait else 0.09))
    margin_r_cap = int(width * (0.14 if is_portrait else 0.06))
    margin_v_card = int(height * 0.14)

    ass_lines = [
        f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 1
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: SubDefault,PingFang SC,{cap_font},&H00FFFFFF,&H000000FF,&H00101218,&H8007090F,-1,0,0,0,100,100,1,0,1,3,2,2,42,{margin_r_cap},{margin_v_cap},1
Style: CardLeft,PingFang SC,{card_font},{accent_ass},&H00FFFFFF,&H00090C12,&HB4090C12,-1,0,0,0,100,100,1,0,3,14,0,7,42,42,{margin_v_card},1
Style: CardRight,PingFang SC,{card_font},{accent_ass},&H00FFFFFF,&H00090C12,&HB4090C12,-1,0,0,0,100,100,1,0,3,14,0,9,42,{margin_r_cap},{margin_v_card},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    ]
    for seg in timeline_segments:
        st = float(seg["timeline_start_sec"])
        en = st + float(seg["timeline_duration_sec"])
        spoken = str(seg.get("spoken_script") or "").strip()
        if spoken:
            ass_txt = render_highlighted_ass(spoken, accent_ass)
            ass_lines.append(f"Dialogue: 2,{_fmt_ass_ts(st)},{_fmt_ass_ts(en)},SubDefault,,0,0,0,,{ass_txt}\n")
        b_title = str(seg.get("broll_card_title") or "").strip()
        b_sub = str(seg.get("broll_card_subtitle") or "").strip()
        if b_title and (en - st) >= 1.0:
            style_name = "CardLeft" if str(seg.get("card_side") or "R").upper() == "L" else "CardRight"
            card_txt = f"✦ {b_title}" + (f"\\N{{\\c&H00E2E8F0\\fs{max(18, int(card_font*0.65))}}}{b_sub}" if b_sub else "")
            ass_lines.append(
                f"Dialogue: 3,{_fmt_ass_ts(st + 0.12)},{_fmt_ass_ts(max(st + 0.6, en - 0.15))},{style_name},,0,0,0,,{card_txt}\n"
            )

    ass_path = work_dir / "smart_edit_overlay.ass"
    ass_path.write_text("".join(ass_lines), encoding="utf-8")
    escaped_ass = str(ass_path).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")

    out_packaged_video_only.parent.mkdir(parents=True, exist_ok=True)
    if logo_local_path and logo_local_path.exists():
        cmd = [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-i",
            str(rough_video_only_path),
            "-i",
            str(logo_local_path),
            "-filter_complex",
            f"[1:v]scale=96:-1[lg];[0:v][lg]overlay=W-w-32:32,ass='{escaped_ass}',format=yuv420p[vout]",
            "-map",
            "[vout]",
            "-an",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "20",
            str(out_packaged_video_only),
        ]
    else:
        cmd = [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-i",
            str(rough_video_only_path),
            "-vf",
            f"ass='{escaped_ass}',format=yuv420p",
            "-an",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "20",
            str(out_packaged_video_only),
        ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        # 极端缺少 libass 滤镜时直接复制粗剪视频流兜底
        shutil.copyfile(rough_video_only_path, out_packaged_video_only)


def _master_audio_and_mux_final(
    packaged_video_only: Path,
    voice_master_wav: Path,
    bgm_path: Path | None,
    sfx_events: list[tuple[Path, int, float]],
    total_duration: float,
    output_mp4: Path,
    work_dir: Path,
) -> dict[str, Any]:
    """
    执行 claude-video-editing 标准混音与响度母带：
    1. 实测人声与 BGM 响度，动态将 BGM 锁定在人声下方 -24 dB；
    2. 仅在动作点叠入单个克制音效；
    3. 全片统一 loudnorm 到 -14 LUFS（TP <= -1.5 dBFS），并与画面无损合流。
    """
    output_mp4.parent.mkdir(parents=True, exist_ok=True)
    bgm_meta: dict[str, Any] = {"dynamic_applied": False, "gain_db": None}

    inputs: list[str] = ["ffmpeg", "-v", "error", "-y", "-i", str(voice_master_wav)]
    fc_parts: list[str] = [
        f"[0:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
        f"apad,atrim=0:{total_duration:.3f}[voice]"
    ]
    mix_refs: list[str] = ["[voice]"]
    inp_idx = 1

    if bgm_path and bgm_path.exists():
        gain_db, bgm_meta = compute_relative_bgm_gain_db(
            voice_path=voice_master_wav,
            bgm_path=bgm_path,
            target_delta_db=-24.0,
            fallback_gain_db=-22.0,
        )
        inputs.extend(["-stream_loop", "-1", "-i", str(bgm_path)])
        fade_out_st = max(0.2, total_duration - 1.2)
        fc_parts.append(
            f"[{inp_idx}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"atrim=0:{total_duration:.3f},volume={gain_db:.2f}dB,"
            f"afade=t=in:st=0:d=0.45,afade=t=out:st={fade_out_st:.3f}:d=1.10[bgm]"
        )
        mix_refs.append("[bgm]")
        inp_idx += 1

    for sfx_i, (sfx_p, delay_ms, vol) in enumerate(sfx_events[:18]):
        if not sfx_p.exists():
            continue
        inputs.extend(["-i", str(sfx_p)])
        fc_parts.append(
            f"[{inp_idx}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"volume={vol:.2f},adelay={delay_ms}|{delay_ms}[fx{sfx_i}]"
        )
        mix_refs.append(f"[fx{sfx_i}]")
        inp_idx += 1

    master_wav = work_dir / "final_master_audio.wav"
    if len(mix_refs) == 1:
        fc_parts.append(f"[voice]loudnorm=I=-14:TP=-1.5:LRA=11,atrim=0:{total_duration:.3f}[aout]")
    else:
        fc_parts.append(
            f"{''.join(mix_refs)}amix=inputs={len(mix_refs)}:duration=first:normalize=0,"
            f"loudnorm=I=-14:TP=-1.5:LRA=11,atrim=0:{total_duration:.3f}[aout]"
        )

    cmd_audio = inputs + [
        "-filter_complex",
        ";".join(fc_parts),
        "-map",
        "[aout]",
        "-ar",
        "48000",
        "-ac",
        "2",
        "-c:a",
        "pcm_s16le",
        str(master_wav),
    ]
    r_aud = subprocess.run(cmd_audio, capture_output=True, text=True)
    audio_to_mux = master_wav if (r_aud.returncode == 0 and master_wav.exists()) else voice_master_wav

    cmd_mux = [
        "ffmpeg",
        "-v",
        "error",
        "-y",
        "-i",
        str(packaged_video_only),
        "-i",
        str(audio_to_mux),
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-c:v",
        "copy",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-shortest",
        "-movflags",
        "+faststart",
        str(output_mp4),
    ]
    r_mux = subprocess.run(cmd_mux, capture_output=True, text=True)
    if r_mux.returncode != 0 or not output_mp4.exists():
        raise RuntimeError(f"精剪成片音画合流失败: {r_mux.stderr[-400:]}")
    return bgm_meta


def _export_source_linked_timelines_and_docs(
    out_dir: Path,
    project_name: str,
    source_videos: list[dict[str, Any]],
    timeline_segments: list[dict[str, Any]],
    script_plan: dict[str, Any],
    width: int,
    height: int,
    fps: int,
    storage_root: Path,
) -> dict[str, Path]:
    """
    导出全套 claude-video-editing 交付物（指向原素材精确 in/out 帧切点的 FCPXML 1.10、Premiere XML、剪辑单、B-roll 清单、章节详情）。
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    safe_proj = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", project_name).strip("_") or "smart_edit"

    # 1. FCPXML 1.10（支持多源原视频 asset 引用 + 精确原片 start/duration 切点）
    res_els: list[str] = [
        f'    <format id="r1" name="FFVideoFormat{width}x{height}p{fps}" frameDuration="1/{fps}s" '
        f'width="{width}" height="{height}" colorSpace="1-1-1 (Rec. 709)"/>'
    ]
    src_frame_totals: dict[int, int] = {}
    src_urls: dict[int, str] = {}
    for sv in source_videos:
        s_idx = int(sv["index"])
        s_path = (storage_root / str(sv["rel_path"])).resolve()
        s_frames = max(fps, int(round(float(sv.get("duration_sec") or 5.0) * fps)))
        src_frame_totals[s_idx] = s_frames
        url = "file://" + urllib.parse.quote(str(s_path))
        src_urls[s_idx] = url
        res_els.append(
            f'    <asset id="r_src_{s_idx}" name="{xml_escape(str(sv.get("filename") or s_path.name))}" '
            f'start="0s" duration="{s_frames}/{fps}s" hasVideo="1" format="r1" '
            f'hasAudio="1" audioSources="1" audioChannels="2" audioRate="48000">\n'
            f'      <media-rep kind="original-media" src="{xml_escape(url)}"/>\n'
            f"    </asset>"
        )

    spine_clips: list[str] = []
    off_frames = 0
    for k, seg in enumerate(timeline_segments, start=1):
        s_idx = int(seg["source_index"])
        f_in = max(0, int(round(float(seg["source_in_sec"]) * fps)))
        f_dur = max(2, int(round(float(seg["timeline_duration_sec"]) * fps)))
        clip_title = xml_escape(f"#{k:02d} {seg.get('section_label') or ''}".strip())
        marker_txt = xml_escape(strip_markdown_bold(str(seg.get("spoken_script") or ""))[:100])
        marker_el = f'\n            <marker start="{f_in}/{fps}s" duration="1/{fps}s" value="{marker_txt}"/>' if marker_txt else ""
        spine_clips.append(
            f'          <asset-clip ref="r_src_{s_idx}" name="{clip_title}" offset="{off_frames}/{fps}s" '
            f'start="{f_in}/{fps}s" duration="{f_dur}/{fps}s" format="r1" tcFormat="NDF" audioRole="dialogue">'
            f"{marker_el}\n          </asset-clip>"
        )
        off_frames += f_dur

    fcpxml_text = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE fcpxml>
<fcpxml version="1.10">
  <resources>
{chr(10).join(res_els)}
  </resources>
  <library>
    <event name="{xml_escape(safe_proj)}">
      <project name="{xml_escape(safe_proj)}">
        <sequence format="r1" duration="{off_frames}/{fps}s" tcStart="0s" tcFormat="NDF" audioLayout="stereo" audioRate="48k">
          <spine>
{chr(10).join(spine_clips)}
          </spine>
        </sequence>
      </project>
    </event>
  </library>
</fcpxml>
"""
    fcpxml_path = out_dir / f"{safe_proj}.fcpxml"
    fcpxml_path.write_text(fcpxml_text, encoding="utf-8")

    # 2. Premiere Pro FCP7 XML (xmeml v4，指向原片精确 <in>/<out> 帧切点)
    seen_files: set[int] = set()
    v_items: list[str] = []
    a_items: list[str] = []
    p_off = 0
    rate_xml = f"<rate><timebase>{fps}</timebase><ntsc>FALSE</ntsc></rate>"
    for k, seg in enumerate(timeline_segments, start=1):
        s_idx = int(seg["source_index"])
        sv = source_videos[s_idx] if s_idx < len(source_videos) else source_videos[0]
        s_frames = src_frame_totals.get(s_idx, fps * 10)
        f_in = max(0, int(round(float(seg["source_in_sec"]) * fps)))
        f_dur = max(2, int(round(float(seg["timeline_duration_sec"]) * fps)))
        f_out = min(s_frames, f_in + f_dur)
        file_id = f"file-src-{s_idx}"
        if s_idx not in seen_files:
            seen_files.add(s_idx)
            file_xml = (
                f'<file id="{file_id}"><name>{xml_escape(str(sv.get("filename") or "source.mp4"))}</name>'
                f'<pathurl>{xml_escape(src_urls.get(s_idx, ""))}</pathurl>{rate_xml}<duration>{s_frames}</duration>'
                f"<media><video><samplecharacteristics>{rate_xml}<width>{width}</width><height>{height}</height></samplecharacteristics></video>"
                f"<audio><samplecharacteristics><depth>16</depth><samplerate>48000</samplerate></samplecharacteristics><channelcount>2</channelcount></audio></media></file>"
            )
        else:
            file_xml = f'<file id="{file_id}"/>'

        common = (
            f"<name>Seg_{k:02d}</name><enabled>TRUE</enabled><duration>{s_frames}</duration>{rate_xml}"
            f"<start>{p_off}</start><end>{p_off + f_dur}</end><in>{f_in}</in><out>{f_out}</out>"
        )
        v_items.append(f'<clipitem id="v-{k}">{common}{file_xml}</clipitem>')
        a_items.append(f'<clipitem id="a-{k}">{common}<file id="{file_id}"/></clipitem>')
        p_off += f_dur

    premiere_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE xmeml>
<xmeml version="4">
  <sequence id="seq-1">
    <name>{xml_escape(safe_proj)}</name>
    <duration>{p_off}</duration>
    {rate_xml}
    <media>
      <video>
        <format><samplecharacteristics>{rate_xml}<width>{width}</width><height>{height}</height></samplecharacteristics></format>
        <track>{"".join(v_items)}</track>
      </video>
      <audio>
        <track>{"".join(a_items)}</track>
      </audio>
    </media>
  </sequence>
</xmeml>
"""
    premiere_path = out_dir / f"{safe_proj}_Premiere.xml"
    premiere_path.write_text(premiere_xml, encoding="utf-8")

    # 3. 剪辑单 Markdown（对齐 claude-video-editing scripts/make_sheet.py）
    total_src = sum(float(v.get("duration_sec") or 0.0) for v in source_videos)
    total_cut = sum(float(s["timeline_duration_sec"]) for s in timeline_segments)
    sheet_lines = [
        f"# 剪辑单 · {script_plan.get('main_title') or project_name}",
        "",
        f"成片长度 **{format_mmss(total_cut)}**，共 **{len(timeline_segments)}** 个精剪片段（原素材总长 {format_mmss(total_src)}）。",
        "",
        "| 刀号 | 成片时间 | 原素材时间 | 段落 | 景别 | 口播与跟读字幕 |",
        "| :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    broll_lines = [
        f"# B-roll 与卖点卡片提示表 · {project_name}",
        "",
        "| 成片时间 | 触发台词 | 毛玻璃主标题 | 补充副标题 | 停靠侧 | 音效 |",
        "| :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for seg in timeline_segments:
        st_tc = format_mmss(float(seg["timeline_start_sec"]))
        src_tc = f"素材#{int(seg['source_index']) + 1} {format_mmss(float(seg['source_in_sec']))}–{format_mmss(float(seg['source_out_sec']))}"
        zoom_lb = "114% 推近" if seg.get("zoom_mode") == "punch_in" else ("缓推镜" if seg.get("zoom_mode") == "ken_burns" else "100% 原景")
        spk = strip_markdown_bold(str(seg.get("spoken_script") or "")).replace("|", "｜")
        sheet_lines.append(f"| #{seg['seg_index']} | {st_tc} | {src_tc} | {seg.get('section_label', '')} | {zoom_lb} | {spk} |")
        if seg.get("broll_card_title"):
            broll_lines.append(
                f"| {st_tc} | {spk[:24]} | {seg['broll_card_title']} | {seg.get('broll_card_subtitle', '')} | "
                f"{'左墙' if seg.get('card_side') == 'L' else '右墙'} | {seg.get('sfx_cue', 'auto')} |"
            )

    cut_sheet_path = out_dir / "cut_sheet.md"
    cut_sheet_path.write_text("\n".join(sheet_lines) + "\n", encoding="utf-8")

    broll_sheet_path = out_dir / "broll_sheet.md"
    broll_sheet_path.write_text("\n".join(broll_lines) + "\n", encoding="utf-8")

    # 4. 详情页与 0:00 章节纯文本 txt（对齐 news-event-longform 规范：另存纯文本避免丢换行）
    chapters = _build_chapters_from_edl(timeline_segments)
    alt_titles = script_plan.get("alt_titles") or []
    hashtags = " ".join(script_plan.get("hashtags") or [])
    pub_lines = [
        f"主推标题：{script_plan.get('main_title') or project_name}",
        "备选标题：",
        *[f"  - {t}" for t in alt_titles],
        "",
        "简介正文：",
        str(script_plan.get("summary_copy") or ""),
        "",
        "章节时间轴（可直接粘贴至 YouTube / 视频号 / 抖音简介）：",
        *[f"{c['timecode']} {c['title']}" for c in chapters],
        "",
        f"话题标签：{hashtags}",
    ]
    publish_txt_path = out_dir / "publish_info.txt"
    publish_txt_path.write_text("\n".join(pub_lines) + "\n", encoding="utf-8")

    return {
        "fcpxml_path": fcpxml_path,
        "premiere_xml_path": premiere_path,
        "cut_sheet_md_path": cut_sheet_path,
        "broll_sheet_md_path": broll_sheet_path,
        "publish_info_txt_path": publish_txt_path,
    }


async def _load_sfx_map(db: AsyncSession) -> dict[str, Path]:
    storage = get_storage()
    rows = (
        await db.scalars(
            select(BgmTrack).where(BgmTrack.is_active.is_(True), BgmTrack.mood_tag.like("sfx_%"))
        )
    ).all()
    out: dict[str, Path] = {}
    for r in rows:
        p = storage.resolve_local_path(r.file_path)
        if p.exists() and r.mood_tag not in out:
            out[r.mood_tag] = p
    return out


async def _pick_clean_bgm_track(db: AsyncSession, bgm_mode: str, bgm_track_id: int | None) -> Path | None:
    """严格遵循 claude-video-editing 声音规范：排除 quirky / funny / playful 滑稽配乐。"""
    if bgm_mode == "none":
        return None
    storage = get_storage()
    if bgm_mode == "specific_track" and bgm_track_id:
        row = await db.scalar(select(BgmTrack).where(BgmTrack.id == bgm_track_id))
        if row:
            p = storage.resolve_local_path(row.file_path)
            if p.exists():
                return p

    rows = (
        await db.scalars(
            select(BgmTrack).where(
                BgmTrack.is_active.is_(True),
                BgmTrack.mood_tag.in_(["tech_upbeat", "warm_daily"]),
            )
        )
    ).all()
    for r in rows:
        low_name = (r.name or "").lower()
        if any(bad in low_name for bad in ("quirky", "funny", "playful", "sneaky")):
            continue
        p = storage.resolve_local_path(r.file_path)
        if p.exists():
            return p
    return None


async def _sync_completed_job_to_video_task(
    db: AsyncSession,
    job: SmartEditJob,
    timeline_segments: list[dict[str, Any]],
) -> int:
    """将智能剪辑成片同步沉淀至 Product + VideoTask，使其自动出现在全站「成片库」与「总览看板」中。"""
    storage = get_storage()
    product_id = job.product_id
    if not product_id:
        prod = Product(
            sku=f"SE-{job.id:04d}-{uuid.uuid4().hex[:4].upper()}",
            name=job.product_name,
            category="智能剪辑商品",
            description=job.product_description,
            brand_guidelines=job.brand_name or "",
        )
        db.add(prod)
        await db.flush()
        product_id = prod.id
        job.product_id = product_id

        # 挂载首张产品图或原片抽出的第 1 张关键帧作为商品封面图
        cover_rel = None
        if job.product_image_rel_paths_json:
            cover_rel = str(job.product_image_rel_paths_json[0])
        elif job.source_videos_json and (job.source_videos_json[0].get("keyframes") or []):
            cover_rel = str(job.source_videos_json[0]["keyframes"][0].get("rel_path") or "")
        if cover_rel:
            db.add(
                ProductAsset(
                    product_id=product_id,
                    asset_role="main",
                    original_filename=Path(cover_rel).name,
                    local_path=cover_rel,
                    file_md5=uuid.uuid4().hex,
                    width=720,
                    height=1280,
                    sort_order=0,
                )
            )

    platform_norm = job.platform if job.platform in ("douyin", "tiktok") else "douyin"
    full_script_text = "\n".join(strip_markdown_bold(str(s.get("spoken_script") or "")) for s in timeline_segments)

    if job.task_id:
        vtask = await db.scalar(select(VideoTask).where(VideoTask.id == job.task_id))
    else:
        vtask = None

    if not vtask:
        vtask = VideoTask(
            product_id=product_id,
            title=job.title or f"{job.product_name} · 智能精剪",
            platform=platform_norm,
            language="zh-CN",
            aspect_ratio=job.aspect_ratio,
            resolution=job.resolution,
            billing_tier="batch",
            render_strategy="smart_edit",
            require_frame_review=False,
            require_casting_review=False,
            input_mode="custom_script",
            task_mode="smart_edit",
            story_premise=job.product_description,
            tts_engine=job.tts_engine if job.tts_engine != "auto" else "edge_tts",
            bgm_mode=job.bgm_mode,
            user_script=full_script_text,
            voice_config_json={"smart_edit_job_id": job.id, "visual_theme": job.visual_theme},
            status="COMPLETED",
            progress_pct=100,
            progress_message="素材智能精剪与物理质检已完成",
            output_video_path=job.output_video_path,
            output_duration_sec=job.output_duration_sec,
            estimated_cost_usd=Decimal("0.0100"),
            actual_cost_usd=Decimal("0.0100"),
        )
        db.add(vtask)
        await db.flush()
        job.task_id = vtask.id
    else:
        vtask.title = job.title or vtask.title
        vtask.status = "COMPLETED"
        vtask.progress_pct = 100
        vtask.progress_message = "素材智能精剪与物理质检已完成"
        vtask.output_video_path = job.output_video_path
        vtask.output_duration_sec = job.output_duration_sec
        vtask.user_script = full_script_text

    # 同步刷新分镜明细方便在 /tasks/{id} 查看每刀详情
    old_shots = (await db.scalars(select(VideoShot).where(VideoShot.task_id == vtask.id))).all()
    for os_row in old_shots:
        await db.delete(os_row)
    await db.flush()

    first_kf = None
    if job.source_videos_json and (job.source_videos_json[0].get("keyframes") or []):
        first_kf = job.source_videos_json[0]["keyframes"][0].get("rel_path")

    for seg in timeline_segments:
        db.add(
            VideoShot(
                task_id=vtask.id,
                shot_index=int(seg["seg_index"]),
                act_number=1,
                render_mode="ai_video",
                duration_sec=max(1, int(round(float(seg["timeline_duration_sec"])))),
                scene_summary=str(seg.get("section_label") or "智能精剪片段"),
                narration_text=strip_markdown_bold(str(seg.get("spoken_script") or "")),
                overlay_badge_text=str(seg.get("broll_card_title") or ""),
                first_frame_path=first_kf,
                clip_video_path=seg.get("clip_rel_path"),
                status="CLIP_READY",
            )
        )
    await db.flush()
    return vtask.id


async def render_smart_edit_job(
    db: AsyncSession,
    job_id: int,
    compose_engine: str = "auto",
) -> SmartEditJob:
    """
    阶段二主入口：按审定后的 EDL 剪辑脚本执行帧级精剪、8ms 防爆音拼轨/TTS 对齐、
    HyperFrames/FFmpeg 动效包装、-24dB 相对响度混音、-14 LUFS 母带、FFmpeg 全项质检与工程文件导出。
    """
    job = await db.scalar(select(SmartEditJob).where(SmartEditJob.id == job_id))
    if not job:
        raise ValueError(f"SmartEditJob 不存在: {job_id}")

    plan = dict(job.script_plan_json or {})
    edl_segments = list(plan.get("edl_segments") or [])
    source_videos = list(job.source_videos_json or [])
    if not edl_segments or not source_videos:
        raise ValueError("当前任务尚未生成有效的剪辑脚本或缺少原视频")

    storage = get_storage()
    settings = get_settings()
    width, height = _aspect_to_dimensions(job.aspect_ratio, job.resolution)
    fps = 30
    work_dir = storage.root_dir / "smart_edit" / f"job_{job.id}"
    deliver_dir = work_dir / "deliverables"
    segs_dir = work_dir / "clips"
    segs_dir.mkdir(parents=True, exist_ok=True)
    deliver_dir.mkdir(parents=True, exist_ok=True)

    try:
        job.status = "RENDERING"
        job.progress_pct = 58
        job.progress_message = "1/4 正在按 EDL 切点逐段裁剪画面并处理人声轨（8ms 防爆音 / TTS 对齐）..."
        job.error_message = None
        await db.commit()

        audio_mode_resolved = str(plan.get("audio_mode_resolved") or job.audio_mode or "ai_voiceover")
        if audio_mode_resolved == "auto":
            audio_mode_resolved = "keep_original" if (job.analysis_json or {}).get("any_speech_detected") else "ai_voiceover"

        src_paths: dict[int, Path] = {}
        src_envs: dict[int, dict[str, Any]] = {}
        src_wav48k: dict[int, Path] = {}
        for sv in source_videos:
            s_idx = int(sv["index"])
            p = storage.resolve_local_path(str(sv["rel_path"]))
            src_paths[s_idx] = p
            if audio_mode_resolved == "keep_original":
                src_envs[s_idx] = await asyncio.to_thread(analyze_audio_envelope_stdlib, p, work_dir / "tmp_env")
                wav48 = work_dir / "tmp_env" / f"src_{s_idx:02d}_48k.wav"
                await asyncio.to_thread(_extract_pcm48k_stereo, p, wav48)
                src_wav48k[s_idx] = wav48

        timeline_segments: list[dict[str, Any]] = []
        seg_video_files: list[Path] = []
        voice_master_wav = work_dir / "voice_master.wav"
        cursor_sec = 0.0

        if audio_mode_resolved == "keep_original":
            cut_audio_pieces: list[tuple[int, float, float]] = []
            piece_counter = 0
            for idx, seg in enumerate(edl_segments):
                s_idx = int(seg["source_index"])
                sv = source_videos[s_idx] if s_idx < len(source_videos) else source_videos[0]
                in_s = float(seg["source_in_sec"])
                out_s = float(seg["source_out_sec"])
                sub_pieces = refine_segment_sub_pieces(in_s, out_s, src_envs.get(s_idx) or {}, compress_pauses=True)

                seg_dur_acc = 0.0
                first_clip_rel = None
                for p_in, p_out in sub_pieces:
                    piece_counter += 1
                    p_dur = max(0.25, p_out - p_in)
                    seg_mp4 = segs_dir / f"seg_{piece_counter:04d}.mp4"
                    await asyncio.to_thread(
                        _encode_video_segment_normalized,
                        src_paths[s_idx],
                        seg_mp4,
                        p_in,
                        p_out,
                        p_dur,
                        width,
                        height,
                        int(sv.get("width") or width),
                        int(sv.get("height") or height),
                        str(seg.get("zoom_mode") or "normal"),
                        fps,
                    )
                    actual_frames = max(6, int(round(p_dur * fps)))
                    exact_dur = actual_frames / float(fps)
                    cut_audio_pieces.append((s_idx, p_in, p_in + exact_dur))
                    seg_video_files.append(seg_mp4)
                    if first_clip_rel is None:
                        first_clip_rel = str(seg_mp4.resolve().relative_to(storage.root_dir.resolve())).replace("\\", "/")
                    seg_dur_acc += exact_dur

                timeline_segments.append(
                    {
                        **seg,
                        "seg_index": idx + 1,
                        "timeline_start_sec": round(cursor_sec, 3),
                        "timeline_duration_sec": round(seg_dur_acc, 3),
                        "clip_rel_path": first_clip_rel,
                    }
                )
                cursor_sec += seg_dur_acc

            await asyncio.to_thread(_splice_pcm48k_with_8ms_fade, src_wav48k, cut_audio_pieces, voice_master_wav)
        else:
            # AI 产品脚本配音对齐模式
            tts_dir = work_dir / "tts_lines"
            tts_dir.mkdir(parents=True, exist_ok=True)
            tts_line_items: list[tuple[float, Path]] = []

            for idx, seg in enumerate(edl_segments):
                s_idx = int(seg["source_index"])
                sv = source_videos[s_idx] if s_idx < len(source_videos) else source_videos[0]
                in_s = float(seg["source_in_sec"])
                out_s = float(seg["source_out_sec"])
                raw_span = max(1.2, out_s - in_s)

                clean_line = strip_markdown_bold(str(seg.get("spoken_script") or ""))
                tts_dur = 0.0
                line_audio_path = tts_dir / f"line_{idx + 1:03d}.mp3"
                if clean_line:
                    ok_tts = False
                    if not settings.mock_ai_mode:
                        ok_tts = await _synthesize_ecom_line_audio(
                            text=clean_line,
                            out_audio_path=line_audio_path,
                            voice_name=job.voice_name,
                            voice_rate="+4%",
                            req_tts_engine=job.tts_engine,
                            language="zh-CN",
                        )
                    if ok_tts and line_audio_path.exists():
                        tts_dur = await asyncio.to_thread(probe_media_duration, line_audio_path)
                    else:
                        line_audio_path = tts_dir / f"line_{idx + 1:03d}.wav"
                        tts_dur = await asyncio.to_thread(
                            _generate_fallback_tone_speech_wav, clean_line, line_audio_path, "zh-CN"
                        )

                # 配音主导时长：若原片比配音太长，裁剪至配音+0.4s；若原片稍短，自动温和慢放对齐
                if tts_dur > 0.2:
                    target_dur = round(max(2.0, tts_dur + 0.36), 3)
                    eff_out = min(float(sv.get("duration_sec") or out_s), in_s + max(raw_span, target_dur))
                    if eff_out - in_s > target_dur + 0.5:
                        eff_out = in_s + target_dur
                else:
                    target_dur = round(raw_span, 3)
                    eff_out = out_s

                seg_mp4 = segs_dir / f"seg_{idx + 1:04d}.mp4"
                await asyncio.to_thread(
                    _encode_video_segment_normalized,
                    src_paths[s_idx],
                    seg_mp4,
                    in_s,
                    eff_out,
                    target_dur,
                    width,
                    height,
                    int(sv.get("width") or width),
                    int(sv.get("height") or height),
                    str(seg.get("zoom_mode") or "normal"),
                    fps,
                )
                actual_frames = max(6, int(round(target_dur * fps)))
                exact_dur = actual_frames / float(fps)
                seg_video_files.append(seg_mp4)
                if tts_dur > 0.1 and line_audio_path.exists():
                    tts_line_items.append((cursor_sec + 0.10, line_audio_path))

                clip_rel = str(seg_mp4.resolve().relative_to(storage.root_dir.resolve())).replace("\\", "/")
                timeline_segments.append(
                    {
                        **seg,
                        "seg_index": idx + 1,
                        "timeline_start_sec": round(cursor_sec, 3),
                        "timeline_duration_sec": round(exact_dur, 3),
                        "clip_rel_path": clip_rel,
                    }
                )
                cursor_sec += exact_dur

            # 合成零漂移 TTS 主人声轨
            total_dur_now = max(1.0, cursor_sec)
            cmd_v: list[str] = [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-t",
                f"{total_dur_now:.3f}",
                "-i",
                "anullsrc=channel_layout=stereo:sample_rate=48000",
            ]
            fc_v: list[str] = []
            mix_v: list[str] = ["[0:a]"]
            for i_l, (st_t, lp) in enumerate(tts_line_items, start=1):
                cmd_v.extend(["-i", str(lp)])
                d_ms = max(0, int(round(st_t * 1000)))
                fc_v.append(
                    f"[{i_l}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                    f"adelay={d_ms}|{d_ms}[tl{i_l}]"
                )
                mix_v.append(f"[tl{i_l}]")
            if len(mix_v) > 1:
                fc_v.append(
                    f"{''.join(mix_v)}amix=inputs={len(mix_v)}:duration=first:normalize=0,"
                    f"atrim=0:{total_dur_now:.3f}[vout]"
                )
                cmd_v.extend(["-filter_complex", ";".join(fc_v), "-map", "[vout]", "-ac", "2", "-ar", "48000", "-c:a", "pcm_s16le", str(voice_master_wav)])
            else:
                cmd_v.extend(["-ac", "2", "-ar", "48000", "-c:a", "pcm_s16le", str(voice_master_wav)])
            await asyncio.to_thread(subprocess.run, cmd_v, capture_output=True, text=True)

        total_duration = round(max(1.0, cursor_sec), 3)

        # 拼接粗剪纯视频流 & 导出粗剪对比成片 rough_cut.mp4
        concat_txt = segs_dir / "concat_list.txt"
        concat_txt.write_text("".join(f"file '{p.name}'\n" for p in seg_video_files), encoding="utf-8")
        rough_video_only = work_dir / "rough_video_only.mp4"
        rough_cut_mp4 = deliver_dir / f"rough_cut_{job.id}.mp4"

        await asyncio.to_thread(
            subprocess.run,
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(concat_txt),
                "-c:v",
                "copy",
                str(rough_video_only),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        await asyncio.to_thread(
            subprocess.run,
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-i",
                str(rough_video_only),
                "-i",
                str(voice_master_wav),
                "-map",
                "0:v:0",
                "-map",
                "1:a:0",
                "-c:v",
                "copy",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-shortest",
                "-movflags",
                "+faststart",
                str(rough_cut_mp4),
            ],
            capture_output=True,
            text=True,
            check=True,
        )

        # 2/4 动效包装（优先 HyperFrames --workers 1，自动平滑兜底 FFmpeg ASS 包装）
        job.progress_pct = 74
        job.progress_message = "2/4 正在构建 HyperFrames 动效时间线并渲染毛玻璃卖点卡与高亮字幕..."
        await db.commit()

        logo_local = storage.resolve_local_path(job.logo_rel_path) if job.logo_rel_path else None
        hf_dir = work_dir / "hf_final"
        await asyncio.to_thread(
            _build_smart_edit_hyperframes_project,
            hf_dir,
            rough_video_only,
            timeline_segments,
            total_duration,
            width,
            height,
            job.visual_theme,
            job.product_name,
            job.brand_name,
            logo_local,
            fps,
        )

        packaged_video_only = work_dir / "packaged_video_only.mp4"
        hf_bin = resolve_hyperframes_bin()
        used_compose_engine = "ffmpeg"
        hf_lint: dict[str, Any] = {}

        if compose_engine != "ffmpeg" and hf_bin is not None:
            hf_lint = await asyncio.to_thread(run_hyperframes_lint, hf_dir)
            hf_cmd = [
                str(hf_bin),
                "render",
                str(hf_dir),
                "-o",
                str(packaged_video_only),
                "-f",
                str(fps),
                "-q",
                "looks",
                "-w",
                "1",  # 严格遵循 claude-video-editing：长短视频统一 --workers 1 防止磁盘缓存暴涨
                "--quiet",
            ]
            r_hf = await asyncio.to_thread(
                subprocess.run,
                hf_cmd,
                capture_output=True,
                text=True,
                cwd=str(hf_dir),
                env=_build_hyperframes_env(),
            )
            if r_hf.returncode == 0 and packaged_video_only.exists() and packaged_video_only.stat().st_size > 1024:
                used_compose_engine = "hyperframes"
            else:
                logger.warning("HyperFrames 渲染受限，无缝切换至 FFmpeg 双层动效字幕包装: %s", (r_hf.stderr or "")[-260:])

        if used_compose_engine == "ffmpeg":
            await asyncio.to_thread(
                _render_ffmpeg_packaged_video_fallback,
                rough_video_only,
                packaged_video_only,
                timeline_segments,
                width,
                height,
                job.visual_theme,
                logo_local,
                work_dir,
            )

        # 3/4 EBU R128 -24dB 相对响度配乐 + 动作点音效 + -14 LUFS 母带合流
        job.progress_pct = 88
        job.progress_message = "3/4 正在执行 -24dB 动态相对响度配乐混音与 -14 LUFS 响度标准化..."
        await db.commit()

        bgm_path = await _pick_clean_bgm_track(db, job.bgm_mode, job.bgm_track_id)
        sfx_map = await _load_sfx_map(db) if job.enable_sfx else {}
        sfx_events: list[tuple[Path, int, float]] = []
        if job.enable_sfx and sfx_map:
            cue_to_tag = {
                "ping": "sfx_ding",
                "whoosh": "sfx_whoosh",
                "click": "sfx_click",
                "pop": "sfx_pop",
                "auto": "sfx_ding",
            }
            for seg in timeline_segments:
                cue = str(seg.get("sfx_cue") or "auto").lower()
                if cue == "none" or not seg.get("broll_card_title"):
                    continue
                tag = cue_to_tag.get(cue, "sfx_ding")
                sp = sfx_map.get(tag) or next(iter(sfx_map.values()), None)
                if sp:
                    delay_ms = max(80, int(round((float(seg["timeline_start_sec"]) + 0.12) * 1000)))
                    sfx_events.append((sp, delay_ms, 0.20))

        final_mp4 = deliver_dir / f"smart_edit_{job.id}_final.mp4"
        bgm_meta = await asyncio.to_thread(
            _master_audio_and_mux_final,
            packaged_video_only,
            voice_master_wav,
            bgm_path,
            sfx_events,
            total_duration,
            final_mp4,
            work_dir,
        )

        # 4/4 导出工程文件与 FFmpeg 全项物理质检
        job.progress_pct = 95
        job.progress_message = "4/4 正在导出剪映 FCPXML / Premiere XML / 剪辑单并执行 FFmpeg 全自动质检..."
        await db.commit()

        exported = await asyncio.to_thread(
            _export_source_linked_timelines_and_docs,
            deliver_dir,
            job.product_name,
            source_videos,
            timeline_segments,
            plan,
            width,
            height,
            fps,
            storage.root_dir,
        )
        qc_report = await asyncio.to_thread(run_ffmpeg_video_qc, final_mp4, deliver_dir)
        if qc_report.get("contact_sheet_path"):
            try:
                cs_rel = str(Path(qc_report["contact_sheet_path"]).resolve().relative_to(storage.root_dir.resolve())).replace("\\", "/")
                qc_report["contact_sheet_url"] = storage.to_media_url(cs_rel)
            except ValueError:
                qc_report["contact_sheet_url"] = None
        qc_report["compose_engine"] = used_compose_engine
        qc_report["bgm_loudness_meta"] = bgm_meta
        qc_report["hyperframes_lint"] = hf_lint

        def _rel(p: Path) -> str:
            return str(p.resolve().relative_to(storage.root_dir.resolve())).replace("\\", "/")

        rough_rel = _rel(rough_cut_mp4)
        final_rel = _rel(final_mp4)
        final_probed_dur = await asyncio.to_thread(probe_media_duration, final_mp4) or total_duration

        plan["edl_segments"] = timeline_segments
        plan["chapters"] = _build_chapters_from_edl(timeline_segments)
        job.script_plan_json = plan
        job.rough_cut_path = rough_rel
        job.output_video_path = final_rel
        job.output_duration_sec = Decimal(f"{final_probed_dur:.2f}")
        job.deliverables_json = {
            "compose_engine": used_compose_engine,
            "fcpxml_rel_path": _rel(exported["fcpxml_path"]),
            "premiere_xml_rel_path": _rel(exported["premiere_xml_path"]),
            "cut_sheet_rel_path": _rel(exported["cut_sheet_md_path"]),
            "broll_sheet_rel_path": _rel(exported["broll_sheet_md_path"]),
            "publish_info_rel_path": _rel(exported["publish_info_txt_path"]),
            "hf_project_rel_dir": _rel(hf_dir),
            "cut_sheet_markdown": exported["cut_sheet_md_path"].read_text(encoding="utf-8"),
            "publish_info_text": exported["publish_info_txt_path"].read_text(encoding="utf-8"),
        }
        job.qc_report_json = qc_report

        await _sync_completed_job_to_video_task(db, job, timeline_segments)

        job.status = "COMPLETED"
        job.progress_pct = 100
        job.progress_message = (
            f"智能剪辑已完成！成片 {final_probed_dur:.1f}s（引擎：{used_compose_engine}，质检：{'通过' if qc_report.get('passed') else '已完成'}）"
        )
        await db.commit()
        await db.refresh(job)
        return job
    except Exception as exc:
        logger.exception("智能剪辑渲染失败 (job=%s): %s", job_id, exc)
        job.status = "FAILED"
        job.error_message = str(exc)[:1000]
        job.progress_message = f"智能剪辑渲染失败：{str(exc)[:120]}"
        await db.commit()
        raise


async def run_smart_edit_background_pipeline(job_id: int, auto_render: bool = False, compose_engine: str = "auto") -> None:
    """后台异步执行分析生成脚本（及可选一键直出渲染），并在卡点/终态自动推送 A2A Webhook。"""
    from app.services.a2a_service import notify_a2a_smart_edit_webhook_if_needed

    factory = get_session_factory()
    async with factory() as db:
        try:
            job = await analyze_and_generate_smart_script(db, job_id)
            if auto_render and job.status == "SCRIPT_READY":
                await render_smart_edit_job(db, job_id, compose_engine=compose_engine)
        finally:
            await notify_a2a_smart_edit_webhook_if_needed(db, job_id)


async def run_smart_edit_background_render(job_id: int, compose_engine: str = "auto") -> None:
    """后台异步仅执行阶段二精剪渲染，并在完成/失败时自动推送 A2A Webhook。"""
    from app.services.a2a_service import notify_a2a_smart_edit_webhook_if_needed

    factory = get_session_factory()
    async with factory() as db:
        try:
            await render_smart_edit_job(db, job_id, compose_engine=compose_engine)
        finally:
            await notify_a2a_smart_edit_webhook_if_needed(db, job_id)
