import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image

from app.core.config import get_settings


def _make_native_speech_clip(out_mp4: Path, dur: float = 4.0) -> None:
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-v", "error", "-y",
        "-f", "lavfi", "-i", f"color=c=#1d4ed8:s=360x640:r=25:d={dur}",
        "-f", "lavfi", "-i", f"sine=frequency=620:sample_rate=48000:duration={dur - 0.6}",
        "-filter_complex", f"[1:a]volume=0.55,adelay=300|300,apad=whole_dur={dur}[aout]",
        "-map", "0:v", "-map", "[aout]",
        "-t", str(dur),
        "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-ar", "48000", "-ac", "2",
        str(out_mp4),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert res.returncode == 0, res.stderr


def _make_silent_clip(out_mp4: Path, dur: float = 3.0) -> None:
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-v", "error", "-y",
        "-f", "lavfi", "-i", f"color=c=#0f172a:s=360x640:r=25:d={dur}",
        "-f", "lavfi", "-t", str(dur), "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
        "-map", "0:v", "-map", "1:a",
        "-t", str(dur),
        "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-ar", "44100", "-ac", "2",
        str(out_mp4),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert res.returncode == 0, res.stderr


def _make_tts_wav(out_wav: Path, dur: float = 2.5) -> None:
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    codec = ["-c:a", "libmp3lame", "-b:a", "128k"] if out_wav.suffix.lower() == ".mp3" else ["-c:a", "pcm_s16le"]
    cmd = [
        "ffmpeg", "-v", "error", "-y",
        "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=44100:duration={dur}",
        "-ar", "44100", "-ac", "2", *codec,
        str(out_wav),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert res.returncode == 0, res.stderr


@pytest.mark.asyncio
async def test_workbench1_agent_session_defaults_to_native_audio(tmp_path: Path, monkeypatch):
    """TDD-1（AI 视频 Skill 对话 Agent）: 新会话默认采用方案B（native_audio 原生人声 0ms 对口型）。"""
    db_file = tmp_path / "test_agent_native.sqlite3"
    storage_dir = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("MOCK_AI_MODE", "true")
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")

    from app.core.database import get_session_factory, init_db, reset_engine
    from app.main import create_app
    from app.services.drama_audio_service import seed_builtin_bgm_tracks

    get_settings.cache_clear()
    reset_engine()
    await init_db()
    async with get_session_factory()() as db:
        await seed_builtin_bgm_tracks(db)

    app = create_app(start_worker=False)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            r1 = await client.post(
                "/api/agent/sessions",
                json={"user_prompt": "一个下雨的夜，小姐姐苏念捡了只流浪猫回家，婆婆不同意", "skill_name": "short-drama-video"},
            )
            assert r1.status_code == 200
            assert r1.json()["plan_json"]["audio_sync_mode"] == "native_audio"
    finally:
        reset_engine()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_workbench2_drama_studio_defaults_to_native_audio_with_silent_fallback(tmp_path: Path, monkeypatch):
    """TDD-2（产品剧情短剧创作台）: ai_video 角色对白镜默认开启 use_native_omni_dialogue，且总装自动区分原生人声与无声回退TTS。"""
    db_file = tmp_path / "test_drama_native.sqlite3"
    storage_dir = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("MOCK_AI_MODE", "true")
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")

    from app.core.database import get_session_factory, init_db, reset_engine
    from app.models.entities import Product, VideoTask
    from app.services.drama_audio_service import DramaShotAssemblyItem, assemble_drama_final_video
    from app.services.drama_pipeline import load_drama_task_full, run_drama_scripting_stage
    from app.services.genai_provider import GenAIProvider

    get_settings.cache_clear()
    reset_engine()
    await init_db()

    try:
        async with get_session_factory()() as db:
            prod = Product(sku="DRAMA-NAT", name="电动指甲刀", category="个护", description="一键修剪")
            db.add(prod)
            await db.flush()
            task = VideoTask(
                product_id=prod.id,
                title="原生人声短剧测试",
                task_mode="drama_story",
                story_premise="顾总和林娜深夜剪指甲",
                render_strategy="hybrid",
                status="SCRIPTING",
            )
            db.add(task)
            await db.commit()
            loaded = await load_drama_task_full(db, task.id)
            assert loaded is not None
            await run_drama_scripting_stage(db, loaded, GenAIProvider())
            after = await load_drama_task_full(db, task.id)
            assert after is not None

            ai_char_shots = [
                s for s in after.shots
                if s.render_mode == "ai_video"
                and s.dialogues
                and s.dialogues[0].speaker_name not in ("旁白", "画外音", "")
            ]
            static_shots = [s for s in after.shots if s.render_mode == "static_ken_burns"]
            assert ai_char_shots, "应包含出镜角色对白的 AI 动态镜"
            assert all(s.use_native_omni_dialogue is True for s in ai_char_shots)
            assert all(s.use_native_omni_dialogue is False for s in static_shots)

        # 验证 assemble_drama_final_video：有原生人声走原生轨，无声片段自动回退 TTS
        native_clip = tmp_path / "drama_native.mp4"
        silent_clip = tmp_path / "drama_silent.mp4"
        tts_wav = tmp_path / "tts_fallback.wav"
        _make_native_speech_clip(native_clip, dur=4.0)
        _make_silent_clip(silent_clip, dur=3.0)
        _make_tts_wav(tts_wav, dur=2.4)

        out_mp4 = tmp_path / "drama_final.mp4"
        dur = await assemble_drama_final_video(
            shots=[
                DramaShotAssemblyItem(
                    shot_index=1,
                    clip_path=native_clip,
                    dialogue_audio_path=tts_wav,
                    use_native_omni_dialogue=True,
                    bgm_mood="warm_daily",
                    overlay_badge_text="",
                    subtitle_lines=[],
                ),
                DramaShotAssemblyItem(
                    shot_index=2,
                    clip_path=silent_clip,
                    dialogue_audio_path=tts_wav,
                    use_native_omni_dialogue=True,  # 即使开启了原生模式，遇到无声视频也必须自动回退 TTS！
                    bgm_mood="warm_daily",
                    overlay_badge_text="",
                    subtitle_lines=[],
                ),
            ],
            bgm_by_mood={},
            bgm_mode="none",
            output_path=out_mp4,
            aspect_ratio="9:16",
            resolution="720p",
            platform="douyin",
            enable_subtitles=False,
        )
        assert out_mp4.exists()
        assert dur >= 6.5
    finally:
        reset_engine()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_workbench3_single_product_studio_defaults_to_native_audio(tmp_path: Path, monkeypatch):
    """TDD-3（单品视频创作工作台）: VoiceConfig 默认 native_audio；AI 镜注入对白原生出声，静镜自动单镜补 TTS。"""
    from app.schemas.dto import VoiceConfig
    from app.services.ffmpeg_service import assemble_final_video
    from app.services.pipeline import _build_ecom_shot_dialogue_context

    vc = VoiceConfig()
    assert vc.audio_sync_mode == "native_audio"

    # 验证单品工作台 AI 镜头会构造对白上下文，让视频模型原生说出带货口播
    ctx = _build_ecom_shot_dialogue_context(
        narration_text="一键单手开盖，316不锈钢内胆倒置不漏！",
        duration_sec=5,
        language="zh-CN",
        voice_config=vc.model_dump(),
    )
    assert ctx is not None
    assert "316不锈钢内胆" in ctx["line_text"]

    # 验证单品工作台总装：镜1带原生人声不叠重复TTS，镜2静态无声自动补TTS
    monkeypatch.setenv("MOCK_AI_MODE", "true")
    get_settings.cache_clear()
    try:
        native_clip = tmp_path / "ecom_ai_native.mp4"
        static_clip = tmp_path / "ecom_static_silent.mp4"
        _make_native_speech_clip(native_clip, dur=4.0)
        _make_silent_clip(static_clip, dur=3.0)
        out_mp4 = tmp_path / "ecom_final.mp4"

        tts_calls: list[str] = []

        async def _fake_edge_tts(text: str, out_path: Path, **kwargs) -> bool:
            tts_calls.append(text)
            _make_tts_wav(out_path, dur=2.2)
            return True

        with patch("app.services.ffmpeg_service.generate_edge_tts", new=AsyncMock(side_effect=_fake_edge_tts)):
            dur = await assemble_final_video(
                clip_paths=[native_clip, static_clip],
                narrations=["第一镜AI原生口播", "第二镜静态运镜补配音"],
                output_path=out_mp4,
                aspect_ratio="9:16",
                resolution="720p",
                platform="douyin",
                language="zh-CN",
                voice_config={"enable_tts": True, "enable_subtitles": False, "audio_sync_mode": "native_audio"},
            )
        assert out_mp4.exists()
        assert dur >= 6.5
        # 镜1已有原生人声 -> 不应重复合成 TTS；镜2为无声静镜 -> 自动补配音！
        assert tts_calls == ["第二镜静态运镜补配音"]
    finally:
        get_settings.cache_clear()
