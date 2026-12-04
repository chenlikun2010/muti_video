import io
import os
import zipfile
from pathlib import Path
from PIL import Image
import pytest
from httpx import ASGITransport, AsyncClient


def _make_sample_jpeg(color=(40, 120, 220)) -> bytes:
    img = Image.new("RGB", (600, 800), color)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


@pytest.mark.asyncio
async def test_full_ecommerce_video_pipeline_e2e(tmp_path: Path, monkeypatch):
    """
    端到端验证（零 API 费用）：
    1. 创建商品并上传多张参考图（测试去重与压缩）
    2. 费用预估器校验（混剪+Batch 显著低于全 AI+Standard）
    3. 创建单品任务（默认混剪档 + 人工审帧防火墙）
    4. 执行 Step 1 分镜 + Step 2 锁首尾关键帧 -> 自动停在 WAIT_REVIEW 成本防火墙
    5. 测试单帧微调重抽 + 人工审核放行 -> Step 3 混合渲染 + Step 4 本地 FFmpeg 成片总装
    6. 验证最终 MP4 文件非空可下载 & 批量 Excel+ZIP 导入
    """
    db_file = tmp_path / "test_e2e.sqlite3"
    storage_dir = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("MOCK_AI_MODE", "true")
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")

    from app.core.config import get_settings
    from app.core.database import get_session_factory, init_db, reset_engine
    from app.main import create_app
    from app.services.pipeline import execute_task_step
    from app.services.seed_templates import seed_default_templates
    from app.services.worker import MySQLTaskWorker

    get_settings.cache_clear()
    reset_engine()
    await init_db()
    async with get_session_factory()() as db:
        await seed_default_templates(db)

    app = create_app(start_worker=False)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. 验证预置抖音/TikTok模板
        tpl_resp = await client.get("/api/templates")
        assert tpl_resp.status_code == 200
        templates = tpl_resp.json()
        assert len(templates) >= 5

        # 2. 验证成本估算器（混剪+Batch 明显更便宜）
        est_hybrid = (
            await client.post(
                "/api/tasks/estimate",
                json={"render_strategy": "hybrid", "resolution": "720p", "billing_tier": "batch", "shot_count": 3},
            )
        ).json()
        est_all_ai = (
            await client.post(
                "/api/tasks/estimate",
                json={"render_strategy": "all_ai", "resolution": "1080p", "billing_tier": "standard", "shot_count": 3},
            )
        ).json()
        assert est_hybrid["per_task_usd"] < est_all_ai["per_task_usd"]
        assert est_hybrid["per_task_cny"] < 4.0

        # 3. 创建商品 & 上传 2 张参考图
        prod_resp = await client.post(
            "/api/products",
            json={
                "sku": "DY-CUP-001",
                "name": "莫兰迪哑光保温杯",
                "category": "家居百货",
                "description": "316不锈钢、12小时长效保温、一盖双饮",
            },
        )
        assert prod_resp.status_code == 200
        product_id = prod_resp.json()["id"]

        files = [
            ("files", ("main.jpg", _make_sample_jpeg((30, 90, 200)), "image/jpeg")),
            ("files", ("detail.jpg", _make_sample_jpeg((200, 90, 50)), "image/jpeg")),
        ]
        up_resp = await client.post(
            f"/api/products/{product_id}/assets",
            files=files,
            data={"roles": "main,detail"},
        )
        assert up_resp.status_code == 200
        assert len(up_resp.json()) == 2

        # 4. 创建单品视频任务（开启人工审帧防火墙，关闭联网 TTS 以保证离线稳定）
        task_resp = await client.post(
            "/api/tasks",
            json={
                "product_id": product_id,
                "template_id": templates[0]["id"],
                "platform": "douyin",
                "language": "zh-CN",
                "aspect_ratio": "9:16",
                "resolution": "720p",
                "billing_tier": "batch",
                "render_strategy": "hybrid",
                "require_frame_review": True,
                "input_mode": "auto_script",
                "voice_config": {"enable_tts": False, "enable_subtitles": True},
            },
        )
        assert task_resp.status_code == 200
        task_id = task_resp.json()["id"]

        # 5. Worker 抢占并推进至 WAIT_REVIEW 成本防火墙
        worker = MySQLTaskWorker()
        async with get_session_factory()() as db:
            claimed = await worker.claim_next_task(db, "test-worker")
            assert claimed == task_id
        async with get_session_factory()() as db:
            await execute_task_step(db, task_id)

        mid_task = (await client.get(f"/api/tasks/{task_id}")).json()
        assert mid_task["status"] == "WAIT_REVIEW"
        assert len(mid_task["shots"]) == 3
        assert all(s["first_frame_path"] for s in mid_task["shots"])

        # 6. 测试单帧微调重抽
        first_shot_id = mid_task["shots"][0]["id"]
        redraw_resp = await client.post(
            f"/api/tasks/{task_id}/shots/{first_shot_id}/redraw",
            json={"frame_type": "first", "instruction": "把商品放大居中，灯光更亮"},
        )
        assert redraw_resp.status_code == 200

        # 7. 审核通过放行 -> 执行 Step 3 + Step 4 FFmpeg 成片总装
        approve_resp = await client.post(f"/api/tasks/{task_id}/approve")
        assert approve_resp.status_code == 200
        assert approve_resp.json()["status"] == "VIDEO_GEN"

        async with get_session_factory()() as db:
            claimed2 = await worker.claim_next_task(db, "test-worker")
            assert claimed2 == task_id
        async with get_session_factory()() as db:
            await execute_task_step(db, task_id)

        done_task = (await client.get(f"/api/tasks/{task_id}")).json()
        assert done_task["status"] == "COMPLETED", done_task.get("error_message")
        assert done_task["output_video_path"]
        out_file = storage_dir / done_task["output_video_path"]
        assert out_file.exists() and out_file.stat().st_size > 10_000

        # 8. 测试批量 Excel 模板下载与批量导入
        dl_tpl = await client.get("/api/batches/template")
        assert dl_tpl.status_code == 200
        zip_buf = io.BytesIO()
        with zipfile.ZipFile(zip_buf, "w") as zf:
            zf.writestr("cup_main.jpg", _make_sample_jpeg((60, 140, 180)))
            zf.writestr("serum_front.jpg", _make_sample_jpeg((220, 170, 60)))
        imp_resp = await client.post(
            "/api/batches/import",
            files={
                "spreadsheet": ("batch.xlsx", dl_tpl.content, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
                "images_zip": ("images.zip", zip_buf.getvalue(), "application/zip"),
            },
            data={"batch_name": "测试批次", "budget_cap_usd": "5.0"},
        )
        assert imp_resp.status_code == 200
        assert imp_resp.json()["total_tasks"] == 2

        # 9. 测试费用看板接口
        dash_resp = await client.get("/api/dashboard/summary")
        assert dash_resp.status_code == 200
        assert dash_resp.json()["completed_tasks"] == 1
