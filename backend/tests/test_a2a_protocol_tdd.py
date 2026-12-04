"""TDD：验证 Google A2A (Agent-to-Agent v0.3) 协议全量对接能力（面向 Grok Bot 等外部 Agent）：
1. GET /.well-known/agent-card.json 与 /.well-known/agent.json 返回标准 Agent Card，覆盖四大工作台 + 审片控制 5 个 Skill；
2. Bearer Token 鉴权保护（未传或错误 Token 返回 401，合法 Token 通过）；
3. 四大工作台默认全自动直出（auto_approve=True）：
   - slideshow_video（图文视频工坊）端到端直出 COMPLETED + 公网 MP4/Contact Sheet Artifact；
   - single_product_ugc（单品女主播口播，含 Base64 商品图 + 自定义主播照 + 默认 native_audio）端到端直出 COMPLETED；
   - product_short_drama（产品剧情短剧创作台）自动创建无卡点短剧任务；
   - ai_video_skill_agent（AI 视频 Skill 对话 Agent，纯故事无需商品图）自动创建 AgentRun + 关联 VideoTask；
4. auto_approve=False 时触发 input-required，多轮回复「确认放行」推进渲染，以及 Webhook 主动回调推送、tasks/cancel 与 message/stream SSE。
"""

from __future__ import annotations

import base64
import io
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image
from sqlalchemy import select

from app.core.config import get_settings


def _make_jpg_b64(rgb=(236, 224, 212)) -> str:
    buf = io.BytesIO()
    Image.new("RGB", (720, 1280), rgb).save(buf, format="JPEG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


@pytest.mark.asyncio
async def test_a2a_agent_card_auth_four_workbenches_auto_approve_and_webhook(tmp_path: Path, monkeypatch):
    db_file = tmp_path / "a2a_test.sqlite3"
    storage_dir = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("MOCK_AI_MODE", "true")
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")
    monkeypatch.setenv("A2A_PUBLIC_BASE_URL", "https://video.example.com")
    monkeypatch.setenv("A2A_WEB_BASE_URL", "https://web.example.com")
    monkeypatch.setenv("A2A_API_KEYS", "grok-bot:sk-grok-test-123")
    monkeypatch.setenv("A2A_DEFAULT_AUTO_APPROVE", "true")

    from app.core.database import get_session_factory, init_db, reset_engine
    from app.main import create_app
    from app.models.entities import VideoTask
    from app.services.a2a_service import notify_a2a_task_webhook_if_needed
    from app.services.audio_library_catalog import seed_builtin_sfx_tracks
    from app.services.drama_audio_service import seed_builtin_bgm_tracks
    from app.services.pipeline import execute_task_step

    get_settings.cache_clear()
    reset_engine()
    await init_db()

    async with get_session_factory()() as db:
        await seed_builtin_bgm_tracks(db)
        await seed_builtin_sfx_tracks(db)

    app = create_app(start_worker=False)
    auth_headers = {"Authorization": "Bearer sk-grok-test-123"}
    prod_b64 = _make_jpg_b64((240, 228, 214))
    host_b64 = _make_jpg_b64((250, 232, 232))

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 1) 验证标准 Agent Card 发现（无需鉴权）与 Grok Tool Schema
            r_card = await client.get("/.well-known/agent-card.json")
            assert r_card.status_code == 200
            card = r_card.json()
            assert card["protocolVersion"] == "0.3.0"
            assert card["url"] == "https://video.example.com/a2a"
            skill_ids = {s["id"] for s in card["skills"]}
            assert {
                "slideshow_video",
                "single_product_ugc",
                "product_short_drama",
                "ai_video_skill_agent",
                "smart_video_editing",
                "task_review_control",
            }.issubset(skill_ids)
            assert card["capabilities"]["streaming"] is True
            assert card["capabilities"]["pushNotifications"] is True

            r_legacy = await client.get("/.well-known/agent.json")
            assert r_legacy.status_code == 200
            assert r_legacy.json()["url"] == card["url"]

            r_tools = await client.get("/api/a2a/tools-schema")
            assert r_tools.status_code == 200
            tools_json = r_tools.json()
            assert tools_json["default_auto_approve"] is True
            skill_enum = tools_json["tools"][0]["function"]["parameters"]["properties"]["skill_id"]["enum"]
            assert "smart_video_editing" in skill_enum
            assert "ai_video_skill_agent" in skill_enum

            # 2) 验证 Bearer 鉴权（无 Token 401，错误 Token 401）
            r_unauth = await client.post(
                "/a2a",
                json={"jsonrpc": "2.0", "id": "u1", "method": "tasks/get", "params": {"id": "none"}},
            )
            assert r_unauth.status_code == 401
            r_bad = await client.post(
                "/a2a",
                headers={"Authorization": "Bearer wrong-key"},
                json={"jsonrpc": "2.0", "id": "u2", "method": "tasks/get", "params": {"id": "none"}},
            )
            assert r_bad.status_code == 401

            # 3) 工作台 1：图文视频工坊 (slideshow_video) 全自动直出成片 + Webhook 推送验真
            r_slide = await client.post(
                "/a2a",
                headers=auth_headers,
                json={
                    "jsonrpc": "2.0",
                    "id": "s1",
                    "method": "message/send",
                    "params": {
                        "configuration": {
                            "pushNotificationConfig": {
                                "url": "https://grok-bot.example.com/hook",
                                "token": "hook-secret-99",
                            }
                        },
                        "message": {
                            "role": "user",
                            "parts": [
                                {"kind": "text", "text": "做一条 3 张卡片的极简奶油风图文视频"},
                                {
                                    "kind": "data",
                                    "data": {
                                        "skill_id": "slideshow_video",
                                        "product_name": "桌面香薰机",
                                        "slide_count": 3,
                                        "compose_engine": "ffmpeg",
                                    },
                                },
                                {
                                    "kind": "file",
                                    "file": {"name": "main.jpg", "mimeType": "image/jpeg", "bytes": prod_b64},
                                },
                            ],
                        },
                    },
                },
            )
            assert r_slide.status_code == 200, r_slide.text
            assert "result" in r_slide.json(), f"JSON-RPC error: {r_slide.json()}"
            slide_task = r_slide.json()["result"]
            assert slide_task["status"]["state"] == "submitted"
            assert slide_task["metadata"]["caller_name"] == "grok-bot"
            slide_a2a_id = slide_task["id"]
            slide_vid_id = slide_task["metadata"]["video_task_id"]

            # 模拟 Worker 跑完整条全自动流水线（auto_approve=True，无审片卡点）
            async with get_session_factory()() as db:
                t_slide = await db.scalar(select(VideoTask).where(VideoTask.id == slide_vid_id))
                assert t_slide is not None
                assert t_slide.require_frame_review is False
                t_slide.status = "SCRIPTING"
                await db.commit()
            async with get_session_factory()() as db:
                await execute_task_step(db, slide_vid_id)

            # 验证 Webhook 主动推送触发且只推一次（防重推）
            posted_hooks: list[dict] = []

            class _FakeResp:
                status_code = 200

            async def _fake_post(self, url, json=None, headers=None, **kwargs):
                posted_hooks.append({"url": url, "json": json, "headers": headers})
                return _FakeResp()

            with patch("httpx.AsyncClient.post", new=_fake_post):
                async with get_session_factory()() as db:
                    pushed1 = await notify_a2a_task_webhook_if_needed(db, slide_vid_id)
                    pushed2 = await notify_a2a_task_webhook_if_needed(db, slide_vid_id)
            assert pushed1 is True
            assert pushed2 is False
            assert len(posted_hooks) == 1
            assert posted_hooks[0]["url"] == "https://grok-bot.example.com/hook"
            assert posted_hooks[0]["headers"]["X-A2A-Notification-Token"] == "hook-secret-99"
            assert posted_hooks[0]["json"]["status"]["state"] == "completed"

            # 通过 tasks/get 获取最终成片公网绝对 URL Artifact
            r_get = await client.post(
                "/a2a",
                headers=auth_headers,
                json={"jsonrpc": "2.0", "id": "g1", "method": "tasks/get", "params": {"id": slide_a2a_id}},
            )
            assert r_get.status_code == 200
            done_task = r_get.json()["result"]
            assert done_task["status"]["state"] == "completed"
            art_map = {a["name"]: a for a in done_task["artifacts"]}
            assert "final_video" in art_map
            assert art_map["final_video"]["parts"][0]["file"]["uri"].startswith("https://video.example.com/media/outputs/")
            summary = art_map["delivery_summary"]["parts"][0]["data"]
            assert summary["web_detail_url"] == f"https://web.example.com/tasks/{slide_vid_id}"
            assert summary["qc_passed"] is True

            # 4) 工作台 2：单品视频创作工作台 (single_product_ugc) 全自动直出（含自定义女主播照 + 默认原生人声）
            r_ugc = await client.post(
                "/a2a",
                headers=auth_headers,
                json={
                    "jsonrpc": "2.0",
                    "id": "u-ugc",
                    "method": "message/send",
                    "params": {
                        "message": {
                            "role": "user",
                            "parts": [
                                {"kind": "text", "text": "做一条 15 秒温柔女主播手持电动指甲刀口播带货视频"},
                                {
                                    "kind": "data",
                                    "data": {
                                        "skill_id": "single_product_ugc",
                                        "product_name": "打磨一体电动指甲刀",
                                        "host_preset_id": "gentle_daily",
                                        "compose_engine": "ffmpeg",
                                    },
                                },
                                {
                                    "kind": "file",
                                    "file": {"name": "main.jpg", "mimeType": "image/jpeg", "bytes": prod_b64},
                                    "metadata": {"role": "main"},
                                },
                                {
                                    "kind": "file",
                                    "file": {"name": "host_portrait.jpg", "mimeType": "image/jpeg", "bytes": host_b64},
                                    "metadata": {"role": "host_portrait"},
                                },
                            ],
                        }
                    },
                },
            )
            assert r_ugc.status_code == 200, r_ugc.text
            ugc_vid_id = r_ugc.json()["result"]["metadata"]["video_task_id"]
            async with get_session_factory()() as db:
                t_ugc = await db.scalar(select(VideoTask).where(VideoTask.id == ugc_vid_id))
                assert t_ugc is not None
                assert t_ugc.require_frame_review is False
                assert (t_ugc.voice_config_json or {}).get("presentation_mode") == "female_host_ugc"
                assert (t_ugc.voice_config_json or {}).get("audio_sync_mode") == "native_audio"
                t_ugc.status = "SCRIPTING"
                await db.commit()
            async with get_session_factory()() as db:
                await execute_task_step(db, ugc_vid_id)
            async with get_session_factory()() as db:
                t_ugc_done = await db.scalar(select(VideoTask).where(VideoTask.id == ugc_vid_id))
                assert t_ugc_done is not None and t_ugc_done.status == "COMPLETED"
                assert "host_portrait" in str((t_ugc_done.voice_config_json or {}).get("host_portrait_path") or "")

            # 5) 工作台 3：产品剧情短剧创作台 (product_short_drama) 全自动直出（零审片卡点）
            r_drama = await client.post(
                "/a2a",
                headers=auth_headers,
                json={
                    "jsonrpc": "2.0",
                    "id": "d1",
                    "method": "message/send",
                    "params": {
                        "message": {
                            "role": "user",
                            "parts": [
                                {"kind": "text", "text": "夫妻深夜剪指甲反转短剧，最后种草电动指甲刀"},
                                {"kind": "data", "data": {"skill_id": "product_short_drama", "product_name": "电动指甲刀"}},
                                {"kind": "file", "file": {"name": "p.jpg", "mimeType": "image/jpeg", "bytes": prod_b64}},
                            ],
                        }
                    },
                },
            )
            assert r_drama.status_code == 200, r_drama.text
            drama_vid_id = r_drama.json()["result"]["metadata"]["video_task_id"]
            async with get_session_factory()() as db:
                t_drama = await db.scalar(select(VideoTask).where(VideoTask.id == drama_vid_id))
                assert t_drama is not None
                assert t_drama.task_mode == "drama_story"
                assert t_drama.require_casting_review is False
                assert t_drama.require_frame_review is False

            # 6) 工作台 4：AI 视频 Skill 对话 Agent (ai_video_skill_agent) 纯故事无需商品图即可全自动派发
            r_skill = await client.post(
                "/a2a",
                headers=auth_headers,
                json={
                    "jsonrpc": "2.0",
                    "id": "k1",
                    "method": "message/send",
                    "params": {
                        "message": {
                            "role": "user",
                            "parts": [
                                {"kind": "text", "text": "用漫剧老李 Skill 拍一集雨夜古剑冢废脉少年觉醒反转短剧"},
                                {"kind": "data", "data": {"skill_id": "ai_video_skill_agent", "skill_name": "manju-laoli-skill"}},
                            ],
                        }
                    },
                },
            )
            assert r_skill.status_code == 200, r_skill.text
            skill_res = r_skill.json()["result"]
            assert skill_res["metadata"]["agent_run_id"] is not None
            assert skill_res["metadata"]["video_task_id"] is not None
            async with get_session_factory()() as db:
                t_sk = await db.scalar(select(VideoTask).where(VideoTask.id == skill_res["metadata"]["video_task_id"]))
                assert t_sk is not None
                assert t_sk.require_frame_review is False
                assert t_sk.require_casting_review is False

            # 7) 验证显式 auto_approve=False -> input-required -> 多轮回复「确认放行」推进状态 + tasks/cancel
            r_rev = await client.post(
                "/a2a",
                headers=auth_headers,
                json={
                    "jsonrpc": "2.0",
                    "id": "rev1",
                    "method": "message/send",
                    "params": {
                        "message": {
                            "role": "user",
                            "parts": [
                                {"kind": "text", "text": "做一条需要我审帧确认的图文视频"},
                                {"kind": "data", "data": {"skill_id": "slideshow_video", "auto_approve": False, "slide_count": 3}},
                                {"kind": "file", "file": {"name": "p.jpg", "mimeType": "image/jpeg", "bytes": prod_b64}},
                            ],
                        }
                    },
                },
            )
            rev_a2a_id = r_rev.json()["result"]["id"]
            rev_vid_id = r_rev.json()["result"]["metadata"]["video_task_id"]
            async with get_session_factory()() as db:
                t_rev = await db.scalar(select(VideoTask).where(VideoTask.id == rev_vid_id))
                assert t_rev is not None and t_rev.require_frame_review is True
                t_rev.status = "SCRIPTING"
                await db.commit()
            async with get_session_factory()() as db:
                await execute_task_step(db, rev_vid_id)

            # 此时应停在 WAIT_REVIEW -> A2A input-required，并附带关键帧预览 Artifact
            r_wait = await client.post(
                "/a2a",
                headers=auth_headers,
                json={"jsonrpc": "2.0", "id": "rev2", "method": "tasks/get", "params": {"id": rev_a2a_id}},
            )
            wait_task = r_wait.json()["result"]
            assert wait_task["status"]["state"] == "input-required"
            assert any(a["name"] == "review_preview" for a in wait_task["artifacts"])

            # Grok Bot 向同一个 taskId 回复「确认放行」 -> 底层任务推进到 VIDEO_GEN (A2A working)
            r_app = await client.post(
                "/a2a",
                headers=auth_headers,
                json={
                    "jsonrpc": "2.0",
                    "id": "rev3",
                    "method": "message/send",
                    "params": {
                        "message": {
                            "role": "user",
                            "taskId": rev_a2a_id,
                            "parts": [{"kind": "text", "text": "关键帧很棒，确认放行生成视频"}],
                        }
                    },
                },
            )
            assert r_app.json()["result"]["status"]["state"] == "working"

            # 测试 tasks/cancel
            r_cancel = await client.post(
                "/a2a",
                headers=auth_headers,
                json={"jsonrpc": "2.0", "id": "rev4", "method": "tasks/cancel", "params": {"id": rev_a2a_id}},
            )
            assert r_cancel.json()["result"]["status"]["state"] == "canceled"

            # 8) 测试 message/stream SSE 流式返回
            r_sse = await client.post(
                "/a2a",
                headers=auth_headers,
                json={
                    "jsonrpc": "2.0",
                    "id": "sse1",
                    "method": "message/stream",
                    "params": {
                        "stream_poll_sec": 1.0,
                        "stream_max_sec": 3.0,
                        "message": {
                            "role": "user",
                            "parts": [
                                {"kind": "text", "text": "拍一条雨夜捡猫治愈短剧"},
                                {"kind": "data", "data": {"skill_id": "ai_video_skill_agent"}},
                            ],
                        },
                    },
                },
            )
            assert r_sse.status_code == 200
            assert "text/event-stream" in r_sse.headers.get("content-type", "")
            assert "status-update" in r_sse.text

            # 9) 工作台 5：素材智能剪辑工坊 (smart_video_editing) 端到端闭环（导入原视频 -> EDL 审阅 -> 自然语言修订 -> 放行渲染 -> 全套工程交付件 + Webhook）
            import subprocess
            raw_mp4 = tmp_path / "smart_input_demo.mp4"
            subprocess.run(
                [
                    "ffmpeg", "-y",
                    "-f", "lavfi", "-i", "color=c=0x1e293b:s=720x1280:r=24:d=4",
                    "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=4",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                    str(raw_mp4),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            raw_mp4_b64 = base64.b64encode(raw_mp4.read_bytes()).decode("ascii")

            r_se = await client.post(
                "/a2a",
                headers=auth_headers,
                json={
                    "jsonrpc": "2.0",
                    "id": "se-1",
                    "method": "message/send",
                    "params": {
                        "configuration": {
                            "pushNotificationConfig": {
                                "url": "https://grok-bot.example.com/hook-smart-edit",
                                "token": "se-hook-token",
                            }
                        },
                        "message": {
                            "role": "user",
                            "parts": [
                                {"kind": "text", "text": "把这段电动指甲刀实拍视频智能剪辑成高转化带货精剪片，突出一键打磨防飞溅"},
                                {
                                    "kind": "data",
                                    "data": {
                                        "skill_id": "smart_video_editing",
                                        "product_name": "打磨一体电动指甲刀",
                                        "brand_name": "极简护甲",
                                        "audio_mode": "keep_original",
                                        "visual_theme": "douyin_punchy",
                                        "auto_approve": False,
                                        "sync": True,
                                    },
                                },
                                {
                                    "kind": "file",
                                    "file": {"name": "raw_demo.mp4", "mimeType": "video/mp4", "bytes": raw_mp4_b64},
                                    "metadata": {"role": "source_video"},
                                },
                            ],
                        },
                    },
                },
            )
            assert r_se.status_code == 200, r_se.text
            assert "result" in r_se.json(), f"smart_video_editing error: {r_se.json()}"
            se_task = r_se.json()["result"]
            assert se_task["status"]["state"] == "input-required"
            assert se_task["metadata"]["smart_edit_job_id"] is not None
            assert any(a["name"] == "review_preview" for a in se_task["artifacts"])
            se_a2a_id = se_task["id"]
            se_job_id = se_task["metadata"]["smart_edit_job_id"]

            # 多轮自然语言修订 EDL 脚本
            r_se_fb = await client.post(
                "/a2a",
                headers=auth_headers,
                json={
                    "jsonrpc": "2.0",
                    "id": "se-2",
                    "method": "message/send",
                    "params": {
                        "message": {
                            "role": "user",
                            "taskId": se_a2a_id,
                            "parts": [{"kind": "text", "text": "把第1段卖点改成极致静音不伤甲"}],
                        }
                    },
                },
            )
            assert r_se_fb.status_code == 200, r_se_fb.text
            assert r_se_fb.json()["result"]["status"]["state"] == "input-required"

            # 确认放行 -> 同步执行精剪渲染与全套工程导出
            r_se_go = await client.post(
                "/a2a",
                headers=auth_headers,
                json={
                    "jsonrpc": "2.0",
                    "id": "se-3",
                    "method": "message/send",
                    "params": {
                        "message": {
                            "role": "user",
                            "taskId": se_a2a_id,
                            "parts": [
                                {"kind": "text", "text": "确认放行生成精剪成片"},
                                {"kind": "data", "data": {"sync": True, "compose_engine": "ffmpeg"}},
                            ],
                        }
                    },
                },
            )
            assert r_se_go.status_code == 200, r_se_go.text
            se_done = r_se_go.json()["result"]
            assert se_done["status"]["state"] == "completed"
            se_arts = {a["name"]: a for a in se_done["artifacts"]}
            assert "final_video" in se_arts
            assert se_arts["final_video"]["parts"][0]["file"]["uri"].startswith("https://video.example.com/media/")
            assert "smart_edit_deliverables" in se_arts
            deliv_keys = {p["metadata"]["deliverable_key"] for p in se_arts["smart_edit_deliverables"]["parts"]}
            assert {"rough_cut_url", "fcpxml_url", "premiere_xml_url", "cut_sheet_url", "publish_info_url"}.issubset(deliv_keys)
            se_summary = se_arts["delivery_summary"]["parts"][0]["data"]
            assert se_summary["web_detail_url"] == f"https://web.example.com/smart-edit?job={se_job_id}"

            # 验证智能剪辑 Webhook 主动回调推送
            from app.services.a2a_service import notify_a2a_smart_edit_webhook_if_needed
            se_hooks: list[dict] = []

            async def _fake_se_post(self, url, json=None, headers=None, **kwargs):
                se_hooks.append({"url": url, "json": json, "headers": headers})
                return _FakeResp()

            with patch("httpx.AsyncClient.post", new=_fake_se_post):
                async with get_session_factory()() as db:
                    se_pushed1 = await notify_a2a_smart_edit_webhook_if_needed(db, se_job_id)
                    se_pushed2 = await notify_a2a_smart_edit_webhook_if_needed(db, se_job_id)
            assert se_pushed1 is True
            assert se_pushed2 is False
            assert len(se_hooks) == 1
            assert se_hooks[0]["url"] == "https://grok-bot.example.com/hook-smart-edit"
            assert se_hooks[0]["headers"]["X-A2A-Notification-Token"] == "se-hook-token"
            assert se_hooks[0]["json"]["status"]["state"] == "completed"
    finally:
        reset_engine()
        get_settings.cache_clear()
