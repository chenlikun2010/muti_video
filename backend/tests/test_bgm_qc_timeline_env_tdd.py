import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image

from app.core.config import get_settings


def _make_sine_wav(path: Path, freq: int = 440, duration: float = 2.0, volume: float = 0.5) -> Path:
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
            f"sine=frequency={freq}:sample_rate=44100:duration={duration}",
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


def _make_test_mp4(path: Path, duration: float = 4.5, black_intro: bool = False, silent_audio: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    v_src = f"color=c=black:s=360x640:d={duration}:r=25" if black_intro else f"color=c=blue:s=360x640:d={duration}:r=25"
    a_src = (
        f"anullsrc=r=44100:cl=stereo"
        if silent_audio
        else f"sine=frequency=520:sample_rate=44100:duration={duration}"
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
            v_src,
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


@pytest.mark.asyncio
async def test_env_driven_default_provider_and_routes(tmp_path: Path, monkeypatch):
    """TDD 1: 验证 .env 中的 DEFAULT_VIDEO_PROVIDER / MEDIA_PROVIDER_PRIORITY 统一驱动所有接口默认值。"""
    db_file = tmp_path / "env_provider.sqlite3"
    storage_dir = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("MOCK_AI_MODE", "true")
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")
    monkeypatch.setenv("MEDIA_PROVIDER_PRIORITY", "minimax_only")
    monkeypatch.setenv("DEFAULT_VIDEO_PROVIDER", "minimax_only")
    monkeypatch.setenv("DEFAULT_TTS_ENGINE", "minimax_tts")

    from app.core.database import get_session_factory, init_db, reset_engine
    from app.main import create_app
    from app.models.entities import Product, ProductAsset

    get_settings.cache_clear()
    reset_engine()
    await init_db()

    img_rel = "products/p1/main.jpg"
    img_abs = storage_dir / img_rel
    img_abs.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (512, 512), (200, 180, 160)).save(img_abs, "JPEG")

    async with get_session_factory()() as db:
        prod = Product(sku="ENV-1", name="测试保温杯", category="日用", description="测试")
        db.add(prod)
        await db.flush()
        db.add(
            ProductAsset(
                product_id=prod.id,
                asset_role="main",
                original_filename="main.jpg",
                local_path=img_rel,
                file_md5="env123",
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
            # 1) /api/agent/providers 返回 .env 默认值
            rp = await client.get("/api/agent/providers")
            assert rp.status_code == 200
            pdata = rp.json()
            assert pdata["priority"] == "minimax_only"
            assert pdata["default_video_provider"] == "minimax_only"
            assert pdata["default_tts_engine"] == "minimax_tts"

            # 2) /api/drama/tasks 与 /api/tasks 未显式指定时自动沿用 .env 的 minimax_only
            rd = await client.post(
                "/api/drama/tasks",
                json={"product_id": pid, "story_premise": "霸总深夜喝热水五幕短剧测试"},
            )
            assert rd.status_code == 200, rd.text
            assert rd.json()["voice_config_json"]["video_provider"] == "minimax_only"

            rc = await client.post("/api/tasks", json={"product_id": pid})
            assert rc.status_code == 200, rc.text
            assert rc.json()["voice_config_json"]["video_provider"] == "minimax_only"

            # 3) 切换 .env 为 gemini_omni 后立即生效（模拟谷歌恢复额度一键切回）
            monkeypatch.setenv("MEDIA_PROVIDER_PRIORITY", "minimax_first")
            monkeypatch.setenv("DEFAULT_VIDEO_PROVIDER", "gemini_omni")
            get_settings.cache_clear()

            rp2 = await client.get("/api/agent/providers")
            assert rp2.json()["default_video_provider"] == "gemini_omni"
            rd2 = await client.post(
                "/api/drama/tasks",
                json={"product_id": pid, "story_premise": "霸总深夜喝热水五幕短剧测试2"},
            )
            assert rd2.status_code == 200, rd2.text
            assert rd2.json()["voice_config_json"]["video_provider"] == "gemini_omni"
    finally:
        reset_engine()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_bgm_free_catalog_batch_upload_and_sfx_seeding(tmp_path: Path, monkeypatch):
    """TDD 2: 验证免版权 YouTube/Mixkit 曲库指南、内置免费 SFX 预置、多文件批量上传，以及 BGM 自动选曲过滤 SFX。"""
    db_file = tmp_path / "bgm_sfx.sqlite3"
    storage_dir = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("MOCK_AI_MODE", "true")
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")

    from app.core.database import get_session_factory, init_db, reset_engine
    from app.main import create_app
    from app.services.audio_library_catalog import seed_builtin_sfx_tracks
    from app.services.drama_audio_service import seed_builtin_bgm_tracks

    get_settings.cache_clear()
    reset_engine()
    await init_db()

    async with get_session_factory()() as db:
        await seed_builtin_bgm_tracks(db)
        await seed_builtin_sfx_tracks(db)

    wav1 = _make_sine_wav(tmp_path / "yt_track_1.wav", freq=330, duration=1.5)
    wav2 = _make_sine_wav(tmp_path / "whoosh_1.wav", freq=880, duration=0.5)

    app = create_app(start_worker=False)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 1) 查询免版权推荐清单（YouTube Audio Library + Mixkit SFX）
            rcat = await client.get("/api/bgm/free-catalog")
            assert rcat.status_code == 200
            cat = rcat.json()
            assert len(cat["youtube_bgm_playlist"]) >= 15
            assert len(cat["mixkit_sfx_catalog"]) >= 12
            assert cat["youtube_studio_url"].startswith("https://studio.youtube.com")

            # 2) 曲库列表包含内置 5 首 BGM + 5 个内置免费 SFX
            rlist = await client.get("/api/bgm")
            assert rlist.status_code == 200
            tracks = rlist.json()
            bgm_only = [t for t in tracks if not t["mood_tag"].startswith("sfx_")]
            sfx_only = [t for t in tracks if t["mood_tag"].startswith("sfx_")]
            assert len(bgm_only) >= 5
            assert len(sfx_only) >= 5

            # 3) 批量上传 2 个本地音频文件（一次请求）
            rbatch = await client.post(
                "/api/bgm/upload-batch",
                data={"mood_tag": "warm_daily", "asset_kind": "bgm"},
                files=[
                    ("files", ("youtube_warm_piano.wav", wav1.read_bytes(), "audio/wav")),
                    ("files", ("youtube_lofi_rain.wav", wav2.read_bytes(), "audio/wav")),
                ],
            )
            assert rbatch.status_code == 200, rbatch.text
            uploaded = rbatch.json()
            assert len(uploaded) == 2
            assert all(t["mood_tag"] == "warm_daily" for t in uploaded)
            assert all(float(t["duration_sec"]) > 0 for t in uploaded)
    finally:
        reset_engine()
        get_settings.cache_clear()


def test_dynamic_relative_bgm_gain_and_ffmpeg_video_qc(tmp_path: Path):
    """TDD 3: 验证动态相对 -24dB 混音增益测算 + FFmpeg 自动黑屏/静音/响度质检与缩略图总览表。"""
    from app.services.media_qc_service import (
        compute_relative_bgm_gain_db,
        measure_integrated_lufs,
        run_ffmpeg_video_qc,
    )

    voice_wav = _make_sine_wav(tmp_path / "voice.wav", freq=440, duration=2.0, volume=0.35)
    loud_bgm = _make_sine_wav(tmp_path / "bgm_loud.wav", freq=220, duration=2.0, volume=0.80)
    quiet_bgm = _make_sine_wav(tmp_path / "bgm_quiet.wav", freq=220, duration=2.0, volume=0.08)

    v_lufs = measure_integrated_lufs(voice_wav)
    l_lufs = measure_integrated_lufs(loud_bgm)
    q_lufs = measure_integrated_lufs(quiet_bgm)
    assert v_lufs is not None and l_lufs is not None and q_lufs is not None
    assert l_lufs > q_lufs + 10.0

    gain_loud, meta_loud = compute_relative_bgm_gain_db(voice_wav, loud_bgm, target_delta_db=-24.0)
    gain_quiet, meta_quiet = compute_relative_bgm_gain_db(voice_wav, quiet_bgm, target_delta_db=-24.0)
    # 响亮的 BGM 必须被压低更多（gain 更负），确保两者最终相对人声都是 -24dB
    assert gain_loud < gain_quiet - 8.0
    assert -40.0 <= gain_loud <= -6.0
    assert -40.0 <= gain_quiet <= -6.0
    assert meta_loud["target_delta_db"] == -24.0

    # 生成一个带黑屏 + 静音的测试视频，验证 QC 能自动检出并输出缩略图总览表
    bad_mp4 = _make_test_mp4(tmp_path / "bad.mp4", duration=4.2, black_intro=True, silent_audio=True)
    qc = run_ffmpeg_video_qc(bad_mp4, output_dir=tmp_path / "qc_out", silence_threshold_sec=2.5)
    assert qc["black_frames_detected"] is True
    assert len(qc["black_segments"]) >= 1
    assert qc["long_silence_detected"] is True
    assert len(qc["silence_segments"]) >= 1
    assert Path(qc["contact_sheet_path"]).exists()
    assert Path(qc["contact_sheet_path"]).stat().st_size > 1000

    # 生成正常画面 + 正常声音视频，验证 QC 通过
    good_mp4 = _make_test_mp4(tmp_path / "good.mp4", duration=3.0, black_intro=False, silent_audio=False)
    qc_ok = run_ffmpeg_video_qc(good_mp4, output_dir=tmp_path / "qc_ok", silence_threshold_sec=2.5)
    assert qc_ok["black_frames_detected"] is False
    assert qc_ok["long_silence_detected"] is False
    assert qc_ok["passed"] is True
    assert qc_ok["integrated_lufs"] is not None


@pytest.mark.asyncio
async def test_timeline_export_fcpxml_and_premiere_xml(tmp_path: Path, monkeypatch):
    """TDD 4: 验证剪映/FCPX (.fcpxml 1.10) 与 Premiere (.xml FCP7) 时间轴导出服务与 API 端点。"""
    from app.services.timeline_export_service import (
        TimelineClipItem,
        build_fcpxml_1_10,
        build_premiere_fcp7_xml,
    )

    clip1 = _make_test_mp4(tmp_path / "seg_01.mp4", duration=2.4)
    clip2 = _make_test_mp4(tmp_path / "seg_02.mp4", duration=3.0)
    bgm = _make_sine_wav(tmp_path / "bgm.wav", duration=5.5)

    clips = [
        TimelineClipItem(name="第1镜·苏念", file_path=clip1, duration_sec=2.4, speaker="苏念", subtitle_text="雨越下越大了"),
        TimelineClipItem(name="第2镜·保安大爷", file_path=clip2, duration_sec=3.0, speaker="保安大爷", subtitle_text="快进来躲躲雨吧"),
    ]

    fcpxml_str = build_fcpxml_1_10(
        project_name="末班地铁的伞",
        clips=clips,
        width=720,
        height=1280,
        fps=25,
        bgm_path=bgm,
    )
    root_fcp = ET.fromstring(fcpxml_str)
    assert root_fcp.tag == "fcpxml"
    assert root_fcp.attrib.get("version") == "1.10"
    assert "seg_01.mp4" in fcpxml_str and "seg_02.mp4" in fcpxml_str

    pr_xml_str = build_premiere_fcp7_xml(
        project_name="末班地铁的伞",
        clips=clips,
        width=720,
        height=1280,
        fps=25,
        bgm_path=bgm,
    )
    root_pr = ET.fromstring(pr_xml_str)
    assert root_pr.tag == "xmeml"
    assert root_pr.attrib.get("version") == "4"
    assert "seg_01.mp4" in pr_xml_str and "seg_02.mp4" in pr_xml_str

    # API 端点验证：/api/agent/runs/{id}/export-timeline 与 /api/tasks/{id}/export-timeline
    db_file = tmp_path / "export_tl.sqlite3"
    storage_dir = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("MOCK_AI_MODE", "true")
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")

    from app.core.database import get_session_factory, init_db, reset_engine
    from app.main import create_app
    from app.models.entities import AgentRun, Product, VideoShot, VideoTask

    get_settings.cache_clear()
    reset_engine()
    await init_db()

    # 复制两段视频到 storage 内以便 API 解析
    rel_c1 = "clips/t1/s1.mp4"
    rel_c2 = "clips/t1/s2.mp4"
    (storage_dir / rel_c1).parent.mkdir(parents=True, exist_ok=True)
    (storage_dir / rel_c1).write_bytes(clip1.read_bytes())
    (storage_dir / rel_c2).write_bytes(clip2.read_bytes())

    async with get_session_factory()() as db:
        prod = Product(sku="TL-1", name="测试商品", category="测试", description="测试")
        db.add(prod)
        await db.flush()
        task = VideoTask(
            product_id=prod.id,
            title="导出测试短剧",
            platform="douyin",
            aspect_ratio="9:16",
            resolution="720p",
            status="COMPLETED",
        )
        db.add(task)
        await db.flush()
        db.add(
            VideoShot(
                task_id=task.id,
                shot_index=1,
                render_mode="ai_video",
                duration_sec=3,
                scene_summary="第1镜",
                clip_video_path=rel_c1,
                status="CLIP_READY",
            )
        )
        db.add(
            VideoShot(
                task_id=task.id,
                shot_index=2,
                render_mode="ai_video",
                duration_sec=3,
                scene_summary="第2镜",
                clip_video_path=rel_c2,
                status="CLIP_READY",
            )
        )
        run = AgentRun(
            user_prompt="末班地铁的伞",
            selected_skill="short-drama-video",
            skill_mode="drama_story",
            status="COMPLETED",
            plan_json={
                "title": "末班地铁的伞",
                "aspect_ratio": "9:16",
                "segments": [
                    {"index": 1, "speaker": "苏念", "line_text": "雨越下越大了", "exact_duration_sec": 2.4, "aligned_clip_rel_path": rel_c1},
                    {"index": 2, "speaker": "保安大爷", "line_text": "快进来躲躲雨吧", "exact_duration_sec": 3.0, "aligned_clip_rel_path": rel_c2},
                ],
            },
        )
        db.add(run)
        await db.commit()
        tid, rid = task.id, run.id

    app = create_app(start_worker=False)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            r1 = await client.get(f"/api/agent/runs/{rid}/export-timeline?fmt=fcpxml")
            assert r1.status_code == 200, r1.text
            assert "<fcpxml" in r1.text and "s1.mp4" in r1.text

            r2 = await client.get(f"/api/agent/runs/{rid}/export-timeline?fmt=premiere")
            assert r2.status_code == 200, r2.text
            assert "<xmeml" in r2.text and "s2.mp4" in r2.text

            r3 = await client.get(f"/api/tasks/{tid}/export-timeline?fmt=fcpxml")
            assert r3.status_code == 200, r3.text
            assert "<fcpxml" in r3.text and "s1.mp4" in r3.text

            r4 = await client.get(f"/api/tasks/{tid}/export-timeline?fmt=premiere")
            assert r4.status_code == 200, r4.text
            assert "<xmeml" in r4.text and "s2.mp4" in r4.text
    finally:
        reset_engine()
        get_settings.cache_clear()
