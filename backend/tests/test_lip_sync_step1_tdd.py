import subprocess
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import get_settings


def _make_video_with_delayed_speech(out_mp4: Path, total_sec: float = 6.0, speech_start: float = 1.5, speech_end: float = 4.75) -> None:
    """用 FFmpeg 合成一段 6 秒测试视频，其原生音轨仅在 [speech_start, speech_end] 区间有 660Hz 人声频段能量（模拟 Omni Flash 延迟开口）。"""
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    dur_speech = round(speech_end - speech_start, 3)
    delay_ms = int(round(speech_start * 1000))
    cmd = [
        "ffmpeg", "-v", "error", "-y",
        "-f", "lavfi", "-i", f"color=c=#1e293b:s=360x640:r=25:d={total_sec}",
        "-f", "lavfi", "-i", f"sine=frequency=660:sample_rate=48000:duration={dur_speech}",
        "-filter_complex", f"[1:a]volume=0.6,adelay={delay_ms}|{delay_ms},apad=whole_dur={total_sec}[aout]",
        "-map", "0:v", "-map", "[aout]",
        "-t", str(total_sec),
        "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-ar", "48000", "-ac", "2",
        str(out_mp4),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert res.returncode == 0, res.stderr


def _make_tts_wav(out_wav: Path, duration_sec: float = 3.8) -> None:
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-v", "error", "-y",
        "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=44100:duration={duration_sec}",
        "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le",
        str(out_wav),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert res.returncode == 0, res.stderr


def _make_silent_video(out_mp4: Path, total_sec: float = 6.0) -> None:
    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-v", "error", "-y",
        "-f", "lavfi", "-i", f"color=c=#0f172a:s=360x640:r=25:d={total_sec}",
        "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p",
        str(out_mp4),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert res.returncode == 0, res.stderr


def test_plan_a_vad_detection_auto_trim_and_micro_warp(tmp_path: Path):
    """TDD-1（方案A）: 自动探测视频原声真实开口窗口（如 1.50s~4.75s），自动裁头并无感微变速对齐 3.80s TTS。"""
    from app.services.shot_sync_engine import (
        align_single_shot,
        compute_lip_sync_warp_plan,
        detect_native_speech_window,
    )

    clip = tmp_path / "omni_delayed.mp4"
    tts = tmp_path / "tts_3_8s.wav"
    _make_video_with_delayed_speech(clip, total_sec=6.0, speech_start=1.50, speech_end=4.75)
    _make_tts_wav(tts, duration_sec=3.80)

    win = detect_native_speech_window(clip)
    assert win["has_native_audio"] is True
    assert win["speech_detected"] is True
    assert 1.35 <= win["speech_start_sec"] <= 1.65
    assert 4.60 <= win["speech_end_sec"] <= 4.90

    warp = compute_lip_sync_warp_plan(
        raw_vid_dur=6.0,
        audio_dur=3.80,
        lead_pause_sec=0.35,
        tail_pause_sec=0.55,
        native_window=win,
        manual_trim_start_sec=0.0,
        auto_lip_align=True,
    )
    assert warp["applied"] is True
    assert 1.00 <= warp["trim_start_sec"] <= 1.35
    assert 1.08 <= warp["pts_multiplier"] <= 1.18

    res = align_single_shot(
        raw_video_path=clip,
        audio_path=tts,
        shot_work_dir=tmp_path / "aligned_a",
        shot_index=2,
        width=360,
        height=640,
        lead_pause_sec=0.35,
        tail_pause_sec=0.55,
        audio_sync_mode="auto_lip_align",
    )
    assert res["audio_sync_mode"] == "auto_lip_align"
    assert res["auto_trim_start_sec"] >= 0.95
    assert res["video_pts_multiplier"] > 1.05
    assert res["shot_av_drift_sec"] < 0.08
    assert Path(res["aligned_preview_path"]).exists()


def test_plan_b_native_audio_mode_and_silent_fallback(tmp_path: Path):
    """TDD-2（方案B）: native_audio 模式直接保留原生音画 0ms 同步；遇到无声视频自动平滑回退到 TTS。"""
    from app.services.shot_sync_engine import align_single_shot

    clip_with_audio = tmp_path / "omni_native.mp4"
    silent_clip = tmp_path / "hailuo_silent.mp4"
    tts = tmp_path / "tts.wav"
    _make_video_with_delayed_speech(clip_with_audio, total_sec=6.0, speech_start=1.20, speech_end=4.50)
    _make_silent_video(silent_clip, total_sec=6.0)
    _make_tts_wav(tts, duration_sec=3.20)

    # 1) 有原生人声 -> 保留原生人声 0ms 对口型
    res_native = align_single_shot(
        raw_video_path=clip_with_audio,
        audio_path=tts,
        shot_work_dir=tmp_path / "aligned_native",
        shot_index=1,
        width=360,
        height=640,
        audio_sync_mode="native_audio",
    )
    assert res_native["used_native_audio"] is True
    assert res_native["shot_av_drift_sec"] < 0.08
    assert Path(res_native["aligned_preview_path"]).exists()

    # 2) 无声视频（如 MiniMax Hailuo）-> 自动回退 TTS，不报错也不出哑剧
    res_fallback = align_single_shot(
        raw_video_path=silent_clip,
        audio_path=tts,
        shot_work_dir=tmp_path / "aligned_fb",
        shot_index=2,
        width=360,
        height=640,
        audio_sync_mode="native_audio",
    )
    assert res_fallback["used_native_audio"] is False
    assert res_fallback["shot_av_drift_sec"] < 0.08


@pytest.mark.asyncio
async def test_api_switch_audio_sync_mode_zero_cost_and_framing_prompt(tmp_path: Path, monkeypatch):
    """TDD-3（方案B API + 方案D 反打景别调度）: 验证 ¥0 切换口型对齐模式接口 + ots_reaction 景别 Prompt 注入。"""
    db_file = tmp_path / "test_lipsync_api.sqlite3"
    storage_dir = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("MOCK_AI_MODE", "true")
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")

    from app.core.database import get_session_factory, init_db, reset_engine
    from app.main import create_app
    from app.services.drama_audio_service import seed_builtin_bgm_tracks
    from app.services.short_drama_skill_engine import build_segment_first_frame_refs_and_prompt

    # 验证方案 D：ots_reaction 景别会生成过肩/反打构图指令而不是强制大头正脸特写
    p1 = tmp_path / "c1.jpg"
    p2 = tmp_path / "c2.jpg"
    p1.write_bytes(b"fake")
    p2.write_bytes(b"fake")
    _, ots_prompt = build_segment_first_frame_refs_and_prompt(
        seg={
            "index": 3,
            "speaker": "老张",
            "character_names": ["老张", "苏念"],
            "location_name": "",
            "shot_framing": "ots_reaction",
            "first_frame_prompt": "Old security guard handing umbrella to young woman",
        },
        plan={
            "characters": [
                {"name": "老张", "gender": "male", "age_range": "60岁", "appearance_prompt": "60yo guard"},
                {"name": "苏念", "gender": "female", "age_range": "26岁", "appearance_prompt": "26yo woman"},
            ]
        },
        char_path_map={"老张": p1, "苏念": p2},
        loc_path_map={},
    )
    assert "over-the-shoulder" in ots_prompt.lower() or "reaction" in ots_prompt.lower()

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
                json={"user_prompt": "暴雨夜的末班地铁出口，年轻女生和老保安关于雨伞的温暖对话", "skill_name": "short-drama-video"},
            )
            assert r1.status_code == 200
            run_id = r1.json()["id"]

            r2 = await client.post(
                f"/api/agent/sessions/{run_id}/reply",
                json={"answers": {"aspect_ratio": "9:16", "model_tier": "minimax_first", "delivery_plan": "standard_30s"}, "sync": True},
            )
            assert r2.status_code == 200

            r3 = await client.post(
                f"/api/agent/sessions/{run_id}/reply",
                json={"answers": {"next_action": "render_all"}, "sync": True},
            )
            assert r3.status_code == 200
            v1_video_calls = sum(1 for u in r3.json()["plan_json"].get("usage_logs", []) if u.get("stage") == "video")

            # 一键 ¥0 切换到 native_audio 模式重混出 v2（不增加任何视频模型付费调用！）
            r_sw = await client.post(
                f"/api/agent/sessions/{run_id}/audio-sync-mode",
                json={"audio_sync_mode": "native_audio", "sync": True},
            )
            assert r_sw.status_code == 200, r_sw.text
            d_sw = r_sw.json()
            assert d_sw["plan_json"]["audio_sync_mode"] == "native_audio"
            assert d_sw["qa_report_json"]["version"] == 2
            v2_video_calls = sum(1 for u in d_sw["plan_json"].get("usage_logs", []) if u.get("stage") == "video")
            assert v2_video_calls == v1_video_calls
    finally:
        reset_engine()
        get_settings.cache_clear()
