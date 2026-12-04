import subprocess
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image

from app.core.config import get_settings


def _make_clip(path: Path, duration: float = 3.0, with_speech: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    a_src = (
        f"aevalsrc='if(lt(t,{duration - 0.6:.2f}),0.45,0.0)*sin(2*PI*380*t)':s=44100:d={duration:.2f}"
        if with_speech
        else f"anullsrc=r=44100:cl=stereo"
    )
    res = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"color=c=#1e293b:s=360x640:d={duration:.2f}:r=25",
            "-f",
            "lavfi",
            "-i",
            a_src,
            "-t",
            f"{duration:.2f}",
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


def _make_audio(path: Path, freq: int, duration: float, volume: float = 0.5) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    res = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency={freq}:sample_rate=44100:duration={duration:.2f}",
            "-af",
            f"volume={volume}",
            "-ar",
            "44100",
            "-ac",
            "2",
            "-c:a",
            "pcm_s16le",
            str(path),
        ],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stderr
    return path


@pytest.mark.asyncio
async def test_create_task_persists_bgm_and_sfx_voice_config(tmp_path: Path, monkeypatch):
    """TDD 1: 验证单品工作台 /api/tasks 默认开启 BGM + Mixkit/内置免费 SFX，且支持自定义指定曲目与风格。"""
    db_file = tmp_path / "create_bgm_sfx.sqlite3"
    storage_dir = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("MOCK_AI_MODE", "true")
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")

    from app.core.database import get_session_factory, init_db, reset_engine
    from app.main import create_app
    from app.models.entities import Product, ProductAsset
    from app.schemas.dto import VoiceConfig

    # 1) VoiceConfig 默认自带 BGM 与 SFX 配置
    vc = VoiceConfig()
    assert vc.bgm_mode == "mood_auto"
    assert vc.bgm_mood == "tech_upbeat"
    assert vc.enable_sfx is True
    assert vc.sfx_preset == "auto"

    get_settings.cache_clear()
    reset_engine()
    await init_db()

    img_rel = "products/p1/main.jpg"
    img_abs = storage_dir / img_rel
    img_abs.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (512, 512), (210, 200, 190)).save(img_abs, "JPEG")

    async with get_session_factory()() as db:
        prod = Product(sku="BGM-1", name="电动指甲刀", category="个护", description="测试")
        db.add(prod)
        await db.flush()
        db.add(
            ProductAsset(
                product_id=prod.id,
                asset_role="main",
                original_filename="main.jpg",
                local_path=img_rel,
                file_md5="bgm123",
                width=512,
                height=512,
                sort_order=0,
            )
        )
        await db.commit()
        pid = prod.id

    app = create_app(start_worker=False)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            r = await client.post(
                "/api/tasks",
                json={
                    "product_id": pid,
                    "voice_config": {
                        "bgm_mode": "mood_auto",
                        "bgm_mood": "warm_daily",
                        "enable_sfx": True,
                        "sfx_preset": "punchy",
                    },
                },
            )
            assert r.status_code == 200, r.text
            saved_vc = r.json()["voice_config_json"]
            assert saved_vc["bgm_mode"] == "mood_auto"
            assert saved_vc["bgm_mood"] == "warm_daily"
            assert saved_vc["enable_sfx"] is True
            assert saved_vc["sfx_preset"] == "punchy"
    finally:
        reset_engine()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_assemble_final_video_mixes_bgm_and_transition_sfx_with_zero_drift(tmp_path: Path, monkeypatch):
    """TDD 2: 验证 assemble_final_video 混入动态 -24dB BGM 与转场/卖点 SFX 卡点，输出有声且零漂移。"""
    from app.services.ffmpeg_service import assemble_final_video
    from app.services.media_qc_service import measure_integrated_lufs
    from app.services.shot_sync_engine import probe_stream_duration

    monkeypatch.setenv("MOCK_AI_MODE", "true")
    get_settings.cache_clear()

    c1 = _make_clip(tmp_path / "s1.mp4", duration=2.5, with_speech=True)
    c2 = _make_clip(tmp_path / "s2.mp4", duration=3.0, with_speech=True)
    c3 = _make_clip(tmp_path / "s3.mp4", duration=2.5, with_speech=True)

    bgm_wav = _make_audio(tmp_path / "bgm.wav", freq=220, duration=8.0, volume=0.7)
    whoosh_wav = _make_audio(tmp_path / "whoosh.wav", freq=900, duration=0.45, volume=0.6)
    ding_wav = _make_audio(tmp_path / "ding.wav", freq=1320, duration=0.5, volume=0.6)
    pop_wav = _make_audio(tmp_path / "pop.wav", freq=660, duration=0.25, volume=0.6)

    out_mp4 = tmp_path / "final_with_bgm_sfx.mp4"
    try:
        dur = await assemble_final_video(
            clip_paths=[c1, c2, c3],
            narrations=["第一镜痛点钩子", "第二镜卖点核心展示", "第三镜促单行动号召"],
            output_path=out_mp4,
            aspect_ratio="9:16",
            resolution="720p",
            platform="douyin",
            language="zh-CN",
            voice_config={
                "enable_tts": False,
                "audio_sync_mode": "native_audio",
                "enable_subtitles": False,
                "bgm_mode": "mood_auto",
                "enable_sfx": True,
                "sfx_preset": "auto",
            },
            bgm_path=bgm_wav,
            sfx_by_tag={
                "sfx_whoosh": whoosh_wav,
                "sfx_ding": ding_wav,
                "sfx_pop": pop_wav,
            },
        )
        assert out_mp4.exists()
        v_dur = probe_stream_duration(out_mp4, "v:0")
        a_dur = probe_stream_duration(out_mp4, "a:0")
        assert abs(v_dur - a_dur) < 0.06, f"音画漂移过大: v={v_dur} vs a={a_dur}"
        assert dur >= 7.8
        lufs = measure_integrated_lufs(out_mp4)
        assert lufs is not None and -25.0 <= lufs <= -10.0

        # 验证纯无声视频开启 BGM + SFX 后成片依然拥有完整清晰背景音与转场音效
        silent_1 = _make_clip(tmp_path / "sil1.mp4", duration=2.0, with_speech=False)
        silent_2 = _make_clip(tmp_path / "sil2.mp4", duration=2.0, with_speech=False)
        out_bgm_only = tmp_path / "final_bgm_sfx_only.mp4"
        await assemble_final_video(
            clip_paths=[silent_1, silent_2],
            narrations=["", ""],
            output_path=out_bgm_only,
            aspect_ratio="9:16",
            resolution="720p",
            platform="douyin",
            language="zh-CN",
            voice_config={
                "enable_tts": False,
                "audio_sync_mode": "native_audio",
                "enable_subtitles": False,
                "bgm_mode": "mood_auto",
                "enable_sfx": True,
                "sfx_preset": "auto",
            },
            bgm_path=bgm_wav,
            sfx_by_tag={"sfx_whoosh": whoosh_wav, "sfx_ding": ding_wav, "sfx_pop": pop_wav},
        )
        lufs_bgm = measure_integrated_lufs(out_bgm_only)
        assert lufs_bgm is not None and lufs_bgm > -45.0, f"BGM/SFX 未真正混入成片: lufs={lufs_bgm}"
    finally:
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_pipeline_resolves_bgm_and_sfx_from_database_preferring_uploads(tmp_path: Path, monkeypatch):
    """TDD 3: 验证单品流水线从曲库自动解析 BGM 与 SFX，优先采用用户上传的 Mixkit/YouTube 素材，绝不误把 SFX 当 BGM。"""
    db_file = tmp_path / "resolve_audio.sqlite3"
    storage_dir = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("MOCK_AI_MODE", "true")
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")

    from app.core.database import get_session_factory, init_db, reset_engine
    from app.models.entities import BgmTrack
    from app.services.audio_library_catalog import seed_builtin_sfx_tracks
    from app.services.drama_audio_service import seed_builtin_bgm_tracks
    from app.services.pipeline import resolve_ecom_bgm_and_sfx

    get_settings.cache_clear()
    reset_engine()
    await init_db()

    try:
        async with get_session_factory()() as db:
            await seed_builtin_bgm_tracks(db)
            await seed_builtin_sfx_tracks(db)

            # 模拟用户上传了一首 Mixkit Whoosh 音效
            custom_sfx_rel = "bgm/sfx/sfx_whoosh/mixkit_custom_whoosh.wav"
            _make_audio(storage_dir / custom_sfx_rel, freq=1100, duration=0.4)
            db.add(
                BgmTrack(
                    name="Mixkit Fast Whoosh",
                    mood_tag="sfx_whoosh",
                    source_type="sfx_upload",
                    prompt="",
                    file_path=custom_sfx_rel,
                    duration_sec=0.4,
                    is_active=True,
                )
            )
            await db.commit()

            bgm_path, sfx_map = await resolve_ecom_bgm_and_sfx(
                db,
                voice_config={"bgm_mode": "mood_auto", "bgm_mood": "tech_upbeat", "enable_sfx": True},
            )
            assert bgm_path is not None and bgm_path.exists()
            assert "sfx_" not in bgm_path.name
            assert "sfx_whoosh" in sfx_map
            # 优先选用用户上传的 Mixkit SFX
            assert sfx_map["sfx_whoosh"].name == "mixkit_custom_whoosh.wav"
            assert "sfx_ding" in sfx_map and sfx_map["sfx_ding"].exists()
            assert "sfx_pop" in sfx_map and sfx_map["sfx_pop"].exists()

            # 关闭 BGM 与 SFX 时返回 None 与空字典
            bgm_none, sfx_none = await resolve_ecom_bgm_and_sfx(
                db,
                voice_config={"bgm_mode": "none", "enable_sfx": False},
            )
            assert bgm_none is None
            assert sfx_none == {}
    finally:
        reset_engine()
        get_settings.cache_clear()
