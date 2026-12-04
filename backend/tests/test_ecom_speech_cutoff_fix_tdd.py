import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from app.core.config import get_settings


def _make_clip_with_speech(path: Path, duration: float, speech_end: float) -> Path:
    """生成带模拟人声的测试视频：0..speech_end 有声，speech_end..duration 静音。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    vol_expr = f"if(lt(t,{speech_end:.2f}),0.6,0.0)"
    res = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"color=c=navy:s=360x640:d={duration:.2f}:r=25",
            "-f",
            "lavfi",
            "-i",
            f"aevalsrc='{vol_expr}*sin(2*PI*360*t)':s=44100:d={duration:.2f}",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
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
    return path


def _make_wav(path: Path, duration: float) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    codec = ["-c:a", "libmp3lame", "-b:a", "128k"] if path.suffix.lower() == ".mp3" else ["-c:a", "pcm_s16le"]
    res = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:sample_rate=44100:duration={duration:.2f}",
            "-ar",
            "44100",
            "-ac",
            "2",
            *codec,
            str(path),
        ],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stderr
    return path


def test_estimate_narration_duration_prevents_5s_cutoff_for_long_chinese_line():
    """TDD 1: 30字中文口播必须自动推算出 >=7 秒，绝不能沿用 5 秒导致话没说完就切镜。"""
    from app.services.pipeline import estimate_narration_duration_sec

    line_30 = "试试这款电动指甲刀！安全不伤肉，自带碎屑收纳仓，一倒就干净！"
    est = estimate_narration_duration_sec(line_30, language="zh-CN")
    assert est >= 7.0, f"30字文案估算时长过短: {est}s"
    assert est <= 10.0

    short_line = "一键修剪超省心！"
    est_short = estimate_narration_duration_sec(short_line, language="zh-CN")
    assert 3.0 <= est_short <= 5.5


def test_detect_native_tail_cutoff_identifies_abrupt_ending(tmp_path: Path):
    """TDD 2: 当原生音频在片段最后 0.2 秒仍在高能量说话时，必须精准检出尾音截断。"""
    from app.services.ffmpeg_service import detect_native_tail_cutoff

    clipped = _make_clip_with_speech(tmp_path / "clipped.mp4", duration=3.0, speech_end=3.0)
    clean = _make_clip_with_speech(tmp_path / "clean.mp4", duration=3.0, speech_end=2.2)

    assert detect_native_tail_cutoff(clipped) is True
    assert detect_native_tail_cutoff(clean) is False


@pytest.mark.asyncio
async def test_assemble_final_video_auto_rescues_tail_cutoff_and_keeps_zero_drift(tmp_path: Path, monkeypatch):
    """TDD 3: 发生原生人声尾音截断时，assemble_final_video 自动兜底完整配音并延长画面，且全片音画零漂移。"""
    from app.services.ffmpeg_service import assemble_final_video
    from app.services.shot_sync_engine import probe_stream_duration

    monkeypatch.setenv("MOCK_AI_MODE", "true")
    get_settings.cache_clear()

    # 模拟 3 秒就硬截断的 AI 片段，但完整台词 TTS 需要 4.8 秒
    clipped = _make_clip_with_speech(tmp_path / "shot2_clipped.mp4", duration=3.0, speech_end=3.0)
    clean_next = _make_clip_with_speech(tmp_path / "shot3_clean.mp4", duration=2.5, speech_end=1.8)

    async def _fake_tts(text, out_audio_path, voice_name, voice_rate, req_tts_engine):
        _make_wav(out_audio_path, duration=4.8)
        return True

    out_mp4 = tmp_path / "final_zero_cutoff.mp4"
    try:
        with patch("app.services.ffmpeg_service._synthesize_ecom_line_audio", new=AsyncMock(side_effect=_fake_tts)):
            dur = await assemble_final_video(
                clip_paths=[clipped, clean_next],
                narrations=[
                    "试试这款电动指甲刀！安全不伤肉，自带碎屑收纳仓，一倒就干净！",
                    "老人小孩都能用！",
                ],
                output_path=out_mp4,
                aspect_ratio="9:16",
                resolution="720p",
                platform="douyin",
                language="zh-CN",
                voice_config={"enable_tts": True, "audio_sync_mode": "native_audio", "enable_subtitles": False},
            )
        assert out_mp4.exists()
        v_dur = probe_stream_duration(out_mp4, "v:0")
        a_dur = probe_stream_duration(out_mp4, "a:0")
        # 镜头 2 被自动延长覆盖完整 4.8s 配音 + 留白，加上镜头 3 的 2.5s，总长应 >= 7.4s
        assert dur >= 7.3, f"截断镜头未被自动延长，总时长仅 {dur}s"
        assert abs(v_dur - a_dur) < 0.06, f"全片音画漂移过大: v={v_dur} vs a={a_dur}"
    finally:
        get_settings.cache_clear()
