"""A2A 单品视频（female_host_ugc / hyperframes_ecom）口型与声音同步回归测试。"""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, PropertyMock, patch

import pytest

from app.services.ffmpeg_service import assemble_slideshow_video
from app.services.gflow_provider import GFlowProvider, _build_ultra_safe_silent_prompt
from app.services.genai_provider import GenAIProvider
from app.services.shot_sync_engine import has_audio_stream


def _make_test_clip(out_path: Path, *, with_tone: bool, duration: float = 2.0) -> None:
    """用 FFmpeg 生成带 1kHz 人声频段正弦波（或纯静音）的测试视频片段。"""
    if with_tone:
        cmd = [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"color=c=pink:s=360x640:r=25:d={duration}",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=1000:sample_rate=44100:duration={duration}",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(out_path),
        ]
    else:
        cmd = [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"color=c=gray:s=360x640:r=25:d={duration}",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-an",
            str(out_path),
        ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert res.returncode == 0, res.stderr


@pytest.mark.asyncio
async def test_assemble_slideshow_video_preserves_native_audio_without_tts_overwrite(tmp_path: Path) -> None:
    """FFmpeg 回退总装时，启用 native_audio_flags 的 AI 口播镜必须保留原视频人声，绝不调用 TTS 覆盖。"""
    clip1 = tmp_path / "shot1_aroll.mp4"
    clip2 = tmp_path / "shot2_broll.mp4"
    out_mp4 = tmp_path / "final.mp4"
    _make_test_clip(clip1, with_tone=True, duration=2.2)
    _make_test_clip(clip2, with_tone=False, duration=2.0)

    tts_calls: list[str] = []

    async def fake_tts(text: str, out_audio_path: Path, *args, **kwargs) -> bool:
        tts_calls.append(text)
        res = subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=660:sample_rate=44100:duration=1.2",
                "-c:a",
                "libmp3lame",
                str(out_audio_path),
            ],
            capture_output=True,
            text=True,
        )
        return res.returncode == 0

    with patch("app.services.ffmpeg_service._synthesize_ecom_line_audio", side_effect=fake_tts):
        dur = await assemble_slideshow_video(
            clip_paths=[clip1, clip2],
            narrations=["Shot 1 native host line", "Shot 2 product detail voiceover"],
            output_path=out_mp4,
            aspect_ratio="9:16",
            resolution="720p",
            platform="tiktok",
            language="en-US",
            voice_config={
                "enable_tts": True,
                "audio_sync_mode": "native_audio",
                "transition_style": "cut",
            },
            native_audio_flags=[True, False],
        )

    assert out_mp4.exists() and out_mp4.stat().st_size > 10_000
    assert dur >= 3.5
    assert has_audio_stream(out_mp4)
    # 镜头 1 保留了原生音频，绝不能触发 TTS；仅镜头 2（B-Roll）触发 TTS
    assert tts_calls == ["Shot 2 product detail voiceover"]


@pytest.mark.asyncio
async def test_gflow_edge_fallback_uses_closed_mouth_silent_prompt(tmp_path: Path) -> None:
    """当 Edge WSS 降级到无原生人声的 fallback_model 时，严禁把台词 prompt 传给无声模型。"""
    ff = tmp_path / "first.jpg"
    # 生成最小有效 JPEG
    from PIL import Image

    Image.new("RGB", (64, 64), color=(255, 192, 203)).save(ff, format="JPEG")
    out_mp4 = tmp_path / "out.mp4"

    captured_payloads: list[dict] = []

    async def fake_call_edge_failover(method: str, payload: dict, **kwargs) -> dict:
        captured_payloads.append(dict(payload))
        if payload.get("model") == "omni-1.2-flash":
            from app.services.edge_rpc_hub import EdgeRPCError

            raise EdgeRPCError("PUBLIC_ERROR_AUDIO_FILTERED")
        return {
            "model": payload.get("model"),
            "has_native_audio": False,
            "video_b64": "ZmFrZV9tcDQ=",
        }

    gf = GFlowProvider()
    with (
        patch("app.services.edge_rpc_hub.edge_rpc_hub.has_online_session", return_value=True),
        patch("app.services.edge_rpc_hub.edge_rpc_hub.call_edge_failover", side_effect=fake_call_edge_failover),
    ):
        actual_model = await gf.generate_video(
            first_frame_path=ff,
            last_frame_path=None,
            prompt="Host holding pink car cleaning kit",
            duration_sec=5,
            aspect_ratio="9:16",
            output_video_path=out_mp4,
            prefer_native_audio=True,
            spoken_line="OMG look at this 17 piece pink car cleaning kit!",
            language="en-US",
        )

    assert actual_model == "veo-lite"
    assert gf.last_clip_has_native_audio is False
    fallback_calls = [p for p in captured_payloads if p.get("model") == "veo-lite"]
    assert len(fallback_calls) == 1
    fb_prompt = fallback_calls[0]["prompt"]
    assert "17 piece pink car cleaning kit" not in fb_prompt
    assert "closed-mouth" in fb_prompt.lower()
    assert "no lip movement" in fb_prompt.lower()


def test_silent_fallback_prompt_explicitly_forbids_lip_movement() -> None:
    p = _build_ultra_safe_silent_prompt(False)
    assert "closed-mouth" in p.lower()
    assert "no talking" in p.lower()
    assert "no lip movement" in p.lower()


@pytest.mark.asyncio
async def test_genai_video_prompt_respects_english_language_not_hardcoded_mandarin(tmp_path: Path) -> None:
    """非中文单品（如 en-US）生成原生对口型视频时，不得硬编码 Mandarin。"""
    ff = tmp_path / "first.jpg"
    from PIL import Image

    Image.new("RGB", (64, 64), color=(255, 192, 203)).save(ff, format="JPEG")
    out_mp4 = tmp_path / "out.mp4"

    provider = GenAIProvider()

    captured_video_prompt: list[str] = []

    async def fake_gemini_video(*, video_prompt: str, **kwargs):
        captured_video_prompt.append(video_prompt)
        out_mp4.write_bytes(b"fake")
        return 100, 200

    with (
        patch.object(GenAIProvider, "is_mock", new_callable=PropertyMock, return_value=False),
        patch.object(provider, "_generate_video_gemini", side_effect=fake_gemini_video),
    ):
        await provider.generate_video_clip(
            first_frame_path=ff,
            last_frame_path=None,
            camera_motion_prompt="Gentle push in",
            audio_sfx_prompt="",
            duration_sec=5,
            aspect_ratio="9:16",
            resolution="720p",
            output_video_path=out_mp4,
            dialogue_context={
                "speaker": "English female presenter",
                "line_text": "Keep your car spotless with this 17 piece pink kit!",
                "language": "en-US",
                "emotion_tag": "friendly enthusiastic",
                "shot_framing": "front_talking",
                "is_lip_sync": True,
            },
            video_provider_override="gemini_omni",
        )

    assert len(captured_video_prompt) == 1
    vp = captured_video_prompt[0]
    assert "English" in vp
    assert "Mandarin" not in vp


def test_hyperframes_native_audio_pipeline_keeps_first_pts_and_avoids_loudnorm_phase_shift() -> None:
    """确认 HyperFrames 原生人声提取使用 aresample=async=1:first_pts=0 且混音轨不叠单遍 loudnorm。"""
    src = Path(__file__).resolve().parents[1] / "app" / "services" / "hyperframes_service.py"
    code = src.read_text(encoding="utf-8")
    assert "aresample=async=1:first_pts=0" in code
    assert "detect_native_speech_window" in code
    assert "alimiter=limit=0.95,adelay={delay_ms}|{delay_ms}[t{inp_i}]" in code
