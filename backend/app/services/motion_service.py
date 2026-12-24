from __future__ import annotations

import asyncio
import copy
import html
import json
import math
import shutil
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import ROOT_DIR
from app.models.entities import AgentRun
from app.services.genai_provider import GenAIProvider, _extract_json_payload
from app.services.storage import get_storage


RUNTIME = ROOT_DIR / "tools/huashu-motion/node_modules/huashu-motion"


def questions(render: bool = False) -> list[dict]:
    choices = {"confirm": ("确认脚本并生成视频", [("render", "开始渲染")])} if render else {
        "purpose": ("视频用途", [("launch", "产品发布片"), ("explainer", "动画讲解"), ("narration", "旁白口播包装（无真人出镜）")]),
        "aspect": ("画面比例", [("16:9", "横屏 16:9"), ("9:16", "竖屏 9:16")]),
        "duration": ("目标时长", [("15", "15 秒"), ("30", "30 秒"), ("60", "60 秒")]),
        "voice": ("声音", [("yes", "中文旁白"), ("no", "纯动效，无旁白")]),
        "style": ("视觉风格", [("dark", "深色科技"), ("light", "明亮简约")]),
    }
    return [{"id": key, "question": title, "options": [{"value": value, "label": label, "recommended": index == 0} for index, (value, label) in enumerate(options)]} for key, (title, options) in choices.items()]


def normalize_script(raw: dict, duration: int) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("动效脚本必须是 JSON 对象")
    scenes = raw.get("scenes")
    if not isinstance(scenes, list) or not 2 <= len(scenes) <= 10:
        raise ValueError("动效脚本需要 2 至 10 个镜头，请重新生成脚本")
    cleaned = []
    for scene in scenes:
        if not isinstance(scene, dict) or not str(scene.get("title") or "").strip():
            raise ValueError("动效镜头缺少标题")
        cleaned.append({"title": str(scene["title"])[:36], "body": str(scene.get("body") or "")[:100],
                        "narration": str(scene.get("narration") or "")[:240],
                        "layout": scene.get("layout") if scene.get("layout") in ("title", "steps", "cards") else "title"})
    return {"title": str(raw.get("title") or "动效视频")[:80], "scenes": cleaned, "duration": duration}


def build_html(script: dict, config: dict, images: list[str]) -> str:
    width, height = (1080, 1920) if config["aspect"] == "9:16" else (1920, 1080)
    paper, ink, accent = ("#0b1120", "#f8fafc", "#38bdf8") if config["style"] == "dark" else ("#f5f1e8", "#172033", "#2563eb")
    sections, animation = [], []
    cursor = 0.0
    for index, scene in enumerate(script["scenes"]):
        duration = float(scene.get("duration") or script["duration"] / len(script["scenes"]))
        image_tag = f'<img src="{html.escape(images[index % len(images)], quote=True)}">' if images else '<div class="orb"></div>'
        body = html.escape(scene["body"])
        if scene["layout"] in ("steps", "cards"):
            body = "".join(f'<div class="card"><b>{part_index + 1:02}</b>{html.escape(part.strip())}</div>' for part_index, part in enumerate(scene["body"].split("；")[:3]) if part.strip())
        sections.append(f'<section id="s{index}"><div class="copy"><small>{index + 1:02} / {len(script["scenes"]):02}</small><h1>{html.escape(scene["title"])}</h1><div class="body">{body}</div></div><div class="visual">{image_tag}</div><div class="subtitle">{html.escape(scene["narration"]) if config["voice"] == "yes" else ""}</div></section>')
        animation.append(f"tl.addLabel('scene:{index}',{cursor}).set('#s{index}',{{visibility:'visible'}},{cursor}).fromTo('#s{index} .copy',{{y:55,opacity:0}},{{y:0,opacity:1,duration:.7}},{cursor}).fromTo('#s{index} .visual',{{scale:.88,opacity:0}},{{scale:1,opacity:1,duration:1}},{cursor}).to('#s{index} .visual',{{y:-20,duration:{max(.2, duration-.8)},ease:'sine.inOut'}},{cursor+.8}).set('#s{index}',{{visibility:'hidden'}},{cursor+duration});")
        cursor += duration
    return f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><script src="vendor/gsap.min.js"></script><style>
    @font-face{{font-family:Motion;src:url('assets/fonts/NotoSansSC-500.woff')}}
    *{{box-sizing:border-box}}body{{margin:0}}#film{{width:{width}px;height:{height}px;background:{paper};color:{ink};font-family:Motion,sans-serif;overflow:hidden;position:relative}}
    section{{position:absolute;inset:0;padding:8%;visibility:hidden;display:flex;align-items:center;gap:5%}}.copy{{width:55%;z-index:1}}small{{color:{accent};font-size:26px;letter-spacing:6px}}h1{{font-size:88px;line-height:1.2;overflow-wrap:anywhere}}.body{{font-size:34px;line-height:1.7}}.visual{{width:40%;display:flex;justify-content:center}}img{{width:100%;max-height:650px;object-fit:contain;border-radius:24px}}.orb{{width:400px;height:400px;border:45px solid {accent};border-radius:45%;box-shadow:0 0 90px {accent}55}}.card{{border-top:2px solid {accent};padding:16px 0}}.card b{{color:{accent};margin-right:24px}}.subtitle{{position:absolute;bottom:6%;left:8%;right:8%;font-size:28px;line-height:1.6;text-align:center}}
    {"section{flex-direction:column;justify-content:center}.copy{width:100%}h1{font-size:76px}.visual{width:65%;margin-top:60px}.body{font-size:38px}.subtitle{font-size:30px}" if height > width else ""}
    </style></head><body><div id="film" data-composition-id="film" data-width="{width}" data-height="{height}" data-duration="{cursor}">{''.join(sections)}</div><script>const tl=gsap.timeline({{paused:true}});{''.join(animation)}window.__timelines['film']=tl;</script></body></html>'''


async def command(*args: str) -> str:
    process = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, start_new_session=True)
    try:
        output, _ = await asyncio.wait_for(process.communicate(), 900)
    except (asyncio.CancelledError, TimeoutError):
        import os
        import signal
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        await process.wait()
        raise
    if process.returncode:
        raise RuntimeError(output.decode(errors="replace")[-1600:])
    return output.decode(errors="replace")


class MotionEngine:
    async def start(self, db: AsyncSession, prompt: str, product_id: int | None, context: dict) -> AgentRun:
        run = AgentRun(user_prompt=prompt, selected_skill="huashu-motion", skill_mode="motion_graphics", product_id=product_id,
                       status="WAITING_CONFIRM", current_stage="motion_config", plan_json={"brand_context": context},
                       messages_json=[{"id": "motion_start", "role": "assistant", "content": "已选择动效视频。请确认用途、画幅、时长与声音。支持图片素材和旁白动画，真人视频精剪请使用素材智能剪辑。"}],
                       pending_questions_json=questions(), steps_trace_json=[], consistency_audit_json={}, qa_report_json={})
        db.add(run)
        await db.commit()
        await db.refresh(run)
        return run

    async def reply(self, db: AsyncSession, run: AgentRun, message: str, answers: dict, refs: list, sync: bool) -> AgentRun:
        if run.status in ("RUNNING", "RENDERING", "CANCELLED"):
            raise ValueError("当前任务正在执行或已结束，请等待执行完成或新建会话")
        plan = copy.deepcopy(run.plan_json or {})
        brand_context = plan.setdefault("brand_context", {})
        config = plan.get("config", {})
        allowed = {question["id"]: {option["value"] for option in question["options"]} for question in questions()}
        for key, value in answers.items():
            if key in allowed:
                if value not in allowed[key]:
                    raise ValueError("无效的动效视频配置")
                config[key] = value
        for key in allowed:
            config.setdefault(key, questions()[list(allowed).index(key)]["options"][0]["value"])
        plan["config"] = config
        if refs:
            brand_context["reference_images"] = (brand_context.get("reference_images", []) + refs)[:8]
        if message:
            plan["revision"] = (str(plan.get("revision", "")) + "\n" + message)[-8000:]
        render = answers.get("confirm") == "render" and run.current_stage == "motion_review" and not message and not refs and not any(key in allowed for key in answers)
        run.plan_json = plan
        run.messages_json = list(run.messages_json or []) + [{"id": f"user_{len(run.messages_json or [])}", "role": "user", "content": message or ("确认脚本并渲染" if render else "确认视频配置")}]
        run.status = "RENDERING" if render else "RUNNING"
        run.current_stage = "motion_render" if render else "motion_script"
        run.pending_questions_json = []
        await db.commit()
        if sync:
            await self.work(run.id, render)
            await db.refresh(run)
        else:
            await db.refresh(run)
            from app.services.short_drama_skill_engine import _register_bg_task
            _register_bg_task(run.id, self.work(run.id, render))
        return run

    async def work(self, run_id: int, render: bool) -> None:
        from app.core.database import get_session_factory
        async with get_session_factory()() as db:
            run = await db.scalar(select(AgentRun).where(AgentRun.id == run_id))
            if not run:
                return
            try:
                plan = copy.deepcopy(run.plan_json)
                if render:
                    report = await self.render(run, plan)
                    run.qa_report_json = report
                    run.status, run.current_stage = "COMPLETED", "motion_completed"
                    content = "动效视频已渲染，画幅与时长检查通过。可播放或下载 MP4，也可发送修改意见生成新版脚本。"
                    artifacts = [{"type": "motion_delivery", "title": "动效视频成片", "data": {"video_url": report["video_url"], "qa_report": report}}]
                else:
                    config = plan["config"]
                    prompt = f'''为动效视频编写中文脚本，严格输出JSON对象：{{"title":"标题","scenes":[{{"title":"不超过18字","body":"不超过70字，用；分隔步骤","narration":"旁白","layout":"title或steps或cards"}}]}}。
                    2至8镜，目标{config['duration']}秒，用途{config['purpose']}，旁白总字数不超过{int(config['duration'])*3}。
                    只使用资料中的事实，不编造数据。用户需求：{run.user_prompt}。资料：{json.dumps(plan['brand_context'], ensure_ascii=False)}。
                    现有脚本：{json.dumps(plan.get('script', {}), ensure_ascii=False)}。累计修改：{plan.get('revision', '')}'''
                    raw, _ = await GenAIProvider().generate_multimodal_text(prompt)
                    script = normalize_script(_extract_json_payload(raw), int(config["duration"]))
                    plan["script"] = script
                    plan["title"] = script["title"]
                    run.plan_json = plan
                    run.status, run.current_stage = "WAITING_CONFIRM", "motion_review"
                    run.pending_questions_json = questions(True)
                    content = f"{script['title']} · {config['duration']} 秒\n\n" + "\n\n".join(f"{index+1}. {scene['title']}\n{scene['body']}\n旁白：{scene['narration']}" for index, scene in enumerate(script["scenes"])) + "\n\n可直接发送修改意见，或确认脚本开始生成。"
                    artifacts = []
                run.messages_json = list(run.messages_json) + [{"id": f"motion_{len(run.messages_json)}", "role": "assistant", "content": content, "artifacts": artifacts}]
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                run.status, run.current_stage = "FAILED", "motion_failed"
                run.messages_json = list(run.messages_json) + [{"id": f"error_{len(run.messages_json)}", "role": "assistant", "content": f"动效制作失败：{str(exc)[:1000]}。可以发送修改意见重新生成脚本。"}]
            await db.commit()

    async def render(self, run: AgentRun, plan: dict) -> dict:
        from app.services.drama_audio_service import synthesize_character_line
        cli = RUNTIME / "cli/om.js"
        if not cli.exists():
            raise RuntimeError("动效渲染依赖尚未安装，请管理员运行 tools/huashu-motion 下的 npm ci")
        storage = get_storage()
        version = len(run.messages_json)
        output, relative = storage.allocate_path("motion", str(run.id), f"v{version}.mp4")
        project = output.parent / f"project_{version}"
        await command("node", str(cli), "new", str(project))
        font_dir = project / "assets/fonts"
        font_dir.mkdir(parents=True, exist_ok=True)
        font = RUNTIME / "fonts/NotoSansSC-500.woff"
        if not font.exists():
            raise RuntimeError("动效引擎缺少中文字体，请检查 huashu-motion 安装")
        shutil.copy2(font, font_dir / font.name)
        images = []
        root = storage.root_dir.resolve()
        for index, reference in enumerate(plan["brand_context"].get("reference_images", [])[:8]):
            source = storage.resolve_local_path(reference.get("rel_path", "")).resolve()
            if source.is_relative_to(root) and source.is_file() and source.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp"):
                target = project / "assets" / f"reference_{index}{source.suffix}"
                shutil.copy2(source, target)
                images.append(target.relative_to(project).as_posix())
        script = copy.deepcopy(plan["script"])
        config = plan["config"]
        audio_inputs, filters = [], []
        total = 0.0
        for index, scene in enumerate(script["scenes"]):
            duration = script["duration"] / len(script["scenes"])
            if config["voice"] == "yes" and not scene["narration"]:
                duration = 2.0
            if config["voice"] == "yes" and scene["narration"]:
                audio = project / f"voice_{index}.wav"
                actual, _, _ = await synthesize_character_line(scene["narration"], "edge_tts", "zh-CN-XiaoxiaoNeural", "清晰自然", "neutral", audio)
                # Follow the spoken line instead of padding every scene to an equal slot.
                # Quantize to render frames; leave only a short breath between lines.
                duration = math.ceil((actual + .25) * 30) / 30
                audio_index = len(audio_inputs) // 2 + 1
                audio_inputs.extend(["-i", str(audio)])
                filters.append(f"[{audio_index}:a]adelay={round(total*1000)}:all=1[a{audio_index}]")
            scene["duration"] = duration
            total += duration
        # A continuous music bed also covers scene boundaries and pure-motion videos.
        # Generate locally so music never depends on a paid provider being available.
        from app.services.drama_audio_service import MOOD_BGM_PRESETS
        music = project / "music.wav"
        expr = MOOD_BGM_PRESETS["warm_daily"]["ffmpeg_expr"]
        await command("ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                      f"aevalsrc='{expr}':s=48000:d={total}", "-af",
                      f"lowpass=f=1800,afade=t=in:d=0.4,afade=t=out:st={max(0, total-.6)}:d=0.6",
                      str(music))
        music_index = len(audio_inputs) // 2 + 1
        audio_inputs.extend(["-i", str(music)])
        voice_labels = "".join(f"[a{index+1}]" for index in range(len(filters)))
        voice_count = len(filters)
        filters.append(f"[{music_index}:a]volume=0.22[music]")
        if voice_count:
            filters.append(f"{voice_labels}amix=inputs={voice_count}:normalize=0,apad,atrim=duration={total},loudnorm=I=-16:TP=-1.5:LRA=11[voice]")
            filters.append("[voice][music]amix=inputs=2:normalize=0:duration=longest,alimiter=limit=0.89[mix]")
        else:
            filters.append("[music]anull[mix]")
        (project / "index.html").write_text(build_html(script, config, images), encoding="utf-8")
        silent = project / "silent.mp4"
        await command("node", str(cli), "render", str(project), "--out", str(silent), "--fps", "30", "--workers", "2", "--silent")
        await command("ffmpeg", "-v", "error", "-y", "-i", str(silent), *audio_inputs, "-filter_complex", ";".join(filters), "-map", "0:v", "-map", "[mix]", "-c:v", "copy", "-c:a", "aac", "-t", str(total), "-movflags", "+faststart", str(output))
        probe = json.loads(await command("ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(output)))
        if not any(stream["codec_type"] == "audio" for stream in probe["streams"]):
            raise RuntimeError("成片缺少音轨")
        video = next(stream for stream in probe["streams"] if stream["codec_type"] == "video")
        expected = (1080, 1920) if config["aspect"] == "9:16" else (1920, 1080)
        measured = float(probe["format"]["duration"])
        if (video["width"], video["height"]) != expected or not math.isfinite(measured) or abs(measured-total) > 1:
            raise RuntimeError("成片画幅或时长检查失败")
        return {"video_url": storage.to_media_url(relative), "duration_sec": measured, "width": expected[0], "height": expected[1], "passed": True, "engine": "huashu-motion", "target_duration_sec": script["duration"], "background_music": "warm_daily", "scene_durations_sec": [scene["duration"] for scene in script["scenes"]], "pacing": "voice_aligned" if config["voice"] == "yes" else "target_duration"}
