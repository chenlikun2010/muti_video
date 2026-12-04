"""参考视频关键帧抽取 + 多模态真实产品使用方式解析服务。

解决“仅靠静态产品图导致 AI 脑补出不符合事实的握持/操作方式”问题：
1. 使用本地 FFmpeg 从用户上传的实拍参考视频中按时间轴均匀抽取 6 帧高清操作关键帧（¥0 费用）；
2. 将按时间顺序排列的操作关键帧发送至多模态大模型（优先本地 CLIProxy，不消耗 AI Studio 额度），
   提炼出《真实产品使用方式事实说明书》（握持姿势、功能面朝向、正确操作步骤、严禁脑补的物理错误）；
3. 自动注入分镜剧本、锁品关键帧与动态视频生成提示词，确保画面动作与真实使用方式 100% 贴合。
"""

from __future__ import annotations

import asyncio
import logging
import subprocess
from pathlib import Path

from app.services.ffmpeg_service import probe_media_duration
from app.services.genai_provider import GenAIProvider

logger = logging.getLogger(__name__)


def extract_reference_video_keyframes(
    video_path: Path,
    output_dir: Path,
    max_frames: int = 6,
) -> tuple[list[Path], float]:
    """按时间轴均匀抽取产品使用演示关键帧（避开首尾黑场/淡入淡出），返回 (frame_paths, duration_sec)。"""
    if not video_path.exists():
        raise FileNotFoundError(f"参考视频不存在: {video_path}")

    output_dir.mkdir(parents=True, exist_ok=True)
    dur = probe_media_duration(video_path)
    if dur <= 0.1:
        # 尝试兜底抽第 1 帧
        single = output_dir / "vframe_01.jpg"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-i", str(video_path), "-frames:v", "1", "-q:v", "2", str(single)],
            capture_output=True,
            text=True,
        )
        return ([single] if single.exists() and single.stat().st_size > 200 else []), max(0.0, dur)

    count = max(1, min(max_frames, 6))
    if count == 1:
        timestamps = [round(dur * 0.5, 2)]
    else:
        start_t = dur * 0.08
        end_t = dur * 0.92
        step = (end_t - start_t) / (count - 1)
        timestamps = [round(start_t + i * step, 2) for i in range(count)]

    frames: list[Path] = []
    for idx, ts in enumerate(timestamps, start=1):
        out_jpg = output_dir / f"vframe_{idx:02d}.jpg"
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
                "-q:v",
                "2",
                str(out_jpg),
            ],
            capture_output=True,
            text=True,
        )
        if res.returncode == 0 and out_jpg.exists() and out_jpg.stat().st_size > 300:
            frames.append(out_jpg)
    return frames, round(dur, 2)


async def analyze_reference_video_usage(
    frame_paths: list[Path],
    product_name: str,
    product_description: str = "",
) -> str:
    """结合参考视频时序关键帧，多模态提炼真实产品使用方式事实说明书（优先 CLIProxy）。"""
    valid_frames = [p for p in frame_paths if p.exists()][:6]
    if not valid_frames:
        return ""

    provider = GenAIProvider()
    if provider.is_mock:
        return (
            f"【参考视频实拍用法事实】1) 握持方式：单手自然稳握{product_name}机身，正面功能口精准朝向操作部位；"
            f"2) 真实步骤：先轻按机身主开关启动，再沿功能面平滑移动完成操作，最后按实际结构打开收纳/清理位；"
            f"3) 禁止错误：严禁倒拿、反面接触或凭空改变机身接口与结构。"
        )

    prompt = f"""你是一位严谨的电商产品结构与实拍动作分析师。
上面按时间先后顺序附带了用户上传的【{product_name}】真实使用参考视频的 {len(valid_frames)} 张连续关键帧。
商品补充信息：{product_description or '以实拍画面为准'}

请严格只根据你从这些视频关键帧中【亲眼看到的物理事实】，用简洁清晰的中文输出一段 120~260 字的《真实产品使用方式事实规范》，用于指导后续分镜、生图和视频生成模型绝不违背使用事实：
1. 握持姿势与朝向：手如何握持产品、哪个部位朝上/朝向使用目标；
2. 正确操作步骤：按时间顺序说明启动/按键位置、产品功能口如何接触或作用于目标部位、关键动作轨迹、清理/收纳方式；
3. 严禁出现的错误脑补：明确指出绝对不能画错的方向、接触面或虚构动作。

直接输出纯文本事实说明，不要 Markdown 标题或多余客套。"""

    try:
        raw_text, meta = await provider.generate_multimodal_text(
            prompt=prompt,
            ref_image_paths=valid_frames,
        )
        clean = (raw_text or "").strip()
        logger.info("参考视频真实使用方式解析完成: model=%s chars=%d", meta.model_id, len(clean))
        return clean[:800]
    except Exception as exc:
        logger.warning("参考视频多模态用法解析失败（仍已保留抽取的实拍演示关键帧）: %s", exc)
        return (
            f"请严格参照已上传的【{product_name}】参考视频实拍关键帧中的真实握持手势、功能面朝向与操作动作，"
            "严禁倒拿、错位接触或脑补不存在的使用方式。"
        )
