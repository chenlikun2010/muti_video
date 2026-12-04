#!/usr/bin/env python3
"""将多段 AI 短剧视频与多角色对白音频按绝对时间轴零漂移合成（安全参数版）。

Manifest (JSON) 示例:
{
  "output": "videos/episode.mp4",
  "tmp": "work/mux",
  "width": 720,
  "height": 1280,
  "fps": 25,
  "clips": [
    {
      "file": "work/clips/clip_1.mp4",
      "lines": [
        {"audio": "work/audio/line_1.wav", "offset": 0.4, "gain": -1.0, "normalize": true}
      ]
    }
  ],
  "music": {"file": "work/audio/bgm.mp3", "gain": -22, "fade_out": 2.5},
  "final_lufs": -16
}

相比旧版升级点:
1. 全程采用列表参数调用 subprocess（禁用 shell=True），彻底兼容中文路径与空格；
2. 逐镜先探测每条对白时长，若对白超出本镜视频长度则自动用 tpad 末帧定格补足，杜绝吞字与跨镜串音；
3. 严守绝对时间轴 adelay + amix(normalize=0:dropout_transition=0) + 最终 EBU R128 loudnorm。
"""
import json
import os
import subprocess
import sys
from pathlib import Path


def run_cmd(args: list[str]) -> None:
    proc = subprocess.run(args, capture_output=True, text=True)
    if proc.returncode != 0:
        sys.stderr.write("FAILED: " + " ".join(args) + "\n" + proc.stderr[-3000:] + "\n")
        sys.exit(1)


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


def assemble_from_manifest(manifest: dict) -> dict:
    width = int(manifest.get("width", 720))
    height = int(manifest.get("height", 1280))
    fps = int(manifest.get("fps", 25))
    out_path = Path(manifest["output"])
    tmp_dir = Path(manifest.get("tmp") or (out_path.parent / "_mux_tmp"))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)

    normalised: list[Path] = []
    timeline: list[dict] = []
    cursor = 0.0

    # 1) 规范化每一段纯视频（-an），若段内台词比画面长则自动 tpad 延展末帧防吞字
    for i, clip in enumerate(manifest["clips"]):
        src = clip["file"]
        if not os.path.exists(src):
            raise FileNotFoundError(f"缺少视频片段: {src}")

        raw_dur = probe_duration(src, "v:0") or probe_duration(src)
        needed_dur = raw_dur
        for line in clip.get("lines", []):
            a_path = line["audio"]
            if not os.path.exists(a_path):
                raise FileNotFoundError(f"缺少对白音频: {a_path}")
            end_in_clip = float(line.get("offset", 0.0)) + probe_duration(a_path) + 0.15
            if end_in_clip > needed_dur:
                needed_dur = end_in_clip

        pad_sec = max(0.0, needed_dur - raw_dur)
        vf = [
            f"scale={width}:{height}:force_original_aspect_ratio=increase",
            f"crop={width}:{height}",
            "setsar=1",
            f"fps={fps}",
        ]
        if pad_sec > 0.05:
            vf.append(f"tpad=stop_mode=clone:stop_duration={pad_sec:.3f}")
        vf.append("format=yuv420p")

        dst = tmp_dir / f"norm_{i + 1:02d}.mp4"
        run_cmd([
            "ffmpeg", "-v", "error", "-y",
            "-i", src,
            "-vf", ",".join(vf),
            "-an",
            "-t", f"{needed_dur:.3f}",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            str(dst),
        ])
        exact_dur = probe_duration(str(dst), "v:0") or needed_dur
        normalised.append(dst)

        for line in clip.get("lines", []):
            timeline.append({
                **line,
                "clip": i,
                "absolute": round(cursor + float(line.get("offset", 0.0)), 4),
            })
        cursor += exact_dur

    total = round(cursor, 4)

    # 2) 无缝拼接纯视频母带
    concat_file = tmp_dir / "concat.txt"
    concat_file.write_text(
        "".join(f"file '{p.resolve().as_posix()}'\n" for p in normalised),
        encoding="utf-8",
    )
    silent_mp4 = tmp_dir / "silent.mp4"
    run_cmd([
        "ffmpeg", "-v", "error", "-y",
        "-f", "concat", "-safe", "0",
        "-i", str(concat_file),
        "-c:v", "copy",
        str(silent_mp4),
    ])

    # 3) 按绝对时间轴构建多角色对白 + 情绪 BGM 音轨（禁用 dropout_transition 2s 淡入吃字）
    mix_cmd = ["ffmpeg", "-v", "error", "-y"]
    filters: list[str] = []

    if timeline:
        for idx, line in enumerate(timeline):
            mix_cmd += ["-i", line["audio"]]
            pre = "loudnorm=I=-19:TP=-2:LRA=7," if line.get("normalize", True) else ""
            delay_ms = int(round(line["absolute"] * 1000))
            gain = float(line.get("gain", -1.0))
            filters.append(
                f"[{idx}:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                f"{pre}adelay={delay_ms}|{delay_ms},volume={gain}dB[a{idx}]"
            )
        labels = "".join(f"[a{i}]" for i in range(len(timeline)))
        filters.append(f"{labels}amix=inputs={len(timeline)}:normalize=0:dropout_transition=0[dlg]")
    else:
        mix_cmd += ["-f", "lavfi", "-t", f"{total:.3f}", "-i", "anullsrc=r=44100:cl=stereo"]
        filters.append("[0:a]anull[dlg]")

    next_idx = len(timeline) if timeline else 1
    if manifest.get("music") and os.path.exists(manifest["music"]["file"]):
        music = manifest["music"]
        mix_cmd += ["-stream_loop", "-1", "-i", music["file"]]
        fade = float(music.get("fade_out", 2.5))
        gain = float(music.get("gain", -22.0))
        fade_st = max(0.0, total - fade)
        filters.append(
            f"[{next_idx}:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"atrim=0:{total:.3f},volume={gain}dB,afade=t=out:st={fade_st:.3f}:d={fade:.2f}[m]"
        )
        filters.append("[dlg][m]amix=inputs=2:normalize=0:dropout_transition=0[raw]")
    else:
        filters.append("[dlg]anull[raw]")

    final_lufs = float(manifest.get("final_lufs", -16))
    filters.append(f"[raw]apad,atrim=0:{total:.3f},loudnorm=I={final_lufs}:TP=-1.5:LRA=11[out]")

    mix_audio = tmp_dir / "mix.m4a"
    mix_cmd += [
        "-filter_complex", ";".join(filters),
        "-map", "[out]",
        "-t", f"{total:.3f}",
        "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "192k",
        str(mix_audio),
    ]
    run_cmd(mix_cmd)

    # 4) 零重编码封装最终 MP4
    run_cmd([
        "ffmpeg", "-v", "error", "-y",
        "-i", str(silent_mp4),
        "-i", str(mix_audio),
        "-c:v", "copy", "-c:a", "copy",
        "-movflags", "+faststart",
        str(out_path),
    ])

    summary = {
        "output": str(out_path),
        "total": total,
        "video_duration": round(probe_duration(str(out_path), "v:0"), 3),
        "audio_duration": round(probe_duration(str(out_path), "a:0"), 3),
        "lines": timeline,
    }
    (tmp_dir / "timeline.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit("用法: python3 align_and_mux.py <manifest.json>")
    manifest = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    summary = assemble_from_manifest(manifest)
    print(f"wrote {summary['output']} (video={summary['video_duration']}s, audio={summary['audio_duration']}s)")


if __name__ == "__main__":
    main()
