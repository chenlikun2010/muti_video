#!/usr/bin/env python3
"""交付前音画混音自动化质检脚本（支持 CLI 人类可读报告与 --json 结构化输出）。

检查项:
1. 成片视频流与音频流时长差（av_drift_sec < 0.15s）
2. 每句对白在绝对时间窗口内的峰值 dBFS（检测静音丢字/被淡入吃字）
3. 检测不同台词之间的时间重叠（overlaps）
4. 检测台词是否超出整片结束时间（overrun_sec）

用法:
  python3 check_mix.py <manifest.json> [finished.mp4] [--json]
"""
import json
import math
import os
import subprocess
import sys
from pathlib import Path


def decode_pcm(path: str, sr: int = 16000) -> list[float]:
    out = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", path, "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"],
        capture_output=True,
    ).stdout
    samples: list[float] = []
    for i in range(0, len(out) - 1, 2):
        v = int.from_bytes(out[i : i + 2], "little", signed=True)
        samples.append(v / 32768.0)
    return samples


def probe_duration(path: str, stream: str | None = None) -> float:
    cmd = ["ffprobe", "-v", "error"]
    if stream:
        cmd += ["-select_streams", stream, "-show_entries", "stream=duration"]
    else:
        cmd += ["-show_entries", "format=duration"]
    cmd += ["-of", "default=noprint_wrappers=1:nokey=1", path]
    out = subprocess.run(cmd, capture_output=True, text=True).stdout.strip()
    if not out:
        return 0.0
    return float(out.splitlines()[0])


def peak_db(samples: list[float], sr: int, start: float, end: float) -> float:
    a = max(0, int(start * sr))
    b = min(int(end * sr), len(samples))
    if b <= a:
        return -99.0
    p = max(abs(v) for v in samples[a:b])
    return round(20 * math.log10(p + 1e-12), 2)


def analyze_mix(manifest: dict, media_path: str | None = None) -> dict:
    media = media_path or manifest["output"]
    if not os.path.exists(media):
        raise FileNotFoundError(f"待检成片不存在: {media}")

    sr = 16000
    samples = decode_pcm(media, sr=sr)
    v_dur = probe_duration(media, "v:0")
    a_dur = probe_duration(media, "a:0")
    av_drift = round(abs(v_dur - a_dur), 4)

    cursor = 0.0
    windows: list[dict] = []
    for clip in manifest.get("clips", []):
        dur = probe_duration(clip["file"], "v:0") or probe_duration(clip["file"])
        for line in clip.get("lines", []):
            start = cursor + float(line.get("offset", 0.0))
            audio = line["audio"]
            line_dur = probe_duration(audio) if os.path.exists(audio) else float(line.get("duration", 0.0))
            windows.append({
                "name": os.path.basename(audio),
                "speaker": line.get("speaker", ""),
                "start": round(start, 3),
                "end": round(start + line_dur, 3),
                "duration": round(line_dur, 3),
            })
        cursor += dur
    total = round(max(cursor, v_dur), 3)

    line_reports: list[dict] = []
    problems: list[str] = []
    for i, w in enumerate(windows):
        db = peak_db(samples, sr, w["start"], w["end"])
        overlaps: list[str] = []
        for j, o in enumerate(windows):
            if i != j and w["start"] < o["end"] - 0.02 and o["start"] < w["end"] - 0.02:
                overlaps.append(o["name"])
        overrun = round(max(0.0, w["end"] - total), 3)
        if db < -40.0 or overlaps or overrun > 0.05:
            problems.append(w["name"])
        line_reports.append({
            **w,
            "peak_db": db,
            "overlaps": overlaps,
            "overrun_sec": overrun,
        })

    if av_drift >= 0.15:
        problems.append(f"AV_DRIFT({av_drift}s)")

    return {
        "ok": len(problems) == 0,
        "media": media,
        "video_duration_sec": round(v_dur, 3),
        "audio_duration_sec": round(a_dur, 3),
        "av_drift_sec": av_drift,
        "timeline_total_sec": total,
        "lines": line_reports,
        "problems": problems,
    }


def main() -> None:
    args = [a for a in sys.argv[1:] if a != "--json"]
    as_json = "--json" in sys.argv[1:]
    if not args:
        sys.exit("用法: python3 check_mix.py <manifest.json> [finished.mp4] [--json]")
    manifest = json.loads(Path(args[0]).read_text(encoding="utf-8"))
    media = args[1] if len(args) > 1 else manifest["output"]
    report = analyze_mix(manifest, media)
    if as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(
            f"成片: {report['media']} (video={report['video_duration_sec']}s, "
            f"audio={report['audio_duration_sec']}s, drift={report['av_drift_sec']}s)"
        )
        for ln in report["lines"]:
            ov = f" overlaps:{','.join(ln['overlaps'])}" if ln["overlaps"] else ""
            orun = f" OVERRUN(+{ln['overrun_sec']}s)" if ln["overrun_sec"] > 0 else ""
            print(f"  {ln['name']:<26} {ln['start']:6.2f}-{ln['end']:6.2f}s  peak={ln['peak_db']:6.1f} dB{ov}{orun}")
        print("OK" if report["ok"] else "PROBLEM: " + ", ".join(report["problems"]))


if __name__ == "__main__":
    main()
