import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image

from app.core.config import get_settings
from app.services.skill_loader import SkillRegistry
from app.services.tiktok_product_video import normalize_plan, validate_video


def test_real_usage_video_with_nonstandard_dimensions_renders(tmp_path):
    source = tmp_path / "usage.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=640x360:d=1", "-c:v", "libx264", str(source)], check=True)
    Image.new("RGB", (360, 700), "white").save(tmp_path / "photo.jpg")
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=2", str(tmp_path / "voice.wav")], check=True)
    config = {"badge": "REAL PRODUCT", "voiceover": "voice.wav", "output": "mixed.mp4", "scenes": [
        {"type": "video", "source": "usage.mp4", "start": 0, "duration": 1, "headline": "See it in action", "caption": "Real usage footage"},
        {"type": "still", "photo": "photo.jpg", "duration": 1, "headline": "Explore the details", "caption": "Tap the product link", "cta": True},
    ]}
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config))
    script = Path(__file__).resolve().parents[2] / ".agents/skills/tiktok-product-video/scripts/render.py"
    subprocess.run([sys.executable, str(script), str(path)], check=True, timeout=120)
    validate_video(tmp_path / "mixed.mp4", 2)


def raw_plan(asset_id="asset_1"):
    scenes = [{"asset_id": asset_id, "headline": "Real product details", "caption": "Take a closer look", "narration": "Take a look at these real product details."},
              {"asset_id": asset_id, "headline": "Explore your next find", "caption": "Tap the product link", "narration": "Tap the product link to take a closer look."}]
    return {"title": "Real product spotlight", "badge": "PRODUCT SPOTLIGHT", "cuts": {k: {"scenes": copy.deepcopy(scenes)} for k in ("organic", "ad")}}


def test_routing_selects_real_product_skill_but_preserves_story_route():
    reg = SkillRegistry()
    skill = reg.route_skill("用商品实拍图做 TikTok 英文带货视频", has_product=True)
    assert skill.name == "tiktok-product-video"
    assert skill.mode == "tiktok_real_product"
    assert "render.py" in skill.script_files
    assert reg.route_skill("TikTok 婆婆剧情带货短剧", has_product=True).name == "ecommerce-short-drama"


@pytest.mark.parametrize("bad", ["Only $10 today", "Discount sale", "7500Pa suction"])
def test_unverified_price_or_spec_is_rejected(bad):
    raw = raw_plan()
    raw["cuts"]["ad"]["scenes"][0]["caption"] = bad
    with pytest.raises(ValueError):
        normalize_plan(raw, [{"id": "asset_1", "type": "still"}], "No specs supplied")


def test_unknown_asset_cannot_be_invented():
    with pytest.raises(ValueError, match="不存在"):
        normalize_plan(raw_plan("invented"), [{"id": "asset_1", "type": "still"}], "")


def test_thousands_separator_matches_listing_without_allowing_substrings():
    raw = raw_plan()
    scene = raw["cuts"]["ad"]["scenes"][0]
    scene["narration"] = "Rated at 7,500 Pa."
    assets = [{"id": "asset_1", "type": "still"}]
    assert normalize_plan(raw, assets, "吸力：7500Pa")["cuts"]["ad"]["scenes"][0]["narration"] == scene["narration"]
    with pytest.raises(ValueError, match="7500"):
        normalize_plan(raw, assets, "吸力：17500Pa")


@pytest.mark.asyncio
async def test_photo_only_draft_repairs_unsupported_claim(tmp_path, monkeypatch):
    from app.services import tiktok_product_video as tk

    photo = tmp_path / "photo.jpg"
    Image.new("RGB", (16, 16), "blue").save(photo)
    monkeypatch.setattr(tk, "safe_asset", lambda _: photo)
    engine = tk.TikTokProductEngine()
    engine.provider = type("DraftProvider", (), {"is_mock": False, "settings": get_settings()})()
    prompts = []

    async def generate(*, prompt, ref_image_paths, **kwargs):
        assert ref_image_paths == [photo]
        prompts.append(prompt)
        result = raw_plan()
        if len(prompts) == 1:
            result["badge"] = "7,500 PA"
        return json.dumps(result), None

    engine.provider.generate_multimodal_text = generate
    plan = await engine.draft("Create an English product video", "Blue bottle", [
        {"id": "asset_1", "type": "still", "rel_path": "photo.jpg"},
    ])
    assert "No usage video was supplied" in prompts[0]
    assert len(prompts) == 2 and "7500" in prompts[1]
    assert all(scene["type"] == "still" for cut in plan["cuts"].values() for scene in cut["scenes"])


@pytest.mark.asyncio
async def test_agent_api_real_render_and_resume_without_ai_images_or_video(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path/'test.db'}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(tmp_path/"storage"))
    monkeypatch.setenv("AUTH_ENFORCEMENT_MODE", "disabled")
    monkeypatch.setenv("LICENSE_ENFORCEMENT_MODE", "disabled")
    monkeypatch.setenv("MOCK_AI_MODE", "true")
    get_settings.cache_clear()
    from app.core.database import init_db, reset_engine
    from app.main import create_app
    from app.services import tiktok_product_video as tk
    from app.services.genai_provider import GenAIProvider
    reset_engine()
    await init_db()
    calls = []

    async def draft(self, request, listing, assets):
        return normalize_plan(raw_plan(assets[0]["id"]), assets, listing)

    async def tts(text, output_audio_path, voice_name, rate):
        calls.append(voice_name)
        assert voice_name.startswith("en-US-")
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=14.5", str(output_audio_path)], check=True)
        return True

    async def forbidden(*args, **kwargs):
        raise AssertionError("Real-product skill must not call image/video generation")

    monkeypatch.setattr(tk.TikTokProductEngine, "draft", draft)
    monkeypatch.setattr(tk, "generate_edge_tts", tts)
    monkeypatch.setattr(GenAIProvider, "generate_keyframe", forbidden)
    monkeypatch.setattr(GenAIProvider, "generate_video_clip", forbidden)
    root = tmp_path/"storage"
    root.mkdir(exist_ok=True)
    Image.new("RGB", (360, 700), "#eeeeff").save(root/"product.jpg")
    try:
        async with AsyncClient(transport=ASGITransport(app=create_app(start_worker=False)), base_url="http://test") as client:
            skills = (await client.get("/api/agent/skills")).json()
            assert any(s["name"] == "tiktok-product-video" for s in skills)
            response = await client.post("/api/agent/sessions", json={"user_prompt": "Make a TK English real product video", "skill_name": "tiktok-product-video", "reference_images": [{"rel_path": "product.jpg"}]})
            assert response.status_code == 200, response.text
            run = response.json()
            assert run["skill_mode"] == "tiktok_real_product"
            assert run["status"] == "WAITING_CONFIRM"
            assert set(run["plan_json"]["cuts"]) == {"organic", "ad"}
            assert run["task_id"] is None
            assert calls == []  # review stage never synthesizes or renders
            response = await client.post(f"/api/agent/sessions/{run['id']}/reply", json={"answers": {"tiktok_cuts": "ad"}, "sync": True})
            assert response.status_code == 200, response.text
            rendered = response.json()
            assert rendered["status"] == "COMPLETED", rendered
            delivery = rendered["qa_report_json"]["deliverables"][0]
            output = root/delivery["video_url"].removeprefix("/media/")
            assert delivery["duration_sec"] >= 6.0
            validate_video(output, delivery["duration_sec"])
            for key in ("preview_url", "cover_url", "contact_sheet_url"):
                assert (root/delivery[key].removeprefix("/media/")).exists()
            assert (root/rendered["qa_report_json"]["posting_pack_url"].removeprefix("/media/")).exists()
            again = await client.post(f"/api/agent/sessions/{run['id']}/resume", json={"sync": True})
            assert again.status_code == 200, again.text
            assert again.json()["status"] == "COMPLETED"
            assert len(calls) == 1  # completed cut is reused
            escape = await client.post("/api/agent/sessions", json={"skill_name": "tiktok-product-video", "user_prompt": "TK video", "reference_images": [{"rel_path": "../../outside.jpg"}]})
            assert escape.status_code == 400
    finally:
        reset_engine()
        get_settings.cache_clear()


def test_adaptive_duration_not_locked_to_37s_or_15s():
    from app.services.tiktok_product_video import normalize_plan

    assets = [
        {"id": "a1", "type": "still", "rel_path": "p1.jpg", "duration_sec": None},
        {"id": "a2", "type": "still", "rel_path": "p2.jpg", "duration_sec": None},
    ]
    short_organic = [
        {"asset_id": "a1", "headline": "Clean fast", "caption": "Compact handheld", "narration": "Keep your desk spotless in seconds with this compact handheld cleaner."},
        {"asset_id": "a2", "headline": "Tap the link", "caption": "Daily essential", "narration": "Tap the product link to grab yours today."},
    ]
    rich_organic = [
        {"asset_id": "a1", "headline": "Full detail kit", "caption": "All tools included", "narration": "This complete car interior detailing kit gives you every brush, nozzle, and microfiber cloth you need for a fresh cabin from seats to dashboard."},
        {"asset_id": "a2", "headline": "Deep reach", "caption": "Tight corners", "narration": "Switch attachments effortlessly to lift crumbs from cup holders, air vents, floor mats, and narrow seat gaps without scratching trim."},
        {"asset_id": "a1", "headline": "Easy storage", "caption": "Zip bag", "narration": "When you finish cleaning, everything packs neatly back into one durable storage bag for your trunk. Tap the product link now."},
    ]
    ad_scenes = [
        {"asset_id": "a1", "headline": "Quick clean", "caption": "Fast results", "narration": "Dusty car interior? This compact handheld kit clears crumbs and vents fast."},
        {"asset_id": "a2", "headline": "Shop now", "caption": "Tap link", "narration": "Packs into one bag. Tap the product link."},
    ]
    p_short = normalize_plan({"cuts": {"organic": {"scenes": short_organic}, "ad": {"scenes": ad_scenes}}}, assets, "car interior detailing kit")
    p_rich = normalize_plan({"cuts": {"organic": {"scenes": rich_organic}, "ad": {"scenes": ad_scenes}}}, assets, "car interior detailing kit")

    assert p_short["cuts"]["organic"]["duration_sec"] < 20.0
    assert p_rich["cuts"]["organic"]["duration_sec"] > p_short["cuts"]["organic"]["duration_sec"] + 8.0
    assert p_short["cuts"]["ad"]["duration_sec"] != 15.0 or p_rich["cuts"]["organic"]["duration_sec"] != 37.0


@pytest.mark.asyncio
async def test_a2a_protocol_supports_tiktok_product_video(tmp_path, monkeypatch):
    import base64
    from httpx import ASGITransport, AsyncClient
    from app.core.config import get_settings
    from app.core.database import init_db, reset_engine
    from app.main import create_app
    from app.services import tiktok_product_video as tk

    root = tmp_path / "storage"
    root.mkdir()
    img_path = tmp_path / "hero.jpg"
    Image.new("RGB", (600, 800), (20, 120, 220)).save(img_path, format="JPEG")
    img_b64 = base64.b64encode(img_path.read_bytes()).decode("ascii")

    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'a2a_tk.sqlite3'}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(root))
    monkeypatch.setenv("MOCK_AI_MODE", "true")
    monkeypatch.setenv("AUTH_ENFORCEMENT_MODE", "off")
    monkeypatch.setenv("A2A_PUBLIC_BASE_URL", "https://video.example.test")
    get_settings.cache_clear()
    reset_engine()
    await init_db()

    async def fake_tts(text, out_path, **kwargs):
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=11", str(out_path)], check=True)
        return True

    monkeypatch.setattr(tk, "generate_edge_tts", fake_tts)

    try:
        async with AsyncClient(transport=ASGITransport(app=create_app(start_worker=False)), base_url="http://test") as client:
            card = (await client.get("/.well-known/agent-card.json")).json()
            assert any(s["id"] == "tiktok_product_video" for s in card["skills"])
            schema = (await client.get("/api/a2a/tools-schema")).json()
            props = schema["tools"][0]["function"]["parameters"]["properties"]
            assert "tiktok_product_video" in props["skill_id"]["enum"]
            assert "tiktok-product-video" in props["skill_name"]["enum"]
            assert "tiktok_cuts" in props

            # 1) 全自动直出（auto_approve=True, sync=True）
            rpc_body = {
                "jsonrpc": "2.0",
                "id": "tk-auto-1",
                "method": "message/send",
                "params": {
                    "message": {
                        "role": "user",
                        "parts": [
                            {"kind": "text", "text": "Make a TK English product video for this compact blue cleaner"},
                            {
                                "kind": "data",
                                "data": {
                                    "skill_id": "tiktok_product_video",
                                    "product_name": "Blue Car Cleaner",
                                    "tiktok_cuts": "ad",
                                    "auto_approve": True,
                                    "sync": True,
                                },
                            },
                            {"kind": "file", "file": {"name": "hero.jpg", "mimeType": "image/jpeg", "bytes": img_b64}},
                        ],
                    }
                },
            }
            r1 = await client.post("/a2a", json=rpc_body)
            assert r1.status_code == 200, r1.text
            res1 = r1.json()["result"]
            assert res1["status"]["state"] == "completed", res1
            art_names = {a["name"] for a in res1["artifacts"]}
            assert {"final_video", "tiktok_deliverables", "posting_pack", "qc_contact_sheet"} <= art_names
            fv = next(a for a in res1["artifacts"] if a["name"] == "final_video")
            assert fv["parts"][0]["file"]["uri"].startswith("https://video.example.test/media/")

            # 2) 交互审稿模式（auto_approve=False -> input-required -> approve -> completed）
            rpc_body["id"] = "tk-inter-1"
            rpc_body["params"]["message"]["parts"][1]["data"]["auto_approve"] = False
            r2 = await client.post("/a2a", json=rpc_body)
            assert r2.status_code == 200
            res2 = r2.json()["result"]
            assert res2["status"]["state"] == "input-required"
            a2a_task_id = res2["id"]

            r3 = await client.post(
                "/a2a",
                json={
                    "jsonrpc": "2.0",
                    "id": "tk-inter-2",
                    "method": "message/send",
                    "params": {
                        "message": {
                            "role": "user",
                            "taskId": a2a_task_id,
                            "parts": [
                                {"kind": "data", "data": {"action": "approve", "tiktok_cuts": "ad", "sync": True}},
                            ],
                        }
                    },
                },
            )
            assert r3.status_code == 200, r3.text
            assert r3.json()["result"]["status"]["state"] == "completed"
    finally:
        reset_engine()
        get_settings.cache_clear()

