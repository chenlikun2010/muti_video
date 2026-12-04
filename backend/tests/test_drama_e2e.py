import io
from pathlib import Path
from PIL import Image
import pytest
from httpx import ASGITransport, AsyncClient


def _make_sample_jpeg(color=(210, 140, 150)) -> bytes:
    img = Image.new("RGB", (600, 800), color)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


@pytest.mark.asyncio
async def test_drama_video_two_stage_pipeline_e2e(tmp_path: Path, monkeypatch):
    """
    端到端验证产品剧情短剧（《深夜一小时的“煎熬”》五幕电动指甲刀短剧，零 API 费用 Mock）：
    1. 启动自动生成 5 首情绪内置 BGM + 测试 Lyria AI 情绪配乐入库
    2. 创建电动指甲刀商品并上传 2 张参考图
    3. 创建剧情任务（默认 Gemini 3.8 TTS + 按幕情绪 BGM + 两段式审片）
    4. Step 1 + 1.5 -> 自动停在 WAIT_CASTING（卡点 A），验证角色定妆照/试听音色/卧室定景照
    5. 修改角色音色 + 确认定妆放行 -> Audio-First 对白合成 + 14 图融合锁帧 -> 停在 WAIT_REVIEW（卡点 B）
    6. 修改单句台词自动重配同步时长 + 放行生成视频 + FFmpeg 三轨混音（对白+音效+分幕闪避BGM+分色字幕）
    7. 验证最终 MP4 成片存在且非空
    """
    db_file = tmp_path / "test_drama.sqlite3"
    storage_dir = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("MOCK_AI_MODE", "true")
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")

    from app.core.config import get_settings
    from app.core.database import get_session_factory, init_db, reset_engine
    from app.main import create_app
    from app.services.drama_audio_service import seed_builtin_bgm_tracks
    from app.services.pipeline import execute_task_step
    from app.services.worker import MySQLTaskWorker

    get_settings.cache_clear()
    reset_engine()
    await init_db()
    async with get_session_factory()() as db:
        await seed_builtin_bgm_tracks(db)

    app = create_app(start_worker=False)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 1. 验证 5 首情绪内置 BGM & Lyria AI 原创生成
        bgm_list = (await client.get("/api/bgm")).json()
        assert len(bgm_list) == 5
        gen_bgm = await client.post(
            "/api/bgm/generate",
            json={"name": "测试甜宠钢琴曲", "mood_tag": "romantic_sweet", "prompt": "Warm piano love theme"},
        )
        assert gen_bgm.status_code == 200
        assert gen_bgm.json()["source_type"] == "lyria_ai"

        # 2. 创建商品与多图资产
        prod = (
            await client.post(
                "/api/products",
                json={"sku": "SKU-308377", "name": "打磨一体电动指甲刀", "category": "个护小家电", "description": "玫瑰金+白机身、一键修剪带打磨、不伤肉、碎屑自动回收"},
            )
        ).json()
        up = await client.post(
            f"/api/products/{prod['id']}/assets",
            files=[
                ("files", ("front.jpg", _make_sample_jpeg((230, 170, 175)), "image/jpeg")),
                ("files", ("detail.jpg", _make_sample_jpeg((240, 235, 230)), "image/jpeg")),
            ],
            data={"roles": "main,detail"},
        )
        assert up.status_code == 200

        # 3. 创建《深夜一小时的“煎熬”》剧情短剧任务
        drama_resp = await client.post(
            "/api/drama/tasks",
            json={
                "product_id": prod["id"],
                "title": "《深夜一小时的“煎熬”》电动指甲刀短剧",
                "story_premise": "霸总裁顾总的老婆林娜拿传统铁指甲刀剪了一小时指甲还剪伤肉，一周后林娜掏出玫瑰金电动指甲刀两分钟搞定且碎屑自动回收，浪漫收尾促单。",
                "platform": "douyin",
                "language": "zh-CN",
                "aspect_ratio": "9:16",
                "resolution": "720p",
                "billing_tier": "batch",
                "render_strategy": "hybrid",
                "tts_engine": "gemini_tts",
                "bgm_mode": "mood_auto",
                "require_casting_review": True,
                "require_frame_review": True,
                "target_shot_count": 8,
            },
        )
        assert drama_resp.status_code == 200
        task_id = drama_resp.json()["id"]

        # 4. 推进至卡点 A（WAIT_CASTING）
        worker = MySQLTaskWorker()
        async with get_session_factory()() as db:
            assert await worker.claim_next_task(db, "drama-w1") == task_id
        async with get_session_factory()() as db:
            await execute_task_step(db, task_id)

        stage_a = (await client.get(f"/api/drama/tasks/{task_id}")).json()
        assert stage_a["status"] == "WAIT_CASTING"
        assert len(stage_a["characters"]) == 3
        assert len(stage_a["locations"]) == 1
        gu_zong = next(c for c in stage_a["characters"] if c["name"] == "顾总")
        lin_na = next(c for c in stage_a["characters"] if c["name"] == "林娜")
        assert gu_zong["voice_id"] != lin_na["voice_id"]
        assert gu_zong["portrait_url"] and gu_zong["sample_audio_url"]

        # 修改顾总声线并收藏到全局演员库
        upd_char = await client.patch(
            f"/api/drama/tasks/{task_id}/characters/{gu_zong['id']}",
            json={"voice_id": "Fenrir", "is_reusable": True},
        )
        assert upd_char.status_code == 200
        assert upd_char.json()["is_reusable"] is True

        # 5. 卡点 A 确认放行 -> Audio-First 配音 + 14 图融合锁首尾帧 -> 停在卡点 B（WAIT_REVIEW）
        ap_cast = await client.post(f"/api/drama/tasks/{task_id}/approve-casting")
        assert ap_cast.status_code == 200
        assert ap_cast.json()["status"] == "KEYFRAME_GEN"

        async with get_session_factory()() as db:
            assert await worker.claim_next_task(db, "drama-w1") == task_id
        async with get_session_factory()() as db:
            await execute_task_step(db, task_id)

        stage_b = (await client.get(f"/api/drama/tasks/{task_id}")).json()
        assert stage_b["status"] == "WAIT_REVIEW"
        assert len(stage_b["shots"]) == 8
        assert all(s["first_frame_url"] for s in stage_b["shots"])
        speaking_shots = [s for s in stage_b["shots"] if s["dialogues"]]
        assert speaking_shots and all(s["shot_audio_url"] for s in speaking_shots)

        # 测试修改单句台词并自动重新配音测算时长
        first_dlg = speaking_shots[0]["dialogues"][0]
        upd_dlg = await client.patch(
            f"/api/drama/tasks/{task_id}/dialogues/{first_dlg['id']}",
            json={"text": "嘶……好痛！你真的剪到我肉了！", "emotion_tag": "剧痛惊呼"},
        )
        assert upd_dlg.status_code == 200
        assert upd_dlg.json()["audio_url"]

        # 6. 卡点 B 审核放行 -> 视频渲染 + 三轨影院总装
        ap_vid = await client.post(f"/api/tasks/{task_id}/approve")
        assert ap_vid.status_code == 200

        async with get_session_factory()() as db:
            assert await worker.claim_next_task(db, "drama-w1") == task_id
        async with get_session_factory()() as db:
            await execute_task_step(db, task_id)

        final_task = (await client.get(f"/api/drama/tasks/{task_id}")).json()
        assert final_task["status"] == "COMPLETED", final_task.get("error_message")
        out_mp4 = storage_dir / final_task["output_video_path"]
        assert out_mp4.exists() and out_mp4.stat().st_size > 20_000

        # 严格校验最终成片音视频流时长零漂移（误差 < 0.15s）
        from app.services.drama_audio_service import _probe_stream_duration

        v_dur = _probe_stream_duration(out_mp4, "v:0")
        a_dur = _probe_stream_duration(out_mp4, "a:0")
        assert abs(v_dur - a_dur) < 0.15, f"音画时长漂移过大: video={v_dur}s vs audio={a_dur}s"
