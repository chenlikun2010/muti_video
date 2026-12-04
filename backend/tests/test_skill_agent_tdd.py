import io
import json
import math
import subprocess
import wave
from pathlib import Path
from PIL import Image
import pytest
from httpx import ASGITransport, AsyncClient


def _make_jpeg(color=(120, 160, 220)) -> bytes:
    img = Image.new("RGB", (600, 800), color)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def _make_tone_wav(path: Path, duration_sec: float, freq_hz: float) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    sr = 24000
    n = int(sr * duration_sec)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        frames = bytearray()
        for i in range(n):
            v = int(6000 * math.sin(2 * math.pi * freq_hz * (i / sr)))
            frames.extend(v.to_bytes(2, "little", signed=True))
        wf.writeframes(bytes(frames))


def _make_color_clip(path: Path, duration_sec: float, color: str = "navy") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-v", "error", "-y",
        "-f", "lavfi", "-i", f"color=c={color}:s=360x640:r=25:d={duration_sec}",
        "-f", "lavfi", "-i", f"anullsrc=r=44100:cl=stereo:d={duration_sec}",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-shortest",
        str(path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    assert res.returncode == 0, res.stderr


# ==============================================================================
# 1. Skill 发现、Frontmatter 解析与按需加载（Progressive Disclosure）
# ==============================================================================
def test_skill_discovery_and_progressive_loading():
    from app.services.skill_loader import SkillRegistry

    registry = SkillRegistry()
    skills = registry.list_skills()
    names = {s.name for s in skills}
    assert "ecommerce-short-drama" in names
    assert "ecommerce-product-showcase" in names

    drama_skill = registry.get_skill("ecommerce-short-drama")
    assert drama_skill is not None
    assert drama_skill.mode == "drama_story"
    assert len(drama_skill.instructions) > 200
    assert "consistency-guide.md" in drama_skill.reference_files
    assert "audio-mixing.md" in drama_skill.reference_files
    ref_text = registry.read_reference("ecommerce-short-drama", "consistency-guide.md")
    assert "Image 1" in ref_text or "定妆照" in ref_text


# ==============================================================================
# 2. Skill 自动路由：剧情故事 vs 普通电商卖点混剪
# ==============================================================================
def test_skill_router_selects_matching_skill():
    from app.services.skill_loader import SkillRegistry

    registry = SkillRegistry()
    drama_match = registry.route_skill(
        "帮我用宠物速干毛巾拍一个雨夜捡猫的带货短剧，婆婆和小姐姐声音必须不一样，结尾引导点击小黄车",
        has_product=True,
    )
    assert drama_match.name == "ecommerce-short-drama"

    pure_story_match = registry.route_skill(
        "一个下雨的夜，小姐姐捡了只流浪猫回家，婆婆不同意，做成30秒连续剧，两人声音必须不一样",
        has_product=False,
    )
    assert pure_story_match.name == "short-drama-video"

    showcase_match = registry.route_skill("帮这款不锈钢保温杯做一条12秒抖音省钱带货主图展示视频，突出保温卖点")
    assert showcase_match.name == "ecommerce-product-showcase"


# ==============================================================================
# 3. 人物/场景/声音/时长一致性审计与自动修复（根治原参考 Skill 人物漂移痛点）
# ==============================================================================
def test_consistency_validator_fixes_drift_and_voice_collision():
    from app.services.consistency_validator import validate_and_repair_drama_blueprint

    # 故意构造有严重一致性缺陷的剧本：
    # - 角色 1 苏念 & 角色 2 陈秀兰撞了同一个 voice_id
    # - 镜头 1 写了双人对话，但 character_names 漏了陈秀兰（原参考脚本痛点！）
    # - 镜头 2 是纯文生模式(missing location / missing character binding)
    # - 镜头 3 写了一句超长 45 字台词但 duration_sec 只有 4 秒（必然截断！）
    flawed_blueprint = {
        "characters": [
            {"name": "苏念", "role_type": "protagonist", "gender": "female", "age_range": "26岁", "appearance_prompt": "young woman in beige knit cardigan", "voice_id": "Kore"},
            {"name": "陈秀兰", "role_type": "partner", "gender": "female", "age_range": "65岁", "appearance_prompt": "elderly woman with silver hair in navy jacket", "voice_id": "Kore"},
        ],
        "locations": [
            {"name": "老式温馨客厅", "location_prompt": "Warm Chinese apartment living room at rainy night"},
        ],
        "shots": [
            {
                "shot_index": 1,
                "act_number": 1,
                "render_mode": "ai_video",
                "duration_sec": 5,
                "scene_summary": "苏念抱猫进门，陈秀兰在客厅皱眉反对",
                "character_names": ["苏念"],  # 漏了陈秀兰！
                "location_name": "",          # 漏了固定场景！
                "include_product": False,
                "bgm_mood": "tense_comedy",
                "first_frame_prompt": "Su Nian holds a wet kitten while Chen Xiulan frowns in the living room.",
                "last_frame_prompt": "Chen Xiulan points at the door firmly.",
                "dialogues": [
                    {"speaker": "陈秀兰", "text": "你怎么抱个猫回来？家里不许养猫！", "emotion_tag": "严厉"}
                ],
            },
            {
                "shot_index": 2,
                "act_number": 2,
                "render_mode": "ai_video",
                "duration_sec": 3,  # 台词超长但时长只有 3 秒！
                "scene_summary": "苏念恳求留宿一晚",
                "character_names": ["苏念"],
                "location_name": "老式温馨客厅",
                "include_product": False,
                "bgm_mood": "warm_daily",
                "first_frame_prompt": "Su Nian pleads gently holding the kitten.",
                "last_frame_prompt": "Su Nian smiles hopefully.",
                "dialogues": [
                    {"speaker": "苏念", "text": "妈，外面雨太大了，我就留它住一宿，明天一早我就带去单位找领养，绝对不弄脏家里！", "emotion_tag": "恳求"}
                ],
            },
        ],
    }

    repaired, audit = validate_and_repair_drama_blueprint(flawed_blueprint, tts_engine="gemini_tts")
    # 1) 撞音色被自动修复为不同声线
    v1 = repaired["characters"][0]["voice_id"]
    v2 = repaired["characters"][1]["voice_id"]
    assert v1 != v2
    # 2) 镜头 1 漏绑的陈秀兰与固定场景被自动补齐
    assert set(repaired["shots"][0]["character_names"]) == {"苏念", "陈秀兰"}
    assert repaired["shots"][0]["location_name"] == "老式温馨客厅"
    # 3) 镜头 2 超长台词时长被自动拉长防止截断
    assert repaired["shots"][1]["duration_sec"] >= 7
    # 4) 审计报告记录了全部自动修复项
    assert audit["auto_fixed_count"] >= 3
    assert audit["passed"] is True


# ==============================================================================
# 4 & 5. Skill 独立脚本 align_and_mux.py 与 check_mix.py（正向零漂移 + 负向检错）
# ==============================================================================
def test_skill_align_and_mux_and_check_mix_scripts(tmp_path: Path):
    skill_scripts = Path("/Users/kanechen/dev/muti_video/.agents/skills/ecommerce-short-drama/scripts")
    align_script = skill_scripts / "align_and_mux.py"
    check_script = skill_scripts / "check_mix.py"
    assert align_script.exists() and check_script.exists()

    c1 = tmp_path / "c1.mp4"
    c2 = tmp_path / "c2.mp4"
    a1 = tmp_path / "s1.wav"
    a2 = tmp_path / "s2.wav"
    bgm = tmp_path / "bgm.wav"
    _make_color_clip(c1, 4.0, "navy")
    _make_color_clip(c2, 4.0, "teal")
    _make_tone_wav(a1, 2.0, 320.0)
    _make_tone_wav(a2, 2.2, 180.0)
    _make_tone_wav(bgm, 10.0, 110.0)

    out_mp4 = tmp_path / "final_episode.mp4"
    manifest_ok = tmp_path / "manifest_ok.json"
    manifest_ok.write_text(
        json.dumps(
            {
                "output": str(out_mp4),
                "tmp": str(tmp_path / "mux_tmp"),
                "width": 360,
                "height": 640,
                "fps": 25,
                "clips": [
                    {"file": str(c1), "lines": [{"audio": str(a1), "offset": 0.4, "gain": -1.0, "normalize": True}]},
                    {"file": str(c2), "lines": [{"audio": str(a2), "offset": 0.4, "gain": -1.0, "normalize": True}]},
                ],
                "music": {"file": str(bgm), "gain": -22, "fade_out": 1.5},
                "final_lufs": -16,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    r_mux = subprocess.run(["python3", str(align_script), str(manifest_ok)], capture_output=True, text=True)
    assert r_mux.returncode == 0, r_mux.stderr
    assert out_mp4.exists() and out_mp4.stat().st_size > 5000

    r_chk = subprocess.run(
        ["python3", str(check_script), str(manifest_ok), str(out_mp4), "--json"],
        capture_output=True,
        text=True,
    )
    assert r_chk.returncode == 0, r_chk.stderr
    report = json.loads(r_chk.stdout)
    assert report["ok"] is True
    assert report["av_drift_sec"] < 0.15
    assert len(report["lines"]) == 2
    assert all(line["peak_db"] > -35 for line in report["lines"])

    # 负向校验：故意制造两句台词重叠 + 超出结尾，断言 check_mix.py 精准报错
    manifest_bad = tmp_path / "manifest_bad.json"
    manifest_bad.write_text(
        json.dumps(
            {
                "output": str(out_mp4),
                "clips": [
                    {
                        "file": str(c1),
                        "lines": [
                            {"audio": str(a1), "offset": 0.5},
                            {"audio": str(a2), "offset": 1.0},  # 与 a1 重叠！
                        ],
                    },
                    {"file": str(c2), "lines": [{"audio": str(a2), "offset": 3.5}]},  # 超出 8s 结尾！
                ],
            }
        ),
        encoding="utf-8",
    )
    r_bad = subprocess.run(
        ["python3", str(check_script), str(manifest_bad), str(out_mp4), "--json"],
        capture_output=True,
        text=True,
    )
    bad_report = json.loads(r_bad.stdout)
    assert bad_report["ok"] is False
    assert any(line["overlaps"] for line in bad_report["lines"])
    assert any(line["overrun_sec"] > 0 for line in bad_report["lines"])


# ==============================================================================
# 6. Skill-Driven Video Agent 端到端全链路（API -> MySQL -> 质检报告）
# ==============================================================================
@pytest.mark.asyncio
async def test_skill_agent_end_to_end_run_and_qa_report(tmp_path: Path, monkeypatch):
    db_file = tmp_path / "test_agent.sqlite3"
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
    from app.services.seed_templates import seed_default_templates
    from app.services.worker import MySQLTaskWorker

    get_settings.cache_clear()
    reset_engine()
    await init_db()
    async with get_session_factory()() as db:
        await seed_default_templates(db)
        await seed_builtin_bgm_tracks(db)

    app = create_app(start_worker=False)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 1. 查询系统发现的 Skills
        sk_resp = await client.get("/api/agent/skills")
        assert sk_resp.status_code == 200
        skills = sk_resp.json()
        assert any(s["name"] == "ecommerce-short-drama" for s in skills)

        # 2. 创建商品并上传参考图
        prod = (
            await client.post(
                "/api/products",
                json={"sku": "CAT-001", "name": "宠物烘干擦毛巾套装", "category": "宠物用品", "description": "超强吸水、速干柔软"},
            )
        ).json()
        up = await client.post(
            f"/api/products/{prod['id']}/assets",
            files=[("files", ("towel.jpg", _make_jpeg((180, 210, 230)), "image/jpeg"))],
            data={"roles": "main"},
        )
        assert up.status_code == 200

        # 3. 发起 Skill Agent 视频创作（自动匹配 ecommerce-short-drama Skill，跳过人工卡点便于端到端自动化验证）
        run_resp = await client.post(
            "/api/agent/runs",
            json={
                "user_prompt": "一个下雨的夜，小姐姐苏念捡了只流浪猫回家，婆婆陈秀兰不同意，用宠物速干毛巾给小猫擦干最后留宿一宿，做成短剧，婆婆和小姐姐声音必须不一样！",
                "product_id": prod["id"],
                "skill_name": "auto",
                "auto_execute": True,
                "require_casting_review": False,
                "require_frame_review": False,
            },
        )
        assert run_resp.status_code == 200
        run_data = run_resp.json()
        assert run_data["selected_skill"] == "ecommerce-short-drama"
        assert run_data["task_id"] is not None
        assert run_data["consistency_audit_json"]["passed"] is True
        run_id = run_data["id"]
        task_id = run_data["task_id"]

        # 4. Worker 推进任务至成片
        worker = MySQLTaskWorker()
        async with get_session_factory()() as db:
            claimed = await worker.claim_next_task(db, "agent-w1")
            assert claimed == task_id
        async with get_session_factory()() as db:
            await execute_task_step(db, task_id)

        # 5. Agent 自动运行交付前 QA 质检（check_mix + 人物一致核验）
        qa_resp = await client.post(f"/api/agent/runs/{run_id}/verify")
        assert qa_resp.status_code == 200
        qa_data = qa_resp.json()
        assert qa_data["status"] == "COMPLETED"
        assert qa_data["qa_report_json"]["ok"] is True
        assert qa_data["qa_report_json"]["av_drift_sec"] < 0.15
        assert qa_data["qa_report_json"]["distinct_voice_count"] >= 2
