import json
import math
import subprocess
import sys
import wave
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image

from app.core.config import ROOT_DIR, get_settings


def _make_tone_wav(path: Path, freq_hz: float, duration_sec: float = 1.6, amplitude: float = 0.45) -> None:
    """生成带基频与泛音的合成人声测试 WAV（便于 F0 与响度精确验真）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    sr = 24000
    n = int(sr * duration_sec)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        buf = bytearray()
        for i in range(n):
            t = i / sr
            # 轻柔淡入淡出避免爆音
            env = min(1.0, t / 0.05) * min(1.0, max(0.0, (duration_sec - t) / 0.05))
            sig = (
                0.70 * math.sin(2.0 * math.pi * freq_hz * t)
                + 0.22 * math.sin(2.0 * math.pi * (2.0 * freq_hz) * t)
                + 0.08 * math.sin(2.0 * math.pi * (3.0 * freq_hz) * t)
            )
            val = max(-32767, min(32767, int(32767 * amplitude * env * sig)))
            buf.extend(val.to_bytes(2, byteorder="little", signed=True))
        wf.writeframes(bytes(buf))


def _make_sample_jpg(path: Path, color: tuple[int, int, int] = (200, 120, 90)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (512, 512), color)
    img.save(path, format="JPEG", quality=90)


def _probe_mean_volume_db(path: Path) -> float:
    res = subprocess.run(
        ["ffmpeg", "-hide_banner", "-i", str(path), "-af", "volumedetect", "-f", "null", "-"],
        capture_output=True,
        text=True,
    )
    for line in res.stderr.splitlines():
        if "mean_volume:" in line:
            return float(line.split("mean_volume:")[1].split("dB")[0].strip())
    raise AssertionError(f"volumedetect 失败: {res.stderr[-300:]}")


@pytest.mark.asyncio
async def test_minimax_primary_and_gemini_quota_fallback_for_image_and_video(tmp_path: Path, monkeypatch):
    """TDD-1: 验证图片/视频优先调用 MiniMax API，额度不足(1008/402)时自动无缝回退 Google Gemini。"""
    from app.services.genai_provider import GenAIProvider
    from app.services.minimax_provider import MiniMaxProvider, MiniMaxQuotaError

    monkeypatch.setenv("MOCK_AI_MODE", "false")
    monkeypatch.setenv("MEDIA_PROVIDER_PRIORITY", "minimax_first")
    monkeypatch.setenv("MINIMAX_API_KEY", "sk-cp-test-minimax-key")
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    get_settings.cache_clear()

    ref_img = tmp_path / "ref_char.jpg"
    _make_sample_jpg(ref_img)
    out_mp4 = tmp_path / "out_clip.mp4"

    provider = GenAIProvider()
    fake_jpg = ref_img.read_bytes()

    # 1A) 图片优先走 MiniMax 成功
    with patch.object(
        MiniMaxProvider,
        "generate_image",
        new=AsyncMock(return_value=(fake_jpg, "image-01")),
    ) as mock_mm_img:
        img_bytes, meta = await provider.generate_keyframe(
            prompt="苏念在雨夜巷口抱起橘白猫",
            ref_image_paths=[ref_img],
            aspect_ratio="9:16",
            resolution="720p",
            prompt_mode="drama",
        )
        assert mock_mm_img.await_count == 1
        assert img_bytes == fake_jpg
        assert meta.model_id == "minimax:image-01"

    # 1B) MiniMax 图片报 1008 余额不足 → 自动回退 Google Nano Banana 2.1
    with (
        patch.object(
            MiniMaxProvider,
            "generate_image",
            new=AsyncMock(side_effect=MiniMaxQuotaError("MiniMax 错误 1008: insufficient balance")),
        ),
        patch.object(
            GenAIProvider,
            "_generate_keyframe_gemini",
            new=AsyncMock(return_value=(fake_jpg, 900, 1120)),
        ) as mock_gem_img,
    ):
        img_bytes, meta = await provider.generate_keyframe(
            prompt="苏念在雨夜巷口抱起橘白猫",
            ref_image_paths=[ref_img],
            aspect_ratio="9:16",
            resolution="720p",
            prompt_mode="drama",
        )
        assert mock_gem_img.await_count == 1
        assert img_bytes == fake_jpg
        assert meta.model_id.startswith("fallback:")
        assert "nano-banana" in meta.model_id

    # 2A) 视频优先走 MiniMax 成功
    async def _fake_mm_video(**kwargs):
        kwargs["output_video_path"].write_bytes(b"FAKE_MP4_MINIMAX")
        return "MiniMax-Hailuo-2.3"

    with patch.object(MiniMaxProvider, "generate_video", new=AsyncMock(side_effect=_fake_mm_video)) as mock_mm_vid:
        meta = await provider.generate_video_clip(
            first_frame_path=ref_img,
            last_frame_path=None,
            camera_motion_prompt="slow push in",
            audio_sfx_prompt="gentle rain",
            duration_sec=6,
            aspect_ratio="9:16",
            resolution="720p",
            output_video_path=out_mp4,
        )
        assert mock_mm_vid.await_count == 1
        assert out_mp4.read_bytes() == b"FAKE_MP4_MINIMAX"
        assert meta.model_id == "minimax:MiniMax-Hailuo-2.3"

    # 2B) MiniMax 视频报 402/1008 额度不足 → 自动回退 Google Omni Flash 1.2
    async def _fake_gem_video(**kwargs):
        kwargs["output_video_path"].write_bytes(b"FAKE_MP4_GEMINI")
        return 1600, 34000

    with (
        patch.object(
            MiniMaxProvider,
            "generate_video",
            new=AsyncMock(side_effect=MiniMaxQuotaError("HTTP 402 quota exceeded")),
        ),
        patch.object(GenAIProvider, "_generate_video_gemini", new=AsyncMock(side_effect=_fake_gem_video)) as mock_gem_vid,
    ):
        meta = await provider.generate_video_clip(
            first_frame_path=ref_img,
            last_frame_path=None,
            camera_motion_prompt="slow push in",
            audio_sfx_prompt="gentle rain",
            duration_sec=6,
            aspect_ratio="9:16",
            resolution="720p",
            output_video_path=out_mp4,
        )
        assert mock_gem_vid.await_count == 1
        assert out_mp4.read_bytes() == b"FAKE_MP4_GEMINI"
        assert meta.model_id.startswith("fallback:")
        assert "omni" in meta.model_id

    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_audio_loudnorm_per_line_equalizes_extreme_levels(tmp_path: Path):
    """TDD-2 (P0-1): 验证逐句 loudnorm=I=-19 能把音量相差 22dB 的两句台词拉平到一致电平。"""
    from app.services.drama_audio_service import merge_shot_dialogue_audios

    loud_wav = tmp_path / "line_loud.wav"
    quiet_wav = tmp_path / "line_quiet.wav"
    _make_tone_wav(loud_wav, freq_hz=240.0, duration_sec=1.5, amplitude=0.75)
    _make_tone_wav(quiet_wav, freq_hz=180.0, duration_sec=1.5, amplitude=0.05)

    raw_loud_db = _probe_mean_volume_db(loud_wav)
    raw_quiet_db = _probe_mean_volume_db(quiet_wav)
    assert abs(raw_loud_db - raw_quiet_db) > 18.0, "前置条件：两句原始音量应相差 >18dB"

    merged_wav = tmp_path / "merged_shot.wav"
    total_dur, offsets = await merge_shot_dialogue_audios([loud_wav, quiet_wav], merged_wav, gap_sec=0.3)
    assert total_dur > 3.0
    assert len(offsets) == 2

    # 切出合并后两句各自区间，验证响度已被拉平（差异 < 3.5 dB）
    seg1 = tmp_path / "seg1.wav"
    seg2 = tmp_path / "seg2.wav"
    for seg_path, (st, ed) in ((seg1, offsets[0]), (seg2, offsets[1])):
        subprocess.run(
            ["ffmpeg", "-y", "-i", str(merged_wav), "-ss", f"{st + 0.15:.2f}", "-to", f"{ed - 0.15:.2f}", str(seg_path)],
            check=True,
            capture_output=True,
        )
    norm_db_1 = _probe_mean_volume_db(seg1)
    norm_db_2 = _probe_mean_volume_db(seg2)
    assert abs(norm_db_1 - norm_db_2) < 3.5, f"逐句 loudnorm 未拉平音量: {norm_db_1:.1f} vs {norm_db_2:.1f}"


def test_f0_check_script_detects_distinct_and_weak_voice_pairs(tmp_path: Path):
    """TDD-3 (P0-2): 验证 f0_check.py 准确测量基频 F0，识别清晰反差与薄弱撞音配对。"""
    script_path = ROOT_DIR / ".agents" / "skills" / "ecommerce-short-drama" / "scripts" / "f0_check.py"
    assert script_path.exists(), f"缺少声学基频检测脚本: {script_path}"

    s1_a = tmp_path / "s1_a.wav"
    s2_elder = tmp_path / "s2_elder.wav"
    s2_too_close = tmp_path / "s2_close.wav"
    _make_tone_wav(s1_a, freq_hz=245.0, duration_sec=1.5)
    _make_tone_wav(s2_elder, freq_hz=165.0, duration_sec=1.5)
    _make_tone_wav(s2_too_close, freq_hz=242.0, duration_sec=1.5)

    # 情况 A：苏念 245Hz vs 婆婆 165Hz → ΔF0 ≈ 80Hz → 通过
    r_ok = subprocess.run(
        [
            sys.executable,
            str(script_path),
            "--json",
            "--group", f"苏念:{s1_a}",
            "--group", f"婆婆:{s2_elder}",
        ],
        capture_output=True,
        text=True,
    )
    assert r_ok.returncode == 0, r_ok.stderr
    rep_ok = json.loads(r_ok.stdout)
    assert rep_ok["distinct_ok"] is True
    assert abs(rep_ok["speaker_medians"]["苏念"] - 245.0) < 6.0
    assert abs(rep_ok["speaker_medians"]["婆婆"] - 165.0) < 6.0
    assert rep_ok["min_speaker_delta_hz"] >= 70.0

    # 情况 B：苏念 245Hz vs 婆婆 242Hz → ΔF0 ≈ 3Hz → 检出薄弱配对并告警
    r_weak = subprocess.run(
        [
            sys.executable,
            str(script_path),
            "--json",
            "--group", f"苏念:{s1_a}",
            "--group", f"婆婆:{s2_too_close}",
        ],
        capture_output=True,
        text=True,
    )
    assert r_weak.returncode == 0
    rep_weak = json.loads(r_weak.stdout)
    assert rep_weak["distinct_ok"] is False
    assert rep_weak["min_speaker_delta_hz"] < 10.0
    assert len(rep_weak["weak_pairs"]) >= 1


@pytest.mark.asyncio
async def test_agent_verify_generates_f0_and_delivery_deviation_report(tmp_path: Path, monkeypatch):
    """TDD-4 (P0-2 + P0-3): 验证 Agent QA 集成 f0_check 与中文《交付说明与偏差报告》及 Provider 状态接口。"""
    db_file = tmp_path / "test_p0_agent.db"
    storage_dir = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("MOCK_AI_MODE", "true")
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")
    monkeypatch.setenv("MEDIA_PROVIDER_PRIORITY", "minimax_first")
    monkeypatch.setenv("MINIMAX_API_KEY", "sk-cp-dummy")
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-gemini")

    from app.core.database import get_session_factory, init_db, reset_engine
    from app.main import create_app
    from app.services.drama_audio_service import seed_builtin_bgm_tracks
    from app.services.pipeline import execute_task_step
    from app.services.seed_templates import seed_default_templates
    from app.services.worker import MySQLTaskWorker

    get_settings.cache_clear()
    reset_engine()
    await init_db()
    SessionLocal = get_session_factory()
    async with SessionLocal() as db:
        await seed_default_templates(db)
        await seed_builtin_bgm_tracks(db)

    app = create_app(start_worker=False)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 1) 查询媒体引擎路由状态（MiniMax 优先 + Google 回退）
            prov_res = await client.get("/api/agent/providers")
            assert prov_res.status_code == 200
            prov_data = prov_res.json()
            assert prov_data["priority"] == "minimax_first"
            assert prov_data["minimax_configured"] is True
            assert prov_data["gemini_configured"] is True

            # 2) 启动短剧 Agent Run 并推进任务至成片（mock 模式）
            run_res = await client.post(
                "/api/agent/runs",
                json={
                    "user_prompt": "霸总顾总和林娜深夜剪指甲剪了一小时，最后电动指甲刀救场，做成微短剧",
                    "skill_name": "auto",
                    "require_casting_review": False,
                    "require_frame_review": False,
                    "auto_execute": True,
                },
            )
            assert run_res.status_code == 200
            run_data = run_res.json()
            run_id = run_data["id"]
            task_id = run_data["task_id"]

            worker = MySQLTaskWorker()
            async with SessionLocal() as db:
                claimed = await worker.claim_next_task(db, "p0-w1")
                assert claimed == task_id
            async with SessionLocal() as db:
                await execute_task_step(db, task_id)

            # 3) 执行 QA 质检 → 应返回 f0_report + models_used + deviations + delivery_report_md
            qa_res = await client.post(f"/api/agent/runs/{run_id}/verify")
            assert qa_res.status_code == 200, qa_res.text
            qa = qa_res.json()["qa_report_json"]
            assert qa["ok"] is True
            assert "f0_report" in qa
            assert qa["f0_report"]["speaker_count"] >= 2
            assert qa["f0_report"]["distinct_ok"] is True
            assert "delivery_report_md" in qa
            assert "交付说明" in qa["delivery_report_md"]
            assert "偏差" in qa["delivery_report_md"]
            assert "ΔF0" in qa["delivery_report_md"] or "基频" in qa["delivery_report_md"]

            # 4) 下载 Markdown 交付报告接口
            rep_res = await client.get(f"/api/agent/runs/{run_id}/report")
            assert rep_res.status_code == 200
            assert "交付说明" in rep_res.text
    finally:
        reset_engine()
        get_settings.cache_clear()
