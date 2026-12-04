import math
import subprocess
import wave
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image

from app.core.config import get_settings


def _make_padded_speech_wav(
    path: Path,
    lead_silence_sec: float,
    tone_sec: float,
    tail_silence_sec: float,
    freq_hz: float = 230.0,
) -> None:
    """生成带前后静音段的测试语音 WAV，用于验证前置静音裁切与精确时长测量。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    sr = 24000
    n_lead = int(sr * lead_silence_sec)
    n_tone = int(sr * tone_sec)
    n_tail = int(sr * tail_silence_sec)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        buf = bytearray()
        buf.extend(b"\x00\x00" * n_lead)
        for i in range(n_tone):
            t = i / sr
            env = min(1.0, t / 0.03) * min(1.0, max(0.0, (tone_sec - t) / 0.03))
            val = int(16000 * env * math.sin(2.0 * math.pi * freq_hz * t))
            buf.extend(val.to_bytes(2, "little", signed=True))
        buf.extend(b"\x00\x00" * n_tail)
        wf.writeframes(bytes(buf))


def _make_color_video(path: Path, duration_sec: float, color: str = "navy") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", f"color=c={color}:s=360x640:r=25:d={duration_sec:.2f}",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-an", str(path),
        ],
        check=True,
        capture_output=True,
    )


def _probe_stream_dur(path: Path, stream: str) -> float:
    res = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-select_streams", stream,
            "-show_entries", "stream=duration",
            "-of", "default=nw=1:nk=1",
            str(path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return float(res.stdout.strip().splitlines()[0])


def test_rule1_audio_first_silence_trim_and_timeline_planning(tmp_path: Path):
    """TDD Rule 1: 先确定声音——裁掉 TTS 开头冗余静音，测出真实时长并标记开场/句尾停顿与目标镜长。"""
    from app.services.shot_sync_engine import compute_audio_first_timing, trim_audio_dead_silence

    raw_wav = tmp_path / "raw_tts.wav"
    clean_wav = tmp_path / "clean_tts.wav"
    _make_padded_speech_wav(raw_wav, lead_silence_sec=0.65, tone_sec=1.50, tail_silence_sec=0.55)

    real_dur = trim_audio_dead_silence(raw_wav, clean_wav)
    # 裁掉 0.65s 开头静音 + 0.55s 结尾静音后，应接近 1.50s（含微弱护边）
    assert 1.35 <= real_dur <= 1.85, f"未有效裁掉前后冗余静音，实测时长={real_dur}s"

    timing = compute_audio_first_timing(audio_duration_sec=real_dur, lead_pause_sec=0.35, tail_pause_sec=0.55)
    assert timing["lead_pause_sec"] == 0.35
    assert timing["tail_pause_sec"] == 0.55
    assert abs(timing["target_clip_duration_sec"] - (0.35 + real_dur + 0.55)) < 0.05
    # 向视频模型请求的档位时长必须严格覆盖完整台词 + 前后停顿
    assert timing["request_video_duration_sec"] >= timing["target_clip_duration_sec"]


@pytest.mark.asyncio
async def test_rule2_video_prompt_includes_speaker_action_and_dialogue_timing(tmp_path: Path, monkeypatch):
    """TDD Rule 2: 按声音安排镜头——生成视频提示词必须明确说话人、动作、台词及开口时机，绝不写 No dialogue。"""
    from app.services.genai_provider import GenAIProvider
    from app.services.minimax_provider import MiniMaxProvider

    monkeypatch.setenv("MOCK_AI_MODE", "false")
    monkeypatch.setenv("MEDIA_PROVIDER_PRIORITY", "minimax_first")
    monkeypatch.setenv("MINIMAX_API_KEY", "sk-cp-test")
    get_settings.cache_clear()

    img_p = tmp_path / "first.jpg"
    Image.new("RGB", (512, 896), (90, 120, 150)).save(img_p, "JPEG")
    out_mp4 = tmp_path / "out.mp4"

    captured = {}

    async def _fake_mm_video(**kwargs):
        captured.update(kwargs)
        kwargs["output_video_path"].write_bytes(b"MP4")
        return "MiniMax-Hailuo-2.3"

    provider = GenAIProvider()
    with patch.object(MiniMaxProvider, "generate_video", new=AsyncMock(side_effect=_fake_mm_video)):
        await provider.generate_video_clip(
            first_frame_path=img_p,
            last_frame_path=None,
            camera_motion_prompt="medium shot pushing gently onto Chen Xiulan",
            audio_sfx_prompt="quiet living room ambience",
            duration_sec=5,
            aspect_ratio="9:16",
            resolution="720p",
            output_video_path=out_mp4,
            dialogue_context={
                "speaker": "陈秀兰",
                "line_text": "你怎么抱个野猫回来？",
                "emotion_tag": "stern disapproving elderly scolding",
                "scene_action": "婆婆抱臂站在客厅门口皱眉质问苏念",
                "lead_pause_sec": 0.35,
                "audio_duration_sec": 2.40,
                "tail_pause_sec": 0.55,
            },
        )

    prompt = captured["prompt"]
    assert "陈秀兰" in prompt
    assert "你怎么抱个野猫回来？" in prompt
    assert "0.35" in prompt
    assert "2.4" in prompt
    assert "no dialogue" not in prompt.lower()
    assert "commercial product shot" not in prompt.lower()
    get_settings.cache_clear()


def test_rule3_per_shot_alignment_and_zero_cumulative_drift_stitch(tmp_path: Path):
    """TDD Rule 3: 逐镜对齐——过长视频自动精剪、过短视频自动补帧，每镜独立对齐后再拼全片，零累计偏移。"""
    from app.services.shot_sync_engine import align_single_shot, stitch_aligned_shots

    work = tmp_path / "sync_work"
    # 3 个长度完全不匹配的原始片段：
    # 镜1: 视频 6.0s 但台词仅 1.6s（需精剪掉多余 3.5s 死寂）
    # 镜2: 视频 2.5s 但台词 3.2s（需 tpad 尾帧平滑延展覆盖完整台词，防截断）
    # 镜3: 视频 6.0s，台词 2.2s，裁掉开头 0.4s 静帧
    c1, c2, c3 = tmp_path / "c1.mp4", tmp_path / "c2.mp4", tmp_path / "c3.mp4"
    a1, a2, a3 = tmp_path / "a1.wav", tmp_path / "a2.wav", tmp_path / "a3.wav"
    _make_color_video(c1, 6.0, "navy")
    _make_color_video(c2, 2.5, "darkgreen")
    _make_color_video(c3, 6.0, "maroon")
    _make_padded_speech_wav(a1, 0.02, 1.60, 0.02, 245.0)
    _make_padded_speech_wav(a2, 0.02, 3.20, 0.02, 170.0)
    _make_padded_speech_wav(a3, 0.02, 2.20, 0.02, 250.0)

    r1 = align_single_shot(c1, a1, work / "s1", shot_index=1, width=360, height=640, lead_pause_sec=0.35, tail_pause_sec=0.50)
    r2 = align_single_shot(c2, a2, work / "s2", shot_index=2, width=360, height=640, lead_pause_sec=0.30, tail_pause_sec=0.50)
    r3 = align_single_shot(c3, a3, work / "s3", shot_index=3, width=360, height=640, lead_pause_sec=0.35, tail_pause_sec=0.50, video_trim_start_sec=0.40)

    # 验证单镜 1 精剪后约 2.49s（而非 6.0s 死寂）
    assert 2.2 <= r1["exact_duration_sec"] <= 2.8
    # 验证单镜 2 延展后完整覆盖 0.30 + 3.24 + 0.50 ≈ 4.04s（绝不截断台词）
    assert r2["exact_duration_sec"] >= 3.95
    assert r1["shot_av_drift_sec"] < 0.06
    assert r2["shot_av_drift_sec"] < 0.06
    assert r3["shot_av_drift_sec"] < 0.06
    assert r1["sync_status"] == "aligned" and r2["sync_status"] == "aligned" and r3["sync_status"] == "aligned"

    # 拼成全片，验证总时长等于 3 镜精确之和且音画漂移 < 0.08s
    final_mp4 = tmp_path / "final_synced.mp4"
    stitched = stitch_aligned_shots(
        aligned_shots=[r1, r2, r3],
        output_path=final_mp4,
        work_dir=work / "master",
        bgm_path=None,
    )
    expected_total = r1["exact_duration_sec"] + r2["exact_duration_sec"] + r3["exact_duration_sec"]
    v_dur = _probe_stream_dur(final_mp4, "v:0")
    a_dur = _probe_stream_dur(final_mp4, "a:0")
    assert abs(v_dur - expected_total) < 0.12
    assert abs(v_dur - a_dur) < 0.08
    assert stitched["av_drift_sec"] < 0.08


@pytest.mark.asyncio
async def test_rule4_targeted_shot_rework_timing_lipsync_and_action_e2e(tmp_path: Path, monkeypatch):
    """TDD Rule 4: 对不合格镜头局部返工——时间偏移剪辑(¥0)、口型同步、动作重生成均只改该镜并零漂移重拼全片。"""
    db_file = tmp_path / "test_rework.sqlite3"
    storage_dir = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("MOCK_AI_MODE", "true")
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")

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
            # 完整跑通 Turn 1 -> Turn 2 -> Turn 3 出 v1 成片
            s1 = await client.post(
                "/api/agent/sessions",
                json={"user_prompt": "一个下雨的夜，小姐姐苏念捡了只流浪猫回家，婆婆陈秀兰不同意，做成30秒连续剧"},
            )
            assert s1.status_code == 200
            run_id = s1.json()["id"]
            # Turn 1 即应有 Audio-First 标记（lead_pause_sec / tail_pause_sec / target_clip_duration_sec）
            seg1_plan = s1.json()["plan_json"]["segments"][0]
            assert seg1_plan["lead_pause_sec"] > 0
            assert seg1_plan["tail_pause_sec"] > 0
            assert seg1_plan["target_clip_duration_sec"] >= seg1_plan["audio_duration_sec"]

            s2 = await client.post(
                f"/api/agent/sessions/{run_id}/reply",
                json={"answers": {"aspect_ratio": "9:16", "model_tier": "minimax_first", "delivery_plan": "standard_30s"}, "sync": True},
            )
            assert s2.status_code == 200

            s3 = await client.post(
                f"/api/agent/sessions/{run_id}/reply",
                json={"answers": {"next_action": "render_all"}, "sync": True},
            )
            assert s3.status_code == 200, s3.text
            run_v1 = s3.json()
            assert run_v1["status"] == "COMPLETED"
            assert run_v1["qa_report_json"]["version"] == 1
            # 每个镜头都已独立逐镜对齐并有单镜对齐预览 URL
            for seg in run_v1["plan_json"]["segments"]:
                assert seg.get("aligned_clip_url"), f"第 {seg['index']} 镜缺少逐镜对齐预览视频"
                assert seg.get("sync_status") == "aligned"
                assert seg.get("shot_av_drift_sec", 9.0) < 0.08

            # 返工 4A：时间偏移用剪辑（¥0，仅调第 2 镜开口延迟与裁开头静帧 -> v2）
            rw_time = await client.post(
                f"/api/agent/sessions/{run_id}/rework-shot",
                json={
                    "segment_index": 2,
                    "rework_type": "timing_trim",
                    "lead_pause_sec": 0.15,
                    "tail_pause_sec": 0.35,
                    "video_trim_start_sec": 0.25,
                    "sync": True,
                },
            )
            assert rw_time.status_code == 200, rw_time.text
            run_v2 = rw_time.json()
            assert run_v2["qa_report_json"]["version"] == 2
            assert run_v2["qa_report_json"]["av_drift_sec"] < 0.10
            seg2 = next(s for s in run_v2["plan_json"]["segments"] if s["index"] == 2)
            assert seg2["lead_pause_sec"] == 0.15
            assert seg2["video_trim_start_sec"] == 0.25

            # 返工 4B：口型错误用口型同步（仅返工第 3 镜 -> v3）
            rw_lip = await client.post(
                f"/api/agent/sessions/{run_id}/rework-shot",
                json={
                    "segment_index": 3,
                    "rework_type": "lip_sync",
                    "instruction": "增强婆婆开口质问时的口型张合清晰度",
                    "sync": True,
                },
            )
            assert rw_lip.status_code == 200, rw_lip.text
            run_v3 = rw_lip.json()
            assert run_v3["qa_report_json"]["version"] == 3
            assert run_v3["qa_report_json"]["av_drift_sec"] < 0.10

            # 返工 4C：动作错误重生成（仅重出第 4 镜 -> v4）
            rw_act = await client.post(
                f"/api/agent/sessions/{run_id}/rework-shot",
                json={
                    "segment_index": 4,
                    "rework_type": "regenerate_action",
                    "instruction": "苏念把小橘猫抱近胸口微微低头恳求婆婆",
                    "sync": True,
                },
            )
            assert rw_act.status_code == 200, rw_act.text
            run_v4 = rw_act.json()
            assert run_v4["qa_report_json"]["version"] == 4
            seg4 = next(s for s in run_v4["plan_json"]["segments"] if s["index"] == 4)
            assert "恳求" in seg4["camera_motion_prompt"] or "恳求" in seg4["scene_summary"]
            assert run_v4["qa_report_json"]["av_drift_sec"] < 0.10
    finally:
        reset_engine()
        get_settings.cache_clear()
