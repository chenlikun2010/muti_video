from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.core.config import get_settings


@pytest.mark.asyncio
async def test_legacy_linked_task_status_sync_and_cancel_both(tmp_path: Path, monkeypatch):
    """TDD-1: 关联旧版 VideoTask 的 AgentRun（如 #2 -> task #6）应同步显示 WAIT_CASTING，且一键结束时同时终止底层任务。"""
    db_file = tmp_path / "test_cancel_legacy.sqlite3"
    storage_dir = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("MOCK_AI_MODE", "true")
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")

    from app.core.database import get_session_factory, init_db, reset_engine
    from app.main import create_app
    from app.models.entities import AgentRun, Product, VideoTask

    get_settings.cache_clear()
    reset_engine()
    await init_db()

    async with get_session_factory()() as db:
        prod = Product(sku="TEST-LEGACY", name="雨夜捡猫", category="短剧", description="测试")
        db.add(prod)
        await db.flush()
        task = VideoTask(
            product_id=prod.id,
            title="[Skill:ecommerce-short-drama] 雨夜捡猫",
            status="WAIT_CASTING",
            task_mode="drama_story",
            progress_pct=32,
            progress_message="卡点 A：等待审核",
        )
        db.add(task)
        await db.flush()
        run = AgentRun(
            user_prompt="一个下雨的夜...",
            selected_skill="ecommerce-short-drama",
            skill_mode="drama_story",
            product_id=prod.id,
            task_id=task.id,
            status="RUNNING",
            current_stage="init",
            plan_json={},
            consistency_audit_json={},
            steps_trace_json=[],
            messages_json=[],
            pending_questions_json=[],
            qa_report_json={},
        )
        db.add(run)
        await db.commit()
        run_id, task_id = run.id, task.id

    app = create_app(start_worker=False)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 1) 查询会话时自动同步底层 VideoTask 状态（不再永久误显示 RUNNING）
            r_get = await client.get(f"/api/agent/runs/{run_id}")
            assert r_get.status_code == 200
            assert r_get.json()["status"] == "WAIT_CASTING"

            # 2) 调用取消接口：同时结束 AgentRun 与底层 VideoTask
            r_cancel = await client.post(f"/api/agent/runs/{run_id}/cancel")
            assert r_cancel.status_code == 200, r_cancel.text
            cancelled_run = r_cancel.json()
            assert cancelled_run["status"] == "CANCELLED"
            assert cancelled_run["current_stage"] == "cancelled"

            r_task = await client.get(f"/api/tasks/{task_id}")
            assert r_task.status_code == 200
            assert r_task.json()["status"] == "CANCELLED"
    finally:
        reset_engine()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_cancel_and_delete_conversational_session_and_cancel_task(tmp_path: Path, monkeypatch):
    """TDD-2: 对话式会话支持随时结束（清空待确认卡并标记 CANCELLED）与删除会话，且 /api/tasks/{id}/cancel 可终止普通任务。"""
    db_file = tmp_path / "test_cancel_conv.sqlite3"
    storage_dir = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("MOCK_AI_MODE", "true")
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")

    from app.core.database import get_session_factory, init_db, reset_engine
    from app.main import create_app
    from app.models.entities import Product, VideoTask
    from app.services.drama_audio_service import seed_builtin_bgm_tracks

    get_settings.cache_clear()
    reset_engine()
    await init_db()
    async with get_session_factory()() as db:
        await seed_builtin_bgm_tracks(db)
        prod = Product(sku="TEST-T2", name="测试商品", category="日用", description="desc")
        db.add(prod)
        await db.flush()
        vt = VideoTask(product_id=prod.id, title="待终止任务", status="PENDING")
        db.add(vt)
        await db.commit()
        vt_id = vt.id

    app = create_app(start_worker=False)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 开启对话式会话（处于 WAITING_CONFIRM）
            r1 = await client.post(
                "/api/agent/sessions",
                json={"user_prompt": "帮我拍一个雨夜捡猫短剧", "skill_name": "short-drama-video"},
            )
            assert r1.status_code == 200
            run_id = r1.json()["id"]
            assert r1.json()["status"] == "WAITING_CONFIRM"

            # 结束该对话任务
            r_cancel = await client.post(f"/api/agent/runs/{run_id}/cancel")
            assert r_cancel.status_code == 200
            body = r_cancel.json()
            assert body["status"] == "CANCELLED"
            assert body["pending_questions_json"] == []
            assert any("已手动结束" in (m.get("content") or "") for m in body["messages_json"])

            # 删除该对话
            r_del = await client.delete(f"/api/agent/runs/{run_id}")
            assert r_del.status_code == 200
            assert r_del.json()["ok"] is True

            r_missing = await client.get(f"/api/agent/runs/{run_id}")
            assert r_missing.status_code == 404

            # 终止普通 VideoTask
            r_t_cancel = await client.post(f"/api/tasks/{vt_id}/cancel")
            assert r_t_cancel.status_code == 200
            assert r_t_cancel.json()["status"] == "CANCELLED"
    finally:
        reset_engine()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_startup_orphan_recovery_marks_stale_running_sessions_interrupted(tmp_path: Path, monkeypatch):
    """TDD-3: 服务重启后，没有后台协程存活的孤儿 RUNNING/RENDERING 会话（如 #5）应自动回收为 FAILED(interrupted)。"""
    db_file = tmp_path / "test_orphan.sqlite3"
    storage_dir = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("MOCK_AI_MODE", "true")
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")

    from app.core.database import get_session_factory, init_db, reset_engine
    from app.models.entities import AgentRun
    from app.services.short_drama_skill_engine import recover_orphaned_agent_runs

    get_settings.cache_clear()
    reset_engine()
    await init_db()

    try:
        async with get_session_factory()() as db:
            orphan = AgentRun(
                user_prompt="雨夜捡猫",
                selected_skill="short-drama-video",
                skill_mode="short_drama_skill",
                task_id=None,
                status="RUNNING",
                current_stage="generating_casting",
                plan_json={"title": "《雨夜捡猫》"},
                consistency_audit_json={},
                steps_trace_json=[],
                messages_json=[],
                pending_questions_json=[],
                qa_report_json={},
            )
            db.add(orphan)
            await db.commit()
            orphan_id = orphan.id

            recovered = await recover_orphaned_agent_runs(db)
            assert recovered == 1

            refreshed = await db.scalar(select(AgentRun).where(AgentRun.id == orphan_id))
            assert refreshed is not None
            assert refreshed.status == "FAILED"
            assert refreshed.current_stage == "interrupted"
            assert any("重启" in (m.get("content") or "") for m in (refreshed.messages_json or []))
    finally:
        reset_engine()
        get_settings.cache_clear()
