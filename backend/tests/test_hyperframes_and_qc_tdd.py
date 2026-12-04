"""TDD：验证 HyperFrames HTML/GSAP 图文视频渲染引擎 + FFmpeg 物理质检闭环（黑屏/定格/静音/LUFS/Contact Sheet）。"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from app.services.hyperframes_service import (
    assemble_slideshow_with_hyperframes,
    build_hyperframes_slideshow_project,
    is_hyperframes_available,
    run_hyperframes_lint,
)
from app.services.media_qc_service import run_ffmpeg_video_qc


def _make_slide_jpg(path: Path, bg_rgb: tuple[int, int, int], accent_rgb: tuple[int, int, int], label: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (720, 1280), bg_rgb)
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([140, 260, 580, 920], radius=48, fill=accent_rgb)
    draw.ellipse([270, 420, 450, 600], fill=(255, 255, 255))
    draw.text((220, 740), label, fill=(35, 35, 35))
    img.save(path, format="JPEG", quality=92)


def _make_soothing_bgm(path: Path, duration_sec: float = 12.0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    res = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=261.63:duration={duration_sec},volume=0.22",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=329.63:duration={duration_sec},volume=0.16",
            "-filter_complex",
            "[0:a][1:a]amix=inputs=2:duration=shortest,lowpass=f=1200[a]",
            "-map",
            "[a]",
            "-ar",
            "44100",
            "-ac",
            "2",
            str(path),
        ],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stderr


@pytest.mark.asyncio
async def test_hyperframes_slideshow_render_and_ffmpeg_qc_pipeline(tmp_path: Path):
    """端到端实测：生成 HyperFrames HTML/GSAP 工程 -> hyperframes lint 通过 -> 渲染真实 MP4 -> 混入舒缓 BGM -> FFmpeg 物理质检全绿。"""
    assert is_hyperframes_available(), "本地 tools/hyperframes CLI 应已就绪"

    slides = []
    palettes = [
        ((244, 236, 224), (212, 163, 115), "SLIDE 1"),
        ((232, 238, 246), (130, 168, 210), "SLIDE 2"),
        ((245, 232, 236), (210, 145, 162), "SLIDE 3"),
    ]
    captions = [
        "修剪打磨二合一，细节一目了然",
        "隐藏式安全刀头，老人宝宝都安心",
        "自带碎屑收纳仓，一倒即净不乱飞",
    ]
    for i, (bg, acc, lbl) in enumerate(palettes):
        p = tmp_path / f"slide_{i + 1}.jpg"
        _make_slide_jpg(p, bg, acc, lbl)
        slides.append(
            {
                "image_path": p,
                "caption": captions[i],
                "scene_summary": f"核心卖点展示 {i + 1}",
                "duration_sec": 2.5,
            }
        )

    # 1. 验证工程构建 + hyperframes lint 预检
    proj_dir = tmp_path / "hf_lint_proj"
    idx_html, planned_dur = build_hyperframes_slideshow_project(
        project_dir=proj_dir,
        slides=slides,
        product_name="电动指甲刀",
        width=720,
        height=1280,
        transition_style="fade",
        visual_style="cream_minimal",
        enable_subtitles=True,
    )
    assert idx_html.exists()
    assert planned_dur > 5.0
    lint_res = run_hyperframes_lint(proj_dir)
    assert lint_res["passed"] is True, f"HyperFrames lint 存在错误: {lint_res}"

    # 2. 真实执行 HyperFrames 渲染 + FFmpeg 舒缓 BGM 混音
    bgm_path = tmp_path / "soothing_bgm.wav"
    _make_soothing_bgm(bgm_path, duration_sec=12.0)
    out_mp4 = tmp_path / "hf_out.mp4"

    final_dur, meta = await assemble_slideshow_with_hyperframes(
        slides=slides,
        product_name="电动指甲刀",
        output_path=out_mp4,
        aspect_ratio="9:16",
        resolution="720p",
        language="zh-CN",
        voice_config={
            "enable_tts": False,
            "enable_subtitles": True,
            "bgm_mode": "mood_auto",
            "bgm_mood": "warm_daily",
            "enable_sfx": False,
            "sfx_preset": "none",
            "transition_style": "fade",
            "visual_style": "cream_minimal",
        },
        bgm_path=bgm_path,
        sfx_by_tag={},
        fps=24,
    )
    assert meta["engine"] == "hyperframes"
    assert out_mp4.exists() and out_mp4.stat().st_size > 20_000
    assert final_dur >= 5.5

    # 3. 执行升级版 FFmpeg 物理质检（ffprobe流 + 黑屏 + 定格 + 静音 + LUFS + 缩略图接触表）
    qc = run_ffmpeg_video_qc(out_mp4, output_dir=tmp_path)
    assert qc["passed"] is True, f"FFmpeg 质检未通过: {qc}"
    assert qc["stream_info"]["width"] == 720
    assert qc["stream_info"]["height"] == 1280
    assert qc["stream_info"]["has_audio"] is True
    assert qc["black_frames_detected"] is False
    assert qc["freeze_detected"] is False
    assert qc["long_silence_detected"] is False
    assert qc["integrated_lufs"] is not None and -24.0 <= qc["integrated_lufs"] <= -10.0
    assert qc["contact_sheet_path"] and Path(qc["contact_sheet_path"]).exists()


def test_hyperframes_mixed_ai_video_and_locked_image_passes_lint(tmp_path: Path):
    """验证 HyperFrames 支持在同一作品中混排 AI 动态视频 (<video muted>) 与 100% 锁品静态图 (<img>) 且通过 hyperframes lint。"""
    img1 = tmp_path / "s1.jpg"
    img2 = tmp_path / "s2.jpg"
    _make_slide_jpg(img1, (240, 232, 224), (210, 160, 110), "AI VID FRAME")
    _make_slide_jpg(img2, (230, 238, 245), (120, 165, 210), "LOCKED IMG")
    vid1 = tmp_path / "s1.mp4"
    res = subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y",
            "-loop", "1", "-i", str(img1), "-t", "3",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(vid1),
        ],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stderr

    proj_dir = tmp_path / "hf_mixed"
    idx_html, total_dur = build_hyperframes_slideshow_project(
        project_dir=proj_dir,
        slides=[
            {
                "image_path": img1,
                "video_path": vid1,
                "render_mode": "ai_video",
                "caption": "动态演示安全修剪",
                "scene_summary": "镜头 1 动态演示",
                "duration_sec": 3.0,
            },
            {
                "image_path": img2,
                "video_path": None,
                "render_mode": "static_ken_burns",
                "caption": "100% 锁品细节特写",
                "scene_summary": "镜头 2 锁品特写",
                "duration_sec": 3.0,
            },
        ],
        product_name="电动指甲刀",
        width=720,
        height=1280,
    )
    html_text = idx_html.read_text(encoding="utf-8")
    assert "<video" in html_text and "muted" in html_text
    assert "<img " in html_text
    # 成片画面仅展示观众口播字幕 caption，严禁将内部分镜导演提示词 scene_summary 泄漏进视频画面！
    assert "动态演示安全修剪" in html_text
    assert "100% 锁品细节特写" in html_text
    assert "镜头 1 动态演示" not in html_text
    assert "镜头 2 锁品特写" not in html_text
    assert "caption-sub" not in html_text or '<p class="caption-sub">' not in html_text
    assert total_dur > 4.5
    lint_res = run_hyperframes_lint(proj_dir)
    assert lint_res["passed"] is True, f"混排工程 lint 失败: {lint_res}"

