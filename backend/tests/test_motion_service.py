import json
import os
from types import SimpleNamespace

import pytest

from app.services.motion_service import MotionEngine, build_html, normalize_script
from app.services.skill_loader import SkillRegistry


def test_motion_routing_preserves_explicit_and_existing_intents():
    registry = SkillRegistry()
    assert registry.route_skill("制作产品动效发布片，公司宣传", has_product=True).name == "huashu-motion"
    assert registry.route_skill("动画讲解", explicit_skill="short-drama-video").name == "short-drama-video"
    assert registry.route_skill("口播剪辑，去气口").name == "smart-video-editing"
    assert registry.route_skill("真人品牌宣传片").name == "manju-laoli-skill"


def test_html_escapes_content_and_uses_portrait_dimensions():
    script = normalize_script({"scenes": [{"title": "<script>alert(1)</script>", "body": "第一步；第二步", "layout": "steps"}, {"title": "结论"}]}, 15)
    page = build_html(script, {"aspect": "9:16", "voice": "no", "style": "dark"}, [])
    assert '<script>alert' not in page
    assert 'data-width="1080" data-height="1920"' in page
    assert "scene:1" in page
    assert 'class="card"' in page


@pytest.mark.parametrize("raw", [[], {}, {"scenes": [{}]}, {"scenes": [{"title": "ok"}, {}]}])
def test_invalid_scripts_are_rejected(raw):
    with pytest.raises(ValueError):
        normalize_script(raw, 30)


@pytest.mark.asyncio
async def test_motion_lifecycle_and_failure_are_persisted(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path}/motion.db")
    from app.core.config import get_settings
    from app.core.database import get_session_factory, reset_engine, get_engine, Base
    from app.models.entities import AgentRun
    from app.services.genai_provider import GenAIProvider
    get_settings.cache_clear()


    reset_engine()
    async with get_engine().begin() as connection:
        await connection.run_sync(Base.metadata.create_all)

    async def generate(self, prompt):
        return json.dumps({"title": "测试发布片", "scenes": [{"title": "开场", "narration": "你好"}, {"title": "结尾"}]}), None

    async def render(self, run, plan):
        return {"video_url": "/media/test.mp4", "passed": True}

    monkeypatch.setattr(GenAIProvider, "generate_multimodal_text", generate)
    monkeypatch.setattr(MotionEngine, "render", render)
    engine = MotionEngine()
    async with get_session_factory()() as db:
        run = await engine.start(db, "产品发布片", None, {"reference_images": []})
        assert run.current_stage == "motion_config"
        run = await engine.reply(db, run, "", {"aspect": "9:16", "voice": "no"}, [], True)
        assert run.current_stage == "motion_review"
        assert run.plan_json["config"]["aspect"] == "9:16"
        run = await engine.reply(db, run, "", {"confirm": "render"}, [], True)
        assert run.status == "COMPLETED"
        assert run.messages_json[-1]["artifacts"][0]["data"]["video_url"] == "/media/test.mp4"
        run = await engine.reply(db, run, "修改第二幕", {}, [], True)
        assert run.current_stage == "motion_review"

        async def fail(self, run, plan):
            raise RuntimeError("测试渲染失败")

        monkeypatch.setattr(MotionEngine, "render", fail)
        run = await engine.reply(db, run, "", {"confirm": "render"}, [], True)
        assert run.status == "FAILED"
        assert "测试渲染失败" in run.messages_json[-1]["content"]
    await get_engine().dispose()
    reset_engine()
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_motion_async_api_reply_and_resume_do_not_500(tmp_path, monkeypatch):
    import asyncio
    from httpx import ASGITransport, AsyncClient

    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path}/motion_api.db")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(tmp_path / "storage"))
    from app.core.config import get_settings
    from app.core.database import Base, get_engine, get_session_factory, reset_engine
    from app.main import app
    from app.models.entities import UserAccount
    from app.services.auth_service import create_access_token, hash_password
    from app.services.genai_provider import GenAIProvider

    get_settings.cache_clear()
    reset_engine()
    async with get_engine().begin() as connection:
        await connection.run_sync(Base.metadata.create_all)

    async def generate(self, prompt):
        return json.dumps({"title": "异步接口测试", "scenes": [{"title": "开场", "narration": "你好"}, {"title": "结尾"}]}), None

    async def render(self, run, plan):
        return {"video_url": "/media/async_test.mp4", "duration_sec": 15.0, "width": 1920, "height": 1080, "passed": True, "target_duration_sec": 15}

    monkeypatch.setattr(GenAIProvider, "generate_multimodal_text", generate)
    monkeypatch.setattr(MotionEngine, "render", render)

    async with get_session_factory()() as db:
        user = UserAccount(username="admin_motion", display_name="Admin", password_hash=hash_password("pass"), role="admin", is_active=True)
        db.add(user)
        await db.commit()
        await db.refresh(user)
        token = create_access_token(user)

    headers = {"Authorization": f"Bearer {token}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test", headers=headers) as client:
        r1 = await client.post("/api/agent/sessions", json={"user_prompt": "制作一个动效发布片", "skill_name": "huashu-motion"})
        assert r1.status_code == 200
        run_id = r1.json()["id"]

        r2 = await client.post(f"/api/agent/sessions/{run_id}/reply", json={
            "answers": {"purpose": "launch", "aspect": "16:9", "duration": "15", "voice": "yes", "style": "dark"},
            "message": "",
            "sync": False,
        })
        assert r2.status_code == 200
        assert r2.json()["status"] == "RUNNING"

        for _ in range(30):
            await asyncio.sleep(0.05)
            r3 = await client.get(f"/api/agent/runs/{run_id}")
            if r3.json()["status"] == "WAITING_CONFIRM":
                break
        assert r3.status_code == 200
        assert r3.json()["current_stage"] == "motion_review"

        r4 = await client.post(f"/api/agent/sessions/{run_id}/reply", json={"answers": {"confirm": "render"}, "sync": False})
        assert r4.status_code == 200
        assert r4.json()["status"] == "RENDERING"

        for _ in range(30):
            await asyncio.sleep(0.05)
            r5 = await client.get(f"/api/agent/runs/{run_id}")
            if r5.json()["status"] == "COMPLETED":
                break
        assert r5.status_code == 200
        assert r5.json()["status"] == "COMPLETED"

        r6 = await client.post(f"/api/agent/sessions/{run_id}/resume", json={"sync": False})
        assert r6.status_code == 200
        for _ in range(30):
            await asyncio.sleep(0.05)
            r7 = await client.get(f"/api/agent/runs/{run_id}")
            if r7.json()["status"] == "COMPLETED":
                break
        assert r7.json()["status"] == "COMPLETED"

    await get_engine().dispose()
    reset_engine()
    get_settings.cache_clear()


@pytest.mark.skipif(os.environ.get("RUN_MOTION_RENDER") != "1", reason="requires Node, Chrome and FFmpeg")
@pytest.mark.parametrize("aspect,voice", [("16:9", "no"), ("9:16", "yes")])
@pytest.mark.asyncio
async def test_real_browser_render(tmp_path, monkeypatch, aspect, voice):
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(tmp_path / "storage"))
    monkeypatch.setenv("MOCK_AI_MODE", "true")
    from app.core.config import get_settings
    get_settings.cache_clear()
    script = normalize_script({"title": "动效渲染验证", "scenes": [
        {"title": "让想法动起来", "body": "真实浏览器逐帧渲染", "narration": "你好", "layout": "title"},
        {"title": "清晰表达", "body": "第一步；第二步", "layout": "steps"},
    ]}, 3)
    report = await MotionEngine().render(SimpleNamespace(id=999, messages_json=[]), {
        "script": script, "config": {"aspect": aspect, "voice": voice, "style": "dark"}, "brand_context": {"reference_images": []},
    })
    assert report["passed"]
    assert report["duration_sec"] >= 3
    assert report["width"] == (1920 if aspect == "16:9" else 1080)
    get_settings.cache_clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("voice", ["yes", "no"])
async def test_real_audio_mix_and_voice_pacing(tmp_path, monkeypatch, voice):
    """Exercise the real FFmpeg graph with short speech and a long target slot."""
    import app.services.motion_service as motion
    import app.services.drama_audio_service as audio_service
    from app.core.config import get_settings
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(tmp_path / "storage"))
    get_settings.cache_clear()
    runtime = tmp_path / "runtime"
    (runtime / "cli").mkdir(parents=True)
    (runtime / "cli/om.js").touch()
    (runtime / "fonts").mkdir()
    (runtime / "fonts/NotoSansSC-500.woff").touch()
    monkeypatch.setattr(motion, "RUNTIME", runtime)
    real_command = motion.command

    async def command(*args):
        if args[0] == "node":
            if args[2] == "new":
                __import__('pathlib').Path(args[3]).mkdir(parents=True)
            else:
                project = __import__('pathlib').Path(args[3])
                import re
                duration = re.search(r'data-duration="([\d.]+)"', (project / "index.html").read_text())[1]
                await real_command("ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=s=1920x1080:r=30", "-t", duration, "-c:v", "libx264", "-preset", "ultrafast", args[args.index("--out") + 1])
            return ""
        return await real_command(*args)

    async def speech(*args):
        await real_command("ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=650:duration=1", str(args[-1]))
        return 1.0, None, None

    monkeypatch.setattr(motion, "command", command)
    monkeypatch.setattr(audio_service, "synthesize_character_line", speech)
    try:
        report = await MotionEngine().render(SimpleNamespace(id=998, messages_json=[]), {
            "script": normalize_script({"scenes": [{"title": "开场", "narration": "你好"}, {"title": "结尾", "narration": "再见"}]}, 20),
            "config": {"aspect": "16:9", "voice": voice, "style": "dark"}, "brand_context": {},
        })
        assert report["passed"]
        assert report["background_music"] == "warm_daily"
        assert report["duration_sec"] == pytest.approx(2.533 if voice == "yes" else 20, abs=.1)
        from app.services.storage import get_storage
        output = next(get_storage().root_dir.rglob("v0.mp4"))
        analysis = await real_command("ffmpeg", "-hide_banner", "-i", str(output), "-af", "silencedetect=noise=-50dB:d=0.5", "-f", "null", "-")
        assert "silence_start" not in analysis
    finally:
        get_settings.cache_clear()
