"""TDD：验证基于 yomislight/claude-video-editing 规范的「素材智能剪辑与产品脚本包装」全链路功能：
1. Skill 发现与路由：`smart-video-editing` 自动加载并命中智能剪辑意图；
2. 纯标准库 10ms RMS 声学包络分析、静音气口剔除、SRT 优先解析与重讲去重（保留最后一遍完整口播）；
3. 端到端闭环 A（带原声视频 + SRT + Logo -> 生成产品剪辑脚本与 EDL -> 自然语言改稿 -> 智能精剪渲染 -> 导出 MP4 / 粗剪 MP4 / FCPXML / Premiere XML / 剪辑单 / 0:00 章节详情 + 同步成片库）；
4. 端到端闭环 B（无口播 16:9 实拍产品视频 -> 自动识别切换 AI 产品脚本配音对齐 + 跨画幅 9:16 氛围底精剪成片）。
"""

from __future__ import annotations

import subprocess
from io import BytesIO
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image

from app.core.config import get_settings


def _create_test_video_with_speech_bursts(video_path: Path) -> None:
    """合成一段 7.0 秒带两段模拟人声脉冲（0.4-2.2s 与 4.0-6.2s）及中间 1.8s 静音气口的 MP4 原片。"""
    video_path.parent.mkdir(parents=True, exist_ok=True)
    af = (
        "volume='if(between(t,0.4,2.2)+between(t,4.0,6.2),0.35,0.0005)':eval=frame"
    )
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        "testsrc=size=720x1280:rate=30:duration=7.0",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=280:sample_rate=48000:duration=7.0",
        "-af",
        af,
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        str(video_path),
    ]
    subprocess.run(cmd, check=True, capture_output=True, text=True)


def _create_silent_landscape_product_video(video_path: Path) -> None:
    """合成一段 5.5 秒无音轨 16:9 横屏实拍模拟视频，测试跨画幅转 9:16 竖屏 + AI 脚本配音对齐。"""
    video_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=1280x720:rate=30:duration=5.5",
        "-an",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-pix_fmt",
        "yuv420p",
        str(video_path),
    ]
    subprocess.run(cmd, check=True, capture_output=True, text=True)


def _make_png_bytes(rgb=(94, 234, 212)) -> bytes:
    buf = BytesIO()
    Image.new("RGBA", (160, 160), (*rgb, 255)).save(buf, format="PNG")
    return buf.getvalue()


def test_smart_video_editing_skill_discovery_and_routing():
    from app.services.skill_loader import SkillRegistry

    reg = SkillRegistry()
    sk = reg.get_skill("smart-video-editing")
    assert sk is not None
    assert sk.mode == "smart_edit"
    assert "video_edit_rules.md" in sk.reference_files

    ref_doc = reg.read_reference("smart-video-editing", "video_edit_rules.md")
    assert "claude_cyber" in ref_doc
    assert "0:00" in ref_doc

    routed = reg.route_skill("请把这段导入视频按剪辑规范做粗剪去气口和智能剪辑", has_product=True)
    assert routed.name == "smart-video-editing"


def test_acoustic_envelope_and_srt_dedup_rules(tmp_path: Path):
    from app.services.smart_video_edit_service import (
        _build_deterministic_edl,
        analyze_audio_envelope_stdlib,
        parse_srt_cues,
    )

    vid = tmp_path / "raw_talking.mp4"
    _create_test_video_with_speech_bursts(vid)

    env = analyze_audio_envelope_stdlib(vid, tmp_path / "work")
    assert env["has_audio"] is True
    assert env["has_speech"] is True
    assert len(env["speech_windows"]) == 2
    assert env["dead_air_saved_sec"] >= 1.4

    # 验证 SRT 解析 + 重讲去重（同一句前 6 字重复只保留最后一条完整口播）+ 语气词清洗
    srt_file = tmp_path / "sample.srt"
    srt_file.write_text(
        "1\n00:00:00,400 --> 00:00:01,500\n嗯，这款电动指甲刀真的卡住了重来\n\n"
        "2\n00:00:00,500 --> 00:00:02,200\n这款电动指甲刀真的超轻音不伤手！\n\n"
        "3\n00:00:04,000 --> 00:00:06,200\n啊，磁吸碎屑仓一倒就干净，闭眼入！\n",
        encoding="utf-8",
    )
    cues = parse_srt_cues(srt_file)
    assert len(cues) == 3

    segs = _build_deterministic_edl(
        source_videos=[{"index": 0, "duration_sec": 7.0, "speech_windows": env["speech_windows"]}],
        srt_cues=cues,
        product_name="极简磁吸电动指甲刀",
        product_description="45dB轻音不吵娃，安全盲剪不伤肉，磁吸碎屑仓",
        audio_mode_resolved="keep_original",
        target_duration_sec=20,
    )
    assert len(segs) == 2
    assert "超轻音不伤手" in segs[0]["spoken_script"]
    assert "卡住了重来" not in segs[0]["spoken_script"]
    # 验证同源跳剪自动交替 100% normal 与 114% punch_in
    assert {segs[0]["zoom_mode"], segs[1]["zoom_mode"]} == {"normal", "punch_in"}


@pytest.mark.asyncio
async def test_smart_edit_e2e_keep_original_with_feedback_and_all_deliverables(tmp_path: Path, monkeypatch):
    db_file = tmp_path / "smart_edit_e2e.sqlite3"
    storage_dir = tmp_path / "storage"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("MOCK_AI_MODE", "true")
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")

    from app.core.database import init_db, reset_engine
    from app.main import create_app

    get_settings.cache_clear()
    reset_engine()
    await init_db()

    raw_vid = tmp_path / "talking_demo.mp4"
    _create_test_video_with_speech_bursts(raw_vid)
    srt_bytes = (
        "1\n00:00:00,450 --> 00:00:02,150\n半夜给宝宝剪指甲再也不怕吵醒他\n\n"
        "2\n00:00:04,050 --> 00:00:06,150\n隐藏式弧形刀头盲剪也绝不夹肉\n"
    ).encode("utf-8")
    logo_bytes = _make_png_bytes()

    app = create_app(start_worker=False)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # 1. 上传原视频、SRT 与品牌 Logo
        r_vid = await client.post(
            "/api/smart-edit/uploads",
            data={"media_kind": "video"},
            files=[("files", ("talking_demo.mp4", raw_vid.read_bytes(), "video/mp4"))],
        )
        assert r_vid.status_code == 200, r_vid.text
        vid_item = r_vid.json()[0]
        assert vid_item["duration_sec"] >= 6.8
        assert vid_item["has_audio"] is True

        r_srt = await client.post(
            "/api/smart-edit/uploads",
            data={"media_kind": "srt"},
            files=[("files", ("talking_demo.srt", srt_bytes, "text/plain"))],
        )
        assert r_srt.status_code == 200
        srt_item = r_srt.json()[0]

        r_logo = await client.post(
            "/api/smart-edit/uploads",
            data={"media_kind": "logo"},
            files=[("files", ("brand_logo.png", logo_bytes, "image/png"))],
        )
        assert r_logo.status_code == 200
        logo_item = r_logo.json()[0]

        # 2. 创建任务并先生成智能剪辑脚本（auto_render=False）
        r_create = await client.post(
            "/api/smart-edit/jobs",
            json={
                "product_name": "破晓之光电动指甲刀",
                "product_description": "45dB轻音不吵娃，隐藏式安全刀头盲剪不伤肉，磁吸碎屑仓一倒即净",
                "brand_name": "破晓之光",
                "platform": "douyin",
                "aspect_ratio": "9:16",
                "resolution": "720p",
                "audio_mode": "auto",
                "visual_theme": "claude_cyber",
                "bgm_mode": "none",
                "enable_sfx": False,
                "source_video_rel_paths": [vid_item["rel_path"]],
                "srt_rel_path": srt_item["rel_path"],
                "logo_rel_path": logo_item["rel_path"],
                "auto_render": False,
                "sync": True,
            },
        )
        assert r_create.status_code == 200, r_create.text
        job = r_create.json()
        job_id = job["id"]
        assert job["status"] == "SCRIPT_READY"
        assert job["script_plan_json"]["audio_mode_resolved"] == "keep_original"
        assert len(job["script_plan_json"]["edl_segments"]) == 2
        assert job["script_plan_json"]["chapters"][0]["timecode"] == "0:00"

        # 3. 发送自然语言改稿意见
        r_fb = await client.post(
            f"/api/smart-edit/jobs/{job_id}/feedback",
            json={"feedback": "第1段卖点卡改成45dB超轻音"},
        )
        assert r_fb.status_code == 200
        assert r_fb.json()["script_plan_json"]["edl_segments"][0]["broll_card_title"] == "45dB超轻音"

        # 4. 执行智能精剪渲染并导出全套工程文件
        r_render = await client.post(
            f"/api/smart-edit/jobs/{job_id}/render",
            json={"compose_engine": "ffmpeg", "sync": True},
        )
        assert r_render.status_code == 200, r_render.text
        done = r_render.json()
        assert done["status"] == "COMPLETED"
        assert done["output_video_url"]
        assert done["rough_cut_url"]
        assert done["task_id"] is not None
        assert done["qc_report_json"]["stream_info"]["has_video"] is True
        assert done["qc_report_json"]["stream_info"]["has_audio"] is True

        # 核验精剪后总时长已剔除中间 1.8s 静音气口（原片 7.0s -> 精剪约 3.8s）
        assert 2.5 <= float(done["output_duration_sec"]) <= 5.2

        # 5. 验证全套 claude-video-editing 工程文件下载
        for kind, expected_marker in [
            ("final_mp4", None),
            ("rough_mp4", None),
            ("fcpxml", "<fcpxml version=\"1.10\">"),
            ("premiere", "<xmeml version=\"4\">"),
            ("cut_sheet", "# 剪辑单"),
            ("publish_info", "0:00 "),
        ]:
            dl = await client.get(f"/api/smart-edit/jobs/{job_id}/download/{kind}")
            assert dl.status_code == 200
            assert len(dl.content) > 64
            if expected_marker:
                assert expected_marker in dl.text

        # 6. 验证已自动归档进 /api/tasks?source_workbench=smart_edit 供成片库与总览看板展示
        r_tasks = await client.get("/api/tasks?source_workbench=smart_edit")
        assert r_tasks.status_code == 200
        smart_tasks = r_tasks.json()
        assert len(smart_tasks) == 1
        assert smart_tasks[0]["id"] == done["task_id"]
        assert smart_tasks[0]["status"] == "COMPLETED"


@pytest.mark.asyncio
async def test_smart_edit_e2e_silent_footage_ai_voiceover_mode(tmp_path: Path, monkeypatch):
    db_file = tmp_path / "smart_edit_vo.sqlite3"
    storage_dir = tmp_path / "storage_vo"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(storage_dir))
    monkeypatch.setenv("MOCK_AI_MODE", "true")
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")

    from app.core.database import init_db, reset_engine
    from app.main import create_app

    get_settings.cache_clear()
    reset_engine()
    await init_db()

    silent_vid = tmp_path / "product_broll_16x9.mp4"
    _create_silent_landscape_product_video(silent_vid)

    app = create_app(start_worker=False)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r_vid = await client.post(
            "/api/smart-edit/uploads",
            data={"media_kind": "video"},
            files=[("files", ("product_broll_16x9.mp4", silent_vid.read_bytes(), "video/mp4"))],
        )
        assert r_vid.status_code == 200
        vid_item = r_vid.json()[0]
        assert vid_item["has_audio"] is False

        r_run = await client.post(
            "/api/smart-edit/jobs",
            json={
                "product_name": "无线便携挂烫机",
                "product_description": "30秒极速出大蒸汽，钛金面板一熨即平，出差折叠塞包里",
                "aspect_ratio": "9:16",
                "resolution": "720p",
                "audio_mode": "auto",
                "visual_theme": "douyin_punchy",
                "bgm_mode": "none",
                "enable_sfx": False,
                "source_video_rel_paths": [vid_item["rel_path"]],
                "auto_render": True,
                "sync": True,
            },
        )
        assert r_run.status_code == 200, r_run.text
        done = r_run.json()
        assert done["status"] == "COMPLETED"
        assert done["script_plan_json"]["audio_mode_resolved"] == "ai_voiceover"
        assert done["qc_report_json"]["stream_info"]["width"] == 720
        assert done["qc_report_json"]["stream_info"]["height"] == 1280
        assert done["qc_report_json"]["stream_info"]["has_audio"] is True
