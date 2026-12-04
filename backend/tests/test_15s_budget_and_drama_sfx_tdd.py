import subprocess
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image

from app.core.config import get_settings


def _make_clip(path: Path, duration: float = 3.5, with_speech: bool = True) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    a_src = (
        f"aevalsrc='if(lt(t,{duration - 0.5:.2f}),0.45,0.0)*sin(2*PI*360*t)':s=44100:d={duration:.2f}"
        if with_speech
        else "anullsrc=r=44100:cl=stereo"
    )
    res = subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", f"color=c=#0f172a:s=360x640:d={duration:.2f}:r=25",
            "-f", "lavfi", "-i", a_src,
            "-t", f"{duration:.2f}",
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-ar", "44100", "-ac", "2",
            str(path),
        ],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stderr
    return path


def _make_wav(path: Path, freq: int, duration: float, volume: float = 0.5) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    res = subprocess.run(
        [
            "ffmpeg", "-v", "error", "-y",
            "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=44100:duration={duration:.2f}",
            "-af", f"volume={volume}",
            "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le",
            str(path),
        ],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stderr
    return path


def test_15s_budget_defaults_and_prompts_for_both_workbenches():
    """TDD 1: 验证单品与短剧工作台均默认按 ~15 秒精炼控本设计。"""
    from app.schemas.dto import DramaTaskCreate
    from app.services.drama_pipeline import _build_drama_director_prompt, _mock_drama_blueprint
    from app.services.genai_provider import GenAIProvider

    # 1) 短剧 Schema 默认 4 镜 (~15s) + 开启免费商用 SFX
    dto = DramaTaskCreate(product_id=1, story_premise="霸总深夜剪指甲痛点反转种草")
    assert dto.target_shot_count == 4
    assert dto.enable_sfx is True
    assert dto.sfx_preset == "auto"

    # 2) 短剧 15s 导演提示词明确包含 15 秒总时长硬约束与简短台词要求
    drama_prompt = _build_drama_director_prompt(
        product_name="电动指甲刀",
        product_description="一键修剪带打磨",
        story_premise="深夜剪指甲反转",
        platform="douyin",
        language="zh-CN",
        render_strategy="hybrid",
        target_shot_count=4,
        has_product_assets=True,
    )
    assert "15" in drama_prompt and "秒" in drama_prompt

    # 3) Mock 短剧蓝图支持按 target_shot_count=4 输出精炼 4 镜 (~15s)
    bp4 = _mock_drama_blueprint("电动指甲刀", "深夜剪指甲", "hybrid", target_shot_count=4)
    assert len(bp4["shots"]) == 4
    total_sec = sum(s["duration_sec"] for s in bp4["shots"])
    assert 13 <= total_sec <= 17, f"4镜15秒蓝图总时长偏差过大: {total_sec}s"

    # 4) 单品分镜提示词明确要求总时长控制在 15 秒左右（每镜 10~18 字）
    ecom_prompt = GenAIProvider._build_storyboard_prompt(
        product_name="电动指甲刀",
        product_description="一键修剪带打磨",
        brand_guidelines="",
        platform="douyin",
        language="zh-CN",
        render_strategy="hybrid",
        input_mode="auto_script",
        user_script="",
        template_system_prompt="抖音带货",
        shot_count=3,
    )
    assert "15" in ecom_prompt and "秒" in ecom_prompt


@pytest.mark.asyncio
async def test_drama_api_persists_15s_and_sfx_config_with_lower_cost(tmp_path: Path, monkeypatch):
    """TDD 2: 验证 POST /api/drama/tasks 默认创建 4 镜 15 秒控本任务并持久化 SFX 音效配置。"""
    db_file = tmp_path / "drama_15s.sqlite3"
    storage_dir = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("MOCK_AI_MODE", "true")
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")

    from app.core.database import get_session_factory, init_db, reset_engine
    from app.main import create_app
    from app.models.entities import Product, ProductAsset

    get_settings.cache_clear()
    reset_engine()
    await init_db()

    img_rel = "products/p1/main.jpg"
    img_abs = storage_dir / img_rel
    img_abs.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (512, 512), (200, 190, 180)).save(img_abs, "JPEG")

    async with get_session_factory()() as db:
        prod = Product(sku="DR15-1", name="电动指甲刀", category="个护", description="测试")
        db.add(prod)
        await db.flush()
        db.add(
            ProductAsset(
                product_id=prod.id,
                asset_role="main",
                original_filename="main.jpg",
                local_path=img_rel,
                file_md5="dr15",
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
            r4 = await client.post(
                "/api/drama/tasks",
                json={"product_id": pid, "story_premise": "霸总深夜剪指甲痛点反转种草"},
            )
            assert r4.status_code == 200, r4.text
            d4 = r4.json()
            assert d4["voice_config_json"]["target_shot_count"] == 4
            assert d4["voice_config_json"]["enable_sfx"] is True
            assert d4["voice_config_json"]["sfx_preset"] == "auto"

            r8 = await client.post(
                "/api/drama/tasks",
                json={
                    "product_id": pid,
                    "story_premise": "霸总深夜剪指甲痛点反转种草",
                    "target_shot_count": 8,
                },
            )
            assert r8.status_code == 200
            # 4镜15秒档预估费用应明显低于8镜35秒档
            assert float(d4["estimated_cost_usd"]) < float(r8.json()["estimated_cost_usd"])
    finally:
        reset_engine()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_drama_assembly_mixes_commercial_sfx_with_native_omni_and_bgm(tmp_path: Path):
    """TDD 3: 验证短剧总装支持在 Omni 原生人声 + 分幕情绪 BGM 基础上叠加 Mixkit/内置免费商用 SFX 且零漂移。"""
    from app.services.drama_audio_service import DramaShotAssemblyItem, assemble_drama_final_video
    from app.services.media_qc_service import measure_integrated_lufs
    from app.services.shot_sync_engine import probe_stream_duration

    c1 = _make_clip(tmp_path / "d1.mp4", duration=3.8, with_speech=True)
    c2 = _make_clip(tmp_path / "d2.mp4", duration=4.0, with_speech=True)
    c3 = _make_clip(tmp_path / "d3.mp4", duration=3.6, with_speech=False)
    c4 = _make_clip(tmp_path / "d4.mp4", duration=3.8, with_speech=True)

    tts3 = _make_wav(tmp_path / "tts3.wav", freq=440, duration=3.0)
    bgm_w = _make_wav(tmp_path / "bgm.wav", freq=220, duration=16.0, volume=0.6)
    whoosh_w = _make_wav(tmp_path / "whoosh.wav", freq=900, duration=0.45, volume=0.6)
    ding_w = _make_wav(tmp_path / "ding.wav", freq=1320, duration=0.45, volume=0.6)
    pop_w = _make_wav(tmp_path / "pop.wav", freq=660, duration=0.25, volume=0.6)

    out_mp4 = tmp_path / "drama_15s_with_sfx.mp4"
    dur = await assemble_drama_final_video(
        shots=[
            DramaShotAssemblyItem(1, c1, None, True, "tense_comedy", "", []),
            DramaShotAssemblyItem(2, c2, None, True, "quirky_twist", "", []),
            DramaShotAssemblyItem(3, c3, tts3, False, "tech_upbeat", "", []),
            DramaShotAssemblyItem(4, c4, None, True, "romantic_sweet", "", []),
        ],
        bgm_by_mood={
            "tense_comedy": bgm_w,
            "quirky_twist": bgm_w,
            "tech_upbeat": bgm_w,
            "romantic_sweet": bgm_w,
        },
        bgm_mode="mood_auto",
        output_path=out_mp4,
        aspect_ratio="9:16",
        resolution="720p",
        platform="douyin",
        enable_subtitles=False,
        sfx_by_tag={"sfx_whoosh": whoosh_w, "sfx_ding": ding_w, "sfx_pop": pop_w},
        sfx_preset="auto",
    )
    assert out_mp4.exists()
    v_dur = probe_stream_duration(out_mp4, "v:0")
    a_dur = probe_stream_duration(out_mp4, "a:0")
    assert 14.0 <= dur <= 16.5
    assert abs(v_dur - a_dur) < 0.06
    lufs = measure_integrated_lufs(out_mp4)
    assert lufs is not None and -24.0 <= lufs <= -10.0
