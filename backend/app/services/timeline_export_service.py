"""零依赖时间轴导出服务：一键导出剪映/FCPX (.fcpxml 1.10) 与 Premiere Pro (.xml FCP7)。

纯 Python 标准库实现，不依赖任何第三方商业库：
- FCPXML 1.10：可直接导入剪映专业版（Jianying / CapCut）、Final Cut Pro X、DaVinci Resolve；
- FCP7 XML (xmeml v4)：可直接导入 Adobe Premiere Pro、DaVinci Resolve；
支持把分镜视频片段、对话标记（Marker）以及独立 BGM 音轨完整映射到专业剪辑软件时间轴，方便二次精剪。
"""

from dataclasses import dataclass
from pathlib import Path
from xml.dom import minidom
from xml.etree import ElementTree as ET

from app.services.ffmpeg_service import probe_media_duration


@dataclass
class TimelineClipItem:
    name: str
    file_path: Path
    duration_sec: float
    speaker: str = ""
    subtitle_text: str = ""


def _sec_to_frames(sec: float, fps: int) -> int:
    return max(1, int(round(max(0.04, float(sec)) * fps)))


def _rational(frames: int, fps: int) -> str:
    return f"{frames}/{fps}s"


def _pretty_xml(root: ET.Element, doctype: str | None = None) -> str:
    raw = ET.tostring(root, encoding="utf-8")
    parsed = minidom.parseString(raw)
    body = parsed.toprettyxml(indent="  ", encoding="utf-8").decode("utf-8")
    # 去掉多余空白行
    lines = [ln for ln in body.splitlines() if ln.strip()]
    if doctype and lines and lines[0].startswith("<?xml"):
        lines.insert(1, doctype)
    return "\n".join(lines) + "\n"


def _resolve_duration(item_dur: float, path: Path) -> float:
    if item_dur and item_dur > 0.05:
        return float(item_dur)
    if path.exists():
        probed = probe_media_duration(path)
        if probed > 0.05:
            return probed
    return 3.0


def build_fcpxml_1_10(
    project_name: str,
    clips: list[TimelineClipItem],
    width: int = 720,
    height: int = 1280,
    fps: int = 25,
    bgm_path: Path | None = None,
    bgm_gain_db: float = -24.0,
) -> str:
    """构建标准 FCPXML 1.10 字符串（兼容剪映专业版 / Final Cut Pro X / DaVinci Resolve）。"""
    if not clips:
        raise ValueError("没有可导出的视频片段")

    root = ET.Element("fcpxml", {"version": "1.10"})
    resources = ET.SubElement(root, "resources")
    ET.SubElement(
        resources,
        "format",
        {
            "id": "r1",
            "name": f"FFVideoFormat{width}x{height}p{fps}",
            "frameDuration": f"1/{fps}s",
            "width": str(width),
            "height": str(height),
            "colorSpace": "1-1-1 (Rec. 709)",
        },
    )

    asset_entries: list[tuple[str, TimelineClipItem, int]] = []
    total_frames = 0
    for idx, clip in enumerate(clips, start=1):
        rid = f"r_clip_{idx}"
        dur = _resolve_duration(clip.duration_sec, clip.file_path)
        frames = _sec_to_frames(dur, fps)
        total_frames += frames
        asset = ET.SubElement(
            resources,
            "asset",
            {
                "id": rid,
                "name": clip.name or f"Shot_{idx:02d}",
                "start": "0s",
                "duration": _rational(frames, fps),
                "hasVideo": "1",
                "hasAudio": "1",
                "format": "r1",
                "audioSources": "1",
                "audioChannels": "2",
                "audioRate": "44100",
            },
        )
        ET.SubElement(
            asset,
            "media-rep",
            {
                "kind": "original-media",
                "src": clip.file_path.resolve().as_uri(),
            },
        )
        asset_entries.append((rid, clip, frames))

    bgm_rid: str | None = None
    if bgm_path and bgm_path.exists():
        bgm_rid = "r_bgm_1"
        bgm_dur = probe_media_duration(bgm_path) or (total_frames / fps)
        bgm_frames = max(total_frames, _sec_to_frames(bgm_dur, fps))
        bgm_asset = ET.SubElement(
            resources,
            "asset",
            {
                "id": bgm_rid,
                "name": bgm_path.stem,
                "start": "0s",
                "duration": _rational(bgm_frames, fps),
                "hasVideo": "0",
                "hasAudio": "1",
                "audioSources": "1",
                "audioChannels": "2",
                "audioRate": "44100",
            },
        )
        ET.SubElement(
            bgm_asset,
            "media-rep",
            {"kind": "original-media", "src": bgm_path.resolve().as_uri()},
        )

    library = ET.SubElement(root, "library")
    event = ET.SubElement(library, "event", {"name": project_name or "AI_Video_Project"})
    project = ET.SubElement(event, "project", {"name": project_name or "AI_Video_Project"})
    sequence = ET.SubElement(
        project,
        "sequence",
        {
            "format": "r1",
            "duration": _rational(total_frames, fps),
            "tcStart": "0s",
            "tcFormat": "NDF",
            "audioLayout": "stereo",
            "audioRate": "44.1k",
        },
    )
    spine = ET.SubElement(sequence, "spine")

    cursor_frames = 0
    for idx, (rid, clip, frames) in enumerate(asset_entries):
        ac = ET.SubElement(
            spine,
            "asset-clip",
            {
                "name": clip.name or f"Shot_{idx + 1:02d}",
                "ref": rid,
                "offset": _rational(cursor_frames, fps),
                "start": "0s",
                "duration": _rational(frames, fps),
                "tcFormat": "NDF",
            },
        )
        if clip.subtitle_text.strip():
            label = f"{clip.speaker}: {clip.subtitle_text.strip()}" if clip.speaker else clip.subtitle_text.strip()
            ET.SubElement(
                ac,
                "marker",
                {
                    "start": "0s",
                    "duration": f"1/{fps}s",
                    "value": label[:120],
                },
            )
        # 在第一段视频上挂载全片独立 BGM 音轨（lane="-1"），剪映/FCPX 打开即可单独调音量或换歌
        if idx == 0 and bgm_rid:
            bgm_el = ET.SubElement(
                ac,
                "asset-clip",
                {
                    "name": bgm_path.stem if bgm_path else "BGM",
                    "ref": bgm_rid,
                    "lane": "-1",
                    "offset": "0s",
                    "start": "0s",
                    "duration": _rational(total_frames, fps),
                    "audioRole": "music",
                },
            )
            ET.SubElement(bgm_el, "adjust-volume", {"amount": f"{bgm_gain_db:.1f}dB"})

        cursor_frames += frames

    return _pretty_xml(root, doctype="<!DOCTYPE fcpxml>")


def build_premiere_fcp7_xml(
    project_name: str,
    clips: list[TimelineClipItem],
    width: int = 720,
    height: int = 1280,
    fps: int = 25,
    bgm_path: Path | None = None,
) -> str:
    """构建标准 FCP7 XML (xmeml v4) 字符串（兼容 Adobe Premiere Pro / DaVinci Resolve）。"""
    if not clips:
        raise ValueError("没有可导出的视频片段")

    root = ET.Element("xmeml", {"version": "4"})
    seq = ET.SubElement(root, "sequence", {"id": "sequence-1"})
    ET.SubElement(seq, "name").text = project_name or "AI_Video_Project"

    clip_frames_list = [_sec_to_frames(_resolve_duration(c.duration_sec, c.file_path), fps) for c in clips]
    total_frames = sum(clip_frames_list)
    ET.SubElement(seq, "duration").text = str(total_frames)

    rate = ET.SubElement(seq, "rate")
    ET.SubElement(rate, "timebase").text = str(fps)
    ET.SubElement(rate, "ntsc").text = "FALSE"

    media = ET.SubElement(seq, "media")
    video = ET.SubElement(media, "video")
    v_fmt = ET.SubElement(video, "format")
    v_sc = ET.SubElement(v_fmt, "samplecharacteristics")
    ET.SubElement(v_sc, "width").text = str(width)
    ET.SubElement(v_sc, "height").text = str(height)
    v_rate = ET.SubElement(v_sc, "rate")
    ET.SubElement(v_rate, "timebase").text = str(fps)
    ET.SubElement(v_rate, "ntsc").text = "FALSE"
    v_track = ET.SubElement(video, "track")

    audio = ET.SubElement(media, "audio")
    a_track_voice = ET.SubElement(audio, "track")

    cursor = 0
    for idx, (clip, frames) in enumerate(zip(clips, clip_frames_list), start=1):
        file_id = f"file-clip-{idx}"
        clip_name = clip.name or f"Shot_{idx:02d}"
        file_uri = clip.file_path.resolve().as_uri()

        # Video clipitem
        v_item = ET.SubElement(v_track, "clipitem", {"id": f"vclip-{idx}"})
        ET.SubElement(v_item, "name").text = clip_name
        ET.SubElement(v_item, "duration").text = str(frames)
        r_el = ET.SubElement(v_item, "rate")
        ET.SubElement(r_el, "timebase").text = str(fps)
        ET.SubElement(r_el, "ntsc").text = "FALSE"
        ET.SubElement(v_item, "start").text = str(cursor)
        ET.SubElement(v_item, "end").text = str(cursor + frames)
        ET.SubElement(v_item, "in").text = "0"
        ET.SubElement(v_item, "out").text = str(frames)

        f_el = ET.SubElement(v_item, "file", {"id": file_id})
        ET.SubElement(f_el, "name").text = clip.file_path.name
        ET.SubElement(f_el, "pathurl").text = file_uri
        ET.SubElement(f_el, "duration").text = str(frames)
        fr_el = ET.SubElement(f_el, "rate")
        ET.SubElement(fr_el, "timebase").text = str(fps)
        ET.SubElement(fr_el, "ntsc").text = "FALSE"

        if clip.subtitle_text.strip():
            mk = ET.SubElement(v_item, "marker")
            ET.SubElement(mk, "name").text = clip.speaker or clip_name
            ET.SubElement(mk, "comment").text = clip.subtitle_text.strip()[:160]
            ET.SubElement(mk, "in").text = "0"
            ET.SubElement(mk, "out").text = "-1"

        # Audio clipitem (引用同一文件)
        a_item = ET.SubElement(a_track_voice, "clipitem", {"id": f"aclip-{idx}"})
        ET.SubElement(a_item, "name").text = clip_name
        ET.SubElement(a_item, "duration").text = str(frames)
        ar_el = ET.SubElement(a_item, "rate")
        ET.SubElement(ar_el, "timebase").text = str(fps)
        ET.SubElement(ar_el, "ntsc").text = "FALSE"
        ET.SubElement(a_item, "start").text = str(cursor)
        ET.SubElement(a_item, "end").text = str(cursor + frames)
        ET.SubElement(a_item, "in").text = "0"
        ET.SubElement(a_item, "out").text = str(frames)
        ET.SubElement(a_item, "file", {"id": file_id})

        cursor += frames

    if bgm_path and bgm_path.exists():
        a_track_bgm = ET.SubElement(audio, "track")
        bgm_item = ET.SubElement(a_track_bgm, "clipitem", {"id": "aclip-bgm-1"})
        ET.SubElement(bgm_item, "name").text = bgm_path.stem
        ET.SubElement(bgm_item, "duration").text = str(total_frames)
        br_el = ET.SubElement(bgm_item, "rate")
        ET.SubElement(br_el, "timebase").text = str(fps)
        ET.SubElement(br_el, "ntsc").text = "FALSE"
        ET.SubElement(bgm_item, "start").text = "0"
        ET.SubElement(bgm_item, "end").text = str(total_frames)
        ET.SubElement(bgm_item, "in").text = "0"
        ET.SubElement(bgm_item, "out").text = str(total_frames)
        bf_el = ET.SubElement(bgm_item, "file", {"id": "file-bgm-1"})
        ET.SubElement(bf_el, "name").text = bgm_path.name
        ET.SubElement(bf_el, "pathurl").text = bgm_path.resolve().as_uri()
        ET.SubElement(bf_el, "duration").text = str(total_frames)

    return _pretty_xml(root, doctype="<!DOCTYPE xmeml>")
