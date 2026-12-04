import math
import subprocess
import wave
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import get_settings


def _make_sample_mp3_bytes(tmp_path: Path, freq_hz: float = 220.0) -> bytes:
    """用 FFmpeg 生成一段真实的合法 MP3 字节流用于测试解码与转 WAV。"""
    wav_p = tmp_path / f"tone_{int(freq_hz)}.wav"
    mp3_p = tmp_path / f"tone_{int(freq_hz)}.mp3"
    sr = 24000
    n = int(sr * 1.2)
    with wave.open(str(wav_p), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        buf = bytearray()
        for i in range(n):
            val = int(12000 * math.sin(2.0 * math.pi * freq_hz * (i / sr)))
            buf.extend(val.to_bytes(2, "little", signed=True))
        wf.writeframes(bytes(buf))
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", str(wav_p), "-c:a", "libmp3lame", "-b:a", "96k", str(mp3_p)],
        check=True,
        capture_output=True,
    )
    return mp3_p.read_bytes()


@pytest.mark.asyncio
async def test_minimax_tts_primary_and_gemini_quota_fallback(tmp_path: Path, monkeypatch):
    """TDD-1: 验证语音合成优先调用 MiniMax 海螺 t2a_v2（含老人音高/语速原生参数），额度不足自动回退 Google Gemini TTS。"""
    from app.services.drama_audio_service import synthesize_character_line
    from app.services.minimax_provider import MiniMaxProvider, MiniMaxQuotaError

    monkeypatch.setenv("MOCK_AI_MODE", "false")
    monkeypatch.setenv("MEDIA_PROVIDER_PRIORITY", "minimax_first")
    monkeypatch.setenv("MINIMAX_API_KEY", "sk-cp-test-key")
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    get_settings.cache_clear()

    mp3_bytes = _make_sample_mp3_bytes(tmp_path, 185.0)
    out_wav_1 = tmp_path / "elder_line.wav"
    out_wav_2 = tmp_path / "fallback_line.wav"

    # 1A) MiniMax 海螺语音主通道成功，且自动为 65 岁婆婆角色传入低音高/慢语速与花甲奶奶音色
    captured_kwargs = {}

    async def _fake_mm_speech(**kwargs):
        captured_kwargs.update(kwargs)
        return mp3_bytes, "speech-2.6-hd"

    with patch.object(MiniMaxProvider, "synthesize_speech", new=AsyncMock(side_effect=_fake_mm_speech)):
        dur, cost, model_id = await synthesize_character_line(
            text="你怎么抱个野猫回来？",
            voice_provider="minimax_tts",
            voice_id="Chinese (Mandarin)_Kind-hearted_Elder",
            voice_style="65岁苍老沙哑、语速偏慢的花甲奶奶声线",
            emotion_tag="stern disapproving elderly scolding",
            output_path=out_wav_1,
            language="zh-CN",
            gender="female",
        )
        assert model_id == "minimax:speech-2.6-hd"
        assert out_wav_1.exists() and out_wav_1.stat().st_size > 1000
        assert dur > 0.5
        assert captured_kwargs["voice_id"] == "Chinese (Mandarin)_Kind-hearted_Elder"
        assert captured_kwargs["pitch"] <= -2
        assert captured_kwargs["speed"] < 1.0
        assert captured_kwargs["emotion"] == "angry"

    # 1B) MiniMax 语音报 1008 余额不足 -> 自动无缝回退 Google Gemini 3.8 TTS
    wav_bytes = (tmp_path / "tone_185.wav").read_bytes()
    with (
        patch.object(
            MiniMaxProvider,
            "synthesize_speech",
            new=AsyncMock(side_effect=MiniMaxQuotaError("MiniMax 错误 1008: insufficient balance")),
        ),
        patch(
            "app.services.drama_audio_service._synthesize_gemini_tts_bytes",
            new=AsyncMock(return_value=wav_bytes),
        ) as mock_gem_tts,
    ):
        dur2, _, model_id_2 = await synthesize_character_line(
            text="小家伙，跟我回家好吗？",
            voice_provider="minimax_tts",
            voice_id="Chinese (Mandarin)_Crisp_Girl",
            voice_style="清脆少女",
            emotion_tag="gentle warm",
            output_path=out_wav_2,
            language="zh-CN",
            gender="female",
        )
        assert mock_gem_tts.await_count == 1
        assert model_id_2.startswith("fallback:")
        assert "tts" in model_id_2
        assert out_wav_2.exists() and dur2 > 0.5

    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_minimax_music_bgm_primary_and_lyria_fallback(tmp_path: Path, monkeypatch):
    """TDD-2: 验证原创 BGM 配乐优先调用 MiniMax music_generation，额度不足自动回退 Google Lyria 3.5。"""
    from app.services.drama_audio_service import generate_lyria_bgm_track
    from app.services.minimax_provider import MiniMaxProvider, MiniMaxQuotaError

    monkeypatch.setenv("MOCK_AI_MODE", "false")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(tmp_path / "storage"))
    monkeypatch.setenv("MEDIA_PROVIDER_PRIORITY", "minimax_first")
    monkeypatch.setenv("MINIMAX_API_KEY", "sk-cp-test-key")
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    get_settings.cache_clear()

    mp3_bytes = _make_sample_mp3_bytes(tmp_path, 330.0)

    # 2A) MiniMax Music 成功
    with patch.object(
        MiniMaxProvider,
        "generate_music",
        new=AsyncMock(return_value=(mp3_bytes, "music-2.5")),
    ) as mock_mm_music:
        rel_path, dur = await generate_lyria_bgm_track("雨夜钢琴", "warm_daily", "gentle rain piano")
        assert mock_mm_music.await_count == 1
        assert rel_path.endswith(".mp3")
        assert dur > 0.5

    # 2B) MiniMax Music 报 1008 额度不足 -> 自动回退 Google Lyria 3.5
    with (
        patch.object(
            MiniMaxProvider,
            "generate_music",
            new=AsyncMock(side_effect=MiniMaxQuotaError("1008 insufficient balance")),
        ),
        patch(
            "app.services.drama_audio_service._generate_lyria_bytes",
            new=AsyncMock(return_value=mp3_bytes),
        ) as mock_lyria,
    ):
        rel_path2, dur2 = await generate_lyria_bgm_track("雨夜钢琴2", "warm_daily", "gentle rain piano")
        assert mock_lyria.await_count == 1
        assert rel_path2.endswith(".mp3")
        assert dur2 > 0.5

    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_minimax_voices_api_and_conversational_session_defaults_to_minimax_tts(tmp_path: Path, monkeypatch):
    """TDD-3: 验证 /api/drama/voices、/api/agent/providers 与对话 Agent 默认采用 MiniMax 海螺语音。"""
    db_file = tmp_path / "test_mm_audio.sqlite3"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(tmp_path / "storage"))
    monkeypatch.setenv("MOCK_AI_MODE", "true")
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")
    monkeypatch.setenv("MEDIA_PROVIDER_PRIORITY", "minimax_first")
    monkeypatch.setenv("MINIMAX_API_KEY", "sk-cp-dummy")
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-gem")

    from app.core.database import get_session_factory, init_db, reset_engine
    from app.main import create_app
    from app.services.drama_audio_service import seed_builtin_bgm_tracks
    from app.services.seed_templates import seed_default_templates

    get_settings.cache_clear()
    reset_engine()
    await init_db()
    async with get_session_factory()() as db:
        await seed_default_templates(db)
        await seed_builtin_bgm_tracks(db)

    app = create_app(start_worker=False)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 1) 音色列表应包含 minimax_voices（含清脆少女与花甲奶奶）
            v_res = await client.get("/api/drama/voices")
            assert v_res.status_code == 200
            v_data = v_res.json()
            assert "minimax_voices" in v_data
            mm_ids = {v["id"] for v in v_data["minimax_voices"]}
            assert "Chinese (Mandarin)_Crisp_Girl" in mm_ids
            assert "Chinese (Mandarin)_Kind-hearted_Elder" in mm_ids

            # 2) Provider 状态应展示 MiniMax 语音与配乐模型
            p_res = await client.get("/api/agent/providers")
            assert p_res.status_code == 200
            p_data = p_res.json()
            assert p_data["minimax_speech_model"]
            assert p_data["minimax_music_model"]

            # 3) 对话 Agent 默认启用 minimax_tts，自动为苏念与陈秀兰分配差异化海螺音色
            s_res = await client.post(
                "/api/agent/sessions",
                json={"user_prompt": "一个下雨的夜，小姐姐苏念捡了只流浪猫回家，婆婆陈秀兰不同意，做成30秒连续剧"},
            )
            assert s_res.status_code == 200, s_res.text
            run = s_res.json()
            assert run["plan_json"]["tts_engine"] == "minimax_tts"
            chars = {c["name"]: c for c in run["plan_json"]["characters"]}
            assert chars["陈秀兰"]["voice_id"] == "Chinese (Mandarin)_Kind-hearted_Elder"
            assert chars["苏念"]["voice_id"] != chars["陈秀兰"]["voice_id"]
    finally:
        reset_engine()
        get_settings.cache_clear()
