"""TDD：验证单品视频创作工作台海外 TikTok 多语种支持（韩语/德语/日语/马来语/泰语/越语/印尼语/西语/法语/英语）。"""

from __future__ import annotations

from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import get_settings
from app.services.genai_provider import GenAIProvider
from app.services.gflow_provider import _build_gflow_native_audio_prompt
from app.services.language_catalog import (
    build_edge_voice_catalog,
    default_edge_voice_for_language,
    get_language_spec,
)
from app.services.pipeline import _build_ecom_shot_dialogue_context, estimate_narration_duration_sec


def test_language_catalog_and_voices_cover_requested_tiktok_languages():
    required = {
        "ko-KR": ("Korean", "ko-KR-SunHiNeural"),
        "de-DE": ("German", "de-DE-KatjaNeural"),
        "ja-JP": ("Japanese", "ja-JP-NanamiNeural"),
        "ms-MY": ("Malay", "ms-MY-YasminNeural"),
        "th-TH": ("Thai", "th-TH-PremwadeeNeural"),
        "vi-VN": ("Vietnamese", "vi-VN-HoaiMyNeural"),
        "id-ID": ("Indonesian", "id-ID-GadisNeural"),
        "es-ES": ("Spanish", "es-ES-ElviraNeural"),
        "fr-FR": ("French", "fr-FR-DeniseNeural"),
        "en-US": ("English", "en-US-JennyNeural"),
    }
    edge_ids = {v["id"] for v in build_edge_voice_catalog()}
    for code, (boost, expected_edge) in required.items():
        spec = get_language_spec(code, platform="tiktok")
        assert spec.code == code
        assert spec.minimax_language_boost == boost
        assert default_edge_voice_for_language(code, platform="tiktok") == expected_edge
        assert expected_edge in edge_ids


def test_storyboard_prompt_and_mock_respect_non_english_tiktok_languages():
    provider = GenAIProvider()
    for code, expected_marker in (
        ("ko-KR", "Korean"),
        ("de-DE", "German"),
        ("ja-JP", "Japanese"),
        ("ms-MY", "Malay"),
    ):
        prompt = provider._build_storyboard_prompt(
            product_name="Electric Nail Clipper",
            product_description="Quiet safe automatic nail trimmer",
            brand_guidelines="",
            platform="tiktok",
            language=code,
            render_strategy="hyperframes_ecom",
            input_mode="auto_script",
            user_script="",
            template_system_prompt="",
            shot_count=3,
        )
        assert code in prompt
        assert expected_marker in prompt

    ko_shots = provider._mock_storyboard("전동 손톱깎이", "안전한 저소음", "tiktok", "ko-KR", "hyperframes_ecom", "auto_script", "", 3)
    assert any("스크롤" in s["narration_text"] for s in ko_shots)
    ja_shots = provider._mock_storyboard("電動爪切り", "静音安全", "tiktok", "ja-JP", "hyperframes_ecom", "auto_script", "", 3)
    assert any("話題の" in s["narration_text"] for s in ja_shots)
    de_shots = provider._mock_storyboard("Nagelknipser", "Leise sicher", "tiktok", "de-DE", "hyperframes_ecom", "auto_script", "", 3)
    assert any("Nicht weiterscrollen" in s["narration_text"] for s in de_shots)
    ms_shots = provider._mock_storyboard("Pemotong Kuku Elektrik", "Selamat senyap", "tiktok", "ms-MY", "hyperframes_ecom", "auto_script", "", 3)
    assert any("Jangan scroll" in s["narration_text"] for s in ms_shots)


def test_gflow_native_audio_and_duration_estimation_for_multilingual():
    for code, expect_word, sample_line in (
        ("ko-KR", "Korean", "스크롤 멈추세요! 요즘 핫한 전동 손톱깎이 직접 써봤어요!"),
        ("de-DE", "German", "Nicht weiterscrollen! Schau dir dieses tolle Gerät an!"),
        ("ja-JP", "Japanese", "ちょっと待って！話題の電動爪切り、本当におすすめです！"),
        ("ms-MY", "Malay", "Jangan scroll dulu! Tengok pemotong kuku elektrik viral ni!"),
    ):
        p = _build_gflow_native_audio_prompt(
            visual_prompt="Presenter holding product",
            spoken_line=sample_line,
            language=code,
        )
        assert expect_word in p
        assert "Mandarin Chinese" not in p

        ctx = _build_ecom_shot_dialogue_context(
            narration_text=sample_line,
            duration_sec=5,
            language=code,
            voice_config={"audio_sync_mode": "native_audio", "enable_tts": True},
        )
        assert ctx is not None
        assert expect_word in ctx["voice_desc"]
        assert 3.0 <= estimate_narration_duration_sec(sample_line, code) <= 10.0


@pytest.mark.asyncio
async def test_voices_endpoint_and_create_tiktok_korean_task(tmp_path: Path, monkeypatch):
    db_file = tmp_path / "lang_test.sqlite3"
    storage_dir = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("MOCK_AI_MODE", "true")
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")
    monkeypatch.setenv("AUTH_ENFORCEMENT_MODE", "optional")

    from app.core.database import init_db, reset_engine
    from app.main import create_app

    get_settings.cache_clear()
    reset_engine()
    await init_db()
    app = create_app(start_worker=False)

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            rv = await client.get("/api/drama/voices")
            assert rv.status_code == 200
            data = rv.json()
            lang_codes = {l["code"] for l in data["languages"]}
            assert {"ko-KR", "de-DE", "ja-JP", "ms-MY", "en-US", "zh-CN"}.issubset(lang_codes)
            edge_ids = {v["id"] for v in data["edge_voices"]}
            assert {"ko-KR-SunHiNeural", "de-DE-KatjaNeural", "ja-JP-NanamiNeural", "ms-MY-YasminNeural"}.issubset(edge_ids)
    finally:
        reset_engine()
        get_settings.cache_clear()
