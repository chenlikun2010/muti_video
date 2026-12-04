"""TDD：验证 CLIProxy 剧本优先、gflow-cli 视频引擎（串行锁/首尾帧/异常回退）以及图文视频 MiniMax & Google Gemini TTS 配音。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from PIL import Image

from app.core.config import get_settings


def _make_jpg(path: Path, rgb=(230, 220, 210)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (180, 320), rgb).save(path, format="JPEG")


@pytest.mark.asyncio
async def test_cliproxy_script_priority_bypasses_ai_studio_for_storyboard(tmp_path: Path, monkeypatch):
    """TDD 1: PREFER_CLIPROXY_SCRIPT=true 时，分镜剧本生成优先走 CLIProxy /chat/completions，不消耗 AI Studio 额度。"""
    monkeypatch.setenv("MOCK_AI_MODE", "false")
    monkeypatch.setenv("PREFER_CLIPROXY_SCRIPT", "true")
    monkeypatch.setenv("CLIPROXY_API_BASE", "http://127.0.0.1:8317/v1")
    monkeypatch.setenv("CLIPROXY_API_KEY", "kane2026")
    monkeypatch.setenv("CLIPROXY_SCRIPT_MODEL", "gemini-3.5-flash-lite")
    get_settings.cache_clear()

    from app.services.genai_provider import GenAIProvider

    ref = tmp_path / "prod.jpg"
    _make_jpg(ref)

    storyboard_json = json.dumps(
        {
            "shots": [
                {
                    "shot_index": 1,
                    "render_mode": "static_ken_burns",
                    "duration_sec": 3,
                    "scene_summary": "封面吸睛展示",
                    "first_frame_prompt": "Cream tabletop product shot",
                    "last_frame_prompt": "",
                    "camera_motion_prompt": "gentle zoom in",
                    "audio_sfx_prompt": "soft chime",
                    "narration_text": "修剪打磨一步到位",
                    "reuse_prev_last_frame": False,
                }
            ]
        },
        ensure_ascii=False,
    )

    async def _mock_post(self, url, **kwargs):
        assert url == "http://127.0.0.1:8317/v1/chat/completions"
        assert kwargs["headers"]["Authorization"] == "Bearer kane2026"
        assert kwargs["json"]["model"] == "gemini-3.5-flash-lite"
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"role": "assistant", "content": storyboard_json}}],
                "usage": {"prompt_tokens": 300, "completion_tokens": 180},
            },
        )

    gp = GenAIProvider()
    with patch.object(httpx.AsyncClient, "post", new=_mock_post), patch.object(
        gp, "_get_client", side_effect=AssertionError("CLIProxy 成功时绝不应调用 AI Studio Client")
    ):
        shots, meta = await gp.generate_storyboard(
            product_name="电动指甲刀",
            product_description="修剪打磨一体",
            brand_guidelines="",
            platform="douyin",
            language="zh-CN",
            render_strategy="slideshow_only",
            input_mode="auto_script",
            user_script="",
            template_system_prompt="策划图文",
            ref_image_paths=[ref],
            shot_count=1,
        )
        assert len(shots) == 1
        assert meta.model_id == "cliproxy:gemini-3.5-flash-lite"
        assert shots[0]["narration_text"] == "修剪打磨一步到位"

    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_gflow_provider_cli_args_serial_lock_and_fallback(tmp_path: Path, monkeypatch):
    """TDD 2: 验证 GFlowProvider 正确拼装 --initial-frame / --end-frame / --out-file，且 gflow_first 遇 AuthError 时自动回退 MiniMax。"""
    monkeypatch.setenv("MOCK_AI_MODE", "false")
    monkeypatch.setenv("GFLOW_COOLDOWN_SEC", "0")
    monkeypatch.setenv("MINIMAX_API_KEY", "fake-mm-key")
    get_settings.cache_clear()

    from app.services.genai_provider import GenAIProvider
    from app.services.gflow_provider import GFlowAuthError, GFlowProvider

    f1 = tmp_path / "f1.jpg"
    f2 = tmp_path / "f2.jpg"
    out_mp4 = tmp_path / "out.mp4"
    _make_jpg(f1)
    _make_jpg(f2)

    captured_cmds: list[list[str]] = []

    class _FakeProc:
        returncode = 0

        def __init__(self, out_file: Path):
            self._out = out_file

        async def communicate(self):
            self._out.write_bytes(b"\x00\x00\x00\x20ftypisom" + b"\x00" * 6000)
            return b'{"model":"veo-lite","status":"ok"}', b""

    async def _fake_exec(*args, **kwargs):
        cmd_list = list(args)
        captured_cmds.append(cmd_list)
        out_idx = cmd_list.index("--out-file") + 1
        return _FakeProc(Path(cmd_list[out_idx]))

    with patch("app.services.gflow_provider.resolve_gflow_bin", return_value=Path("/usr/local/bin/gflow")), patch(
        "asyncio.create_subprocess_exec", new=_fake_exec
    ):
        gf = GFlowProvider()
        model_used = await gf.generate_video(
            first_frame_path=f1,
            last_frame_path=f2,
            prompt="smooth macro showcase",
            duration_sec=5,
            aspect_ratio="9:16",
            output_video_path=out_mp4,
        )
        assert model_used == "veo-lite"
        assert out_mp4.exists() and out_mp4.stat().st_size > 4096
        assert "--initial-frame" in captured_cmds[0]
        assert "--end-frame" in captured_cmds[0]
        assert "--aspect" in captured_cmds[0] and "9:16" in captured_cmds[0]
        assert "--out-file" in captured_cmds[0]

    # 验证 GenAIProvider.generate_video_clip 在 gflow_first 触发 GFlowAuthError 时自动平滑回退 MiniMax
    gp = GenAIProvider()
    out_mp4_2 = tmp_path / "out2.mp4"
    with patch.object(GFlowProvider, "generate_video", new=AsyncMock(side_effect=GFlowAuthError("not logged in"))), patch(
        "app.services.minimax_provider.MiniMaxProvider.generate_video",
        new=AsyncMock(return_value="MiniMax-Hailuo-2.3"),
    ) as mock_mm:
        meta = await gp.generate_video_clip(
            first_frame_path=f1,
            last_frame_path=None,
            camera_motion_prompt="slow push in",
            audio_sfx_prompt="quiet",
            duration_sec=5,
            aspect_ratio="9:16",
            resolution="720p",
            output_video_path=out_mp4_2,
            video_provider_override="gflow_first",
        )
        assert mock_mm.await_count == 1
        assert meta.model_id == "minimax:MiniMax-Hailuo-2.3"

    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_slideshow_tts_supports_explicit_minimax_and_google_gemini(tmp_path: Path, monkeypatch):
    """TDD 3: 验证图文视频配音函数 _synthesize_ecom_line_audio 同时支持显式选择 MiniMax TTS 与 Google Gemini TTS（不被 MEDIA_PROVIDER_PRIORITY 拦截）。"""
    monkeypatch.setenv("MOCK_AI_MODE", "false")
    monkeypatch.setenv("MEDIA_PROVIDER_PRIORITY", "gemini_only")
    monkeypatch.setenv("MINIMAX_API_KEY", "fake-mm-key")
    monkeypatch.setenv("GEMINI_API_KEY", "fake-gem-key")
    get_settings.cache_clear()

    from app.services.ffmpeg_service import _synthesize_ecom_line_audio

    fake_mp3 = b"ID3" + b"\x00" * 1024
    out_mm = tmp_path / "line_mm.mp3"
    with patch(
        "app.services.minimax_provider.MiniMaxProvider.synthesize_speech",
        new=AsyncMock(return_value=(fake_mp3, "speech-2.6-hd")),
    ) as mock_mm_tts:
        ok_mm = await _synthesize_ecom_line_audio(
            text="一倒就干净，老人宝宝都放心用",
            out_audio_path=out_mm,
            voice_name="Chinese (Mandarin)_Warm_Bestie",
            voice_rate="+5%",
            req_tts_engine="minimax_tts",
            language="zh-CN",
        )
        assert ok_mm is True
        assert mock_mm_tts.await_count == 1
        assert mock_mm_tts.await_args.kwargs["voice_id"] == "Chinese (Mandarin)_Warm_Bestie"
        assert out_mm.exists() and out_mm.stat().st_size > 256

    out_gem = tmp_path / "line_gem.mp3"
    with patch(
        "app.services.drama_audio_service._synthesize_gemini_tts_bytes",
        new=AsyncMock(return_value=fake_mp3),
    ) as mock_gem_tts:
        ok_gem = await _synthesize_ecom_line_audio(
            text="极简奶油风质感，居家护甲新选择",
            out_audio_path=out_gem,
            voice_name="Aoede",
            voice_rate="+5%",
            req_tts_engine="gemini_tts",
            language="zh-CN",
        )
        assert ok_gem is True
        assert mock_gem_tts.await_count == 1
        assert mock_gem_tts.await_args.args[1] == "Aoede"
        assert out_gem.exists() and out_gem.stat().st_size > 256

    get_settings.cache_clear()
