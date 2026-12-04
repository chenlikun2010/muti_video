#!/usr/bin/env python3
"""
声学基频（F0）量化检测脚本（零外部 ML 依赖，纯本地免费运行）：
借鉴实战短剧声线验收方法，对每个角色的配音文件通过 FFmpeg 解码为 16kHz 单声道 PCM，
使用短时自相关 + 抛物线插值估计基频 F0 中位数，自动量化不同角色间的音高反差 ΔF0，
揪出同性别/老少角色声线过近（ΔF0 < 15Hz 或最薄弱单句配对 < 10Hz）的潜在撞音风险。

用法：
    python3 f0_check.py --group "苏念:a.wav,b.wav" --group "婆婆:c.wav,d.wav" --json
"""

from __future__ import annotations

import argparse
import array
import json
import math
import statistics
import subprocess
import sys
from pathlib import Path
from typing import Any


SAMPLE_RATE = 16000
FRAME_MS = 40
HOP_MS = 20
MIN_F0_HZ = 75.0
MAX_F0_HZ = 420.0
MIN_RMS_THRESHOLD = 0.012
MIN_PERIODICITY = 0.35


def _decode_mono_f32(audio_path: Path) -> list[float]:
    """用 FFmpeg 解码任意音频为 16kHz 单声道 16-bit PCM 并归一化到 [-1.0, 1.0]。"""
    res = subprocess.run(
        [
            "ffmpeg", "-v", "error",
            "-i", str(audio_path),
            "-ac", "1",
            "-ar", str(SAMPLE_RATE),
            "-f", "s16le",
            "-",
        ],
        capture_output=True,
    )
    if res.returncode != 0 or not res.stdout:
        return []
    pcm = array.array("h")
    pcm.frombytes(res.stdout[: len(res.stdout) - (len(res.stdout) % 2)])
    if sys.byteorder != "little":
        pcm.byteswap()
    inv = 1.0 / 32768.0
    return [s * inv for s in pcm]


def estimate_file_f0_hz(audio_path: Path) -> float | None:
    """对单条音频估计有声帧的基频 F0 中位数（Hz）。"""
    samples = _decode_mono_f32(audio_path)
    frame_len = int(SAMPLE_RATE * FRAME_MS / 1000)
    hop_len = int(SAMPLE_RATE * HOP_MS / 1000)
    if len(samples) < frame_len:
        return None

    min_lag = max(1, int(SAMPLE_RATE / MAX_F0_HZ))
    max_lag = min(frame_len // 2, int(SAMPLE_RATE / MIN_F0_HZ))
    if max_lag <= min_lag + 2:
        return None

    f0_values: list[float] = []
    # 最多均匀采样 60 帧，确保每条音频 <40ms 完成
    total_frames = max(1, (len(samples) - frame_len) // hop_len)
    stride = max(1, total_frames // 60)

    for f_idx in range(0, total_frames, stride):
        start = f_idx * hop_len
        frame = samples[start : start + frame_len]
        mean = sum(frame) / frame_len
        centered = [x - mean for x in frame]
        energy = sum(x * x for x in centered)
        rms = math.sqrt(energy / frame_len)
        if rms < MIN_RMS_THRESHOLD or energy <= 1e-9:
            continue

        best_lag = -1
        best_corr = -1.0
        corrs: dict[int, float] = {}
        # 使用归一化自相关（防止低延迟偏置），并优先选取首个显著基频峰
        for lag in range(min_lag, max_lag + 1):
            n_ov = frame_len - lag
            num = 0.0
            for i in range(n_ov):
                num += centered[i] * centered[i + lag]
            c = num / energy
            corrs[lag] = c
            if c > best_corr:
                best_corr = c
                best_lag = lag

        if best_lag < 0 or best_corr < MIN_PERIODICITY:
            continue

        # 抛物线插值精细定位峰值（亚采样级精度）
        lag_refined = float(best_lag)
        if (best_lag - 1) in corrs and (best_lag + 1) in corrs:
            y0 = corrs[best_lag - 1]
            y1 = corrs[best_lag]
            y2 = corrs[best_lag + 1]
            denom = (y0 - 2.0 * y1 + y2)
            if abs(denom) > 1e-9:
                delta = 0.5 * (y0 - y2) / denom
                if -0.5 <= delta <= 0.5:
                    lag_refined = best_lag + delta

        f0 = SAMPLE_RATE / lag_refined
        if MIN_F0_HZ <= f0 <= MAX_F0_HZ:
            f0_values.append(f0)

    if not f0_values:
        return None
    return round(float(statistics.median(f0_values)), 1)


def analyze_speaker_f0(
    speaker_files: dict[str, list[str]],
    min_median_delta_hz: float = 15.0,
    min_single_pair_delta_hz: float = 10.0,
) -> dict[str, Any]:
    """
    批量测算各角色基频中位数、角色间 ΔF0 及最薄弱单句配对。
    返回结构化 JSON 供 Skill Agent QA 与《交付说明与偏差报告》直接消费。
    """
    file_entries: list[dict[str, Any]] = []
    speaker_f0s: dict[str, list[tuple[str, float]]] = {}

    for speaker, paths in speaker_files.items():
        for raw_p in paths:
            p = Path(raw_p)
            if not p.exists():
                continue
            f0 = estimate_file_f0_hz(p)
            file_entries.append({
                "speaker": speaker,
                "file": p.name,
                "path": str(p),
                "f0_hz": f0,
            })
            if f0 is not None:
                speaker_f0s.setdefault(speaker, []).append((p.name, f0))

    speaker_medians: dict[str, float] = {
        spk: round(float(statistics.median([v for _, v in vals])), 1)
        for spk, vals in speaker_f0s.items()
        if vals
    }

    speakers = sorted(speaker_medians.keys())
    pairwise_medians: list[dict[str, Any]] = []
    weak_pairs: list[dict[str, Any]] = []
    worst_single_pair: dict[str, Any] | None = None

    for i in range(len(speakers)):
        for j in range(i + 1, len(speakers)):
            sa, sb = speakers[i], speakers[j]
            med_delta = round(abs(speaker_medians[sa] - speaker_medians[sb]), 1)
            pairwise_medians.append({
                "speaker_a": sa,
                "f0_a_hz": speaker_medians[sa],
                "speaker_b": sb,
                "f0_b_hz": speaker_medians[sb],
                "delta_hz": med_delta,
                "ok": med_delta >= min_median_delta_hz,
            })

            # 检查两角色之间的单句最差配对（如《雨夜捡猫》段3婆婆 212.2Hz vs 苏念 213.0Hz）
            for fa, va in speaker_f0s[sa]:
                for fb, vb in speaker_f0s[sb]:
                    d = round(abs(va - vb), 1)
                    pair_info = {
                        "speaker_a": sa,
                        "file_a": fa,
                        "f0_a_hz": va,
                        "speaker_b": sb,
                        "file_b": fb,
                        "f0_b_hz": vb,
                        "delta_hz": d,
                    }
                    if worst_single_pair is None or d < worst_single_pair["delta_hz"]:
                        worst_single_pair = pair_info
                    if d < min_single_pair_delta_hz:
                        weak_pairs.append(pair_info)

    min_speaker_delta = (
        min((p["delta_hz"] for p in pairwise_medians), default=None)
        if pairwise_medians
        else None
    )
    distinct_ok = True
    if len(speakers) >= 2:
        distinct_ok = bool(min_speaker_delta is not None and min_speaker_delta >= min_median_delta_hz)

    return {
        "speaker_count": len(speakers),
        "speaker_medians": speaker_medians,
        "pairwise_medians": pairwise_medians,
        "min_speaker_delta_hz": min_speaker_delta,
        "worst_single_pair": worst_single_pair,
        "weak_pairs": weak_pairs[:10],
        "threshold_median_hz": min_median_delta_hz,
        "threshold_single_hz": min_single_pair_delta_hz,
        "distinct_ok": distinct_ok,
        "files": file_entries,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="多角色配音基频 F0 声学反差量化校验工具")
    parser.add_argument(
        "--group",
        action="append",
        default=[],
        help='按角色分组：格式 "角色名:file1.wav,file2.wav"（可多次传入）',
    )
    parser.add_argument("--min-delta", type=float, default=15.0, help="角色中位数最小 ΔF0 阈值(Hz)")
    parser.add_argument("--json", action="store_true", dest="as_json", help="输出结构化 JSON")
    args = parser.parse_args()

    speaker_files: dict[str, list[str]] = {}
    for item in args.group:
        if ":" not in item:
            continue
        spk, raw_list = item.split(":", 1)
        paths = [p.strip() for p in raw_list.split(",") if p.strip()]
        speaker_files.setdefault(spk.strip(), []).extend(paths)

    report = analyze_speaker_f0(speaker_files, min_median_delta_hz=args.min_delta)
    if args.as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print("=== 角色声学基频 F0 验收报告 ===")
        for spk, f0 in report["speaker_medians"].items():
            print(f"  {spk}: 中位数 F0 = {f0:.1f} Hz")
        if report["min_speaker_delta_hz"] is not None:
            print(f"  角色间最小中位数 ΔF0 = {report['min_speaker_delta_hz']:.1f} Hz (阈值 ≥ {args.min_delta:.1f} Hz)")
        if report["weak_pairs"]:
            print(f"  [WARN] 检出 {len(report['weak_pairs'])} 组单句基频过近配对，建议对薄弱角色重配拉大音高差。")
        print(f"  结论: {'PASS' if report['distinct_ok'] else 'WARN'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
