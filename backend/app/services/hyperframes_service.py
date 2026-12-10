"""HyperFrames (HTML/CSS/GSAP) 图文视频渲染引擎适配层。

核心工作流（借鉴 heygen-com/hyperframes + yomislight/claude-video-editing）：
1. 基于图生图产出的高清商品介绍图与卖点文案，自动生成确定性 HTML/CSS/GSAP Composition 工程；
   - 本地内嵌 gsap.min.js（离线零 CDN 依赖、确定性逐帧 seek）
   - 按画面风格（极简奶油/高级棚拍/温馨居家/科技干净）生成高对比度毛玻璃卖点卡片 + 顶部页码进度条 + 柔和运镜转场
   - 严格避让抖音/小红书/TikTok 底部与右侧 UI 遮挡安全区
2. 先执行 `hyperframes lint --json` 做静态结构检查；
3. 调用 `hyperframes render` 渲染高清 30fps MP4 画面；
4. 使用 FFmpeg 无损合流（`-c:v copy`）混入舒缓 BGM（EBU R128 -16 LUFS，或叠加可选 TTS 人声自动闪避）及轻柔转场 SFX；
5. 最终交由 `media_qc_service.run_ffmpeg_video_qc()` 做黑屏/定格/静音/响度/抽帧总览接触表全自动质检。
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from app.core.config import ROOT_DIR
from app.services.ffmpeg_service import (
    _synthesize_ecom_line_audio,
    probe_media_duration,
)
from app.services.genai_provider import _aspect_to_dimensions

logger = logging.getLogger(__name__)

HYPERFRAMES_RUNTIME_DIR = ROOT_DIR / "tools" / "hyperframes"
HYPERFRAMES_BIN = HYPERFRAMES_RUNTIME_DIR / "node_modules" / ".bin" / "hyperframes"
LOCAL_GSAP_MIN_JS = HYPERFRAMES_RUNTIME_DIR / "node_modules" / "gsap" / "dist" / "gsap.min.js"

_STYLE_THEMES: dict[str, dict[str, str]] = {
    "cream_minimal": {
        "ground": "#F5EFE6",
        "accent": "#D4A373",
        "badge_bg": "rgba(255, 250, 244, 0.88)",
        "badge_fg": "#3B2F2F",
        "card_bg": "rgba(28, 22, 18, 0.58)",
        "card_border": "rgba(255, 245, 232, 0.28)",
        "headline_fg": "#FFFDF9",
        "sub_fg": "#F5E9D9",
        "scrim": "linear-gradient(180deg, rgba(24,18,14,0.28) 0%, rgba(24,18,14,0.0) 24%, rgba(24,18,14,0.08) 58%, rgba(24,18,14,0.72) 100%)",
    },
    "studio_luxury": {
        "ground": "#0D0E12",
        "accent": "#E6C78E",
        "badge_bg": "rgba(18, 20, 26, 0.82)",
        "badge_fg": "#F5DFB6",
        "card_bg": "rgba(12, 13, 18, 0.66)",
        "card_border": "rgba(230, 199, 142, 0.34)",
        "headline_fg": "#FFFFFF",
        "sub_fg": "#E6D8BE",
        "scrim": "linear-gradient(180deg, rgba(8,9,12,0.34) 0%, rgba(8,9,12,0.0) 24%, rgba(8,9,12,0.12) 56%, rgba(8,9,12,0.82) 100%)",
    },
    "warm_home": {
        "ground": "#FBF5EE",
        "accent": "#E08E6D",
        "badge_bg": "rgba(255, 248, 242, 0.90)",
        "badge_fg": "#5A3324",
        "card_bg": "rgba(42, 26, 20, 0.56)",
        "card_border": "rgba(255, 224, 208, 0.30)",
        "headline_fg": "#FFFDFB",
        "sub_fg": "#FCE4D6",
        "scrim": "linear-gradient(180deg, rgba(35,20,14,0.25) 0%, rgba(35,20,14,0.0) 24%, rgba(35,20,14,0.08) 58%, rgba(35,20,14,0.72) 100%)",
    },
    "tech_clean": {
        "ground": "#0B1120",
        "accent": "#38BDF8",
        "badge_bg": "rgba(15, 23, 42, 0.82)",
        "badge_fg": "#BAE6FD",
        "card_bg": "rgba(15, 23, 42, 0.64)",
        "card_border": "rgba(56, 189, 248, 0.34)",
        "headline_fg": "#F8FAFC",
        "sub_fg": "#CBD5E1",
        "scrim": "linear-gradient(180deg, rgba(11,17,32,0.34) 0%, rgba(11,17,32,0.0) 24%, rgba(11,17,32,0.10) 58%, rgba(11,17,32,0.80) 100%)",
    },
}


def resolve_hyperframes_bin() -> Path | None:
    """定位可用的 HyperFrames CLI 可执行文件（优先项目本地 tools/hyperframes）。"""
    if HYPERFRAMES_BIN.exists():
        return HYPERFRAMES_BIN
    global_bin = shutil.which("hyperframes")
    return Path(global_bin) if global_bin else None


def is_hyperframes_available() -> bool:
    return resolve_hyperframes_bin() is not None


def _build_hyperframes_env() -> dict[str, str]:
    """自动注入本机已安装的 Chrome 路径，避免离线/代理环境下重复下载 chrome-headless-shell。"""
    env = dict(os.environ)
    if not env.get("HYPERFRAMES_BROWSER_PATH"):
        candidates = [
            Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            Path("/Applications/Chromium.app/Contents/MacOS/Chromium"),
            Path("/usr/bin/google-chrome"),
            Path("/usr/bin/chromium"),
            Path("/usr/bin/chromium-browser"),
        ]
        for c in candidates:
            if c.exists():
                env["HYPERFRAMES_BROWSER_PATH"] = str(c)
                break
    return env


def build_hyperframes_slideshow_project(
    project_dir: Path,
    slides: list[dict[str, Any]],
    product_name: str,
    width: int,
    height: int,
    transition_style: str = "fade",
    visual_style: str = "cream_minimal",
    enable_subtitles: bool = True,
    fps: int = 30,
) -> tuple[Path, float]:
    """
    生成符合 HyperFrames v0.9+ 规范的确定性 HTML/CSS/GSAP 图文视频项目目录。

    slides 每项格式：
    {"image_path": Path, "caption": str, "scene_summary": str, "duration_sec": float}
    返回：(index_html_path, total_duration_sec)
    """
    project_dir.mkdir(parents=True, exist_ok=True)
    assets_dir = project_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)

    # 1. 复制本地 GSAP 实现 100% 离线确定性渲染
    gsap_tag = '<script src="https://cdn.jsdelivr.net/npm/gsap@3.15.0/dist/gsap.min.js"></script>'
    if LOCAL_GSAP_MIN_JS.exists():
        shutil.copyfile(LOCAL_GSAP_MIN_JS, assets_dir / "gsap.min.js")
        gsap_tag = '<script src="assets/gsap.min.js"></script>'

    theme = _STYLE_THEMES.get(visual_style, _STYLE_THEMES["cream_minimal"])
    is_portrait = height >= width
    title_size = int(round(min(width, height) * (0.056 if is_portrait else 0.044)))
    sub_size = max(18, int(round(title_size * 0.56)))
    badge_size = max(16, int(round(title_size * 0.48)))

    trans_sec = 0.0 if transition_style == "cut" else 0.45
    total_slides = len(slides)

    # 计算每张卡片的时间轴起点和持续时长（同时支持 100% 锁品静态图 <img> 与 AI 动态片段 <video> 混排！）
    timeline_items: list[dict[str, Any]] = []
    cursor = 0.0
    for idx, sl in enumerate(slides):
        vid_raw = sl.get("video_path")
        use_video = (
            str(sl.get("render_mode") or "static_ken_burns") == "ai_video"
            and vid_raw is not None
            and Path(vid_raw).exists()
        )
        if use_video:
            src_vid = Path(vid_raw)
            v_ext = src_vid.suffix.lower() if src_vid.suffix else ".mp4"
            local_vid_name = f"slide_{idx + 1:02d}{v_ext}"
            shutil.copyfile(src_vid, assets_dir / local_vid_name)
            media_src = f"assets/{local_vid_name}"
        else:
            src_img = Path(sl["image_path"])
            ext = src_img.suffix.lower() if src_img.suffix else ".jpg"
            local_name = f"slide_{idx + 1:02d}{ext}"
            shutil.copyfile(src_img, assets_dir / local_name)
            media_src = f"assets/{local_name}"

        dur = max(2.0, float(sl.get("duration_sec") or 3.0))
        start_t = 0.0 if idx == 0 else max(0.0, cursor - trans_sec)
        end_t = start_t + dur
        cursor = end_t
        timeline_items.append(
            {
                "idx": idx,
                "num": f"{idx + 1:02d}",
                "is_video": use_video,
                "media_src": media_src,
                "caption": str(sl.get("caption") or "").strip(),
                "summary": str(sl.get("scene_summary") or "").strip(),
                "start": round(start_t, 3),
                "duration": round(dur, 3),
                "end": round(end_t, 3),
            }
        )

    total_duration = round(max(2.0, cursor), 3)

    # 清理商品名称中的平台活动前缀（如 【TikTokShopHolidayHaul】），避免中文括号标签直接印进海外视频
    import re
    clean_product_name = re.sub(r"^(?:【[^】]*】\s*)+", "", (product_name or "").strip()).strip() or (product_name or "").strip()
    if len(clean_product_name) > 42:
        clean_product_name = clean_product_name[:41].rstrip() + "…"

    # 构建每张图文卡片 DOM（全部标为 class="clip" + data-start + data-duration，通过 HyperFrames lint）
    # 注意：严禁把内部分镜导演提示词 scene_summary 渲染进观众看到的视频画面，仅展示口播字幕 caption！
    slide_dom_blocks: list[str] = []
    for item in timeline_items:
        idx = item["idx"]
        cap_html = html.escape(item["caption"]) if item["caption"] else ""
        caption_block = ""
        if enable_subtitles and cap_html:
            caption_block = f"""
          <div class="caption-card" id="cap-{idx}">
            <div class="caption-pill">{html.escape(clean_product_name)} · {item["num"]}/{total_slides:02d}</div>
            <h2 class="caption-title">{cap_html}</h2>
          </div>"""

        if item["is_video"]:
            # HyperFrames 规范：<video> 必须作为舞台直接子元素声明 data-start/data-duration，不能嵌套在另一个定时容器内
            slide_dom_blocks.append(
                f"""      <video
        id="img-{idx}"
        class="clip slide-photo"
        src="{item['media_src']}"
        data-start="{item['start']}"
        data-duration="{item['duration']}"
        data-track-index="{idx}"
        muted
        playsinline
      ></video>
      <section
        id="slide-{idx}"
        class="clip slide-layer"
        data-start="{item['start']}"
        data-duration="{item['duration']}"
        data-track-index="{idx}"
      >
        <div class="scrim"></div>{caption_block}
      </section>"""
            )
        else:
            slide_dom_blocks.append(
                f"""      <section
        id="slide-{idx}"
        class="clip slide-layer"
        data-start="{item['start']}"
        data-duration="{item['duration']}"
        data-track-index="{idx}"
      >
        <div class="photo-wrap">
          <img id="img-{idx}" class="slide-photo" src="{item['media_src']}" alt="slide {item['num']}" />
        </div>
        <div class="scrim"></div>{caption_block}
      </section>"""
            )

    # 顶部步骤指示条（放在安全区顶部，带实时进度高亮）
    dots_html = "\n".join(
        f'        <div class="progress-seg"><div class="progress-fill" id="prog-{i}"></div></div>'
        for i in range(total_slides)
    )

    # 确定性 GSAP 动画脚本（严禁 Math.random / Date.now）
    gsap_lines: list[str] = [
        "const tl = gsap.timeline({ paused: true });",
        f'const totalDur = {total_duration};',
    ]
    for item in timeline_items:
        idx = item["idx"]
        st = item["start"]
        dur = item["duration"]
        if item["is_video"]:
            # AI 动态视频镜头保持原画幅稳定展示（仅微弱呼吸感 1.0 -> 1.02，避免裁切主体动作）
            from_img = "{ scale: 1.0, xPercent: 0, yPercent: 0 }"
            to_img = "{ scale: 1.02, xPercent: 0, yPercent: 0, duration: " + f"{dur:.3f}, ease: 'none' }}"
        elif idx % 3 == 0:
            # 交替轻柔运镜方向（放大 / 轻缓回拉 / 轻微横移）
            from_img = "{ scale: 1.02, xPercent: 0, yPercent: 0 }"
            to_img = "{ scale: 1.09, xPercent: 0, yPercent: -1.0, duration: " + f"{dur:.3f}, ease: 'none' }}"
        elif idx % 3 == 1:
            from_img = "{ scale: 1.09, xPercent: -1.0, yPercent: 0 }"
            to_img = "{ scale: 1.02, xPercent: 1.0, yPercent: 0, duration: " + f"{dur:.3f}, ease: 'none' }}"
        else:
            from_img = "{ scale: 1.03, xPercent: 1.0, yPercent: -0.6 }"
            to_img = "{ scale: 1.08, xPercent: -1.0, yPercent: 0.6, duration: " + f"{dur:.3f}, ease: 'none' }}"

        gsap_lines.append(f'tl.fromTo("#img-{idx}", {from_img}, {to_img}, {st:.3f});')

        # 卡片入场转场（首张平稳淡入，后续按 transition_style 切换）
        if idx == 0:
            gsap_lines.append(
                f'tl.fromTo("#slide-{idx}", {{ opacity: 0.92 }}, {{ opacity: 1, duration: 0.35, ease: "power2.out" }}, 0);'
            )
        else:
            if transition_style == "slideleft":
                gsap_lines.append(
                    f'tl.fromTo("#slide-{idx}", {{ xPercent: 100, opacity: 1 }}, {{ xPercent: 0, opacity: 1, duration: {trans_sec:.3f}, ease: "power3.inOut" }}, {st:.3f});'
                )
            elif transition_style == "cut":
                gsap_lines.append(f'tl.set("#slide-{idx}", {{ opacity: 1 }}, {st:.3f});')
            else:
                # fade / dissolve
                gsap_lines.append(
                    f'tl.fromTo("#slide-{idx}", {{ opacity: 0 }}, {{ opacity: 1, duration: {trans_sec:.3f}, ease: "power2.inOut" }}, {st:.3f});'
                )

        # 卖点卡片文字优雅上浮入场 + 退场（仅当有观众口播字幕时生成动画，严禁渲染空卡片）
        if enable_subtitles and item["caption"]:
            cap_in = round(st + (0.22 if idx > 0 else 0.18), 3)
            cap_out = round(max(cap_in + 0.4, item["end"] - 0.32), 3)
            gsap_lines.append(
                f'tl.fromTo("#cap-{idx}", {{ opacity: 0, y: 26 }}, {{ opacity: 1, y: 0, duration: 0.42, ease: "power3.out" }}, {cap_in:.3f});'
            )
            if idx < total_slides - 1:
                gsap_lines.append(
                    f'tl.to("#cap-{idx}", {{ opacity: 0, y: -12, duration: 0.25, ease: "power2.in" }}, {cap_out:.3f});'
                )

        # 顶部指示进度条推进
        gsap_lines.append(
            f'tl.fromTo("#prog-{idx}", {{ scaleX: 0 }}, {{ scaleX: 1, duration: {dur:.3f}, ease: "none" }}, {st:.3f});'
        )

    gsap_lines.append('window.__timelines = window.__timelines || {};')
    gsap_lines.append('window.__timelines["main"] = tl;')
    gsap_lines.append("tl.seek(0);")

    # 抖音/小红书安全区边距（右侧 14% 避开点赞评论，底部 17% 避开文案区，顶部 7% 避开状态栏）
    safe_bottom = "17%" if is_portrait else "9%"
    safe_right = "13%" if is_portrait else "7%"
    safe_left = "6%"

    index_html = f"""<!doctype html>
<html lang="zh-CN">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width={width}, height={height}" />
    {gsap_tag}
    <style>
      :root {{
        --ground: {theme["ground"]};
        --accent: {theme["accent"]};
        --badge-bg: {theme["badge_bg"]};
        --badge-fg: {theme["badge_fg"]};
        --card-bg: {theme["card_bg"]};
        --card-border: {theme["card_border"]};
        --headline-fg: {theme["headline_fg"]};
        --sub-fg: {theme["sub_fg"]};
        --font-display: system-ui, -apple-system, "PingFang SC", "Hiragino Sans", "Apple SD Gothic Neo", "Thonburi", "Noto Sans", sans-serif;
      }}
      * {{
        margin: 0;
        padding: 0;
        box-sizing: border-box;
      }}
      html,
      body {{
        margin: 0;
        width: {width}px;
        height: {height}px;
        overflow: hidden;
        background: var(--ground);
        font-family: var(--font-display);
      }}
      #root {{
        position: relative;
        width: {width}px;
        height: {height}px;
        overflow: hidden;
        background: var(--ground);
      }}
      .clip {{
        position: absolute;
        inset: 0;
        width: 100%;
        height: 100%;
      }}
      .slide-layer {{
        overflow: hidden;
      }}
      .photo-wrap {{
        position: absolute;
        inset: 0;
        overflow: hidden;
      }}
      .slide-photo {{
        width: 100%;
        height: 100%;
        object-fit: cover;
        display: block;
        transform-origin: center center;
        will-change: transform;
      }}
      .scrim {{
        position: absolute;
        inset: 0;
        background: {theme["scrim"]};
        pointer-events: none;
      }}
      .top-progress {{
        position: absolute;
        top: 4.5%;
        left: 6%;
        right: 6%;
        display: flex;
        gap: 8px;
        z-index: 40;
      }}
      .progress-seg {{
        flex: 1;
        height: 5px;
        border-radius: 999px;
        background: rgba(255, 255, 255, 0.28);
        overflow: hidden;
      }}
      .progress-fill {{
        width: 100%;
        height: 100%;
        border-radius: 999px;
        background: var(--accent);
        transform-origin: left center;
        transform: scaleX(0);
      }}
      .caption-card {{
        position: absolute;
        left: {safe_left};
        right: {safe_right};
        bottom: {safe_bottom};
        z-index: 30;
        padding: 16px 22px;
        border-radius: 18px;
        background: var(--card-bg);
        border: 1.5px solid var(--card-border);
        backdrop-filter: blur(14px);
        -webkit-backdrop-filter: blur(14px);
        box-shadow: 0 14px 34px rgba(0, 0, 0, 0.24);
      }}
      .caption-pill {{
        display: inline-block;
        padding: 5px 12px;
        border-radius: 999px;
        background: var(--badge-bg);
        color: var(--badge-fg);
        font-size: {badge_size}px;
        font-weight: 700;
        letter-spacing: 0.03em;
        margin-bottom: 8px;
      }}
      .caption-title {{
        color: var(--headline-fg);
        font-size: {title_size}px;
        font-weight: 700;
        line-height: 1.32;
        letter-spacing: 0.01em;
        word-break: break-word;
      }}
      .caption-sub {{
        margin-top: 8px;
        color: var(--sub-fg);
        font-size: {sub_size}px;
        font-weight: 500;
        line-height: 1.4;
        opacity: 0.92;
      }}
    </style>
  </head>
  <body>
    <div
      id="root"
      data-composition-id="main"
      data-start="0"
      data-duration="{total_duration}"
      data-width="{width}"
      data-height="{height}"
      data-fps="{fps}"
    >
{chr(10).join(slide_dom_blocks)}
      <div
        id="hud-progress"
        class="clip"
        data-start="0"
        data-duration="{total_duration}"
        data-track-index="{total_slides}"
      >
        <div class="top-progress">
{dots_html}
        </div>
      </div>
    </div>
    <script>
      {chr(10).join("      " + ln for ln in gsap_lines)}
    </script>
  </body>
</html>
"""

    index_path = project_dir / "index.html"
    index_path.write_text(index_html, encoding="utf-8")

    (project_dir / "hyperframes.json").write_text(
        json.dumps(
            {
                "$schema": "https://hyperframes.heygen.com/schema/hyperframes.json",
                "paths": {
                    "blocks": "compositions",
                    "components": "compositions/components",
                    "assets": "assets",
                },
                "media": {"autoProxy": False},
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    (project_dir / "meta.json").write_text(
        json.dumps({"id": "slideshow-main", "name": product_name or "slideshow"}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return index_path, total_duration


def run_hyperframes_lint(project_dir: Path) -> dict[str, Any]:
    """执行 `hyperframes lint --json` 对 HTML/GSAP 组合工程做预检。"""
    hf_bin = resolve_hyperframes_bin()
    if not hf_bin:
        return {"available": False, "passed": False, "errors": ["未检测到 HyperFrames CLI"], "warnings": []}

    res = subprocess.run(
        [str(hf_bin), "lint", "--json", str(project_dir)],
        capture_output=True,
        text=True,
        cwd=str(project_dir),
    )
    stdout = (res.stdout or "").strip()
    parsed: dict[str, Any] = {}
    # 过滤前缀告警行，定位 JSON 对象
    json_start = stdout.find("{")
    if json_start != -1:
        try:
            parsed = json.loads(stdout[json_start:])
        except Exception:
            parsed = {}
    errors = parsed.get("errors") if isinstance(parsed.get("errors"), list) else []
    warnings = parsed.get("warnings") if isinstance(parsed.get("warnings"), list) else []
    findings = parsed.get("findings") if isinstance(parsed.get("findings"), list) else []
    if findings and not errors and not warnings:
        errors = [f for f in findings if str(f.get("severity", "")).lower() == "error"]
        warnings = [f for f in findings if str(f.get("severity", "")).lower() == "warning"]
    return {
        "available": True,
        "returncode": res.returncode,
        "passed": res.returncode == 0 and len(errors) == 0,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": errors[:10],
        "warnings": warnings[:10],
    }


def _mux_slideshow_audio_with_ffmpeg(
    video_only_path: Path,
    output_path: Path,
    total_duration: float,
    slide_durations: list[float],
    narrations: list[str],
    language: str,
    voice_config: dict[str, Any],
    bgm_path: Path | None,
    sfx_by_tag: dict[str, Path] | None,
    tts_track_path: Path | None = None,
) -> float:
    """
    将 HyperFrames 渲染好的高清 MP4 与舒缓 BGM / 可选 TTS / 轻柔 SFX 无损合流（-c:v copy）。
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)
    bgm_mode = str(voice_config.get("bgm_mode") or "mood_auto").lower()
    sfx_preset = str(voice_config.get("sfx_preset") or "subtle").lower()
    enable_sfx = bool(voice_config.get("enable_sfx", True)) and sfx_preset != "none"
    has_bgm = bgm_mode != "none" and bgm_path is not None and bgm_path.exists()
    has_tts = tts_track_path is not None and tts_track_path.exists()

    # 收集轻柔转场 SFX
    sfx_events: list[tuple[Path, int, float]] = []
    if enable_sfx and sfx_by_tag and len(slide_durations) > 1:
        whoosh_p = sfx_by_tag.get("sfx_whoosh") or sfx_by_tag.get("sfx_pop")
        if whoosh_p and whoosh_p.exists():
            vol = 0.06 if sfx_preset == "subtle" else 0.14
            trans_overlap = 0.0 if str(voice_config.get("transition_style") or "fade") == "cut" else 0.45
            acc = 0.0
            for idx in range(len(slide_durations) - 1):
                acc += max(1.0, slide_durations[idx] - (trans_overlap if idx > 0 else 0.0))
                delay_ms = max(120, int(round((acc - 0.12) * 1000)))
                sfx_events.append((whoosh_p, delay_ms, vol))

    # 若没有任何音轨，补一条标准静音音轨以保证全平台播放器兼容
    if not has_bgm and not has_tts and not sfx_events:
        cmd = [
            "ffmpeg",
            "-y",
            "-i",
            str(video_only_path),
            "-f",
            "lavfi",
            "-i",
            f"anullsrc=r=44100:cl=stereo:d={total_duration:.2f}",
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
            str(output_path),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(f"FFmpeg 音频合流失败: {res.stderr[-500:]}")
        return probe_media_duration(output_path) or total_duration

    cmd: list[str] = ["ffmpeg", "-y", "-i", str(video_only_path)]
    filter_parts: list[str] = []
    mix_labels: list[str] = []
    next_idx = 1

    if has_tts and tts_track_path:
        cmd += ["-i", str(tts_track_path)]
        tts_idx = next_idx
        next_idx += 1
        filter_parts.append(
            f"[{tts_idx}:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,"
            f"loudnorm=I=-16:TP=-1.5:LRA=11[tts_main]"
        )
        mix_labels.append("[tts_main]")

    if has_bgm and bgm_path:
        cmd += ["-stream_loop", "-1", "-i", str(bgm_path)]
        bgm_idx = next_idx
        next_idx += 1
        fade_out_st = max(0.5, total_duration - 1.4)
        if has_tts:
            filter_parts.append(
                f"[{bgm_idx}:a]atrim=0:{total_duration:.2f},asetpts=PTS-STARTPTS,"
                f"aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,"
                f"loudnorm=I=-16:TP=-1.5:LRA=11,volume=-20dB,"
                f"afade=t=in:st=0:d=0.8,afade=t=out:st={fade_out_st:.2f}:d=1.4[bgm_bed]"
            )
        else:
            # 无旁白纯音乐图文：保留原曲自然音色与动态范围，避免单遍动态 loudnorm 造成泵浦变调，确保成片与试听一致
            filter_parts.append(
                f"[{bgm_idx}:a]atrim=0:{total_duration:.2f},asetpts=PTS-STARTPTS,"
                f"aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,"
                f"afade=t=in:st=0:d=0.6,afade=t=out:st={fade_out_st:.2f}:d=1.2[bgm_bed]"
            )
        mix_labels.append("[bgm_bed]")

    for s_idx, (sfx_p, delay_ms, vol) in enumerate(sfx_events):
        cmd += ["-i", str(sfx_p)]
        in_i = next_idx
        next_idx += 1
        lbl = f"sfx_{s_idx}"
        filter_parts.append(
            f"[{in_i}:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,"
            f"volume={vol:.3f},adelay={delay_ms}|{delay_ms}[{lbl}]"
        )
        mix_labels.append(f"[{lbl}]")

    if len(mix_labels) == 1:
        filter_parts.append(f"{mix_labels[0]}alimiter=limit=0.95[aout]")
    else:
        filter_parts.append(
            f"{''.join(mix_labels)}amix=inputs={len(mix_labels)}:duration=longest:dropout_transition=0:normalize=0,"
            f"atrim=0:{total_duration:.2f},alimiter=limit=0.95[aout]"
        )

    cmd += [
        "-filter_complex",
        ";".join(filter_parts),
        "-map",
        "0:v:0",
        "-map",
        "[aout]",
        "-c:v",
        "copy",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-shortest",
        "-movflags",
        "+faststart",
        str(output_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"FFmpeg 混音合流失败: {res.stderr[-600:]}")
    return probe_media_duration(output_path) or total_duration


async def assemble_slideshow_with_hyperframes(
    slides: list[dict[str, Any]],
    product_name: str,
    output_path: Path,
    aspect_ratio: str,
    resolution: str,
    language: str,
    voice_config: dict[str, Any],
    bgm_path: Path | None = None,
    sfx_by_tag: dict[str, Path] | None = None,
    fps: int = 30,
) -> tuple[float, dict[str, Any]]:
    """
    使用 HyperFrames CLI 渲染 HTML/CSS/GSAP 图文视频 + FFmpeg 无损合流舒缓 BGM/音效。
    返回：(final_duration_sec, render_meta)
    """
    hf_bin = resolve_hyperframes_bin()
    if not hf_bin:
        raise RuntimeError("未检测到本地 HyperFrames CLI（tools/hyperframes），无法执行 HyperFrames 渲染")

    valid_slides = [s for s in slides if s.get("image_path") and Path(s["image_path"]).exists()]
    if not valid_slides:
        raise RuntimeError("没有可用于 HyperFrames 渲染的产品介绍图片")

    width, height = _aspect_to_dimensions(aspect_ratio, resolution)
    transition_style = str(voice_config.get("transition_style") or "fade").lower()
    visual_style = str(voice_config.get("visual_style") or "cream_minimal").lower()
    enable_subtitles = bool(voice_config.get("enable_subtitles", True))
    enable_tts = bool(voice_config.get("enable_tts", False))
    narrations = [str(s.get("caption") or "").strip() for s in valid_slides]

    with tempfile.TemporaryDirectory(prefix="hf_slideshow_") as tmp:
        tmp_dir = Path(tmp)
        proj_dir = tmp_dir / "project"
        raw_video_path = tmp_dir / "hf_visual.mp4"

        # 逐卡构建人声轨：
        # - 若该卡为 AI 视频且启用了 Veo 原生人声（use_native_audio=True），直接无损提取该视频片段自带原生人声轨，
        #   以 0ms 精确贴合该镜头起点（跳过 TTS 杜绝重音），并自动同步卡片时长防截断；
        # - 其余卡片（B-Roll 锁品特写 / 用户选择统一配音模式 / 偶发静音兜底镜头）自动合成统一 TTS 配音。
        tts_master_path: Path | None = None
        # (slide_idx, audio_path, is_native_clip_audio)
        tts_segments_info: list[tuple[int, Path, bool]] = []
        tts_dir = tmp_dir / "tts"
        tts_dir.mkdir(parents=True, exist_ok=True)
        req_tts_engine = str(voice_config.get("tts_engine") or "auto")
        voice_name = str(voice_config.get("voice_name") or "")
        voice_rate = str(voice_config.get("rate") or "+5%")

        from app.services.shot_sync_engine import detect_native_speech_window, probe_stream_duration

        for idx, sl in enumerate(valid_slides):
            line = narrations[idx]
            vid_raw = sl.get("video_path")
            want_native_slide = (
                bool(sl.get("use_native_audio"))
                and str(sl.get("render_mode") or "") == "ai_video"
                and vid_raw is not None
                and Path(vid_raw).exists()
            )
            extracted_native = False
            if want_native_slide:
                native_wav = tts_dir / f"native_{idx + 1:02d}.wav"
                clip_p = Path(vid_raw)
                native_info = await asyncio.to_thread(detect_native_speech_window, clip_p)
                has_valid_voice = bool(
                    native_info.get("has_native_audio")
                    and (native_info.get("speech_detected") or float(native_info.get("peak_rms") or 0.0) > 0.005)
                )
                if has_valid_voice:
                    r_ext = await asyncio.to_thread(
                        subprocess.run,
                        [
                            "ffmpeg",
                            "-v",
                            "error",
                            "-y",
                            "-i",
                            str(clip_p),
                            "-vn",
                            "-af",
                            "aresample=async=1:first_pts=0",
                            "-ar",
                            "44100",
                            "-ac",
                            "2",
                            "-c:a",
                            "pcm_s16le",
                            str(native_wav),
                        ],
                        capture_output=True,
                        text=True,
                    )
                    if r_ext.returncode == 0 and native_wav.exists() and native_wav.stat().st_size > 4096:
                        clip_dur = (
                            await asyncio.to_thread(probe_stream_duration, clip_p, "v:0")
                            or probe_media_duration(clip_p)
                            or probe_media_duration(native_wav)
                        )
                        if clip_dur and clip_dur >= 2.0:
                            valid_slides[idx]["duration_sec"] = round(min(max(3.0, clip_dur), 10.0), 3)
                        tts_segments_info.append((idx, native_wav, True))
                        extracted_native = True
                        logger.info(
                            "镜头 %d 保留原生人声轨（0ms 对口型，dur=%.3fs）",
                            idx + 1,
                            float(valid_slides[idx]["duration_sec"]),
                        )
                else:
                    logger.warning("镜头 %d 原视频音轨未检测到有效人声，自动回退 TTS 配音", idx + 1)

            if not extracted_native and enable_tts and line:
                seg_path = tts_dir / f"line_{idx + 1:02d}.mp3"
                ok = await _synthesize_ecom_line_audio(
                    text=line,
                    out_audio_path=seg_path,
                    voice_name=voice_name,
                    voice_rate=voice_rate,
                    req_tts_engine=req_tts_engine,
                    language=language,
                )
                if ok and seg_path.exists():
                    seg_dur = probe_media_duration(seg_path)
                    valid_slides[idx]["duration_sec"] = max(
                        float(valid_slides[idx].get("duration_sec") or 3.0),
                        seg_dur + 0.65,
                    )
                    tts_segments_info.append((idx, seg_path, False))

        # 1. 生成 HyperFrames HTML/CSS/GSAP 工程
        _, planned_duration = build_hyperframes_slideshow_project(
            project_dir=proj_dir,
            slides=valid_slides,
            product_name=product_name,
            width=width,
            height=height,
            transition_style=transition_style,
            visual_style=visual_style,
            enable_subtitles=enable_subtitles,
            fps=fps,
        )

        # 按每张卡片在时间轴上的精确起点拼接零漂移人声主轨（原生 Veo 人声 0ms 对齐起点，TTS 留 180ms 呼吸）
        if tts_segments_info:
            trans_overlap = 0.0 if transition_style == "cut" else 0.45
            card_starts: list[float] = []
            cur_t = 0.0
            for idx_s, sl in enumerate(valid_slides):
                st_t = 0.0 if idx_s == 0 else max(0.0, cur_t - trans_overlap)
                card_starts.append(round(st_t, 3))
                cur_t = st_t + max(2.0, float(sl.get("duration_sec") or 3.0))

            tts_master_path = tmp_dir / "tts_master.wav"
            cmd_tts: list[str] = [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-t",
                f"{planned_duration:.3f}",
                "-i",
                "anullsrc=channel_layout=stereo:sample_rate=44100",
            ]
            fc_tts: list[str] = []
            mix_tts: list[str] = ["[0:a]"]
            for inp_i, (slide_idx, seg_p, is_native) in enumerate(tts_segments_info, start=1):
                cmd_tts.extend(["-i", str(seg_p)])
                if is_native:
                    # 原生人声严格 0ms 对齐 <video data-start> 起点并裁剪至镜头时长；
                    # 避开单遍动态 loudnorm 的 lookahead 相位漂移，改用零延迟重采样与限幅保证精准对口型
                    delay_ms = max(0, int(round(card_starts[slide_idx] * 1000)))
                    sl_dur = round(max(2.0, float(valid_slides[slide_idx].get("duration_sec") or 4.0)), 3)
                    fc_tts.append(
                        f"[{inp_i}:a]atrim=0:{sl_dur:.3f},asetpts=PTS-STARTPTS,"
                        f"aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                        f"alimiter=limit=0.95,adelay={delay_ms}|{delay_ms}[t{inp_i}]"
                    )
                else:
                    delay_ms = max(120, int(round((card_starts[slide_idx] + 0.18) * 1000)))
                    fc_tts.append(
                        f"[{inp_i}:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo,"
                        f"loudnorm=I=-18:TP=-1.5:LRA=9,adelay={delay_ms}|{delay_ms}[t{inp_i}]"
                    )
                mix_tts.append(f"[t{inp_i}]")
            fc_tts.append(
                f"{''.join(mix_tts)}amix=inputs={len(mix_tts)}:duration=first:normalize=0,"
                f"apad,atrim=0:{planned_duration:.3f}[tout]"
            )
            cmd_tts.extend(
                [
                    "-filter_complex",
                    ";".join(fc_tts),
                    "-map",
                    "[tout]",
                    "-ar",
                    "44100",
                    "-ac",
                    "2",
                    "-c:a",
                    "pcm_s16le",
                    str(tts_master_path),
                ]
            )
            r_tts = await asyncio.to_thread(subprocess.run, cmd_tts, capture_output=True, text=True)
            if r_tts.returncode != 0 or not tts_master_path.exists():
                logger.warning("HyperFrames 配音轨对齐合成失败，跳过配音: %s", r_tts.stderr[-300:])
                tts_master_path = None

        # 2. 执行 HyperFrames 静态 lint 预检
        lint_result = await asyncio.to_thread(run_hyperframes_lint, proj_dir)
        logger.info("HyperFrames lint 结果: passed=%s errors=%d warnings=%d", lint_result.get("passed"), lint_result.get("error_count", 0), lint_result.get("warning_count", 0))

        # 3. 执行 HyperFrames 确定性渲染（固定 2 workers 跳过慢速探测，稳定高效）
        render_cmd = [
            str(hf_bin),
            "render",
            str(proj_dir),
            "-o",
            str(raw_video_path),
            "-f",
            str(fps),
            "-q",
            "looks",
            "-w",
            "2",
            "--quiet",
        ]
        res = await asyncio.to_thread(
            subprocess.run,
            render_cmd,
            capture_output=True,
            text=True,
            cwd=str(proj_dir),
            env=_build_hyperframes_env(),
        )
        if res.returncode != 0 or not raw_video_path.exists() or raw_video_path.stat().st_size < 1024:
            err_tail = ((res.stderr or "") + "\n" + (res.stdout or ""))[-800:]
            raise RuntimeError(f"HyperFrames 渲染失败 (exit={res.returncode}): {err_tail}")

        rendered_dur = probe_media_duration(raw_video_path) or planned_duration

        # 4. FFmpeg 无损合流舒缓 BGM / 可选 TTS / 轻柔 SFX
        final_dur = await asyncio.to_thread(
            _mux_slideshow_audio_with_ffmpeg,
            raw_video_path,
            output_path,
            rendered_dur,
            [float(s.get("duration_sec") or 3.0) for s in valid_slides],
            narrations,
            language,
            voice_config,
            bgm_path,
            sfx_by_tag,
            tts_master_path,
        )

    meta = {
        "engine": "hyperframes",
        "width": width,
        "height": height,
        "fps": fps,
        "transition_style": transition_style,
        "visual_style": visual_style,
        "lint": lint_result,
    }
    return final_dur, meta
