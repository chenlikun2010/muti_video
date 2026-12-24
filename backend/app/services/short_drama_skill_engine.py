"""
对话 + 选择交互式 Skill 视频 Agent 引擎（严格遵循 short-drama-video/SKILL.md + 5 项人物一致性硬铁律）：

三轮交互式制片流：
- Turn 1（零图片/零视频付费筹备）：
    读取 SKILL.md -> 生成纯剧情分镜节拍表（不强插商品广告） -> 按角色分配差异化声线并合成全部台词
    -> ffprobe 实测每句真实时长防截断 -> 运行 f0_check.py 实测角色间基频差 ΔF0
    -> 在对话中汇报实测数据 + 弹出【三项交互式确认卡】（画面比例 / 生成模型 / 时长交付方案）。
- Turn 1.5（随时支持自然语言对话局部修改）：
    用户可随时发消息如「把第4段台词改成：妈，就留它住一宿，明天我就抱走」或「重配婆婆声音」，
    Agent 仅局部重配该句并复测 F0，无需推倒重来。
- Turn 2（用户确认三项选择后 -> 锁角色定妆照 + 固定空场景 + 每段锁定首帧）：
    优先 MiniMax image-01（额度不足自动回退 Google Nano Banana 2.1）生成角色定妆照、固定空场景图，
    再以「定妆照 + 空场景」多图锚定生成每段锁定首帧（彻底杜绝原版纯文生段 2/4 换脸漂移！）
    -> 在对话中展示定妆照与首帧画廊 + 弹出【付费视频生成确认卡】（全段生成 / 仅第1段探针）。
- Turn 3（用户确认付费后 -> 分段视频生成 + align_and_mux.py 零漂移合成 + check_mix + f0_check + 交付偏差报告）：
    优先 MiniMax Hailuo（额度不足自动回退 Google Omni Flash 1.2），调用 Skill 内置 scripts/align_and_mux.py
    执行逐句 loudnorm I=-19 + 音效豁免 + 绝对时间轴 adelay + dropout_transition=0 + 总线 I=-16 零漂移合成，
    随后自动跑 check_mix.py & f0_check.py 并产出中文《交付说明与偏差报告》，直接在对话中交付可播放 MP4！
"""

from __future__ import annotations

import asyncio
import copy
import importlib.util
import json
import logging
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import ROOT_DIR, get_settings
from app.core.database import get_session_factory
from app.models.entities import AgentRun, BgmTrack, Product, VideoTask
from app.services.consistency_validator import validate_and_repair_drama_blueprint
from app.services.delivery_report import build_delivery_deviation_report
from app.services.drama_audio_service import (
    pick_default_voice,
    synthesize_character_line,
)
from app.services.ffmpeg_service import probe_media_duration, render_ken_burns_clip
from app.services.genai_provider import GenAIProvider, _aspect_to_dimensions, _extract_json_payload
from app.services.manju_laoli_adapter import (
    LIVE_ACTION_REALISM_LOCK,
    MAX_LAOLI_DURATION_SEC,
    build_laoli_director_prompt,
    build_laoli_front_locks_questions,
    build_laoli_seven_section_feed_md,
    enforce_40s_duration_budget,
    mock_laoli_blueprint,
    resolve_style_aesthetic_phrase,
    user_explicitly_wants_non_real_style,
)
from app.services.product_consistency_service import (
    audit_frame_product_consistency,
    audit_video_product_consistency,
    build_prop_single_instance_lock_block,
    build_video_rigid_product_lock,
    extract_visual_dna_from_paths,
)
from app.services.shot_sync_engine import (
    align_single_shot,
    compute_audio_first_timing,
    stitch_aligned_shots,
    trim_audio_dead_silence,
)
from app.services.skill_loader import SkillRegistry
from app.services.storage import get_storage

logger = logging.getLogger(__name__)

# 进程内正在运行的对话后台任务注册表（用于随时响应用户的「结束任务」请求并真正中止协程）
_ACTIVE_RUN_TASKS: dict[int, asyncio.Task[Any]] = {}


def _register_bg_task(run_id: int, coro: Any) -> asyncio.Task[Any]:
    prev = _ACTIVE_RUN_TASKS.get(run_id)
    if prev and not prev.done():
        prev.cancel()
    task = asyncio.create_task(coro, name=f"agent-run-{run_id}")
    _ACTIVE_RUN_TASKS[run_id] = task

    def _cleanup(t: asyncio.Task[Any]) -> None:
        if _ACTIVE_RUN_TASKS.get(run_id) is t:
            _ACTIVE_RUN_TASKS.pop(run_id, None)

    task.add_done_callback(_cleanup)
    return task


async def recover_orphaned_agent_runs(db: AsyncSession) -> int:
    """服务启动时回收因进程重启中断而残留的 RUNNING / RENDERING 孤儿对话任务，避免前端永久转圈。"""
    rows = (
        await db.scalars(
            select(AgentRun).where(
                AgentRun.task_id.is_(None),
                AgentRun.status.in_(["RUNNING", "RENDERING"]),
            )
        )
    ).all()
    recovered = 0
    for run in rows:
        if run.id in _ACTIVE_RUN_TASKS and not _ACTIVE_RUN_TASKS[run.id].done():
            continue
        msgs = copy.deepcopy(run.messages_json or [])
        msgs.append({
            "id": f"msg_{len(msgs) + 1}",
            "role": "assistant",
            "created_at": _now_hms(),
            "content": "⚠️ 检测到后台服务此前发生重启，该次正在进行中的生成任务已中断。你可以直接点击右上角「结束任务 / 删除对话」清理，或新建对话重新生成。",
        })
        run.messages_json = msgs
        run.pending_questions_json = []
        run.status = "FAILED"
        run.current_stage = "interrupted"
        recovered += 1
    if recovered:
        await db.commit()
        logger.info("已自动回收 %s 个因服务重启中断的孤儿 Agent 会话", recovered)
    return recovered


async def sync_legacy_agent_run_status(db: AsyncSession, runs: list[AgentRun]) -> None:
    """将关联旧版 VideoTask 的 AgentRun（如 #1 / #2）状态实时同步，避免底层卡在 WAIT_CASTING 时前端误显示 RUNNING。"""
    linked = [r for r in runs if r.task_id and r.status not in ("COMPLETED", "CANCELLED")]
    if not linked:
        return
    task_ids = [int(r.task_id) for r in linked if r.task_id is not None]
    tasks = (await db.scalars(select(VideoTask).where(VideoTask.id.in_(task_ids)))).all()
    task_map = {t.id: t for t in tasks}
    changed_runs: list[AgentRun] = []
    for r in linked:
        t = task_map.get(int(r.task_id)) if r.task_id is not None else None
        if not t:
            continue
        if t.status in ("WAIT_CASTING", "WAIT_REVIEW", "COMPLETED", "FAILED", "CANCELLED", "PAUSED_BUDGET"):
            if r.status != t.status:
                r.status = t.status
                r.current_stage = t.status.lower()
                changed_runs.append(r)
    if changed_runs:
        await db.commit()
        for r in changed_runs:
            await db.refresh(r)


async def _is_run_cancelled(db: AsyncSession, run_id: int) -> bool:
    status = await db.scalar(select(AgentRun.status).where(AgentRun.id == run_id))
    return status == "CANCELLED"


def _now_hms() -> str:
    return datetime.now().strftime("%H:%M:%S")


def _load_script(script_name: str, module_alias: str):
    path = ROOT_DIR / ".agents" / "skills" / "short-drama-video" / "scripts" / script_name
    if not path.exists():
        path = ROOT_DIR / ".agents" / "skills" / "ecommerce-short-drama" / "scripts" / script_name
    spec = importlib.util.spec_from_file_location(module_alias, str(path))
    if not spec or not spec.loader:
        raise RuntimeError(f"无法加载 Skill 脚本: {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_alias] = mod
    spec.loader.exec_module(mod)
    return mod


def _is_elder_role(name: str, age_range: str, style: str) -> bool:
    blob = f"{name} {age_range} {style}"
    return any(k in blob for k in ("婆婆", "奶奶", "爷爷", "老人", "老年", "花甲", "60", "65", "70", "苍老", "沙哑"))


async def _apply_voice_pitch_speed_if_needed(
    src_wav: Path,
    dst_wav: Path,
    is_elder: bool,
    gender: str,
) -> Path:
    """
    针对同性别跨年龄角色（如 65 岁婆婆 vs 28 岁小姐姐），在本地用 FFmpeg 轻微降调+放慢语速，
    确保即使两位女声也能在物理基频 ΔF0 与听感上拉开显著反差。
    """
    if not is_elder:
        return src_wav
    # 将基频下移约 -2.8 半音（0.85x）并用 atempo 修正语速为约 0.90x（苍老、沉稳、偏慢）
    cmd = [
        "ffmpeg", "-v", "error", "-y",
        "-i", str(src_wav),
        "-af", "asetrate=44100*0.84,aresample=44100,atempo=1.06",
        "-ar", "44100", "-ac", "2", "-c:a", "pcm_s16le",
        str(dst_wav),
    ]
    res = await asyncio.to_thread(subprocess.run, cmd, capture_output=True, text=True)
    if res.returncode == 0 and dst_wav.exists():
        return dst_wav
    return src_wav


def _build_pure_story_prompt(
    user_prompt: str,
    segment_count: int = 5,
    brand_context: dict[str, Any] | None = None,
) -> str:
    wants_non_real = user_explicitly_wants_non_real_style(user_prompt)
    realism_rule = (
        "8. **画风服从用户指定**：按用户原文要求的视觉风格撰写提示词。"
        if wants_non_real
        else "8. **绝对真人实拍铁律（严禁 3D/CG/动漫）**：所有角色定妆 `appearance_prompt`、固定场景 `location_prompt` 与首尾帧 `first_frame_prompt`/`last_frame_prompt` 必须为 **真实人类演员电影级实拍摄影（photorealistic live-action cinema with real human actors, natural skin texture, 35mm film camera）**，绝对禁止生成 3D 建模人物、CG 动画、二次元或卡通风！"
    )
    bc = brand_context or {}
    company_name = str(bc.get("company_name") or "").strip()
    product_name = str(bc.get("product_name") or "").strip()
    product_desc = str(bc.get("product_description") or "").strip()
    brand_refs = bc.get("reference_images") or []
    visual_dna = bc.get("visual_dna") or {}
    has_brand_or_product = bool(company_name or product_name or brand_refs)
    brand_block = ""
    if has_brand_or_product:
        b_lines = ["\n【用户上传的真实产品图片 / 公司与品牌信息（请作为核心主角自然融入剧情与镜头）】:"]
        if company_name:
            b_lines.append(f"- 公司/品牌名：{company_name}")
        if product_name:
            b_lines.append(f"- 核心产品名：{product_name}")
        if product_desc:
            b_lines.append(f"- 产品/业务卖点：{product_desc[:280]}")
        if brand_refs:
            b_lines.append(f"- 已上传 {len(brand_refs)} 张真实参考图（AI 导演已查看附图），请将出现该产品/品牌元素的核心镜头设 `include_product: true`，并在首尾帧提示词中精准还原其外形与真实手持/展示动作！")
        if visual_dna.get("compact_lock_prompt"):
            b_lines.append(f"- 实拍视觉 DNA 锁（严禁变形跑品）：{visual_dna['compact_lock_prompt']}")
        brand_block = "\n".join(b_lines) + "\n"
    rule_1 = (
        "1. **紧扣用户上传的产品图/公司品牌自然叙事**：将真实产品或公司理念自然融入真人剧情/展示镜头，出现产品或公司元素的核心镜头必须设 `include_product: true`，严禁生硬堆砌无关竞品。"
        if has_brand_or_product
        else "1. **绝对忠实于用户故事，严禁强插电商广告/带货商品/小黄车/促单旁白**（除非用户原文明确要求带货）。"
    )
    return f"""你是一位遵循 `short-drama-video` Skill 规范的顶级中文 AI 真人短剧导演。
请严格根据用户的故事创意，拆解为一段**闭环、连贯、高情感张力**的 {segment_count} 段竖屏真人微短剧分镜脚本（原生适配 Google Flow `omni-1.2-flash` 原生带音频视频直出）。

【用户故事创意】：
{user_prompt}
{brand_block}
【硬性工程约束（必须全部遵守）】：
{rule_1}
2. **闭环戏剧节拍**：完整覆盖「场景设定 → 事件触发 → 行动 → 冲突 → 谈判/反转 → 结局收尾」。
3. **人物与服装锚点（防换脸/变装）**：为每位出镜角色（含宠物/关键道具）写出极其具体的英文面容、年龄、发型与固定服装，全片不得改变。
4. **固定场景锚点（防串场）**：为出现的每个场景写出独立的英文空景描述（`locations`），每个分镜必须绑定一个 `location_name` 与完整出镜 `character_names`。
5. **单段单人一句原则**：每段每个说话人最多一句中文台词（6~22 字，3~5 秒内可清晰念完），确保配音与画面严丝合缝。
6. **声线强反差**：若有老人与年轻人/男女对手戏，务必在 `age_range` 和 `voice_style_prompt` 中明确写出年龄与声带质感差异（如「65岁苍老沙哑、语速偏慢」vs「26岁清脆明亮少女音」）。
7. **影视级景别与反打调度（防全程大头怼脸口型穿帮）**：在 `shot_framing` 字段中合理混排 `front_talking`（2~3 个核心情绪正脸/微侧脸中近景）与 `ots_reaction`（过肩反打/听众反应镜）或 `action_cutaway`（递道具/手部特写动作镜），让节奏更像真实电影短剧。
{realism_rule}

请仅输出合法 JSON（不要 Markdown 代码块）：
{{
  "title": "故事片名（如《雨夜捡猫》）",
  "characters": [
    {{
      "name": "苏念",
      "role_type": "protagonist",
      "gender": "female",
      "age_range": "26-28岁",
      "appearance_prompt": "28-year-old East Asian young woman, shoulder-length black hair, thin metal-frame glasses, beige knit cardigan over white shirt, dark grey trousers, natural gentle face, cinematic photorealistic portrait",
      "voice_style_prompt": "清脆明亮、温柔坚定的年轻女性声线",
      "subtitle_color": "#FDE047"
    }}
  ],
  "locations": [
    {{
      "name": "雨夜后巷",
      "location_prompt": "Narrow Chinese residential alley at deep rainy night, wet asphalt reflecting dim warm streetlights, falling rain streaks, moody cinematic lighting, empty scene establishing shot"
    }}
  ],
  "shots": [
    {{
      "shot_index": 1,
      "act_number": 1,
      "beat_label": "场景设定与触发",
      "render_mode": "ai_video",
      "duration_sec": 6,
      "scene_summary": "雨夜巷口：苏念蹲在积水边捧起湿透的小橘猫",
      "character_names": ["苏念", "小橘猫"],
      "location_name": "雨夜后巷",
      "include_product": false,
      "bgm_mood": "warm_daily",
      "overlay_badge_text": "",
      "first_frame_prompt": "英文电影级首帧构图描述（明确人物动作、服装、光线与位置）",
      "last_frame_prompt": "英文电影级尾帧构图描述",
      "camera_motion_prompt": "slow cinematic push-in, gentle rain falling, natural subtle movement",
      "audio_sfx_prompt": "soft night rain, distant faint kitten meow",
      "dialogues": [
        {{
          "speaker": "苏念",
          "text": "小家伙，跟我回家好吗？我给你擦干。",
          "emotion_tag": "gentle warm affectionate whisper"
        }}
      ]
    }}
  ]
}}
"""


def _mock_pure_story_blueprint(user_prompt: str, segment_count: int = 5) -> dict[str, Any]:
    """智能纯故事离线蓝图：优先贴合《雨夜捡猫》或从用户故事自动提取角色与 5 段闭环节拍，绝不强插商品广告。"""
    if any(k in user_prompt for k in ("猫", "苏念", "婆婆", "陈秀兰", "雨夜")):
        return {
            "title": "《雨夜捡猫》",
            "characters": [
                {
                    "name": "苏念",
                    "role_type": "protagonist",
                    "gender": "female",
                    "age_range": "26-28岁",
                    "appearance_prompt": "28-year-old East Asian young woman, shoulder-length black hair slightly damp from rain, thin wire-frame glasses, beige knit cardigan over white shirt, dark grey trousers, gentle expressive eyes, cinematic photorealistic film portrait",
                    "voice_style_prompt": "清脆明亮、温柔且带有坚持感的年轻少女声线",
                    "subtitle_color": "#FDE047",
                },
                {
                    "name": "陈秀兰",
                    "role_type": "partner",
                    "gender": "female",
                    "age_range": "65岁",
                    "appearance_prompt": "65-year-old Chinese grandmother mother-in-law, short curly silver-white hair, wearing dark navy traditional buttoned home cardigan and wooden bead necklace, stern brow yet kind eyes, warm indoor lighting, photorealistic cinema portrait",
                    "voice_style_prompt": "65岁苍老沙哑、音高低沉、语速偏慢且带长辈威严的花甲奶奶声线",
                    "subtitle_color": "#7DD3FC",
                },
                {
                    "name": "小橘猫",
                    "role_type": "supporting",
                    "gender": "neutral",
                    "age_range": "幼猫",
                    "appearance_prompt": "Tiny palm-sized orange-and-white tabby kitten, wet fluffy fur shivering slightly, big round watery eyes, photorealistic close-up",
                    "voice_style_prompt": "稚嫩奶猫叫声",
                    "subtitle_color": "#FDBA74",
                },
            ],
            "locations": [
                {
                    "name": "雨夜巷口",
                    "location_prompt": "Quiet Chinese old alley at deep midnight rain, wet cobblestone reflecting dim golden streetlamp, falling rain streaks, deep night dark sky, cinematic shallow depth of field, empty establishing shot",
                },
                {
                    "name": "居民楼防盗门玄关",
                    "location_prompt": "Old Chinese apartment hallway and open security door at night, warm golden light spilling from inside the home, shoe cabinet by entrance, realistic cozy texture, empty establishing shot",
                },
                {
                    "name": "暖黄中式客厅",
                    "location_prompt": "Warm cozy middle-class Chinese apartment living room at night, wooden coffee table, fabric sofa, soft warm overhead ceiling lamp, homey atmosphere, empty establishing shot",
                },
            ],
            "shots": [
                {
                    "shot_index": 1,
                    "act_number": 1,
                    "beat_label": "场景设定与捡猫触发",
                    "render_mode": "ai_video",
                    "duration_sec": 6,
                    "scene_summary": "雨夜巷口：苏念蹲在积水边，双手捧起淋湿发抖的小橘猫",
                    "character_names": ["苏念", "小橘猫"],
                    "location_name": "雨夜巷口",
                    "include_product": False,
                    "bgm_mood": "warm_daily",
                    "overlay_badge_text": "",
                    "first_frame_prompt": "Young woman Su Nian crouching beside rain puddle in deep dark rainy alley, gently cradling tiny wet orange-and-white kitten in both hands under warm streetlamp, raindrops glistening",
                    "last_frame_prompt": "Su Nian smiling softly as she tucks the tiny wet orange-and-white kitten against her beige knit cardigan to shield it from the rain",
                    "camera_motion_prompt": "slow intimate push-in towards Su Nian and the kitten, gentle rain falling",
                    "audio_sfx_prompt": "steady night rain ambience, soft tiny kitten meow",
                    "dialogues": [
                        {"speaker": "苏念", "text": "小家伙，跟我回家好吗？我给你擦干。", "emotion_tag": "gentle tender caring whisper"}
                    ],
                },
                {
                    "shot_index": 2,
                    "act_number": 2,
                    "beat_label": "抱猫回家开门",
                    "render_mode": "ai_video",
                    "duration_sec": 6,
                    "scene_summary": "楼道玄关：苏念怀抱小猫推开家门，暖黄灯光洒在身上",
                    "character_names": ["苏念", "小橘猫"],
                    "location_name": "居民楼防盗门玄关",
                    "include_product": False,
                    "bgm_mood": "warm_daily",
                    "overlay_badge_text": "",
                    "first_frame_prompt": "Su Nian standing at apartment entrance holding the tiny orange-and-white kitten close to her chest, opening the front door as warm golden indoor light spills across her beige cardigan and glasses",
                    "last_frame_prompt": "Su Nian stepping inside the warm apartment entrance looking tentatively toward the living room while cradling the kitten",
                    "camera_motion_prompt": "smooth handheld follow shot stepping from hallway into warm doorway",
                    "audio_sfx_prompt": "key turning in lock, apartment door opening softly",
                    "dialogues": [
                        {"speaker": "苏念", "text": "妈，我回来了。", "emotion_tag": "soft tentative greeting"}
                    ],
                },
                {
                    "shot_index": 3,
                    "act_number": 3,
                    "beat_label": "婆婆反对冲突爆发",
                    "render_mode": "ai_video",
                    "duration_sec": 6,
                    "scene_summary": "客厅门口：婆婆陈秀兰抱臂皱眉盯着苏念怀里的小猫",
                    "character_names": ["陈秀兰", "苏念", "小橘猫"],
                    "location_name": "暖黄中式客厅",
                    "include_product": False,
                    "bgm_mood": "tense_comedy",
                    "overlay_badge_text": "",
                    "first_frame_prompt": "Grandmother Chen Xiulan in dark navy buttoned cardigan standing in warm living room with arms crossed, frowning sternly at Su Nian who stands by the doorway cradling the small orange kitten",
                    "last_frame_prompt": "Chen Xiulan leaning slightly forward with disapproving expression pointing toward the kitten while Su Nian looks apologetic",
                    "camera_motion_prompt": "medium two-shot slow push-in onto Chen Xiulan's stern frowning face",
                    "audio_sfx_prompt": "quiet indoor room tone, subtle tense wooden floor creak",
                    "dialogues": [
                        {"speaker": "陈秀兰", "text": "你怎么抱个野猫回来？", "emotion_tag": "stern disapproving elderly scolding"}
                    ],
                },
                {
                    "shot_index": 4,
                    "act_number": 4,
                    "beat_label": "护猫求情谈判",
                    "render_mode": "ai_video",
                    "duration_sec": 6,
                    "scene_summary": "暖黄客厅：苏念护着小橘猫急切求情，保证只借住一晚",
                    "character_names": ["苏念", "陈秀兰", "小橘猫"],
                    "location_name": "暖黄中式客厅",
                    "include_product": False,
                    "bgm_mood": "quirky_twist",
                    "overlay_badge_text": "",
                    "first_frame_prompt": "Su Nian holding the orange-and-white kitten protectively against her beige cardigan in warm living room, pleading earnestly with sincere eyes while Chen Xiulan stands beside her in navy cardigan listening skeptically",
                    "last_frame_prompt": "Su Nian gently patting the kitten's head with hopeful expression while Chen Xiulan glances down at the shivering tiny kitten",
                    "camera_motion_prompt": "gentle over-the-shoulder shot focusing on Su Nian's earnest pleading face",
                    "audio_sfx_prompt": "soft quiet living room ambience",
                    "dialogues": [
                        {"speaker": "苏念", "text": "我就留它住一宿，明天就抱走，带去单位。", "emotion_tag": "earnest pleading sincere"}
                    ],
                },
                {
                    "shot_index": 5,
                    "act_number": 5,
                    "beat_label": "嘴硬心软勉强同意",
                    "render_mode": "ai_video",
                    "duration_sec": 6,
                    "scene_summary": "暖黄客厅：婆婆皱眉摆手勉强松口，苏念如释重负抱着小猫进屋",
                    "character_names": ["陈秀兰", "苏念", "小橘猫"],
                    "location_name": "暖黄中式客厅",
                    "include_product": False,
                    "bgm_mood": "romantic_sweet",
                    "overlay_badge_text": "",
                    "first_frame_prompt": "Chen Xiulan in dark navy cardigan waving her hand reluctantly with a stern yet softening expression in warm living room, while Su Nian holds the orange kitten waiting nervously",
                    "last_frame_prompt": "Chen Xiulan turning slightly away with a faint reluctant sigh as Su Nian breaks into a relieved warm smile and walks toward the bedroom with the kitten",
                    "camera_motion_prompt": "warm slow pull-back revealing cozy living room resolution",
                    "audio_sfx_prompt": "gentle sigh, soft warm piano chord ambience",
                    "dialogues": [
                        {"speaker": "陈秀兰", "text": "不许养猫！……就一宿，明天必须抱走。", "emotion_tag": "gruff stern then reluctant softening sigh"}
                    ],
                },
            ],
        }

    # 通用纯故事兜底蓝图（根据用户描述动态构造 5 段）
    short_title = f"《{user_prompt.strip()[:12]}》"
    return {
        "title": short_title,
        "characters": [
            {
                "name": "主角A",
                "role_type": "protagonist",
                "gender": "female",
                "age_range": "26岁",
                "appearance_prompt": "26-year-old East Asian young woman, neat black hair, warm beige knit sweater, natural cinematic lighting, photorealistic portrait",
                "voice_style_prompt": "清脆明亮、富有感染力的年轻女声",
                "subtitle_color": "#FDE047",
            },
            {
                "name": "对手角色B",
                "role_type": "partner",
                "gender": "male",
                "age_range": "45岁",
                "appearance_prompt": "45-year-old East Asian man, short dark hair, charcoal jacket, composed expressive face, natural cinematic lighting, photorealistic portrait",
                "voice_style_prompt": "低沉稳重、语速偏慢的成熟男声",
                "subtitle_color": "#7DD3FC",
            },
        ],
        "locations": [
            {
                "name": "故事主场景",
                "location_prompt": "Warm realistic contemporary urban interior setting, soft cinematic key lighting, shallow depth of field, empty establishing shot",
            }
        ],
        "shots": [
            {
                "shot_index": i + 1,
                "act_number": i + 1,
                "beat_label": f"第{i + 1}段剧情节拍",
                "render_mode": "ai_video",
                "duration_sec": 6,
                "scene_summary": f"第{i + 1}段：{user_prompt.strip()[:28]}",
                "character_names": ["主角A"] if i % 2 == 0 else ["对手角色B", "主角A"],
                "location_name": "故事主场景",
                "include_product": False,
                "bgm_mood": "warm_daily" if i in (0, 4) else "tense_comedy",
                "overlay_badge_text": "",
                "first_frame_prompt": f"Cinematic film still for beat {i + 1} of the story, consistent characters and lighting",
                "last_frame_prompt": f"Continuation film still for beat {i + 1}, smooth emotional progression",
                "camera_motion_prompt": "smooth cinematic camera push-in",
                "audio_sfx_prompt": "natural quiet ambient room tone",
                "dialogues": [
                    {
                        "speaker": "主角A" if i % 2 == 0 else "对手角色B",
                        "text": [
                            "这件事，我必须先和你说明白。",
                            "你先别急，听我把前因后果讲完。",
                            "可眼下情况真不是你想的那么简单。",
                            "给我一次机会，明天一定给你交代。",
                            "行，就这一次，下不为例。",
                        ][i % 5],
                        "emotion_tag": "natural expressive dialogue",
                    }
                ],
            }
            for i in range(max(3, min(8, segment_count)))
        ],
    }


def _resolve_video_provider_for_tier(model_tier: str) -> str:
    """解析 /agent 会话实际调用的视频生成通道：默认优先 Google Flow (omni-1.2-flash 原生带音频视频)。"""
    tier = (model_tier or "").strip().lower()
    if tier in ("gflow_first", "gflow_only"):
        return tier
    if tier in ("gemini_only", "gemini_omni"):
        return "gemini_omni"
    if tier in ("minimax_only", "minimax_first"):
        return tier
    env_vp = (get_settings().resolve_video_provider() or "gflow_first").strip().lower()
    if env_vp in ("gflow_first", "gflow_only", "gemini_omni", "minimax_first", "minimax_only"):
        return env_vp
    return "gflow_first"


def _resolve_provider_priority_for_tier(model_tier: str) -> str:
    """结合用户选择的 model_tier 与 .env MEDIA_PROVIDER_PRIORITY 决定兜底媒体路由（默认不强走 MiniMax）。"""
    tier = (model_tier or "").strip().lower()
    if tier in ("gflow_first", "gflow_only", "gemini_only", "gemini_omni", "hybrid_save"):
        return "gemini_only"
    if tier == "minimax_only":
        return "minimax_only"
    if tier == "minimax_first":
        return "minimax_first"
    env_vp = (get_settings().resolve_video_provider() or "gflow_first").strip().lower()
    if env_vp in ("gflow_first", "gflow_only", "gemini_omni"):
        return "gemini_only"
    env_prio = (get_settings().media_provider_priority or "gemini_only").strip().lower()
    return env_prio if env_prio in ("gemini_only", "minimax_first", "minimax_only") else "gemini_only"


def _build_plan_questions(default_aspect: str = "9:16") -> list[dict[str, Any]]:
    gflow_opt = {
        "value": "gflow_first",
        "label": "Google Flow（Omni 1.2 Flash 原生带音频 0ms 对口型 + CLIProxy 真人实拍生图 · 推荐）",
        "recommended": True,
    }
    gem_opt = {
        "value": "gemini_only",
        "label": "Google Gemini API（直连 Omni 1.2 Flash 原生人声）",
        "recommended": False,
    }
    mm_opt = {
        "value": "minimax_first",
        "label": "MiniMax 海螺优先 + Google 兜底（需 MiniMax 余额）",
        "recommended": False,
    }
    hybrid_opt = {
        "value": "hybrid_save",
        "label": "极速省钱混剪（核心冲突镜 Flow Omni 视频 + 其余镜高清定帧运镜）",
        "recommended": False,
    }
    model_options = [gflow_opt, gem_opt, mm_opt, hybrid_opt]
    return [
        {
            "id": "aspect_ratio",
            "question": "成片用什么画面比例？",
            "options": [
                {"value": "9:16", "label": "9:16 竖屏（推荐 · 抖音/TikTok/视频号）", "recommended": default_aspect == "9:16"},
                {"value": "16:9", "label": "16:9 横屏（B站/YouTube 电影感）", "recommended": default_aspect == "16:9"},
            ],
        },
        {
            "id": "model_tier",
            "question": "用哪个视频与音画引擎生成？（默认 Google Flow omni-1.2-flash 原生带音频，真人实拍）",
            "options": model_options,
        },
        {
            "id": "delivery_plan",
            "question": "成片时长与生成节奏？",
            "options": [
                {"value": "standard_30s", "label": "30 秒标准剧（5 段 × 6s，先审真人定妆照再出视频，推荐）", "recommended": True},
                {"value": "extended_45s", "label": "45 秒加长剧（更充裕的戏剧冲突与情绪停顿）", "recommended": False},
                {"value": "casting_only", "label": "仅先生成真人定妆照与每段锁定首帧（先看画风，暂不花视频费）", "recommended": False},
            ],
        },
    ]


def _build_casting_confirm_questions() -> list[dict[str, Any]]:
    return [
        {
            "id": "next_action",
            "question": "角色定妆照与全部段落首帧已锁定（0 纯文生防换脸），请选择下一步：",
            "options": [
                {
                    "value": "render_all",
                    "label": "定妆与首帧满意，立即提交付费分段视频生成并合成完整成片（推荐）",
                    "recommended": True,
                },
                {
                    "value": "probe_first",
                    "label": "先仅生成第 1 段探针（验证额度与动态画质，满意再跑剩余段）",
                    "recommended": False,
                },
            ],
        }
    ]


def _format_answers_bubble(questions: list[dict[str, Any]], answers: dict[str, str], extra_note: str = "") -> str:
    q_map = {q["id"]: q for q in questions}
    lines: list[str] = []
    for q_id, val in answers.items():
        q_obj = q_map.get(q_id)
        q_title = q_obj["question"] if q_obj else q_id
        opt_label = val
        if q_obj:
            for opt in q_obj.get("options", []):
                if opt["value"] == val:
                    opt_label = opt["label"]
                    break
        lines.append(f"Q: {q_title}\nA: {opt_label}")
    if extra_note.strip():
        lines.append(f"补充说明：{extra_note.strip()}")
    return "\n\n".join(lines)


def build_segment_first_frame_refs_and_prompt(
    seg: dict[str, Any],
    plan: dict[str, Any],
    char_path_map: dict[str, Path],
    loc_path_map: dict[str, Path],
    extra_instruction: str = "",
    brand_ref_paths: list[Path] | None = None,
) -> tuple[list[Path], str]:
    """
    核心防串人 + 锁实拍产品/品牌算法：
    1. 只要该镜有说话人 `speaker`，强制把 `speaker` 的定妆照排在 `refs[0]`（Image 1）作为第一主锚点；
    2. 明确标出 `PRIMARY SPEAKING SUBJECT IN FOCUS: Image 1 is {speaker}`，严禁把画面主体画成其他角色；
    3. 紧随其后绑定同框其他出镜角色、固定空场景参考图；
    4. 若用户上传了产品图片/公司图且本镜包含产品或品牌展示，精简绑定 1~2 张官方参考图并注入道具单实例锁 + 视觉 DNA 硬约束！
    """
    char_by_name = {c["name"]: c for c in plan.get("characters", [])}
    speaker = (seg.get("speaker") or "").strip()
    raw_names = [n for n in (seg.get("character_names") or []) if n]

    # 强制把说话人排在第一位！
    ordered_names: list[str] = []
    if speaker and speaker in char_path_map:
        ordered_names.append(speaker)
    for nm in raw_names:
        if nm not in ordered_names and nm in char_path_map:
            ordered_names.append(nm)

    refs: list[Path] = []
    bindings: list[str] = []
    for idx, cname in enumerate(ordered_names):
        cp = char_path_map.get(cname)
        if cp and cp.exists():
            refs.append(cp)
            cobj = char_by_name.get(cname) or {}
            gender = cobj.get("gender") or ""
            age = cobj.get("age_range") or ""
            desc = cobj.get("appearance_prompt") or ""
            if idx == 0 and speaker and cname == speaker:
                bindings.append(
                    f"Image {len(refs)} is the PRIMARY SPEAKING SUBJECT '{cname}' ({gender}, {age}, {desc}) — "
                    f"MUST be the main person clearly facing the camera in focus! Preserve exact face, gender, age, hair, and outfit."
                )
            else:
                bindings.append(
                    f"Image {len(refs)} is supporting co-star '{cname}' ({gender}, {age}, {desc}) — preserve exact face and outfit."
                )

    loc_name = (seg.get("location_name") or "").strip()
    lp = loc_path_map.get(loc_name)
    if lp and lp.exists():
        refs.append(lp)
        bindings.append(
            f"Image {len(refs)} is fixed location '{loc_name}' — preserve exact architecture, props, and lighting."
        )

    # 绑定用户上传的产品图 / 公司品牌图参考锚点（总参考图控制在 <= 6 张，防槽位稀释）
    brand_ctx = plan.get("brand_context") or {}
    valid_brand_refs = [p for p in (brand_ref_paths or []) if p and p.exists()]
    include_brand_in_shot = bool(valid_brand_refs) and bool(seg.get("include_product", True))
    prop_lock_block = ""
    if include_brand_in_shot:
        max_brand_slots = max(1, min(2, 6 - len(refs)))
        prod_indices: list[int] = []
        subject_name = (
            str(brand_ctx.get("product_name") or "").strip()
            or str(brand_ctx.get("company_name") or "").strip()
            or "the uploaded product/brand"
        )
        for bp in valid_brand_refs[:max_brand_slots]:
            if bp not in refs:
                refs.append(bp)
                prod_indices.append(len(refs))
                bindings.append(
                    f"Image {len(refs)} is the OFFICIAL UPLOADED REFERENCE PHOTO of '{subject_name}' — "
                    f"MUST reproduce its EXACT silhouette, colors, logo, materials, and true scale!"
                )
        if prod_indices:
            prop_lock_block = "\n" + build_prop_single_instance_lock_block(
                product_name=subject_name,
                prod_indices=prod_indices,
                visual_dna=brand_ctx.get("visual_dna") or None,
                has_characters=bool(ordered_names),
            ) + "\n"

    speaker_rule = ""
    shot_framing = (seg.get("shot_framing") or "front_talking").strip().lower()
    if speaker and speaker in char_by_name:
        spk_obj = char_by_name[speaker]
        speaker_rule = (
            f"\nMANDATORY SUBJECT RULE: The speaking character in this shot is '{speaker}' "
            f"({spk_obj.get('gender', '')}, {spk_obj.get('age_range', '')}, {spk_obj.get('appearance_prompt', '')}). "
            f"Do NOT replace '{speaker}' with a different gender or different character!\n"
        )
    if len(ordered_names) == 1:
        speaker_rule += f"ONLY show 1 person in frame: '{ordered_names[0]}'. Do NOT add extra people.\n"
    if shot_framing == "ots_reaction":
        speaker_rule += (
            "CINEMATIC FRAMING (OVER-THE-SHOULDER / REACTION): Compose as an over-the-shoulder or listener reaction shot "
            "capturing eye contact and emotional interaction rather than a rigid frontal mugshot.\n"
        )
    elif shot_framing == "action_cutaway":
        speaker_rule += (
            "CINEMATIC FRAMING (ACTION CUTAWAY): Emphasize key narrative action/prop interaction and body language "
            "in natural medium framing rather than a tight frontal mouth close-up.\n"
        )

    scene_desc = seg.get("first_frame_prompt") or seg.get("scene_summary") or ""
    refine_part = f"\nUser visual modification request: {extra_instruction.strip()}" if extra_instruction.strip() else ""
    frame_prompt = (
        "STRICT CHARACTER & LOCATION CONTINUITY BINDINGS:\n"
        + "\n".join(bindings)
        + prop_lock_block
        + speaker_rule
        + f"\nScene action: {scene_desc}"
        + refine_part
        + "\nNo subtitles, no text, photorealistic cinema still."
    )
    return refs, frame_prompt


def build_segment_last_frame_refs_and_prompt(
    seg: dict[str, Any],
    plan: dict[str, Any],
    first_frame_path: Path,
    char_path_map: dict[str, Path],
    loc_path_map: dict[str, Path],
    brand_ref_paths: list[Path] | None = None,
    extra_instruction: str = "",
) -> tuple[list[Path], str]:
    """
    为含上传实物产品的 Agent 分镜构建【产品锁定尾帧】参考图绑定与提示词：
    - Image 1 强制锚定本镜已通过 M2 质检的锁定首帧（保持人物站位、服装、构图、光线与持物手势连续）；
    - Image 2..3 绑定用户上传的官方产品实拍图 + Visual DNA 单实例锁；
    - 仅允许自然的微表情/说话神态/轻微手持微调，严禁翻转、旋转、藏匿或将产品变形为剃须刀/鼠标/长杆！
    """
    refs: list[Path] = []
    bindings: list[str] = []
    if first_frame_path and first_frame_path.exists():
        refs.append(first_frame_path)
        bindings.append(
            "Image 1 is the EXACT LOCKED OPENING FRAME of this same unbroken shot — "
            "MUST keep identical camera framing, character identity/face/hair/outfit, background lighting, "
            "and the EXACT SAME handheld/tabletop product in nearly identical camera-facing orientation!"
        )

    brand_ctx = plan.get("brand_context") or {}
    subject_name = (
        str(brand_ctx.get("product_name") or "").strip()
        or str(brand_ctx.get("company_name") or "").strip()
        or "the uploaded product/brand"
    )
    valid_brand_refs = [p for p in (brand_ref_paths or []) if p and p.exists()]
    prod_indices: list[int] = []
    for bp in valid_brand_refs[:2]:
        if bp not in refs:
            refs.append(bp)
            prod_indices.append(len(refs))
            bindings.append(
                f"Image {len(refs)} is the OFFICIAL UPLOADED REFERENCE PHOTO of '{subject_name}' — "
                f"the product in this ending frame MUST match Image {len(refs)} AND Image 1 pixel-for-pixel in 3D silhouette, color blocking, buttons, screen, and finish!"
            )

    speaker = (seg.get("speaker") or "").strip()
    if speaker and speaker in char_path_map and char_path_map[speaker].exists() and len(refs) < 5:
        cp = char_path_map[speaker]
        if cp not in refs:
            refs.append(cp)
            bindings.append(f"Image {len(refs)} is speaking character '{speaker}' — keep face and outfit 100% unchanged.")

    loc_name = (seg.get("location_name") or "").strip()
    lp = loc_path_map.get(loc_name)
    if lp and lp.exists() and lp not in refs and len(refs) < 6:
        refs.append(lp)
        bindings.append(f"Image {len(refs)} is fixed location '{loc_name}' — keep exact background and lighting.")

    prop_lock_block = ""
    if prod_indices:
        prop_lock_block = "\n" + build_prop_single_instance_lock_block(
            product_name=subject_name,
            prod_indices=prod_indices,
            visual_dna=brand_ctx.get("visual_dna") or None,
            has_characters=bool(seg.get("character_names") or speaker),
        ) + "\n"

    last_desc = (seg.get("last_frame_prompt") or seg.get("scene_summary") or "").strip()
    refine_part = f"\nAdditional style/direction: {extra_instruction.strip()}" if extra_instruction.strip() else ""
    frame_prompt = (
        "STRICT ENDING-FRAME PRODUCT & CONTINUITY LOCK (SAME UNBROKEN SHOT AS IMAGE 1):\n"
        + "\n".join(bindings)
        + prop_lock_block
        + "\nMANDATORY ENDING-FRAME RIGID PRODUCT RULE:\n"
        + "Continuing directly from Image 1, evolve ONLY subtle facial expression, speaking poise, or a tiny natural finger/wrist micro-shift.\n"
        + f"The real product '{subject_name}' MUST remain clearly visible, held steadily in the SAME camera-facing orientation as Image 1 — "
        + "STRICTLY DO NOT flip it backward, rotate it sideways, hide it off-screen, or morph its silhouette/buttons/display!\n"
        + (f"Subtle ending beat: {last_desc}" if last_desc else "")
        + refine_part
        + "\nNo subtitles, no text, photorealistic cinema still."
    )
    return refs, frame_prompt


class ConversationalShortDramaEngine:
    """实现完全贴合 short-drama-video Skill 的对话 + 选择交互式视频生成 Agent。"""

    def __init__(self) -> None:
        self.registry = SkillRegistry()
        self.provider = GenAIProvider()
        self.storage = get_storage()

    def _run_dir(self, run_id: int) -> Path:
        d = self.storage.resolve_local_path(f"agent_sessions/run_{run_id}")
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _resolve_safe_ref_images(self, raw_refs: list[dict[str, Any]] | None) -> tuple[list[dict[str, Any]], list[Path]]:
        """校验前端传入的参考图 rel_path 位于本地存储根目录内，返回 (标准化元数据列表, 存在的文件路径列表)。"""
        clean_items: list[dict[str, Any]] = []
        valid_paths: list[Path] = []
        seen: set[str] = set()
        root_resolved = self.storage.root_dir.resolve()
        for item in (raw_refs or [])[:8]:
            if not isinstance(item, dict):
                continue
            rel = str(item.get("rel_path") or "").strip().lstrip("/")
            if not rel or rel in seen:
                continue
            abs_p = self.storage.resolve_local_path(rel).resolve()
            try:
                abs_p.relative_to(root_resolved)
            except ValueError:
                continue
            if not abs_p.exists() or not abs_p.is_file():
                continue
            seen.add(rel)
            kind = str(item.get("kind") or "product").strip().lower()
            if kind not in ("product", "company", "logo", "scene", "other"):
                kind = "product"
            clean_items.append({
                "rel_path": rel,
                "url": str(item.get("url") or self.storage.to_media_url(rel) or ""),
                "label": str(item.get("label") or abs_p.name)[:120],
                "kind": kind,
            })
            valid_paths.append(abs_p)
        return clean_items, valid_paths

    def _collect_brand_ref_paths(self, plan: dict[str, Any]) -> tuple[list[Path], list[Path]]:
        """从 plan['brand_context'] 中分别收集 (产品/品牌/Logo 参考图路径, 公司/场景参考图路径)。"""
        bc = plan.get("brand_context") or {}
        refs = bc.get("reference_images") or []
        product_paths: list[Path] = []
        scene_paths: list[Path] = []
        for item in refs:
            rel = str(item.get("rel_path") or "").strip()
            if not rel:
                continue
            p = self.storage.resolve_local_path(rel)
            if not p.exists():
                continue
            kind = str(item.get("kind") or "product").lower()
            if kind == "scene":
                scene_paths.append(p)
            elif kind == "company":
                product_paths.append(p)
                scene_paths.append(p)
            else:
                product_paths.append(p)
        return product_paths, scene_paths

    async def _ensure_segment_locked_last_frame(
        self,
        run_id: int,
        seg: dict[str, Any],
        plan: dict[str, Any],
        provider: GenAIProvider,
        char_path_map: dict[str, Path],
        loc_path_map: dict[str, Path],
        brand_ref_paths: list[Path],
        usage_logs: list[dict[str, Any]],
        extra_style_str: str = "",
        force_redraw: bool = False,
    ) -> Path | None:
        """
        为含用户上传实物产品的分镜生成【产品锁定尾帧】（anchored to Image 1 = 锁定首帧 + 官方产品图 + Visual DNA + M2 门禁）。
        保证 Google Flow omni-1.2-flash 收到 `--initial-frame` + `--end-frame` 首尾双帧几何钉死，彻底杜绝视频中段产品变形跑品！
        """
        if not brand_ref_paths or not bool(seg.get("include_product", False)):
            return None
        first_rel = seg.get("first_frame_rel_path")
        if not first_rel:
            return None
        first_abs = self.storage.resolve_local_path(first_rel)
        if not first_abs.exists():
            return None

        existing_last_rel = seg.get("last_frame_rel_path")
        if existing_last_rel and not force_redraw:
            existing_abs = self.storage.resolve_local_path(existing_last_rel)
            if existing_abs.exists() and existing_abs.stat().st_size > 1024:
                return existing_abs

        frames_dir = self._run_dir(run_id) / "frames"
        frames_dir.mkdir(parents=True, exist_ok=True)
        aspect_ratio = plan.get("aspect_ratio") or "9:16"
        brand_ctx = plan.get("brand_context") or {}
        subject_name_qc = (
            str(brand_ctx.get("product_name") or "").strip()
            or str(brand_ctx.get("company_name") or "").strip()
            or "上传产品"
        )
        l_refs, l_prompt = build_segment_last_frame_refs_and_prompt(
            seg=seg,
            plan=plan,
            first_frame_path=first_abs,
            char_path_map=char_path_map,
            loc_path_map=loc_path_map,
            brand_ref_paths=brand_ref_paths,
            extra_instruction=extra_style_str,
        )
        ver = int(seg.get("frame_version") or 1)
        l_out = frames_dir / (
            f"seg_{seg['index']:02d}_last_v{ver}.jpg" if ver > 1 else f"seg_{seg['index']:02d}_last.jpg"
        )
        img_bytes, meta = await provider.generate_keyframe(
            prompt=l_prompt,
            ref_image_paths=l_refs,
            aspect_ratio=aspect_ratio,
            resolution="720p",
            prompt_mode="drama",
            image_provider_override="auto",
        )
        l_out.write_bytes(img_bytes)

        qc = await audit_frame_product_consistency(
            product_ref_paths=brand_ref_paths[:2],
            generated_frame_path=l_out,
            product_name=subject_name_qc,
            visual_dna=brand_ctx.get("visual_dna") or None,
            provider=provider,
        )
        if not qc.get("passed", True) and qc.get("fix_instruction"):
            logger.warning(
                "Agent run#%s 第 %s 镜锁定尾帧 M2 锁品未通过 (score=%s): %s -> 自动原地重绘",
                run_id, seg["index"], qc.get("score"), qc.get("mismatch_reason"),
            )
            retry_bytes, retry_meta = await provider.generate_keyframe(
                prompt=l_prompt,
                ref_image_paths=l_refs,
                aspect_ratio=aspect_ratio,
                resolution="720p",
                refine_instruction=f"CRITICAL PRODUCT SHAPE FIX: {qc['fix_instruction']}",
                prompt_mode="drama",
                image_provider_override="auto",
            )
            l_out.write_bytes(retry_bytes)
            meta = retry_meta

        rel = f"agent_sessions/run_{run_id}/frames/{l_out.name}"
        seg["last_frame_rel_path"] = rel
        seg["last_frame_url"] = self.storage.to_media_url(rel)
        usage_logs.append({
            "stage": "keyframe_end",
            "model_id": meta.model_id,
            "cost_usd": 0.0 if (meta.model_id or "").startswith("gflow:") else 0.04,
        })
        return l_out

    async def _generate_segment_video_with_m3_qc(
        self,
        *,
        run_id: int,
        seg: dict[str, Any],
        plan: dict[str, Any],
        provider: GenAIProvider,
        first_abs: Path,
        clip_out: Path,
        req_dur: int,
        timing: dict[str, Any],
        aspect_ratio: str,
        resolved_vp: str,
        usage_logs: list[dict[str, Any]],
        steps: list[dict[str, Any]],
        action_override: str = "",
        force_lip_sync: bool = False,
    ) -> Any:
        """
        统一的 Agent 分镜视频生成 + 刚体锁品 + 双帧钉死 + M3 视频级商品实物一致性门禁闭环：
        1. 含上传产品图的镜头自动补齐并传入锁定尾帧（`--initial-frame` + `--end-frame` 首尾双帧几何钉死）；
        2. Google Flow 路由下自动启用 `strict_omni_only=True`，绝不中途退化为易变形无声 `veo_3_1_lite`；
        3. 注入独立不被截断的 `product_lock_prompt`（刚体外形/配色/屏幕按键/禁变形黑名单 + 禁旋转翻面）；
        4. 视频生成后自动抽取中段与后段帧跑 M3 视频级商品一致性门禁，发现变形跑品自动加强刚体锁重生成 1 次！
        """
        brand_ref_paths, _ = self._collect_brand_ref_paths(plan)
        bc_video = plan.get("brand_context") or {}
        has_product_lock = bool(brand_ref_paths and bool(seg.get("include_product", False)))
        subject_name = (
            str(bc_video.get("product_name") or "").strip()
            or str(bc_video.get("company_name") or "").strip()
            or "上传产品"
        )
        visual_dna = bc_video.get("visual_dna") or {}

        last_abs: Path | None = None
        if has_product_lock:
            char_map, loc_map = self._collect_plan_asset_paths(plan)
            live_action_only = bool(plan.get("live_action_only", True))
            style_phrase = (plan.get("style_aesthetic_phrase") or "").strip()
            extra_style_str = " ".join(
                p for p in (LIVE_ACTION_REALISM_LOCK if live_action_only else "", f"Visual style lock: {style_phrase}" if style_phrase else "") if p
            )
            last_abs = await self._ensure_segment_locked_last_frame(
                run_id=run_id,
                seg=seg,
                plan=plan,
                provider=provider,
                char_path_map=char_map,
                loc_path_map=loc_map,
                brand_ref_paths=brand_ref_paths,
                usage_logs=usage_logs,
                extra_style_str=extra_style_str,
                force_redraw=False,
            )
        elif seg.get("last_frame_rel_path"):
            cand = self.storage.resolve_local_path(seg["last_frame_rel_path"])
            if cand.exists() and cand.stat().st_size > 1024:
                last_abs = cand

        spk_char = next((c for c in plan.get("characters", []) if c.get("name") == seg.get("speaker")), {}) or {}
        voice_desc = " ".join(
            p for p in (spk_char.get("gender"), spk_char.get("age_range"), spk_char.get("voice_style_prompt")) if p
        )
        want_native = (plan.get("audio_sync_mode") or "native_audio") == "native_audio"
        is_gflow_route = resolved_vp.startswith("gflow")
        prod_lock_prompt = (
            build_video_rigid_product_lock(subject_name, visual_dna)
            if has_product_lock
            else ""
        )
        scene_act_vid = action_override.strip() or (seg.get("scene_summary") or "")
        cam_motion = seg.get("camera_motion_prompt") or "smooth cinematic motion"
        if has_product_lock:
            cam_motion = f"{cam_motion}; smooth steady subtle framing keeping handheld product completely rigid and clearly facing camera"

        async def _call_video(p_lock: str, motion_txt: str) -> Any:
            return await provider.generate_video_clip(
                first_frame_path=first_abs,
                last_frame_path=last_abs,
                camera_motion_prompt=motion_txt,
                audio_sfx_prompt="" if is_gflow_route else (seg.get("audio_sfx_prompt") or "quiet ambient room tone"),
                duration_sec=req_dur,
                aspect_ratio=aspect_ratio,
                resolution="720p",
                output_video_path=clip_out,
                dialogue_context={
                    "is_drama": True,
                    "strict_omni_only": is_gflow_route,
                    "speaker": seg.get("speaker") or "",
                    "line_text": seg.get("line_text") or "",
                    "language": "zh-CN",
                    "emotion_tag": seg.get("emotion_tag") or "natural expressive dialogue",
                    "scene_action": scene_act_vid,
                    "voice_desc": voice_desc,
                    "shot_framing": seg.get("shot_framing") or "front_talking",
                    "lead_pause_sec": timing["lead_pause_sec"],
                    "audio_duration_sec": timing["audio_duration_sec"],
                    "tail_pause_sec": timing["tail_pause_sec"],
                    "is_lip_sync": bool(force_lip_sync or want_native or seg.get("lip_sync_requested", False)),
                    "product_lock_prompt": p_lock,
                },
                video_provider_override=resolved_vp,
                prefer_gflow_omni=True,
            )

        meta = await _call_video(prod_lock_prompt, cam_motion)

        # M3 视频级商品实物一致性门禁：实抽中段/后段视频帧比对上传实物图，若发生变形/消失则自动加强刚体锁重生成 1 次！
        if has_product_lock and clip_out.exists() and clip_out.stat().st_size > 1024:
            vqc = await audit_video_product_consistency(
                product_ref_paths=brand_ref_paths[:2],
                first_frame_path=first_abs,
                video_path=clip_out,
                product_name=subject_name,
                visual_dna=visual_dna,
                provider=provider,
            )
            seg["video_product_qc"] = vqc
            if not vqc.get("passed", True):
                logger.warning(
                    "Agent run#%s 第 %s 镜 M3 视频级锁品未通过 (score=%s): %s -> 启动刚体双帧锁自动重生成 1 次",
                    run_id, seg["index"], vqc.get("score"), vqc.get("mismatch_reason"),
                )
                steps.append({
                    "time": _now_hms(),
                    "step": f"m3_video_qc_retry_seg_{seg['index']}",
                    "status": "warning",
                    "message": (
                        f"M3 视频级实物门禁拦截第 {seg['index']} 镜产品变形 (评分 {vqc.get('score')}/100："
                        f"{(vqc.get('mismatch_reason') or '')[:80]})，正在启用刚体双帧锁自动重生成..."
                    ),
                })
                retry_lock = build_video_rigid_product_lock(
                    subject_name,
                    visual_dna,
                    extra_fix=vqc.get("fix_instruction") or vqc.get("mismatch_reason") or "Keep exact silhouette, buttons, and screen unchanged",
                )
                calm_motion = "very slow subtle steady cinematic push-in; actor keeps the handheld product completely still, rigid, and facing camera without rotating or lowering it"
                meta = await _call_video(retry_lock, calm_motion)
                vqc_after = await audit_video_product_consistency(
                    product_ref_paths=brand_ref_paths[:2],
                    first_frame_path=first_abs,
                    video_path=clip_out,
                    product_name=subject_name,
                    visual_dna=visual_dna,
                    provider=provider,
                )
                vqc_after["auto_retried"] = True
                vqc_after["initial_score"] = vqc.get("score")
                seg["video_product_qc"] = vqc_after

        return meta

    async def _generate_pure_blueprint(
        self,
        user_prompt: str,
        segment_count: int = 5,
        is_laoli: bool = False,
        brand_context: dict[str, Any] | None = None,
        ref_image_paths: list[Path] | None = None,
    ) -> tuple[dict[str, Any], str]:
        if self.provider.is_mock:
            if is_laoli:
                return mock_laoli_blueprint(user_prompt, brand_context=brand_context), f"mock:{self.provider.settings.gemini_script_model}"
            return _mock_pure_story_blueprint(user_prompt, segment_count), f"mock:{self.provider.settings.gemini_script_model}"

        prompt = (
            build_laoli_director_prompt(
                user_prompt,
                max_total_sec=int(MAX_LAOLI_DURATION_SEC),
                brand_context=brand_context,
            )
            if is_laoli
            else _build_pure_story_prompt(
                user_prompt,
                segment_count,
                brand_context=brand_context,
            )
        )

        try:
            raw_text, meta = await self.provider.generate_multimodal_text(
                prompt=prompt,
                ref_image_paths=(ref_image_paths or [])[:4],
            )
            bp = _extract_json_payload(raw_text or "")
            if isinstance(bp, dict) and bp.get("shots"):
                return bp, meta.model_id
        except Exception as exc:
            logger.warning("剧本 LLM 多模态生成失败，启用内置蓝图兜底: %s", exc)
        if is_laoli:
            return mock_laoli_blueprint(user_prompt, brand_context=brand_context), "fallback:laoli_template"
        return _mock_pure_story_blueprint(user_prompt, segment_count), "fallback:story_template"

    async def _synthesize_all_segment_voices(
        self,
        run_id: int,
        plan: dict[str, Any],
        tts_engine: str,
        only_segment_index: int | None = None,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """为所有（或指定）分镜台词合成独立音频，实测 ffprobe 时长并运行 f0_check.py。"""
        audio_dir = self._run_dir(run_id) / "audio"
        audio_dir.mkdir(parents=True, exist_ok=True)
        char_by_name = {c["name"]: c for c in plan.get("characters", [])}
        tts_models_used: list[dict[str, Any]] = []

        for seg in plan.get("segments", []):
            if only_segment_index is not None and seg["index"] != only_segment_index:
                continue
            text = (seg.get("line_text") or "").strip()
            speaker = (seg.get("speaker") or "").strip()
            if not text or not speaker:
                seg["audio_duration_sec"] = 0.0
                continue
            ch = char_by_name.get(speaker) or {}
            gender = ch.get("gender") or "female"
            age_range = ch.get("age_range") or ""
            voice_style = ch.get("voice_style_prompt") or ""
            voice_id = ch.get("voice_id") or pick_default_voice(
                gender,
                "protagonist",
                seg["index"],
                tts_engine,
                "zh-CN",
                character_hint=f"{speaker} {age_range} {voice_style}",
            )
            ch["voice_id"] = voice_id
            is_elder = _is_elder_role(speaker, age_range, voice_style)

            raw_wav = audio_dir / f"seg_{seg['index']:02d}_raw.wav"
            shaped_wav = audio_dir / f"seg_{seg['index']:02d}_shaped.wav"
            final_wav = audio_dir / f"seg_{seg['index']:02d}.wav"
            dur, cost_usd, model_id = await synthesize_character_line(
                text=text,
                voice_provider=tts_engine,
                voice_id=voice_id,
                voice_style=voice_style,
                emotion_tag=seg.get("emotion_tag") or "natural expressive dialogue",
                output_path=raw_wav,
                language="zh-CN",
                gender=gender,
            )
            # MiniMax 海螺语音已原生支持 pitch=-4 / speed=0.88，仅在非 MiniMax 原生出声时做本地声学降调辅助
            if model_id.startswith("minimax:"):
                shaped_wav.write_bytes(raw_wav.read_bytes())
            else:
                used_path = await _apply_voice_pitch_speed_if_needed(raw_wav, shaped_wav, is_elder=is_elder, gender=gender)
                if used_path != shaped_wav:
                    shaped_wav.write_bytes(used_path.read_bytes())

            # 规则 1：先确定声音——裁切 TTS 前后冗余静音，测出真实净时长并显式标记开场停顿与句尾留白
            real_dur = await asyncio.to_thread(trim_audio_dead_silence, shaped_wav, final_wav)
            if real_dur <= 0:
                real_dur = dur
            timing = compute_audio_first_timing(
                audio_duration_sec=real_dur,
                lead_pause_sec=float(seg.get("lead_pause_sec") if seg.get("lead_pause_sec") is not None else 0.35),
                tail_pause_sec=float(seg.get("tail_pause_sec") if seg.get("tail_pause_sec") is not None else 0.55),
            )
            seg["audio_rel_path"] = f"agent_sessions/run_{run_id}/audio/{final_wav.name}"
            seg["audio_url"] = self.storage.to_media_url(seg["audio_rel_path"])
            seg["audio_duration_sec"] = timing["audio_duration_sec"]
            seg["lead_pause_sec"] = timing["lead_pause_sec"]
            seg["tail_pause_sec"] = timing["tail_pause_sec"]
            seg["offset_sec"] = timing["lead_pause_sec"]
            seg["target_clip_duration_sec"] = timing["target_clip_duration_sec"]
            seg["duration_sec"] = timing["request_video_duration_sec"]
            seg["video_trim_start_sec"] = float(seg.get("video_trim_start_sec") or 0.0)
            seg["sync_status"] = "audio_locked"
            seg["voice_id"] = voice_id
            tts_models_used.append({"stage": "tts", "model_id": model_id, "cost_usd": cost_usd})

        # 按角色分组跑 f0_check.py 真实声学基频校验
        speaker_groups: dict[str, list[str]] = {}
        for seg in plan.get("segments", []):
            rel = seg.get("audio_rel_path")
            spk = (seg.get("speaker") or "").strip()
            if rel and spk:
                abs_p = self.storage.resolve_local_path(rel)
                if abs_p.exists():
                    speaker_groups.setdefault(spk, []).append(str(abs_p))

        f0_mod = _load_script("f0_check.py", "short_drama_f0_check")
        f0_report = await asyncio.to_thread(f0_mod.analyze_speaker_f0, speaker_groups)
        plan["f0_report"] = f0_report
        return f0_report, tts_models_used

    async def start_session(
        self,
        db: AsyncSession,
        user_prompt: str,
        skill_name: str = "auto",
        product_id: int | None = None,
        tts_engine: str = "edge_tts",
        company_name: str = "",
        product_name: str = "",
        reference_images: list[dict[str, Any]] | None = None,
        reference_videos: list[dict[str, Any]] | None = None,
    ) -> AgentRun:
        """Turn 1：零视频/零生图扣费筹备——加载产品/公司参考图并提取视觉 DNA、匹配 Skill、生成分镜、试配台词并实测 F0、发起交互确认。"""
        t0 = time.perf_counter()
        resolved_company = (company_name or "").strip()
        resolved_product = (product_name or "").strip()
        resolved_product_desc = ""
        resolved_brand_guidelines = ""
        raw_refs: list[dict[str, Any]] = list(reference_images or [])

        # 若选择了商品库已有商品，自动拉取其文字资料与最干净的实拍图（过滤视频模糊抽帧）
        if product_id is not None:
            prod = await db.scalar(
                select(Product)
                .options(selectinload(Product.assets))
                .where(Product.id == product_id)
            )
            if prod:
                if not resolved_product:
                    resolved_product = prod.name or ""
                resolved_product_desc = prod.description or ""
                resolved_brand_guidelines = prod.brand_guidelines or ""
                assets = sorted(prod.assets or [], key=lambda a: (a.sort_order or 0, a.id))
                clean_assets = [a for a in assets if (a.asset_role or "").lower() != "ref_video_frame"] or assets
                for a in clean_assets[:4]:
                    if a.local_path:
                        raw_refs.append({
                            "rel_path": a.local_path,
                            "url": self.storage.to_media_url(a.local_path) or "",
                            "label": a.original_filename or prod.name or "商品实拍图",
                            "kind": "product",
                        })

        normalized_refs, ref_abs_paths = self._resolve_safe_ref_images(raw_refs)

        # 若用户只上传了图片或填写了公司/产品名，自动补齐清晰的中文导演任务描述
        clean_prompt = (user_prompt or "").strip()
        if not clean_prompt:
            parts_desc = []
            if resolved_company:
                parts_desc.append(f"公司/品牌「{resolved_company}」")
            if resolved_product:
                parts_desc.append(f"产品「{resolved_product}」")
            if normalized_refs:
                parts_desc.append(f"已上传的 {len(normalized_refs)} 张真实参考图")
            target_desc = "与".join(parts_desc) or "所提供素材"
            clean_prompt = f"请根据{target_desc}，制作一条 35 秒以内高质感真人实拍品牌宣传广告片（使用 Google Flow omni-1.2-flash 原生带音频直出）。"

        has_brand_or_product = bool(
            product_id is not None or normalized_refs or resolved_company or resolved_product
        )
        routing_text = clean_prompt
        if resolved_company and "公司" not in routing_text and "品牌" not in routing_text:
            routing_text = f"{routing_text} 公司宣传片 {resolved_company}"
        elif normalized_refs and (not any(k in routing_text.lower() for k in ("短剧", "剧情", "故事", "主图", "测款", "带货"))):
            routing_text = f"{routing_text} 产品宣传广告片"

        skill = self.registry.route_skill(
            routing_text,
            explicit_skill=skill_name,
            has_product=bool(product_id is not None or normalized_refs or resolved_product),
        )

        if skill.mode == "tiktok_real_product":
            from app.services.tiktok_product_video import TikTokProductEngine
            return await TikTokProductEngine().start_session(
                db, user_prompt=clean_prompt, product_id=product_id,
                company_name=company_name, product_name=product_name,
                reference_images=reference_images, reference_videos=reference_videos,
            )

        if skill.mode == "motion_graphics":
            from app.services.motion_service import MotionEngine
            return await MotionEngine().start(db, clean_prompt, product_id, {
                "company_name": resolved_company, "product_name": resolved_product,
                "product_description": resolved_product_desc, "brand_guidelines": resolved_brand_guidelines,
                "reference_images": normalized_refs,
            })

        thinking_steps: list[dict[str, Any]] = [
            {
                "time": _now_hms(),
                "step": "load_skill",
                "status": "done",
                "message": f"匹配并加载 Skill：【{skill.title}】({skill.name})，附带 {len(skill.reference_files)} 份规范与 {len(skill.script_files)} 个脚本",
            }
        ]

        visual_dna: dict[str, str] = {}
        if ref_abs_paths:
            primary_kind = str(normalized_refs[0].get("kind") or "product")
            subject_title = resolved_product or resolved_company or "上传产品/品牌"
            visual_dna = await extract_visual_dna_from_paths(
                subject_name=subject_title,
                subject_desc=resolved_product_desc or clean_prompt[:180],
                image_paths=ref_abs_paths[:3],
                provider=self.provider,
                subject_kind=primary_kind,
            )
            thinking_steps.append({
                "time": _now_hms(),
                "step": "extract_visual_dna",
                "status": "done",
                "message": (
                    f"已识别 {len(normalized_refs)} 张上传参考图（{subject_title}）并提取《产品/品牌视觉 DNA 锁》，"
                    f"全片生图与视频将严格还原真实外形与品牌特征"
                ),
            })

        brand_context: dict[str, Any] = {
            "company_name": resolved_company,
            "product_id": product_id,
            "product_name": resolved_product,
            "product_description": resolved_product_desc,
            "brand_guidelines": resolved_brand_guidelines,
            "reference_images": normalized_refs,
            "visual_dna": visual_dna,
        }

        # 先创建 AgentRun 拿 run_id 建隔离会话目录
        run = AgentRun(
            user_prompt=clean_prompt,
            selected_skill=skill.name,
            skill_mode=skill.mode,
            product_id=product_id,
            task_id=None,
            status="WAITING_CONFIRM",
            current_stage="awaiting_plan_confirm",
            plan_json={},
            consistency_audit_json={},
            steps_trace_json=[],
            messages_json=[],
            pending_questions_json=[],
            qa_report_json={},
        )
        db.add(run)
        await db.flush()

        # Step 1: 生成纯故事/漫剧老李分镜蓝图并通过 ConsistencyValidator 5 大铁律校验
        is_laoli = skill.mode == "manju_laoli_director"
        target_segments = 5
        raw_bp, script_model = await self._generate_pure_blueprint(
            clean_prompt,
            segment_count=target_segments,
            is_laoli=is_laoli,
            brand_context=brand_context if has_brand_or_product else None,
            ref_image_paths=ref_abs_paths[:4],
        )
        clean_bp, audit_report = validate_and_repair_drama_blueprint(
            raw_bp, tts_engine=tts_engine, language="zh-CN"
        )
        thinking_steps.append({
            "time": _now_hms(),
            "step": "write_beats",
            "status": "done",
            "message": (
                f"完成{'漫剧老李 ≤40s 广告/宣传片' if is_laoli else '真人实拍'}分镜表《{raw_bp.get('title') or 'AI 视频'}》"
                f"（{len(clean_bp['shots'])} 段 / {len(clean_bp['characters'])} 位角色 / {len(clean_bp['locations'])} 处场景），"
                f"一致性 5 项铁律自检通过（自动修复 {audit_report['auto_fixed_count']} 处潜在漂移）"
            ),
        })

        # 整理紧凑的会话 Workspace Plan（保留 include_product 标记，若用户上传了参考图且模型未显式标 true，则默认在核心展示镜开启）
        raw_shots = clean_bp["shots"]
        any_marked_product = any(bool(s.get("include_product")) for s in raw_shots)
        segments: list[dict[str, Any]] = []
        for s in raw_shots:
            dlgs = s.get("dialogues") or []
            primary_dlg = dlgs[0] if dlgs else {}
            s_idx = int(s["shot_index"])
            inc_prod = bool(s.get("include_product", False))
            if ref_abs_paths and not any_marked_product:
                inc_prod = s_idx in (1, 2, 3, len(raw_shots))
            segments.append({
                "index": s_idx,
                "beat_label": s.get("beat_label") or f"第{s['shot_index']}段",
                "shot_framing": (s.get("shot_framing") or ("ots_reaction" if (len(s.get("character_names") or []) >= 2 and s_idx == 3) else "front_talking")),
                "tension_score": int(s.get("tension_score") or 7),
                "stance_declaration": s.get("stance_declaration") or "",
                "duration_sec": int(s.get("duration_sec", 6)),
                "scene_summary": s.get("scene_summary") or "",
                "character_names": list(s.get("character_names") or []),
                "location_name": s.get("location_name") or "",
                "include_product": inc_prod,
                "bgm_mood": s.get("bgm_mood") or "warm_daily",
                "first_frame_prompt": s.get("first_frame_prompt") or "",
                "last_frame_prompt": s.get("last_frame_prompt") or "",
                "camera_motion_prompt": s.get("camera_motion_prompt") or "smooth cinematic motion",
                "audio_sfx_prompt": s.get("audio_sfx_prompt") or "natural ambience",
                "speaker": primary_dlg.get("speaker") or "",
                "line_text": primary_dlg.get("text") or s.get("narration_text") or "",
                "emotion_tag": primary_dlg.get("emotion_tag") or "natural expressive dialogue",
                "offset_sec": 0.35,
                "audio_duration_sec": 0.0,
                "audio_rel_path": None,
                "audio_url": None,
                "first_frame_rel_path": None,
                "first_frame_url": None,
                "clip_rel_path": None,
                "clip_url": None,
            })

        plan: dict[str, Any] = {
            "title": raw_bp.get("title") or f"《{clean_prompt[:14]}》",
            "skill_name": skill.name,
            "skill_mode": skill.mode,
            "tts_engine": tts_engine,
            "aspect_ratio": "9:16",
            "model_tier": _resolve_video_provider_for_tier(""),
            "audio_sync_mode": "native_audio",
            "live_action_only": not user_explicitly_wants_non_real_style(clean_prompt),
            "delivery_plan": "standard_30s",
            "max_total_duration_sec": int(MAX_LAOLI_DURATION_SEC) if is_laoli else None,
            "brand_context": brand_context,
            "characters": clean_bp["characters"],
            "locations": clean_bp["locations"],
            "segments": segments,
            "usage_logs": [{"stage": "scripting", "model_id": script_model, "cost_usd": 0.002}],
        }

        # Step 2: 立即分角色试配全部台词（默认免费 Edge-TTS，不走 MiniMax 音频，用于实测时长锁轴与降级兜底）
        f0_report, tts_logs = await self._synthesize_all_segment_voices(run.id, plan, tts_engine=tts_engine)
        plan["usage_logs"].extend(tts_logs)
        if is_laoli:
            budget_res = enforce_40s_duration_budget(plan["segments"], max_total_sec=MAX_LAOLI_DURATION_SEC)
            plan["duration_budget"] = budget_res
            thinking_steps.append({
                "time": _now_hms(),
                "step": "enforce_40s_cap",
                "status": "done",
                "message": f"AI 广告片/概念片 ≤40 秒硬预算校验：{budget_res['note']}（默认 Google Flow omni-1.2-flash 原生带音频 + 真人实拍）",
            })

        medians = f0_report.get("speaker_medians") or {}
        voice_summary_parts = [f"{spk} 实测基频约 {hz} Hz" for spk, hz in medians.items()]
        delta_hz = f0_report.get("min_speaker_delta_hz")
        voice_verdict = (
            f"参考音轨已测轴（默认成片将直接使用 Google Flow `omni-1.2-flash` 原生带音频人声，不用 MiniMax 音频；参考试听：{'，'.join(voice_summary_parts)}）"
            + (f"（ΔF0 = {delta_hz} Hz，区分清晰）" if delta_hz is not None and f0_report.get("distinct_ok") else "")
            if voice_summary_parts
            else "剧本分镜与真人角色设定已备好（成片默认使用 Google Flow `omni-1.2-flash` 原生音频）"
        )
        thinking_steps.append({
            "time": _now_hms(),
            "step": "voice_f0_audit",
            "status": "done",
            "message": f"{voice_verdict}；每句台词已用 ffprobe 实测时长锁轴，防尾音截断",
        })

        brand_summary_parts: list[str] = []
        if resolved_company:
            brand_summary_parts.append(f"公司/品牌：**{resolved_company}**")
        if resolved_product:
            brand_summary_parts.append(f"产品：**{resolved_product}**")
        if normalized_refs:
            brand_summary_parts.append(f"已锁定 **{len(normalized_refs)} 张** 上传参考图（含视觉 DNA 与防跑品门禁）")
        brand_intro = f"\n\n📌 已挂载素材：{' ｜ '.join(brand_summary_parts)}。" if brand_summary_parts else ""

        if is_laoli:
            questions, style_cards = build_laoli_front_locks_questions(clean_prompt)
            plan["style_cards"] = style_cards
            total_planned = sum(float(s.get("target_clip_duration_sec") or 0) for s in plan["segments"])
            assistant_text = (
                f"已装载 **漫剧老李 V7.5.0-SLIM（AI 广告片 / 品牌宣传片 / 概念片 · 真人实拍版）**，完成 **{plan['title']}** 的 {len(segments)} 段高质感分镜建档"
                f"（总时长严格压在 **{total_planned:.1f}s ≤ 40s**，默认**真人实拍**拒绝 3D 建模感，视频默认走 **Google Flow `omni-1.2-flash` 原生带音频 0ms 对口型**，不用 MiniMax 音频）。"
                f"{brand_intro}\n\n"
                f"{voice_verdict}。\n\n"
                f"开工前请先确认 **五道前置锁 + 真人实拍画风锁**："
            )
        else:
            questions = _build_plan_questions(default_aspect="9:16")
            assistant_text = (
                f"已按 `{skill.name}` Skill 完成 **{plan['title']}** 的 {len(segments)} 段**真人实拍**分镜与角色建档（拒绝默认 3D/CG，视频默认使用 **Google Flow `omni-1.2-flash` 原生带音频直出**，不用 MiniMax 音频）。"
                f"{brand_intro}\n\n"
                f"{voice_verdict}（如需改某段台词或设定，直接打字告诉我即可）。\n\n"
                f"现在需要你先确认 **三件事**，确认后我将生成真人定妆照、固定空场景与每段锁定首帧："
            )

        elapsed = round(time.perf_counter() - t0, 1)
        messages = [
            {
                "id": "msg_1",
                "role": "user",
                "created_at": _now_hms(),
                "content": clean_prompt,
                "attachments": normalized_refs,
                "company_name": resolved_company,
                "product_name": resolved_product,
            },
            {
                "id": "msg_2",
                "role": "assistant",
                "created_at": _now_hms(),
                "duration_sec": elapsed,
                "content": assistant_text,
                "thinking_steps": thinking_steps,
                "artifacts": [
                    {
                        "type": "beat_sheet",
                        "title": f"{plan['title']} · 剧本分镜与试音表（{len(segments)} 段）",
                        "data": {
                            "title": plan["title"],
                            "brand_context": brand_context if has_brand_or_product else None,
                            "characters": plan["characters"],
                            "locations": plan["locations"],
                            "segments": segments,
                            "f0_report": f0_report,
                        },
                    }
                ],
                "questions": questions,
            },
        ]

        run.plan_json = plan
        run.consistency_audit_json = audit_report
        run.steps_trace_json = thinking_steps
        run.messages_json = messages
        run.pending_questions_json = questions
        await db.commit()
        await db.refresh(run)
        return run

    async def handle_reply(
        self,
        db: AsyncSession,
        run_id: int,
        message: str = "",
        answers: dict[str, str] | None = None,
        reference_images: list[dict[str, Any]] | None = None,
        sync: bool = False,
        reference_videos: list[dict[str, Any]] | None = None,
    ) -> AgentRun:
        """处理用户的选择卡片提交或自由文本修改意见（支持会话中追加产品/公司参考图），推进对话状态机。"""
        run = await db.scalar(select(AgentRun).where(AgentRun.id == run_id))
        if not run:
            raise ValueError("Agent 对话会话不存在")

        if run.skill_mode == "tiktok_real_product":
            from app.services.tiktok_product_video import TikTokProductEngine
            return await TikTokProductEngine().handle_reply(
                db, run_id, message=message, answers=answers,
                reference_images=reference_images, reference_videos=reference_videos, sync=sync,
            )

        answers = answers or {}
        message = (message or "").strip()
        new_refs, new_ref_paths = self._resolve_safe_ref_images(reference_images)
        if not answers and not message and not new_refs:
            raise ValueError("请输入回复内容、上传参考图或选择确认选项")

        if run.skill_mode == "motion_graphics":
            from app.services.motion_service import MotionEngine
            return await MotionEngine().reply(db, run, message, answers, new_refs, sync)

        plan = copy.deepcopy(run.plan_json or {})
        messages = copy.deepcopy(run.messages_json or [])
        trace = copy.deepcopy(run.steps_trace_json or [])
        pending_q = copy.deepcopy(run.pending_questions_json or [])

        # 若用户在对话中追加上传了新的产品/公司参考图，立即合并入 brand_context 并刷新视觉 DNA
        if new_refs:
            bc = dict(plan.get("brand_context") or {})
            existing = list(bc.get("reference_images") or [])
            seen_rel = {str(x.get("rel_path") or "") for x in existing}
            for item in new_refs:
                if item["rel_path"] not in seen_rel:
                    existing.append(item)
                    seen_rel.add(item["rel_path"])
            bc["reference_images"] = existing[:8]
            all_paths = [self.storage.resolve_local_path(x["rel_path"]) for x in bc["reference_images"]]
            all_paths = [p for p in all_paths if p.exists()]
            if all_paths:
                subject_title = bc.get("product_name") or bc.get("company_name") or "上传产品/品牌"
                bc["visual_dna"] = await extract_visual_dna_from_paths(
                    subject_name=str(subject_title),
                    subject_desc=str(bc.get("product_description") or message or run.user_prompt)[:180],
                    image_paths=all_paths[:3],
                    provider=self.provider,
                    subject_kind=str(new_refs[0].get("kind") or "product"),
                )
            plan["brand_context"] = bc
            for seg in plan.get("segments", []):
                if seg.get("index") in (1, 2, 3, len(plan.get("segments", []))):
                    seg["include_product"] = True
            if not message and not answers:
                message = f"已追加上传 {len(new_refs)} 张产品/公司参考图，请在后续画面中严格按此图还原。"

        # ------------------------------------------------------------------
        # 情况 A：用户提交了自由文本修改指令（如「把第4段台词改成：...」「重混 v2」或追加图片）
        # ------------------------------------------------------------------
        if message and not answers:
            return await self._handle_free_text_revision(
                db, run, plan, messages, trace, pending_q, message, attachments=new_refs
            )

        # ------------------------------------------------------------------
        # 情况 B：用户提交了 Phase 1 确认卡（含三项确认卡 或 漫剧老李五道前置锁+画风锁）-> 生成定妆照 + 空场景 + 每段锁定首帧
        # ------------------------------------------------------------------
        if run.current_stage == "awaiting_plan_confirm" and any(
            k in answers for k in ("aspect_ratio", "model_tier", "delivery_plan", "source_type", "seam_mode", "style_lock", "action_tier")
        ):
            user_bubble = _format_answers_bubble(pending_q, answers, extra_note=message)
            messages.append({
                "id": f"msg_{len(messages) + 1}",
                "role": "user",
                "created_at": _now_hms(),
                "content": user_bubble,
            })
            plan["aspect_ratio"] = answers.get("aspect_ratio") or plan.get("aspect_ratio", "9:16")
            if run.skill_mode == "manju_laoli_director":
                plan["source_type"] = answers.get("source_type") or "brand_ad"
                plan["seam_mode"] = answers.get("seam_mode") or "held_end_frame"
                plan["action_tier"] = answers.get("action_tier") or "R2_commercial"
                plan["style_lock"] = answers.get("style_lock") or "auto_recommended"
                plan["style_aesthetic_phrase"] = resolve_style_aesthetic_phrase(
                    plan["style_lock"], plan.get("style_cards") or []
                )
                # 漫剧老李模式默认走 Google Flow omni-1.2-flash 原生带音频视频直出（不默认走 MiniMax）
                plan["model_tier"] = _resolve_video_provider_for_tier("gflow_first")
                plan["max_total_duration_sec"] = int(MAX_LAOLI_DURATION_SEC)
            else:
                plan["model_tier"] = answers.get("model_tier") or plan.get("model_tier") or _resolve_video_provider_for_tier("")
                plan["delivery_plan"] = answers.get("delivery_plan") or plan.get("delivery_plan", "standard_30s")

            run.messages_json = messages
            run.pending_questions_json = []
            run.plan_json = plan
            run.status = "RUNNING"
            run.current_stage = "generating_casting"
            await db.commit()

            if sync:
                return await self._run_phase2_casting_and_frames(db, run.id)
            _register_bg_task(run.id, self._run_phase2_bg(run.id))
            await db.refresh(run)
            return run

        # ------------------------------------------------------------------
        # 情况 C：用户确认 Phase 2（定妆与首帧满意 -> 发起探针或全段视频生成+合成交付）
        # ------------------------------------------------------------------
        next_action = answers.get("next_action")
        if next_action in ("render_all", "probe_first"):
            user_bubble = _format_answers_bubble(pending_q, answers, extra_note=message)
            messages.append({
                "id": f"msg_{len(messages) + 1}",
                "role": "user",
                "created_at": _now_hms(),
                "content": user_bubble,
            })
            run.messages_json = messages
            run.pending_questions_json = []
            run.status = "RENDERING"
            run.current_stage = "rendering_probe" if next_action == "probe_first" else "rendering_video"
            await db.commit()

            probe_only = next_action == "probe_first"
            if sync:
                return await self._run_phase3_video_and_deliver(db, run.id, probe_only=probe_only)
            _register_bg_task(run.id, self._run_phase3_bg(run.id, probe_only=probe_only))
            await db.refresh(run)
            return run

        # 兜底当作自由文本处理
        return await self._handle_free_text_revision(db, run, plan, messages, trace, pending_q, message or json.dumps(answers, ensure_ascii=False))

    async def _handle_free_text_revision(
        self,
        db: AsyncSession,
        run: AgentRun,
        plan: dict[str, Any],
        messages: list[dict[str, Any]],
        trace: list[dict[str, Any]],
        pending_q: list[dict[str, Any]],
        user_text: str,
        attachments: list[dict[str, Any]] | None = None,
    ) -> AgentRun:
        """处理用户自然语言局部修改：修改指定段落台词并仅重配该句、本地重混 v2 或记录补充指导与追加参考图。"""
        t0 = time.perf_counter()
        messages.append({
            "id": f"msg_{len(messages) + 1}",
            "role": "user",
            "created_at": _now_hms(),
            "content": user_text,
            "attachments": attachments or [],
        })
        steps: list[dict[str, Any]] = []

        # 若当前会话处于 FAILED / CANCELLED 状态，且用户回复「继续 / 重试 / 断点续跑 / 恢复」，直接触发断点续跑（保留已完成素材）
        if run.status in ("FAILED", "CANCELLED") and re.search(
            r"(继续|重试|断点续跑|接着生成|恢复生成|重新尝试|resume|retry)",
            user_text,
            re.IGNORECASE,
        ):
            return await self.resume_failed_session(db=db, run_id=run.id, sync=False)

        # 匹配「把第N段台词改成：XXX」/「第N段改成XXX」
        m_line = re.search(
            r"第\s*(\d+)\s*(?:段|镜|幕)[^：:\n]*?(?:改成|改为|换成|修改为)[：:\s]*[「“\"']?(.+?)[」”\"']?$",
            user_text,
        )
        if m_line:
            seg_idx = int(m_line.group(1))
            new_line = m_line.group(2).strip()
            target = next((s for s in plan.get("segments", []) if s["index"] == seg_idx), None)
            if target:
                old_line = target.get("line_text", "")
                target["line_text"] = new_line
                f0_report, tts_logs = await self._synthesize_all_segment_voices(
                    run.id, plan, tts_engine=plan.get("tts_engine", "gemini_tts"), only_segment_index=seg_idx
                )
                plan.setdefault("usage_logs", []).extend(tts_logs)
                steps.append({
                    "time": _now_hms(),
                    "step": "revise_line",
                    "status": "done",
                    "message": f"已仅重配第 {seg_idx} 段台词（{old_line} -> {new_line}），ffprobe 实测时长 {target['audio_duration_sec']}s，ΔF0={f0_report.get('min_speaker_delta_hz')}Hz",
                })
                reply_text = (
                    f"已为你局部更新 **第 {seg_idx} 段** 台词并重新配音（未改动其他段落，几乎零成本）：\n"
                    f"- 原台词：{old_line}\n"
                    f"- 新台词：**{new_line}**（实测时长 `{target['audio_duration_sec']}s`）\n\n"
                    f"确认无误后，请直接点击下方选项继续："
                )
            else:
                reply_text = f"未找到第 {seg_idx} 段，当前剧本共有 {len(plan.get('segments', []))} 段。"
        elif any(k in user_text for k in ("重混", "重新混音", "v2", "V2")) and run.current_stage == "completed":
            # 本地 ¥0 重新混音
            return await self._run_phase3_video_and_deliver(db, run.id, probe_only=False, remix_only=True)
        elif re.search(r"第\s*(\d+)\s*(?:段|镜|幕).*(口型|对口型|重生成|重画动作|动作|提前|延后|时间)", user_text) and run.current_stage == "completed":
            m_rw = re.search(r"第\s*(\d+)\s*(?:段|镜|幕)", user_text)
            seg_i = int(m_rw.group(1)) if m_rw else 1
            if any(k in user_text for k in ("口型", "对口型")):
                return await self.rework_shot(db, run.id, seg_i, "lip_sync", instruction=user_text, sync=False)
            if any(k in user_text for k in ("重生成", "重画动作", "动作")):
                return await self.rework_shot(db, run.id, seg_i, "regenerate_action", instruction=user_text, sync=False)
            # 时间偏移剪辑
            m_sec = re.search(r"(\d+(?:\.\d+)?)\s*(?:秒|s)", user_text)
            delta = float(m_sec.group(1)) if m_sec else 0.2
            cur_seg = next((s for s in plan.get("segments", []) if s["index"] == seg_i), None)
            cur_lead = float((cur_seg or {}).get("lead_pause_sec") or 0.35)
            new_lead = max(0.05, round(cur_lead - delta, 2)) if "提前" in user_text else min(2.0, round(cur_lead + delta, 2))
            return await self.rework_shot(db, run.id, seg_i, "timing_trim", lead_pause_sec=new_lead, sync=True)
        else:
            # 通用导演指令记录
            notes = list(plan.get("director_notes") or [])
            notes.append(user_text)
            plan["director_notes"] = notes
            steps.append({
                "time": _now_hms(),
                "step": "record_note",
                "status": "done",
                "message": f"已将你的导演微调要求写入制片上下文：{user_text[:60]}",
            })
            reply_text = (
                f"收到！已记录你的补充要求：**「{user_text}」**，将在接下来的定妆/生成步骤中严格执行。\n\n"
                f"你也可以直接说「把第4段台词改成：……」做单句精准修改，或点击下方选项继续推进："
            )

        trace.extend(steps)
        messages.append({
            "id": f"msg_{len(messages) + 1}",
            "role": "assistant",
            "created_at": _now_hms(),
            "duration_sec": round(time.perf_counter() - t0, 1),
            "content": reply_text,
            "thinking_steps": steps,
            "artifacts": [
                {
                    "type": "beat_sheet",
                    "title": f"{plan.get('title', '短剧')} · 最新剧本分镜与试音表",
                    "data": {
                        "title": plan.get("title", ""),
                        "characters": plan.get("characters", []),
                        "locations": plan.get("locations", []),
                        "segments": plan.get("segments", []),
                        "f0_report": plan.get("f0_report") or {},
                    },
                }
            ],
            "questions": pending_q,
        })

        run.plan_json = plan
        run.steps_trace_json = trace
        run.messages_json = messages
        await db.commit()
        await db.refresh(run)
        return run

    async def _run_phase2_bg(self, run_id: int) -> None:
        async with get_session_factory()() as db:
            try:
                await self._run_phase2_casting_and_frames(db, run_id)
            except asyncio.CancelledError:
                logger.info("Phase 2 后台任务已被用户主动取消 (run_id=%s)", run_id)
            except Exception as exc:
                if await _is_run_cancelled(db, run_id):
                    return
                logger.exception("Phase 2 定妆与首帧锁定失败 (run_id=%s): %s", run_id, exc)
                run = await db.scalar(select(AgentRun).where(AgentRun.id == run_id))
                if run and run.status != "CANCELLED":
                    msgs = list(run.messages_json or [])
                    msgs.append({
                        "id": f"msg_{len(msgs) + 1}",
                        "role": "assistant",
                        "created_at": _now_hms(),
                        "content": f"生成定妆照/首帧时遇到异常：`{exc}`。请检查 API 额度或重新尝试。",
                    })
                    run.messages_json = msgs
                    run.status = "FAILED"
                    await db.commit()

    async def _run_phase2_casting_and_frames(self, db: AsyncSession, run_id: int) -> AgentRun:
        """Turn 2：按一致性 5 铁律生成角色定妆照 + 固定空场景图 + 每段锁定首帧（严禁纯文生漂移）。"""
        t0 = time.perf_counter()
        run = await db.scalar(select(AgentRun).where(AgentRun.id == run_id))
        if not run:
            raise ValueError("会话不存在")

        plan = copy.deepcopy(run.plan_json or {})
        messages = copy.deepcopy(run.messages_json or [])
        trace = copy.deepcopy(run.steps_trace_json or [])
        aspect_ratio = plan.get("aspect_ratio") or "9:16"
        model_tier = plan.get("model_tier") or "minimax_first"
        cast_dir = self._run_dir(run_id) / "casting"
        frames_dir = self._run_dir(run_id) / "frames"
        cast_dir.mkdir(parents=True, exist_ok=True)
        frames_dir.mkdir(parents=True, exist_ok=True)

        # 按用户选择的模型档位临时调整路由优先级（尊重用户的显式选择！）
        provider = GenAIProvider()
        provider.settings = provider.settings.model_copy(
            update={"media_provider_priority": _resolve_provider_priority_for_tier(model_tier)}
        )

        steps: list[dict[str, Any]] = []
        usage_logs = list(plan.get("usage_logs") or [])
        char_path_map: dict[str, Path] = {}
        loc_path_map: dict[str, Path] = {}

        # 2.1 生成每位出镜角色 9:16 定妆照（默认强锁真实人类演员实拍，拒绝 3D/CG/塑料感）
        live_action_only = bool(plan.get("live_action_only", True))
        realism_prefix = f"{LIVE_ACTION_REALISM_LOCK} " if live_action_only else ""
        for idx, ch in enumerate(plan.get("characters", []), start=1):
            if ch.get("role_type") == "narrator":
                continue
            p_out = cast_dir / f"char_{idx:02d}.jpg"
            prompt = (
                f"{realism_prefix}Character casting reference portrait, clean studio/film key lighting, front three-quarter view, "
                f"no text, no watermark. {ch.get('appearance_prompt') or ch['name']}"
            )
            img_bytes, meta = await provider.generate_keyframe(
                prompt=prompt,
                ref_image_paths=[],
                aspect_ratio=aspect_ratio,
                resolution="720p",
                prompt_mode="casting",
                image_provider_override="auto",
            )
            p_out.write_bytes(img_bytes)
            rel = f"agent_sessions/run_{run_id}/casting/{p_out.name}"
            ch["portrait_rel_path"] = rel
            ch["portrait_url"] = self.storage.to_media_url(rel)
            char_path_map[ch["name"]] = p_out
            usage_logs.append({"stage": "casting", "model_id": meta.model_id, "cost_usd": 0.0 if (meta.model_id or "").startswith("gflow:") else 0.04})

        steps.append({
            "time": _now_hms(),
            "step": "generate_casting",
            "status": "done",
            "message": f"已生成 {len(char_path_map)} 张真人角色定妆照（全片人脸/服装永久锁死）",
        })

        # 2.2 生成固定空场景参考图（若用户上传了公司实景/场景图，直接作为参考锚点融入场景！）
        brand_ref_paths, scene_ref_paths = self._collect_brand_ref_paths(plan)
        brand_ctx = plan.get("brand_context") or {}
        for idx, loc in enumerate(plan.get("locations", []), start=1):
            l_out = cast_dir / f"loc_{idx:02d}.jpg"
            loc_refs = scene_ref_paths[:2]
            loc_ref_hint = (
                " Preserve the architectural mood, brand interior tone, and key visual cues from the attached company/scene reference photo(s)."
                if loc_refs
                else ""
            )
            prompt = (
                f"{realism_prefix}Empty film location establishing reference shot, NO people, NO characters, no text, "
                f"consistent lighting and architecture.{loc_ref_hint} {loc.get('location_prompt') or loc['name']}"
            )
            img_bytes, meta = await provider.generate_keyframe(
                prompt=prompt,
                ref_image_paths=loc_refs,
                aspect_ratio=aspect_ratio,
                resolution="720p",
                prompt_mode="casting",
                image_provider_override="auto",
            )
            l_out.write_bytes(img_bytes)
            rel = f"agent_sessions/run_{run_id}/casting/{l_out.name}"
            loc["reference_rel_path"] = rel
            loc["reference_image_url"] = self.storage.to_media_url(rel)
            loc_path_map[loc["name"]] = l_out
            usage_logs.append({"stage": "casting", "model_id": meta.model_id, "cost_usd": 0.0 if (meta.model_id or "").startswith("gflow:") else 0.04})

        steps.append({
            "time": _now_hms(),
            "step": "generate_locations",
            "status": "done",
            "message": f"已生成 {len(loc_path_map)} 张固定空场景参考图（杜绝跨段串场）",
        })

        # 2.3 为每一个分镜生成锁定首帧（说话人排 refs[0]，并自动绑定上传的产品/公司参考图 + M2 一致性门禁！）
        style_phrase = (plan.get("style_aesthetic_phrase") or "").strip()
        extra_style_parts: list[str] = []
        if live_action_only:
            extra_style_parts.append(LIVE_ACTION_REALISM_LOCK)
        if style_phrase:
            extra_style_parts.append(f"Visual style lock: {style_phrase}")
        extra_style_str = " ".join(extra_style_parts)
        subject_name_qc = (
            str(brand_ctx.get("product_name") or "").strip()
            or str(brand_ctx.get("company_name") or "").strip()
            or "上传产品"
        )
        m2_redraw_count = 0
        for seg in plan.get("segments", []):
            if await _is_run_cancelled(db, run_id):
                raise asyncio.CancelledError("用户已手动结束任务")
            refs, frame_prompt = build_segment_first_frame_refs_and_prompt(
                seg=seg,
                plan=plan,
                char_path_map=char_path_map,
                loc_path_map=loc_path_map,
                extra_instruction=extra_style_str,
                brand_ref_paths=brand_ref_paths,
            )
            f_out = frames_dir / f"seg_{seg['index']:02d}_first.jpg"
            img_bytes, meta = await provider.generate_keyframe(
                prompt=frame_prompt,
                ref_image_paths=refs,
                aspect_ratio=aspect_ratio,
                resolution="720p",
                prompt_mode="drama",
                image_provider_override="auto",
            )
            f_out.write_bytes(img_bytes)

            # M2 实物一致性视觉门禁：对含上传产品图的首帧执行自动比对，跑品即原地重绘一次
            if brand_ref_paths and bool(seg.get("include_product", False)):
                qc = await audit_frame_product_consistency(
                    product_ref_paths=brand_ref_paths[:2],
                    generated_frame_path=f_out,
                    product_name=subject_name_qc,
                    visual_dna=brand_ctx.get("visual_dna") or None,
                    provider=provider,
                )
                if not qc.get("passed", True) and qc.get("fix_instruction"):
                    logger.warning(
                        "Agent run#%s 第 %s 镜 M2 锁品未通过 (score=%s): %s -> 自动原地重绘",
                        run_id, seg["index"], qc.get("score"), qc.get("mismatch_reason"),
                    )
                    retry_bytes, retry_meta = await provider.generate_keyframe(
                        prompt=frame_prompt,
                        ref_image_paths=refs,
                        aspect_ratio=aspect_ratio,
                        resolution="720p",
                        refine_instruction=f"CRITICAL PRODUCT SHAPE FIX: {qc['fix_instruction']}",
                        prompt_mode="drama",
                        image_provider_override="auto",
                    )
                    f_out.write_bytes(retry_bytes)
                    meta = retry_meta
                    m2_redraw_count += 1

            rel = f"agent_sessions/run_{run_id}/frames/{f_out.name}"
            seg["first_frame_rel_path"] = rel
            seg["first_frame_url"] = self.storage.to_media_url(rel)
            usage_logs.append({"stage": "keyframe", "model_id": meta.model_id, "cost_usd": 0.0 if (meta.model_id or "").startswith("gflow:") else 0.04})

            # 对含上传产品图的分镜同步生成【产品锁定尾帧】（锚定首帧 + 官方产品图 + M2 门禁），供视频阶段首尾双帧几何钉死防变形！
            if brand_ref_paths and bool(seg.get("include_product", False)):
                await self._ensure_segment_locked_last_frame(
                    run_id=run_id,
                    seg=seg,
                    plan=plan,
                    provider=provider,
                    char_path_map=char_path_map,
                    loc_path_map=loc_path_map,
                    brand_ref_paths=brand_ref_paths,
                    usage_logs=usage_logs,
                    extra_style_str=extra_style_str,
                    force_redraw=True,
                )

        locked_end_cnt = sum(1 for s in plan.get("segments", []) if s.get("last_frame_rel_path"))
        steps.append({
            "time": _now_hms(),
            "step": "lock_first_frames",
            "status": "done",
            "message": (
                f"已完成全部 {len(plan.get('segments', []))} 段锁定首帧生成（100% 绑定说话人定妆照、空场景"
                + (
                    f"与 {len(brand_ref_paths)} 张上传产品/品牌参考图，同步锁定 {locked_end_cnt} 镜产品尾帧双锚点，M2 自动纠偏 {m2_redraw_count} 镜）"
                    if brand_ref_paths
                    else "，0 纯文生漂移）"
                )
            ),
        })

        # 若为漫剧老李模式，同步编译并落盘《七段式工业投喂稿》
        phase2_artifacts: list[dict[str, Any]] = [
            {
                "type": "casting_gallery",
                "title": f"{plan.get('title', '短剧')} · 定妆照、固定场景与每段锁定首帧",
                "data": {
                    "characters": plan.get("characters", []),
                    "locations": plan.get("locations", []),
                    "segments": plan.get("segments", []),
                },
            }
        ]
        if run.skill_mode == "manju_laoli_director":
            feed_md = build_laoli_seven_section_feed_md(plan)
            plan["seven_section_feed_md"] = feed_md
            feed_rel = f"agent_sessions/run_{run_id}/laoli_seven_section_feed.md"
            self.storage.resolve_local_path(feed_rel).write_text(feed_md, encoding="utf-8")
            plan["seven_section_feed_url"] = self.storage.to_media_url(feed_rel)
            steps.append({
                "time": _now_hms(),
                "step": "compile_laoli_feed",
                "status": "done",
                "message": "已按漫剧老李七段式规范编译《工业投喂稿 & 素材接线单》（零导演人名转译）",
            })
            phase2_artifacts.append({
                "type": "laoli_feed",
                "title": f"{plan.get('title', '短剧')} · 漫剧老李七段式投喂稿（≤40秒）",
                "data": {"markdown": feed_md, "style_aesthetic_phrase": style_phrase},
            })

        plan["usage_logs"] = usage_logs
        trace.extend(steps)
        next_questions = _build_casting_confirm_questions()
        elapsed = round(time.perf_counter() - t0, 1)

        img_models = sorted({u["model_id"] for u in usage_logs if u["stage"] in ("casting", "keyframe")})
        used_hint = "、".join(f"`{m}`" for m in img_models)

        if plan.get("delivery_plan") == "casting_only":
            content = (
                f"角色定妆照、固定空场景与全部 {len(plan.get('segments', []))} 段锁定首帧已生成完毕（实际使用模型：{used_hint}），"
                f"按你的要求暂未提交付费视频生成。审图满意后可随时点击下方按钮进入视频生成："
            )
        else:
            content = (
                f"真人角色定妆照、固定空场景与全部 {len(plan.get('segments', []))} 段锁定首帧已生成完毕（实际使用模型：{used_hint}）。\n\n"
                f"请先目检下方每段人物面容、服装与场景是否一致（任一卡片均可直接点击「修改/重画/换图」）；满意后点击确认，我将立即使用 **Google Flow `omni-1.2-flash`** 原生带音频直出分段视频并逐镜对齐合成成片："
            )

        messages.append({
            "id": f"msg_{len(messages) + 1}",
            "role": "assistant",
            "created_at": _now_hms(),
            "duration_sec": elapsed,
            "content": content,
            "thinking_steps": steps,
            "artifacts": phase2_artifacts,
            "questions": next_questions,
        })

        run.plan_json = plan
        run.steps_trace_json = trace
        run.messages_json = messages
        run.pending_questions_json = next_questions
        run.status = "WAITING_CONFIRM"
        run.current_stage = "awaiting_render_confirm"
        await db.commit()
        await db.refresh(run)
        return run

    async def _run_phase3_bg(self, run_id: int, probe_only: bool = False) -> None:
        async with get_session_factory()() as db:
            try:
                await self._run_phase3_video_and_deliver(db, run_id, probe_only=probe_only)
            except asyncio.CancelledError:
                logger.info("Phase 3 后台任务已被用户主动取消 (run_id=%s)", run_id)
            except Exception as exc:
                if await _is_run_cancelled(db, run_id):
                    return
                logger.exception("Phase 3 视频生成与合成失败 (run_id=%s): %s", run_id, exc)
                run = await db.scalar(select(AgentRun).where(AgentRun.id == run_id))
                if run and run.status != "CANCELLED":
                    msgs = list(run.messages_json or [])
                    msgs.append({
                        "id": f"msg_{len(msgs) + 1}",
                        "role": "assistant",
                        "created_at": _now_hms(),
                        "content": f"分段视频生成或成片合成失败：`{exc}`。已完成的前置素材已完整保留，排查后可继续。",
                    })
                    run.messages_json = msgs
                    run.status = "FAILED"
                    await db.commit()

    async def _run_phase3_video_and_deliver(
        self,
        db: AsyncSession,
        run_id: int,
        probe_only: bool = False,
        remix_only: bool = False,
    ) -> AgentRun:
        """Turn 3：分段视频生成（MiniMax 优先 -> Google 回退）+ align_and_mux.py 零漂移合成 + check_mix + f0_check + 交付报告。"""
        t0 = time.perf_counter()
        run = await db.scalar(select(AgentRun).where(AgentRun.id == run_id))
        if not run:
            raise ValueError("会话不存在")

        plan = copy.deepcopy(run.plan_json or {})
        messages = copy.deepcopy(run.messages_json or [])
        trace = copy.deepcopy(run.steps_trace_json or [])
        usage_logs = list(plan.get("usage_logs") or [])
        aspect_ratio = plan.get("aspect_ratio") or "9:16"
        model_tier = plan.get("model_tier") or _resolve_video_provider_for_tier("")
        resolved_vp = _resolve_video_provider_for_tier(model_tier)
        width, height = _aspect_to_dimensions(aspect_ratio, "720p")

        clips_dir = self._run_dir(run_id) / "clips"
        videos_dir = self._run_dir(run_id) / "videos"
        clips_dir.mkdir(parents=True, exist_ok=True)
        videos_dir.mkdir(parents=True, exist_ok=True)

        provider = GenAIProvider()
        provider.settings = provider.settings.model_copy(
            update={"media_provider_priority": _resolve_provider_priority_for_tier(model_tier)}
        )

        steps: list[dict[str, Any]] = []
        segments = plan.get("segments", [])
        target_segments = segments[:1] if probe_only else segments

        # 规则 2：按声音安排镜头——将说话人、台词、情绪与开口/停顿精确时长注入视频生成提示词，确保画面动作与声音严丝合缝
        if not remix_only:
            for seg in target_segments:
                if await _is_run_cancelled(db, run_id):
                    raise asyncio.CancelledError("用户已手动结束任务")
                clip_out = clips_dir / f"clip_{seg['index']:02d}.mp4"
                # 已生成过的探针段或断点续跑前已落盘的分段视频自动复用，绝不重复扣费！
                if clip_out.exists() and clip_out.stat().st_size > 1024:
                    if not seg.get("clip_rel_path"):
                        seg["clip_rel_path"] = f"agent_sessions/run_{run_id}/clips/{clip_out.name}"
                        seg["clip_url"] = self.storage.to_media_url(seg["clip_rel_path"])
                    continue
                first_rel = seg.get("first_frame_rel_path")
                if not first_rel:
                    raise RuntimeError(f"第 {seg['index']} 段缺少锁定首帧")
                first_abs = self.storage.resolve_local_path(first_rel)

                timing = compute_audio_first_timing(
                    audio_duration_sec=float(seg.get("audio_duration_sec") or 0.0),
                    lead_pause_sec=float(seg.get("lead_pause_sec") if seg.get("lead_pause_sec") is not None else 0.35),
                    tail_pause_sec=float(seg.get("tail_pause_sec") if seg.get("tail_pause_sec") is not None else 0.55),
                )
                req_dur = max(int(seg.get("duration_sec") or 6), timing["request_video_duration_sec"])
                seg["duration_sec"] = req_dur
                seg["target_clip_duration_sec"] = timing["target_clip_duration_sec"]

                use_static = model_tier == "hybrid_save" and seg["index"] not in (1, 3, 5)
                if use_static:
                    await asyncio.to_thread(
                        render_ken_burns_clip,
                        first_abs,
                        clip_out,
                        req_dur,
                        width,
                        height,
                        "zoom_in" if seg["index"] % 2 == 0 else "pan_right",
                    )
                    used_model = "ffmpeg:ken_burns"
                else:
                    meta = await self._generate_segment_video_with_m3_qc(
                        run_id=run_id,
                        seg=seg,
                        plan=plan,
                        provider=provider,
                        first_abs=first_abs,
                        clip_out=clip_out,
                        req_dur=req_dur,
                        timing=timing,
                        aspect_ratio=aspect_ratio,
                        resolved_vp=resolved_vp,
                        usage_logs=usage_logs,
                        steps=steps,
                    )
                    used_model = meta.model_id
                    seg["has_native_audio"] = bool(
                        getattr(meta, "has_native_audio", False)
                        or (used_model or "").startswith(("gemini-omni", "fallback:gemini-omni"))
                    )

                seg["clip_rel_path"] = f"agent_sessions/run_{run_id}/clips/{clip_out.name}"
                seg["clip_url"] = self.storage.to_media_url(seg["clip_rel_path"])
                billed_vid_cost = 0.0 if (use_static or (used_model or "").startswith("gflow:")) else 0.18
                usage_logs.append({"stage": "video", "model_id": used_model, "cost_usd": billed_vid_cost})
                steps.append({
                    "time": _now_hms(),
                    "step": f"render_seg_{seg['index']}",
                    "status": "done",
                    "message": (
                        f"第 {seg['index']} 段按声画脚本生成完成（模型：{used_model}，"
                        f"说话人：{seg.get('speaker') or '无'}，目标镜长：{timing['target_clip_duration_sec']}s）"
                    ),
                })
                # 逐段增量持久化至数据库：若后续分段异常失败，已完成分段绝不丢失，断点续跑可直接跳过！
                plan["usage_logs"] = usage_logs
                run.plan_json = copy.deepcopy(plan)
                await db.commit()

        # 若仅跑第 1 段探针：同步做第 1 镜逐镜对齐，返回带同步声音的探针试看卡片
        if probe_only:
            seg0 = segments[0]
            aligned_dir = self._run_dir(run_id) / "aligned" / f"seg_{seg0['index']:02d}"
            aud0 = self.storage.resolve_local_path(seg0["audio_rel_path"]) if seg0.get("audio_rel_path") else None
            al0 = await asyncio.to_thread(
                align_single_shot,
                self.storage.resolve_local_path(seg0["clip_rel_path"]),
                aud0,
                aligned_dir,
                seg0["index"],
                width,
                height,
                float(seg0.get("lead_pause_sec") if seg0.get("lead_pause_sec") is not None else 0.35),
                float(seg0.get("tail_pause_sec") if seg0.get("tail_pause_sec") is not None else 0.55),
                float(seg0.get("video_trim_start_sec") or 0.0),
            )
            al_rel = f"agent_sessions/run_{run_id}/aligned/seg_{seg0['index']:02d}/{Path(al0['aligned_preview_path']).name}"
            seg0["aligned_clip_rel_path"] = al_rel
            seg0["aligned_clip_url"] = self.storage.to_media_url(al_rel)
            seg0["exact_duration_sec"] = al0["exact_duration_sec"]
            seg0["shot_av_drift_sec"] = al0["shot_av_drift_sec"]
            seg0["sync_status"] = al0["sync_status"]

            plan["usage_logs"] = usage_logs
            trace.extend(steps)
            probe_q = [
                {
                    "id": "next_action",
                    "question": "第 1 段探针已完成单镜音画对齐，是否继续生成剩余段落并逐镜对齐拼成全片？",
                    "options": [
                        {"value": "render_all", "label": "音画与画质满意，继续生成剩余段落并拼成完整成片（复用第1段不重复扣费）", "recommended": True},
                    ],
                }
            ]
            messages.append({
                "id": f"msg_{len(messages) + 1}",
                "role": "assistant",
                "created_at": _now_hms(),
                "duration_sec": round(time.perf_counter() - t0, 1),
                "content": f"第 1 段探针视频已完成逐镜音画对齐（精确时长 `{al0['exact_duration_sec']}s`，单镜漂移 `{al0['shot_av_drift_sec']}s`）！请试看确认：",
                "thinking_steps": steps,
                "artifacts": [
                    {
                        "type": "probe_preview",
                        "title": "第 1 段探针（逐镜音画对齐版）试看",
                        "data": {"segment": seg0},
                    }
                ],
                "questions": probe_q,
            })
            run.plan_json = plan
            run.steps_trace_json = trace
            run.messages_json = messages
            run.pending_questions_json = probe_q
            run.status = "WAITING_CONFIRM"
            run.current_stage = "awaiting_render_confirm"
            await db.commit()
            await db.refresh(run)
            return run

        # 规则 3：逐镜独立对齐（每镜精确精剪/补帧到 lead+aud+tail、逐句 loudnorm I=-19、输出单镜预览 aligned_seg_XX.mp4）
        aligned_results, stitched, mix_report, f0_report, qa_report, version_num = await self._align_and_stitch_all_shots(
            db=db,
            run=run,
            plan=plan,
            usage_logs=usage_logs,
            width=width,
            height=height,
            aspect_ratio=aspect_ratio,
            model_tier=model_tier,
            steps=steps,
        )

        plan["usage_logs"] = usage_logs
        plan["f0_report"] = f0_report
        trace.extend(steps)

        elapsed = round(time.perf_counter() - t0, 1)
        messages.append({
            "id": f"msg_{len(messages) + 1}",
            "role": "assistant",
            "created_at": _now_hms(),
            "duration_sec": elapsed,
            "content": (
                f"🎉 **{plan.get('title', '短剧')}** 第 v{version_num} 版成片已通过「逐镜对齐 → 零漂移拼片」验收交付！\n\n"
                f"- 成片时长：`{mix_report['video_duration_sec']}s`（`{aspect_ratio}`）｜ **全片音画漂移：`{stitched['av_drift_sec']}s`**（{len(aligned_results)} 镜均已独立对齐）\n"
                f"- 角色声学反差 ΔF0：`{f0_report.get('min_speaker_delta_hz')} Hz` ｜ 定妆锁定率：`{qa_report['portrait_coverage_pct']}%`\n"
                f"- 下方可逐镜试看每个单镜的音画效果；若任一镜头不满意，可直接点击该镜的 **「时间微调剪辑(¥0) / 口型同步 / 动作重生成」** 进行局部返工，不重跑其他合格镜头！"
            ),
            "thinking_steps": steps,
            "artifacts": [
                {
                    "type": "video_delivery",
                    "title": f"{plan.get('title', '短剧')} · 成片交付（v{version_num} · 逐镜对齐版）与局部返工台",
                    "data": {
                        "video_url": qa_report["video_url"],
                        "version": version_num,
                        "qa_report": qa_report,
                        "segments": segments,
                    },
                }
            ],
            "questions": [],
        })

        run.plan_json = plan
        run.steps_trace_json = trace
        run.messages_json = messages
        run.pending_questions_json = []
        run.qa_report_json = qa_report
        run.status = "COMPLETED"
        run.current_stage = "completed"
        await db.commit()
        await db.refresh(run)
        return run

    async def _align_and_stitch_all_shots(
        self,
        db: AsyncSession,
        run: AgentRun,
        plan: dict[str, Any],
        usage_logs: list[dict[str, Any]],
        width: int,
        height: int,
        aspect_ratio: str,
        model_tier: str,
        steps: list[dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any], int]:
        """规则 3 核心：对所有分镜执行逐镜校正对齐 -> 零累计偏移拼接成全片 -> check_mix & f0_check & 交付偏差报告。"""
        run_id = run.id
        segments = plan.get("segments", [])
        if plan.get("max_total_duration_sec"):
            enforce_40s_duration_budget(segments, max_total_sec=float(plan["max_total_duration_sec"]))
        videos_dir = self._run_dir(run_id) / "videos"
        videos_dir.mkdir(parents=True, exist_ok=True)

        aligned_results: list[dict[str, Any]] = []
        manifest_clips: list[dict[str, Any]] = []
        speaker_groups: dict[str, list[str]] = {}

        plan_sync_mode = (plan.get("audio_sync_mode") or "native_audio").strip().lower()
        for seg in segments:
            clip_abs = self.storage.resolve_local_path(seg["clip_rel_path"])
            aud_abs = self.storage.resolve_local_path(seg["audio_rel_path"]) if seg.get("audio_rel_path") else None
            if aud_abs and not aud_abs.exists():
                aud_abs = None

            lead_p = float(seg.get("lead_pause_sec") if seg.get("lead_pause_sec") is not None else 0.35)
            tail_p = float(seg.get("tail_pause_sec") if seg.get("tail_pause_sec") is not None else 0.55)
            manual_override = bool(seg.get("manual_timing_override", False))
            trim_s = float(seg.get("video_trim_start_sec") or 0.0) if manual_override else 0.0
            if manual_override:
                eff_mode = "tts_fixed"
            elif plan_sync_mode == "native_audio" and seg.get("has_native_audio") is False:
                # 若该单镜因 Flow 审核误报自动切换了静音 veo-lite，则仅对该镜自动混入兜底配音，绝不出静音镜！
                eff_mode = "auto_lip_align"
            else:
                eff_mode = plan_sync_mode
            shot_dir = self._run_dir(run_id) / "aligned" / f"seg_{seg['index']:02d}"

            al = await asyncio.to_thread(
                align_single_shot,
                clip_abs,
                aud_abs,
                shot_dir,
                seg["index"],
                width,
                height,
                lead_p,
                tail_p,
                trim_s,
                25,
                eff_mode,
            )
            al_rel = f"agent_sessions/run_{run_id}/aligned/seg_{seg['index']:02d}/{Path(al['aligned_preview_path']).name}"
            seg["aligned_clip_rel_path"] = al_rel
            seg["aligned_clip_url"] = self.storage.to_media_url(al_rel)
            seg["exact_duration_sec"] = al["exact_duration_sec"]
            seg["shot_av_drift_sec"] = al["shot_av_drift_sec"]
            seg["sync_status"] = al["sync_status"]
            seg["lead_pause_sec"] = al["lead_pause_sec"]
            seg["tail_pause_sec"] = al["tail_pause_sec"]
            seg["offset_sec"] = al["lead_pause_sec"]
            seg["video_trim_start_sec"] = al["video_trim_start_sec"]
            seg["auto_trim_start_sec"] = al.get("auto_trim_start_sec", 0.0)
            seg["video_pts_multiplier"] = al.get("video_pts_multiplier", 1.0)
            seg["native_speech_start_sec"] = al.get("native_speech_start_sec")
            seg["native_speech_end_sec"] = al.get("native_speech_end_sec")
            seg["used_native_audio"] = bool(al.get("used_native_audio", False))
            seg["audio_sync_mode"] = al.get("audio_sync_mode", eff_mode)
            aligned_results.append(al)

            lines = []
            if aud_abs:
                lines.append({
                    "audio": str(aud_abs),
                    "speaker": seg.get("speaker") or "",
                    "offset": al["lead_pause_sec"],
                    "gain": -1.0,
                    "normalize": True,
                })
                if seg.get("speaker"):
                    speaker_groups.setdefault(seg["speaker"], []).append(str(aud_abs))
            manifest_clips.append({"file": al["norm_video_path"], "lines": lines})

        steps.append({
            "time": _now_hms(),
            "step": "align_per_shot",
            "status": "done",
            "message": (
                f"已完成全部 {len(aligned_results)} 镜逐镜独立对齐（精确裁剪/补帧覆盖完整台词，"
                f"最大单镜漂移 {max((r['shot_av_drift_sec'] for r in aligned_results), default=0.0)}s）"
            ),
        })

        bgm_row = await db.scalar(
            select(BgmTrack)
            .where(BgmTrack.is_active.is_(True), ~BgmTrack.mood_tag.startswith("sfx_"))
            .order_by(BgmTrack.id.asc())
            .limit(1)
        )
        bgm_abs = (
            self.storage.resolve_local_path(bgm_row.file_path)
            if bgm_row and bgm_row.file_path
            else None
        )
        if bgm_abs and not bgm_abs.exists():
            bgm_abs = None

        version_num = int(plan.get("delivery_version") or 0) + 1
        plan["delivery_version"] = version_num
        out_name = f"final_v{version_num}.mp4"
        out_abs = videos_dir / out_name
        out_rel = f"agent_sessions/run_{run_id}/videos/{out_name}"

        stitched = await asyncio.to_thread(
            stitch_aligned_shots,
            aligned_results,
            out_abs,
            self._run_dir(run_id) / "master" / f"v{version_num}",
            bgm_abs,
        )
        steps.append({
            "time": _now_hms(),
            "step": "stitch_zero_drift",
            "status": "done",
            "message": (
                f"逐镜对齐母带拼片完成 -> {out_name}（总时长 {stitched['video_duration_sec']}s，"
                f"全片音画漂移 {stitched['av_drift_sec']}s，逐句 loudnorm I=-19 -> 总线 I=-16）"
            ),
        })

        manifest: dict[str, Any] = {
            "output": str(out_abs),
            "width": width,
            "height": height,
            "fps": 25,
            "clips": manifest_clips,
        }
        if bgm_abs:
            manifest["music"] = {"file": str(bgm_abs), "gain": -22.0, "fade_out": 2.5}
        manifest_path = self._run_dir(run_id) / f"episode_manifest_v{version_num}.json"
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

        check_mod = _load_script("check_mix.py", "short_drama_check_mix")
        mix_report = await asyncio.to_thread(check_mod.analyze_mix, manifest, str(out_abs))
        f0_mod = _load_script("f0_check.py", "short_drama_f0_check")
        f0_report = await asyncio.to_thread(f0_mod.analyze_speaker_f0, speaker_groups)

        # 自动化 FFmpeg 物理质检（黑屏检测 / 长静音检测 / 综合响度 / 缩略图总览表）
        from app.services.media_qc_service import run_ffmpeg_video_qc

        qc_inspection = await asyncio.to_thread(run_ffmpeg_video_qc, out_abs, videos_dir, 3.0)
        sheet_abs_str = qc_inspection.get("contact_sheet_path")
        if sheet_abs_str:
            sheet_rel = f"agent_sessions/run_{run_id}/videos/{Path(sheet_abs_str).name}"
            qc_inspection["contact_sheet_url"] = self.storage.to_media_url(sheet_rel)
        else:
            qc_inspection["contact_sheet_url"] = None

        pseudo_task = SimpleNamespace(
            id=run.id,
            aspect_ratio=aspect_ratio,
            resolution="720p",
            characters=[
                SimpleNamespace(
                    role_type=c.get("role_type", "protagonist"),
                    portrait_path=c.get("portrait_rel_path"),
                    voice_id=c.get("voice_id"),
                )
                for c in plan.get("characters", [])
            ],
            locations=[
                SimpleNamespace(reference_image_path=loc.get("reference_rel_path"))
                for loc in plan.get("locations", [])
            ],
            shots=[
                SimpleNamespace(
                    shot_index=s["index"],
                    render_mode="static_ken_burns" if (model_tier == "hybrid_save" and s["index"] not in (1, 3, 5)) else "ai_video",
                    use_native_omni_dialogue=False,
                )
                for s in segments
            ],
        )
        pseudo_logs = [SimpleNamespace(stage=u["stage"], model_id=u["model_id"]) for u in usage_logs]
        report_md, deviations, models_used = build_delivery_deviation_report(
            task=pseudo_task,
            skill_name=run.selected_skill,
            mix_report=mix_report,
            f0_report=f0_report,
            usage_logs=pseudo_logs,
            provider_priority=model_tier,
        )
        report_rel = f"agent_sessions/run_{run_id}/delivery_report_v{version_num}.md"
        self.storage.resolve_local_path(report_rel).write_text(report_md, encoding="utf-8")

        video_url = self.storage.to_media_url(out_rel)
        distinct_voices = len({c.get("voice_id") for c in plan.get("characters", []) if c.get("voice_id")})
        on_screen = [c for c in plan.get("characters", []) if c.get("role_type") != "narrator"]
        portrait_locked = sum(1 for c in on_screen if c.get("portrait_rel_path"))

        qa_report = {
            **mix_report,
            "audio_sync_mode": plan_sync_mode,
            "av_drift_sec": stitched["av_drift_sec"],
            "output_video_path": str(out_abs),
            "video_url": video_url,
            "version": version_num,
            "per_shot_sync": [
                {
                    "shot_index": r["shot_index"],
                    "exact_duration_sec": r["exact_duration_sec"],
                    "lead_pause_sec": r["lead_pause_sec"],
                    "audio_duration_sec": r["audio_duration_sec"],
                    "shot_av_drift_sec": r["shot_av_drift_sec"],
                    "sync_status": r["sync_status"],
                    "audio_sync_mode": r.get("audio_sync_mode", plan_sync_mode),
                    "used_native_audio": bool(r.get("used_native_audio", False)),
                    "auto_trim_start_sec": r.get("auto_trim_start_sec", 0.0),
                    "video_pts_multiplier": r.get("video_pts_multiplier", 1.0),
                    "native_speech_start_sec": r.get("native_speech_start_sec"),
                    "native_speech_end_sec": r.get("native_speech_end_sec"),
                }
                for r in aligned_results
            ],
            "on_screen_character_count": len(on_screen),
            "portrait_locked_count": portrait_locked,
            "portrait_coverage_pct": round(100.0 * portrait_locked / max(1, len(on_screen)), 1) if on_screen else 100.0,
            "distinct_voice_count": distinct_voices,
            "location_locked_count": sum(1 for loc in plan.get("locations", []) if loc.get("reference_rel_path")),
            "f0_report": f0_report,
            "qc_inspection": qc_inspection,
            "bgm_gain_db": stitched.get("bgm_gain_db"),
            "models_used": models_used,
            "deviations": deviations,
            "delivery_report_md": report_md,
            "delivery_report_url": self.storage.to_media_url(report_rel),
        }

        steps.append({
            "time": _now_hms(),
            "step": "qa_and_deliver",
            "status": "done" if (mix_report["ok"] and f0_report.get("distinct_ok", True)) else "warning",
            "message": (
                f"check_mix + f0_check 验收完成：时长 {stitched['video_duration_sec']}s，"
                f"音画漂移 {stitched['av_drift_sec']}s，ΔF0={f0_report.get('min_speaker_delta_hz')}Hz"
            ),
        })
        return aligned_results, stitched, mix_report, f0_report, qa_report, version_num

    async def rework_shot(
        self,
        db: AsyncSession,
        run_id: int,
        segment_index: int,
        rework_type: str,
        lead_pause_sec: float | None = None,
        tail_pause_sec: float | None = None,
        video_trim_start_sec: float | None = None,
        instruction: str = "",
        sync: bool = False,
    ) -> AgentRun:
        """
        规则 4：对不合格单镜进行局部精准返工（其余合格镜头 100% 复用不重复扣费）：
        - timing_trim: 时间偏移用剪辑（¥0，秒级调整开场停顿/裁开头静帧/句尾留白 -> 仅重对齐该镜并重拼全片）
        - lip_sync: 口型错误用口型同步（注入强化口型同步与精确开口窗口指令重出该镜 -> 逐镜对齐并重拼）
        - regenerate_action: 动作错误重生成（更新动作描述重出该镜 -> 逐镜对齐并重拼）
        """
        run = await db.scalar(select(AgentRun).where(AgentRun.id == run_id))
        if not run:
            raise ValueError("会话不存在")
        if run.skill_mode == "tiktok_real_product":
            raise ValueError("请在对话中修改英文脚本并重新确认；实拍商品视频不使用 AI 重绘入口")
        plan = copy.deepcopy(run.plan_json or {})
        segments = plan.get("segments", [])
        target = next((s for s in segments if s["index"] == segment_index), None)
        if not target:
            raise ValueError(f"第 {segment_index} 镜不存在")
        if not target.get("clip_rel_path"):
            raise ValueError(f"第 {segment_index} 镜尚未生成原始视频片段，请先完成整片初版生成")

        rework_labels = {
            "timing_trim": "时间偏移剪辑校正（¥0）",
            "lip_sync": "口型同步返工",
            "regenerate_action": "动作重生成返工",
        }
        messages = copy.deepcopy(run.messages_json or [])
        summary_parts = [f"对第 {segment_index} 镜执行【{rework_labels.get(rework_type, rework_type)}】"]
        if lead_pause_sec is not None:
            summary_parts.append(f"开口延迟={lead_pause_sec}s")
        if video_trim_start_sec is not None:
            summary_parts.append(f"裁开头静帧={video_trim_start_sec}s")
        if tail_pause_sec is not None:
            summary_parts.append(f"句尾留白={tail_pause_sec}s")
        if instruction.strip():
            summary_parts.append(f"指导：{instruction.strip()}")
        messages.append({
            "id": f"msg_{len(messages) + 1}",
            "role": "user",
            "created_at": _now_hms(),
            "content": " · ".join(summary_parts),
        })
        run.messages_json = messages
        run.status = "RENDERING"
        run.current_stage = f"reworking_seg_{segment_index}"
        await db.commit()

        # timing_trim 为纯本地 FFmpeg 毫秒级剪辑，通常 1~2 秒完成，直接同步执行即可立即看到新版！
        if sync or rework_type == "timing_trim":
            return await self._execute_rework_shot(
                db=db,
                run_id=run_id,
                segment_index=segment_index,
                rework_type=rework_type,
                lead_pause_sec=lead_pause_sec,
                tail_pause_sec=tail_pause_sec,
                video_trim_start_sec=video_trim_start_sec,
                instruction=instruction,
            )

        _register_bg_task(
            run_id,
            self._execute_rework_bg(
                run_id=run_id,
                segment_index=segment_index,
                rework_type=rework_type,
                lead_pause_sec=lead_pause_sec,
                tail_pause_sec=tail_pause_sec,
                video_trim_start_sec=video_trim_start_sec,
                instruction=instruction,
            ),
        )
        await db.refresh(run)
        return run

    async def _execute_rework_bg(
        self,
        run_id: int,
        segment_index: int,
        rework_type: str,
        lead_pause_sec: float | None,
        tail_pause_sec: float | None,
        video_trim_start_sec: float | None,
        instruction: str,
    ) -> None:
        async with get_session_factory()() as db:
            try:
                await self._execute_rework_shot(
                    db=db,
                    run_id=run_id,
                    segment_index=segment_index,
                    rework_type=rework_type,
                    lead_pause_sec=lead_pause_sec,
                    tail_pause_sec=tail_pause_sec,
                    video_trim_start_sec=video_trim_start_sec,
                    instruction=instruction,
                )
            except asyncio.CancelledError:
                logger.info("局部单镜返工已被用户主动取消 (run_id=%s, seg=%s)", run_id, segment_index)
            except Exception as exc:
                if await _is_run_cancelled(db, run_id):
                    return
                logger.exception("局部单镜返工失败 (run_id=%s, seg=%s): %s", run_id, segment_index, exc)
                run = await db.scalar(select(AgentRun).where(AgentRun.id == run_id))
                if run and run.status != "CANCELLED":
                    msgs = list(run.messages_json or [])
                    msgs.append({
                        "id": f"msg_{len(msgs) + 1}",
                        "role": "assistant",
                        "created_at": _now_hms(),
                        "content": f"第 {segment_index} 镜局部返工失败：`{exc}`，原版成片已完整保留。",
                    })
                    run.messages_json = msgs
                    run.status = "COMPLETED"
                    run.current_stage = "completed"
                    await db.commit()

    async def _execute_rework_shot(
        self,
        db: AsyncSession,
        run_id: int,
        segment_index: int,
        rework_type: str,
        lead_pause_sec: float | None,
        tail_pause_sec: float | None,
        video_trim_start_sec: float | None,
        instruction: str,
    ) -> AgentRun:
        t0 = time.perf_counter()
        run = await db.scalar(select(AgentRun).where(AgentRun.id == run_id))
        if not run:
            raise ValueError("会话不存在")

        plan = copy.deepcopy(run.plan_json or {})
        messages = copy.deepcopy(run.messages_json or [])
        trace = copy.deepcopy(run.steps_trace_json or [])
        usage_logs = list(plan.get("usage_logs") or [])
        aspect_ratio = plan.get("aspect_ratio") or "9:16"
        model_tier = plan.get("model_tier") or "minimax_first"
        width, height = _aspect_to_dimensions(aspect_ratio, "720p")

        segments = plan.get("segments", [])
        target = next((s for s in segments if s["index"] == segment_index), None)
        if not target:
            raise ValueError(f"第 {segment_index} 镜不存在")

        steps: list[dict[str, Any]] = []
        if lead_pause_sec is not None:
            target["lead_pause_sec"] = round(float(lead_pause_sec), 2)
            target["offset_sec"] = target["lead_pause_sec"]
        if tail_pause_sec is not None:
            target["tail_pause_sec"] = round(float(tail_pause_sec), 2)
        if video_trim_start_sec is not None:
            target["video_trim_start_sec"] = round(float(video_trim_start_sec), 2)

        if rework_type == "timing_trim":
            target["manual_timing_override"] = True
            steps.append({
                "time": _now_hms(),
                "step": f"rework_timing_seg_{segment_index}",
                "status": "done",
                "message": (
                    f"第 {segment_index} 镜时间偏移剪辑校正（¥0）：开口延迟 {target.get('lead_pause_sec')}s，"
                    f"裁开头静帧 {target.get('video_trim_start_sec')}s，句尾留白 {target.get('tail_pause_sec')}s"
                ),
            })
        else:
            # 仅重生成这一镜（lip_sync 或 regenerate_action），其余合格镜头完全不动！
            if rework_type == "regenerate_action" and instruction.strip():
                target["camera_motion_prompt"] = f"{target.get('camera_motion_prompt', '')}; {instruction.strip()}".strip("; ")
                target["scene_summary"] = f"{target.get('scene_summary', '')}（返工：{instruction.strip()}）"
            is_lip = rework_type == "lip_sync"
            target["lip_sync_requested"] = is_lip

            provider = GenAIProvider()
            provider.settings = provider.settings.model_copy(
                update={"media_provider_priority": _resolve_provider_priority_for_tier(model_tier)}
            )

            first_abs = self.storage.resolve_local_path(target["first_frame_rel_path"])
            rev_ver = int(target.get("rework_count") or 0) + 1
            target["rework_count"] = rev_ver
            clips_dir = self._run_dir(run_id) / "clips"
            clip_out = clips_dir / f"clip_{segment_index:02d}_r{rev_ver}.mp4"

            timing = compute_audio_first_timing(
                audio_duration_sec=float(target.get("audio_duration_sec") or 2.5),
                lead_pause_sec=float(target.get("lead_pause_sec") if target.get("lead_pause_sec") is not None else 0.35),
                tail_pause_sec=float(target.get("tail_pause_sec") if target.get("tail_pause_sec") is not None else 0.55),
            )
            action_note = instruction.strip() or target.get("scene_summary") or ""
            resolved_vp_rw = _resolve_video_provider_for_tier(model_tier)
            meta = await self._generate_segment_video_with_m3_qc(
                run_id=run_id,
                seg=target,
                plan=plan,
                provider=provider,
                first_abs=first_abs,
                clip_out=clip_out,
                req_dur=timing["request_video_duration_sec"],
                timing=timing,
                aspect_ratio=aspect_ratio,
                resolved_vp=resolved_vp_rw,
                usage_logs=usage_logs,
                steps=steps,
                action_override=action_note,
                force_lip_sync=is_lip,
            )
            target["has_native_audio"] = bool(
                getattr(meta, "has_native_audio", False)
                or (meta.model_id or "").startswith(("gemini-omni", "fallback:gemini-omni"))
            )
            target["clip_rel_path"] = f"agent_sessions/run_{run_id}/clips/{clip_out.name}"
            target["clip_url"] = self.storage.to_media_url(target["clip_rel_path"])
            usage_logs.append({"stage": "video", "model_id": meta.model_id, "cost_usd": 0.0 if (meta.model_id or "").startswith("gflow:") else 0.18})
            steps.append({
                "time": _now_hms(),
                "step": f"rework_{rework_type}_seg_{segment_index}",
                "status": "done",
                "message": (
                    f"已完成第 {segment_index} 镜【{'口型同步' if is_lip else '动作重生成'}】"
                    f"（模型：{meta.model_id}，其余 {len(segments) - 1} 个合格镜头零重跑复用）"
                ),
            })

        # 重新逐镜对齐并零漂移拼出新版成片
        _, stitched, mix_report, f0_report, qa_report, version_num = await self._align_and_stitch_all_shots(
            db=db,
            run=run,
            plan=plan,
            usage_logs=usage_logs,
            width=width,
            height=height,
            aspect_ratio=aspect_ratio,
            model_tier=model_tier,
            steps=steps,
        )
        plan["usage_logs"] = usage_logs
        plan["f0_report"] = f0_report
        trace.extend(steps)

        action_label = {"timing_trim": "时间偏移剪辑校正（¥0）", "lip_sync": "口型同步返工", "regenerate_action": "动作重生成返工"}.get(rework_type, rework_type)
        messages.append({
            "id": f"msg_{len(messages) + 1}",
            "role": "assistant",
            "created_at": _now_hms(),
            "duration_sec": round(time.perf_counter() - t0, 1),
            "content": (
                f"✅ 已完成 **第 {segment_index} 镜**【{action_label}】并零漂移重拼出 **v{version_num}** 成片！\n"
                f"- 该镜最新时长：`{target.get('exact_duration_sec')}s`（单镜漂移 `{target.get('shot_av_drift_sec')}s`）\n"
                f"- 全片总时长：`{stitched['video_duration_sec']}s` ｜ **全片音画漂移：`{stitched['av_drift_sec']}s`**"
            ),
            "thinking_steps": steps,
            "artifacts": [
                {
                    "type": "video_delivery",
                    "title": f"{plan.get('title', '短剧')} · 局部返工后成片（v{version_num}）与逐镜验收台",
                    "data": {
                        "video_url": qa_report["video_url"],
                        "version": version_num,
                        "qa_report": qa_report,
                        "segments": segments,
                    },
                }
            ],
            "questions": [],
        })

        run.plan_json = plan
        run.steps_trace_json = trace
        run.messages_json = messages
        run.qa_report_json = qa_report
        run.status = "COMPLETED"
        run.current_stage = "completed"
        await db.commit()
        await db.refresh(run)
        return run

    def _collect_plan_asset_paths(self, plan: dict[str, Any]) -> tuple[dict[str, Path], dict[str, Path]]:
        char_map: dict[str, Path] = {}
        for c in plan.get("characters", []):
            rel = c.get("portrait_rel_path")
            if rel:
                p = self.storage.resolve_local_path(rel)
                if p.exists():
                    char_map[c["name"]] = p
        loc_map: dict[str, Path] = {}
        for loc in plan.get("locations", []):
            rel = loc.get("reference_rel_path")
            if rel:
                p = self.storage.resolve_local_path(rel)
                if p.exists():
                    loc_map[loc["name"]] = p
        return char_map, loc_map

    async def edit_session_asset(
        self,
        db: AsyncSession,
        run_id: int,
        asset_type: str,
        target_name: str = "",
        segment_index: int | None = None,
        speaker: str | None = None,
        character_names: list[str] | None = None,
        instruction: str = "",
        also_rerender_video: bool = False,
        sync: bool = False,
    ) -> AgentRun:
        """
        支持任意时刻（成片前或成片后）修改重画角色定妆照、固定空场景或任意分段锁定首帧；
        修改分镜首帧时可同时切换出镜人物/说话人并一键触发该镜重生成 + 全片零漂移重拼！
        """
        run = await db.scalar(select(AgentRun).where(AgentRun.id == run_id))
        if not run:
            raise ValueError("会话不存在")
        if asset_type == "first_frame" and not segment_index:
            raise ValueError("修改分镜首帧必须指定 segment_index")

        messages = copy.deepcopy(run.messages_json or [])
        label = (
            f"重画角色定妆照【{target_name}】"
            if asset_type == "character"
            else (
                f"重画固定空场景【{target_name}】"
                if asset_type == "location"
                else f"重画第 {segment_index} 镜锁定首帧" + ("并重出该镜视频" if also_rerender_video else "")
            )
        )
        detail = f"（{instruction.strip()}）" if instruction.strip() else ""
        messages.append({
            "id": f"msg_{len(messages) + 1}",
            "role": "user",
            "created_at": _now_hms(),
            "content": f"{label}{detail}",
        })
        prev_status = run.status
        prev_stage = run.current_stage
        run.messages_json = messages
        run.status = "RENDERING" if also_rerender_video else "RUNNING"
        run.current_stage = f"editing_{asset_type}"
        await db.commit()

        if sync:
            return await self._execute_edit_asset(
                db=db,
                run_id=run_id,
                asset_type=asset_type,
                target_name=target_name,
                segment_index=segment_index,
                speaker=speaker,
                character_names=character_names,
                instruction=instruction,
                also_rerender_video=also_rerender_video,
                prev_status=prev_status,
                prev_stage=prev_stage,
            )

        _register_bg_task(
            run_id,
            self._execute_edit_asset_bg(
                run_id=run_id,
                asset_type=asset_type,
                target_name=target_name,
                segment_index=segment_index,
                speaker=speaker,
                character_names=character_names,
                instruction=instruction,
                also_rerender_video=also_rerender_video,
                prev_status=prev_status,
                prev_stage=prev_stage,
            ),
        )
        await db.refresh(run)
        return run

    async def _execute_edit_asset_bg(self, **kwargs: Any) -> None:
        async with get_session_factory()() as db:
            try:
                await self._execute_edit_asset(db=db, **kwargs)
            except asyncio.CancelledError:
                logger.info("修改定妆/场景/首帧后台任务已被用户主动取消 (run_id=%s)", kwargs.get("run_id"))
            except Exception as exc:
                run_id = kwargs["run_id"]
                if await _is_run_cancelled(db, run_id):
                    return
                logger.exception("修改定妆/场景/首帧失败 (run_id=%s): %s", run_id, exc)
                run = await db.scalar(select(AgentRun).where(AgentRun.id == run_id))
                if run and run.status != "CANCELLED":
                    msgs = list(run.messages_json or [])
                    msgs.append({
                        "id": f"msg_{len(msgs) + 1}",
                        "role": "assistant",
                        "created_at": _now_hms(),
                        "content": f"素材修改重画失败：`{exc}`，原素材已完整保留。",
                    })
                    run.messages_json = msgs
                    run.status = kwargs.get("prev_status") or "WAITING_CONFIRM"
                    run.current_stage = kwargs.get("prev_stage") or "awaiting_render_confirm"
                    await db.commit()

    async def _execute_edit_asset(
        self,
        db: AsyncSession,
        run_id: int,
        asset_type: str,
        target_name: str,
        segment_index: int | None,
        speaker: str | None,
        character_names: list[str] | None,
        instruction: str,
        also_rerender_video: bool,
        prev_status: str,
        prev_stage: str,
    ) -> AgentRun:
        t0 = time.perf_counter()
        run = await db.scalar(select(AgentRun).where(AgentRun.id == run_id))
        if not run:
            raise ValueError("会话不存在")

        plan = copy.deepcopy(run.plan_json or {})
        messages = copy.deepcopy(run.messages_json or [])
        trace = copy.deepcopy(run.steps_trace_json or [])
        usage_logs = list(plan.get("usage_logs") or [])
        aspect_ratio = plan.get("aspect_ratio") or "9:16"
        model_tier = plan.get("model_tier") or "minimax_first"
        width, height = _aspect_to_dimensions(aspect_ratio, "720p")

        provider = GenAIProvider()
        provider.settings = provider.settings.model_copy(
            update={"media_provider_priority": _resolve_provider_priority_for_tier(model_tier)}
        )

        cast_dir = self._run_dir(run_id) / "casting"
        frames_dir = self._run_dir(run_id) / "frames"
        cast_dir.mkdir(parents=True, exist_ok=True)
        frames_dir.mkdir(parents=True, exist_ok=True)
        steps: list[dict[str, Any]] = []
        reply_text = ""

        if asset_type == "character":
            ch = next((c for c in plan.get("characters", []) if c["name"] == target_name), None)
            if not ch:
                raise ValueError(f"角色 {target_name} 不存在")
            if instruction.strip():
                ch["appearance_prompt"] = f"{ch.get('appearance_prompt', '')}; {instruction.strip()}".strip("; ")
            ver = int(ch.get("version") or 1) + 1
            ch["version"] = ver
            c_idx = plan["characters"].index(ch) + 1
            p_out = cast_dir / f"char_{c_idx:02d}_v{ver}.jpg"
            realism_prefix = f"{LIVE_ACTION_REALISM_LOCK} " if bool(plan.get("live_action_only", True)) else ""
            prompt = (
                f"{realism_prefix}Character casting reference portrait, clean studio/film key lighting, front three-quarter view, "
                f"no text, no watermark. {ch.get('appearance_prompt') or ch['name']}"
            )
            img_bytes, meta = await provider.generate_keyframe(
                prompt=prompt,
                ref_image_paths=[],
                aspect_ratio=aspect_ratio,
                resolution="720p",
                refine_instruction=instruction,
                prompt_mode="casting",
                image_provider_override="auto",
            )
            p_out.write_bytes(img_bytes)
            rel = f"agent_sessions/run_{run_id}/casting/{p_out.name}"
            ch["portrait_rel_path"] = rel
            ch["portrait_url"] = self.storage.to_media_url(rel)
            usage_logs.append({"stage": "casting", "model_id": meta.model_id, "cost_usd": 0.04})
            steps.append({
                "time": _now_hms(),
                "step": "redraw_character",
                "status": "done",
                "message": f"角色【{ch['name']}】定妆照已重画更新为 v{ver}（模型：{meta.model_id}）",
            })
            reply_text = f"✅ 已更新角色 **{ch['name']}** 的定妆照（v{ver}），后续重画对应镜头首帧将自动采用新定妆照。"

        elif asset_type == "location":
            loc = next((l for l in plan.get("locations", []) if l["name"] == target_name), None)
            if not loc:
                raise ValueError(f"场景 {target_name} 不存在")
            if instruction.strip():
                loc["location_prompt"] = f"{loc.get('location_prompt', '')}; {instruction.strip()}".strip("; ")
            ver = int(loc.get("version") or 1) + 1
            loc["version"] = ver
            l_idx = plan["locations"].index(loc) + 1
            l_out = cast_dir / f"loc_{l_idx:02d}_v{ver}.jpg"
            prompt = (
                f"Empty film location establishing reference shot, NO people, NO characters, no text, "
                f"consistent lighting and architecture. {loc.get('location_prompt') or loc['name']}"
            )
            img_bytes, meta = await provider.generate_keyframe(
                prompt=prompt,
                ref_image_paths=[],
                aspect_ratio=aspect_ratio,
                resolution="720p",
                refine_instruction=instruction,
                prompt_mode="casting",
            )
            l_out.write_bytes(img_bytes)
            rel = f"agent_sessions/run_{run_id}/casting/{l_out.name}"
            loc["reference_rel_path"] = rel
            loc["reference_image_url"] = self.storage.to_media_url(rel)
            usage_logs.append({"stage": "casting", "model_id": meta.model_id, "cost_usd": 0.04})
            steps.append({
                "time": _now_hms(),
                "step": "redraw_location",
                "status": "done",
                "message": f"固定空场景【{loc['name']}】已重画更新为 v{ver}（模型：{meta.model_id}）",
            })
            reply_text = f"✅ 已更新固定空场景 **{loc['name']}**（v{ver}）。"

        elif asset_type == "first_frame":
            seg = next((s for s in plan.get("segments", []) if s["index"] == segment_index), None)
            if not seg:
                raise ValueError(f"第 {segment_index} 镜不存在")
            if speaker is not None and speaker.strip():
                seg["speaker"] = speaker.strip()
            if character_names is not None:
                seg["character_names"] = [c for c in character_names if c]
            if instruction.strip():
                seg["first_frame_prompt"] = f"{seg.get('first_frame_prompt', '')}; {instruction.strip()}".strip("; ")

            char_map, loc_map = self._collect_plan_asset_paths(plan)
            brand_ref_paths_ed, _ = self._collect_brand_ref_paths(plan)
            refs, frame_prompt = build_segment_first_frame_refs_and_prompt(
                seg=seg,
                plan=plan,
                char_path_map=char_map,
                loc_path_map=loc_map,
                extra_instruction=instruction,
                brand_ref_paths=brand_ref_paths_ed,
            )
            ver = int(seg.get("frame_version") or 1) + 1
            seg["frame_version"] = ver
            f_out = frames_dir / f"seg_{seg['index']:02d}_first_v{ver}.jpg"
            img_bytes, meta = await provider.generate_keyframe(
                prompt=frame_prompt,
                ref_image_paths=refs,
                aspect_ratio=aspect_ratio,
                resolution="720p",
                refine_instruction=instruction,
                prompt_mode="drama",
            )
            f_out.write_bytes(img_bytes)
            if brand_ref_paths_ed and bool(seg.get("include_product", False)):
                bc_ed = plan.get("brand_context") or {}
                subj_ed = str(bc_ed.get("product_name") or bc_ed.get("company_name") or "上传产品")
                qc_ed = await audit_frame_product_consistency(
                    product_ref_paths=brand_ref_paths_ed[:2],
                    generated_frame_path=f_out,
                    product_name=subj_ed,
                    visual_dna=bc_ed.get("visual_dna") or None,
                    provider=provider,
                )
                if not qc_ed.get("passed", True) and qc_ed.get("fix_instruction"):
                    retry_bytes, retry_meta = await provider.generate_keyframe(
                        prompt=frame_prompt,
                        ref_image_paths=refs,
                        aspect_ratio=aspect_ratio,
                        resolution="720p",
                        refine_instruction=f"CRITICAL PRODUCT SHAPE FIX: {qc_ed['fix_instruction']}",
                        prompt_mode="drama",
                        image_provider_override="auto",
                    )
                    f_out.write_bytes(retry_bytes)
                    meta = retry_meta
            rel = f"agent_sessions/run_{run_id}/frames/{f_out.name}"
            seg["first_frame_rel_path"] = rel
            seg["first_frame_url"] = self.storage.to_media_url(rel)
            usage_logs.append({"stage": "keyframe", "model_id": meta.model_id, "cost_usd": 0.0 if (meta.model_id or "").startswith("gflow:") else 0.04})
            if brand_ref_paths_ed and bool(seg.get("include_product", False)):
                await self._ensure_segment_locked_last_frame(
                    run_id=run_id,
                    seg=seg,
                    plan=plan,
                    provider=provider,
                    char_path_map=char_map,
                    loc_path_map=loc_map,
                    brand_ref_paths=brand_ref_paths_ed,
                    usage_logs=usage_logs,
                    extra_style_str=instruction,
                    force_redraw=True,
                )
            steps.append({
                "time": _now_hms(),
                "step": f"redraw_ff_seg_{seg['index']}",
                "status": "done",
                "message": (
                    f"第 {seg['index']} 镜锁定首帧已重画为 v{ver}（主参考锁定说话人：{seg.get('speaker') or '无'}，"
                    f"出镜：{', '.join(seg.get('character_names') or [])}，模型：{meta.model_id}）"
                ),
            })

            # 若用户要求同时重生成该镜视频并重拼成片（尤其适合已成片后修正人物错配或产品变形镜头！）
            if also_rerender_video and all(s.get("clip_rel_path") or s["index"] == seg["index"] for s in plan.get("segments", [])):
                rev_ver = int(seg.get("rework_count") or 0) + 1
                seg["rework_count"] = rev_ver
                clips_dir = self._run_dir(run_id) / "clips"
                clips_dir.mkdir(parents=True, exist_ok=True)
                clip_out = clips_dir / f"clip_{seg['index']:02d}_r{rev_ver}.mp4"
                timing = compute_audio_first_timing(
                    audio_duration_sec=float(seg.get("audio_duration_sec") or 2.5),
                    lead_pause_sec=float(seg.get("lead_pause_sec") if seg.get("lead_pause_sec") is not None else 0.35),
                    tail_pause_sec=float(seg.get("tail_pause_sec") if seg.get("tail_pause_sec") is not None else 0.55),
                )
                resolved_vp_ed = _resolve_video_provider_for_tier(model_tier)
                v_meta = await self._generate_segment_video_with_m3_qc(
                    run_id=run_id,
                    seg=seg,
                    plan=plan,
                    provider=provider,
                    first_abs=f_out,
                    clip_out=clip_out,
                    req_dur=timing["request_video_duration_sec"],
                    timing=timing,
                    aspect_ratio=aspect_ratio,
                    resolved_vp=resolved_vp_ed,
                    usage_logs=usage_logs,
                    steps=steps,
                    action_override=instruction.strip() or seg.get("scene_summary") or "",
                    force_lip_sync=True,
                )
                seg["has_native_audio"] = bool(
                    getattr(v_meta, "has_native_audio", False)
                    or (v_meta.model_id or "").startswith(("gemini-omni", "fallback:gemini-omni"))
                )
                seg["clip_rel_path"] = f"agent_sessions/run_{run_id}/clips/{clip_out.name}"
                seg["clip_url"] = self.storage.to_media_url(seg["clip_rel_path"])
                usage_logs.append({"stage": "video", "model_id": v_meta.model_id, "cost_usd": 0.0 if (v_meta.model_id or "").startswith("gflow:") else 0.18})
                steps.append({
                    "time": _now_hms(),
                    "step": f"rerender_seg_{seg['index']}",
                    "status": "done",
                    "message": f"已按新首帧重生成第 {seg['index']} 镜视频（模型：{v_meta.model_id}）",
                })

                _, stitched, _, f0_report, qa_report, version_num = await self._align_and_stitch_all_shots(
                    db=db,
                    run=run,
                    plan=plan,
                    usage_logs=usage_logs,
                    width=width,
                    height=height,
                    aspect_ratio=aspect_ratio,
                    model_tier=model_tier,
                    steps=steps,
                )
                plan["usage_logs"] = usage_logs
                plan["f0_report"] = f0_report
                trace.extend(steps)
                messages.append({
                    "id": f"msg_{len(messages) + 1}",
                    "role": "assistant",
                    "created_at": _now_hms(),
                    "duration_sec": round(time.perf_counter() - t0, 1),
                    "content": (
                        f"✅ 已按说话人 **{seg.get('speaker')}** 重画第 {seg['index']} 镜锁定首帧（v{ver}），"
                        f"并重生成该镜视频、零漂移重拼出 **v{version_num}** 成片（音画漂移 `{stitched['av_drift_sec']}s`）！"
                    ),
                    "thinking_steps": steps,
                    "artifacts": [
                        {
                            "type": "video_delivery",
                            "title": f"{plan.get('title', '短剧')} · 修正第 {seg['index']} 镜后成片（v{version_num}）",
                            "data": {
                                "video_url": qa_report["video_url"],
                                "version": version_num,
                                "qa_report": qa_report,
                                "segments": plan["segments"],
                            },
                        }
                    ],
                    "questions": [],
                })
                run.plan_json = plan
                run.steps_trace_json = trace
                run.messages_json = messages
                run.qa_report_json = qa_report
                run.status = "COMPLETED"
                run.current_stage = "completed"
                await db.commit()
                await db.refresh(run)
                return run

            reply_text = (
                f"✅ 已重画 **第 {seg['index']} 镜** 锁定首帧（v{ver}，主参考已强制锁定说话人：**{seg.get('speaker') or '无'}**）。"
            )
        else:
            raise ValueError(f"不支持的 asset_type: {asset_type}")

        plan["usage_logs"] = usage_logs
        trace.extend(steps)
        restored_status = "COMPLETED" if prev_stage == "completed" else "WAITING_CONFIRM"
        restored_stage = prev_stage if prev_stage in ("completed", "awaiting_render_confirm") else "awaiting_render_confirm"
        questions = _build_casting_confirm_questions() if restored_stage == "awaiting_render_confirm" else []

        messages.append({
            "id": f"msg_{len(messages) + 1}",
            "role": "assistant",
            "created_at": _now_hms(),
            "duration_sec": round(time.perf_counter() - t0, 1),
            "content": reply_text,
            "thinking_steps": steps,
            "artifacts": [
                {
                    "type": "casting_gallery",
                    "title": f"{plan.get('title', '短剧')} · 最新定妆照、固定场景与每段锁定首帧",
                    "data": {
                        "characters": plan.get("characters", []),
                        "locations": plan.get("locations", []),
                        "segments": plan.get("segments", []),
                    },
                }
            ],
            "questions": questions,
        })
        run.plan_json = plan
        run.steps_trace_json = trace
        run.messages_json = messages
        run.pending_questions_json = questions
        run.status = restored_status
        run.current_stage = restored_stage
        await db.commit()
        await db.refresh(run)
        return run

    async def upload_session_asset(
        self,
        db: AsyncSession,
        run_id: int,
        asset_type: str,
        image_bytes: bytes,
        target_name: str = "",
        segment_index: int | None = None,
    ) -> AgentRun:
        """支持直接上传本地图片替换任意角色定妆照、固定空场景或分镜首帧（¥0 成本）。"""
        run = await db.scalar(select(AgentRun).where(AgentRun.id == run_id))
        if not run:
            raise ValueError("会话不存在")
        plan = copy.deepcopy(run.plan_json or {})
        messages = copy.deepcopy(run.messages_json or [])
        cast_dir = self._run_dir(run_id) / "casting"
        frames_dir = self._run_dir(run_id) / "frames"
        cast_dir.mkdir(parents=True, exist_ok=True)
        frames_dir.mkdir(parents=True, exist_ok=True)

        if asset_type == "character":
            ch = next((c for c in plan.get("characters", []) if c["name"] == target_name), None)
            if not ch:
                raise ValueError(f"角色 {target_name} 不存在")
            ver = int(ch.get("version") or 1) + 1
            ch["version"] = ver
            out = cast_dir / f"char_upload_{plan['characters'].index(ch) + 1:02d}_v{ver}.jpg"
            out.write_bytes(image_bytes)
            rel = f"agent_sessions/run_{run_id}/casting/{out.name}"
            ch["portrait_rel_path"] = rel
            ch["portrait_url"] = self.storage.to_media_url(rel)
            note = f"已手动上传替换角色【{target_name}】定妆照（v{ver}）"
        elif asset_type == "location":
            loc = next((l for l in plan.get("locations", []) if l["name"] == target_name), None)
            if not loc:
                raise ValueError(f"场景 {target_name} 不存在")
            ver = int(loc.get("version") or 1) + 1
            loc["version"] = ver
            out = cast_dir / f"loc_upload_{plan['locations'].index(loc) + 1:02d}_v{ver}.jpg"
            out.write_bytes(image_bytes)
            rel = f"agent_sessions/run_{run_id}/casting/{out.name}"
            loc["reference_rel_path"] = rel
            loc["reference_image_url"] = self.storage.to_media_url(rel)
            note = f"已手动上传替换固定空场景【{target_name}】（v{ver}）"
        elif asset_type == "first_frame" and segment_index:
            seg = next((s for s in plan.get("segments", []) if s["index"] == segment_index), None)
            if not seg:
                raise ValueError(f"第 {segment_index} 镜不存在")
            ver = int(seg.get("frame_version") or 1) + 1
            seg["frame_version"] = ver
            out = frames_dir / f"seg_{segment_index:02d}_upload_v{ver}.jpg"
            out.write_bytes(image_bytes)
            rel = f"agent_sessions/run_{run_id}/frames/{out.name}"
            seg["first_frame_rel_path"] = rel
            seg["first_frame_url"] = self.storage.to_media_url(rel)
            note = f"已手动上传替换第 {segment_index} 镜锁定首帧（v{ver}）"
        else:
            raise ValueError("不支持的上传资产类型")

        messages.append({
            "id": f"msg_{len(messages) + 1}",
            "role": "assistant",
            "created_at": _now_hms(),
            "content": f"✅ {note}。如需生成最新视频，点击该镜「动作重生成」或顶部「重新生成全片」即可。",
            "artifacts": [
                {
                    "type": "casting_gallery",
                    "title": f"{plan.get('title', '短剧')} · 最新定妆照、固定场景与每段锁定首帧",
                    "data": {
                        "characters": plan.get("characters", []),
                        "locations": plan.get("locations", []),
                        "segments": plan.get("segments", []),
                    },
                }
            ],
            "questions": run.pending_questions_json or [],
        })
        run.plan_json = plan
        run.messages_json = messages
        await db.commit()
        await db.refresh(run)
        return run

    async def rerender_all_shots(self, db: AsyncSession, run_id: int, sync: bool = False) -> AgentRun:
        """支持成片后按最新修改后的首帧/定妆照/台词一键重新生成全片（生成全新版本 vN+1）。"""
        run = await db.scalar(select(AgentRun).where(AgentRun.id == run_id))
        if not run:
            raise ValueError("会话不存在")
        plan = copy.deepcopy(run.plan_json or {})
        messages = copy.deepcopy(run.messages_json or [])
        clips_dir = self._run_dir(run_id) / "clips"
        for seg in plan.get("segments", []):
            # 清空旧 clip 引用及落盘缓存，强制按最新锁定首帧和声画脚本全部重新生成
            seg["clip_rel_path"] = None
            seg["clip_url"] = None
            old_clip = clips_dir / f"clip_{seg['index']:02d}.mp4"
            if old_clip.exists():
                try:
                    old_clip.unlink()
                except OSError:
                    pass

        messages.append({
            "id": f"msg_{len(messages) + 1}",
            "role": "user",
            "created_at": _now_hms(),
            "content": "按当前最新修改后的定妆照、锁定首帧与语音时间轴，重新生成全片视频",
        })
        run.plan_json = plan
        run.messages_json = messages
        run.pending_questions_json = []
        run.status = "RENDERING"
        run.current_stage = "rendering_video"
        await db.commit()

        if sync:
            return await self._run_phase3_video_and_deliver(db, run_id, probe_only=False)
        _register_bg_task(run.id, self._run_phase3_bg(run_id, probe_only=False))
        await db.refresh(run)
        return run

    async def resume_failed_session(self, db: AsyncSession, run_id: int, sync: bool = False) -> AgentRun:
        """
        断点续跑（用于 FAILED / CANCELLED 会话）：
        - 自动检测前置素材完成进度，完整保留已有定妆照、固定空场景、锁定首帧及已生成的分段视频；
        - 若缺少锁定首帧则续跑 Phase 2（定妆照与首帧），否则直接续跑 Phase 3（跳过已完成分段，仅生成剩余分段并合成成片）。
        """
        run = await db.scalar(select(AgentRun).where(AgentRun.id == run_id))
        if not run:
            raise ValueError("会话不存在")
        if run.status in ("RUNNING", "RENDERING"):
            raise ValueError("当前任务正在后台执行中，无需重复触发续跑")

        if run.skill_mode == "tiktok_real_product":
            from app.services.tiktok_product_video import TikTokProductEngine
            return await TikTokProductEngine().resume(db, run_id, sync=sync)

        if run.skill_mode == "motion_graphics":
            from app.services.motion_service import MotionEngine
            plan = copy.deepcopy(run.plan_json or {})
            has_script = bool(plan.get("script"))
            run.messages_json = list(run.messages_json or []) + [{
                "id": f"user_{len(run.messages_json or [])}",
                "role": "user",
                "content": "断点续跑：继续渲染动效视频" if has_script else "断点续跑：重新生成动效脚本",
            }]
            run.status = "RENDERING" if has_script else "RUNNING"
            run.current_stage = "motion_render" if has_script else "motion_script"
            run.pending_questions_json = []
            await db.commit()
            engine = MotionEngine()
            if sync:
                await engine.work(run.id, has_script)
                await db.refresh(run)
            else:
                await db.refresh(run)
                _register_bg_task(run.id, engine.work(run.id, has_script))
            return run

        plan = copy.deepcopy(run.plan_json or {})
        messages = copy.deepcopy(run.messages_json or [])
        segments = plan.get("segments") or []
        clips_dir = self._run_dir(run_id) / "clips"

        # 同步扫描磁盘上已落盘的分段视频，防止旧版未及时入库导致重复生成
        reused_clips = 0
        for seg in segments:
            clip_out = clips_dir / f"clip_{seg['index']:02d}.mp4"
            if clip_out.exists() and clip_out.stat().st_size > 1024:
                if not seg.get("clip_rel_path"):
                    seg["clip_rel_path"] = f"agent_sessions/run_{run_id}/clips/{clip_out.name}"
                    seg["clip_url"] = self.storage.to_media_url(seg["clip_rel_path"])
                reused_clips += 1

        all_frames_ready = bool(segments) and all(
            seg.get("first_frame_rel_path")
            and self.storage.resolve_local_path(str(seg["first_frame_rel_path"])).exists()
            for seg in segments
        )

        if not all_frames_ready:
            messages.append({
                "id": f"msg_{len(messages) + 1}",
                "role": "user",
                "created_at": _now_hms(),
                "content": "断点续跑：保留已完成素材，继续补全定妆照与分镜锁定首帧",
            })
            run.plan_json = plan
            run.messages_json = messages
            run.pending_questions_json = []
            run.status = "RUNNING"
            run.current_stage = "generating_casting"
            await db.commit()
            if sync:
                return await self._run_phase2_casting_and_frames(db, run_id)
            _register_bg_task(run.id, self._run_phase2_bg(run_id))
            await db.refresh(run)
            return run

        reuse_note = f"（已自动复用 {reused_clips}/{len(segments)} 段已生成视频）" if reused_clips else ""
        messages.append({
            "id": f"msg_{len(messages) + 1}",
            "role": "user",
            "created_at": _now_hms(),
            "content": f"断点续跑：保留已完成定妆照与锁定首帧，继续生成剩余分段视频并合成成片{reuse_note}",
        })
        run.plan_json = plan
        run.messages_json = messages
        run.pending_questions_json = []
        run.status = "RENDERING"
        run.current_stage = "rendering_video"
        await db.commit()

        if sync:
            return await self._run_phase3_video_and_deliver(db, run_id, probe_only=False)
        _register_bg_task(run.id, self._run_phase3_bg(run_id, probe_only=False))
        await db.refresh(run)
        return run

    async def switch_audio_sync_mode(
        self,
        db: AsyncSession,
        run_id: int,
        audio_sync_mode: str = "auto_lip_align",
        sync: bool = True,
    ) -> AgentRun:
        """
        ¥0 秒级切换口型同步引擎并本地重对齐重拼新版成片（不重复调用任何付费视频模型）：
        - auto_lip_align（方案 A）：保留 MiniMax 固定声线 + 自动探测视频原声开口窗口裁头 + 无感微变速对齐
        - native_audio（方案 B）：直接保留视频自带原生人声（0ms 像素级对口型，无声视频自动回退方案 A）
        - tts_fixed：固定时间轴模式
        """
        t0 = time.perf_counter()
        run = await db.scalar(select(AgentRun).where(AgentRun.id == run_id))
        if not run:
            raise ValueError("会话不存在")
        plan = copy.deepcopy(run.plan_json or {})
        segments = plan.get("segments") or []
        if not segments or not all(s.get("clip_rel_path") for s in segments):
            raise ValueError("该会话尚未生成完整分段视频，请先完成初版视频生成后再切换口型同步模式")

        mode = audio_sync_mode if audio_sync_mode in ("auto_lip_align", "native_audio", "tts_fixed") else "auto_lip_align"
        plan["audio_sync_mode"] = mode
        for seg in segments:
            seg["manual_timing_override"] = False
            if mode in ("auto_lip_align", "native_audio"):
                seg["video_trim_start_sec"] = 0.0
                seg["lead_pause_sec"] = 0.35

        mode_labels = {
            "auto_lip_align": "方案 A · 固定声线 + 原声 VAD 智能裁头微变速对齐（¥0）",
            "native_audio": "方案 B · 保留视频原生人声（0ms 对口型 · ¥0）",
            "tts_fixed": "固定时间轴 TTS 贴合模式（¥0）",
        }
        messages = copy.deepcopy(run.messages_json or [])
        trace = copy.deepcopy(run.steps_trace_json or [])
        usage_logs = list(plan.get("usage_logs") or [])
        aspect_ratio = plan.get("aspect_ratio") or "9:16"
        model_tier = plan.get("model_tier") or "minimax_first"
        width, height = _aspect_to_dimensions(aspect_ratio, "720p")

        messages.append({
            "id": f"msg_{len(messages) + 1}",
            "role": "user",
            "created_at": _now_hms(),
            "content": f"切换口型同步模式 -> 【{mode_labels[mode]}】并本地重拼成片",
        })

        steps: list[dict[str, Any]] = []
        aligned_results, stitched, mix_report, f0_report, qa_report, version_num = await self._align_and_stitch_all_shots(
            db=db,
            run=run,
            plan=plan,
            usage_logs=usage_logs,
            width=width,
            height=height,
            aspect_ratio=aspect_ratio,
            model_tier=model_tier,
            steps=steps,
        )

        # 汇总各镜自动口型对齐细节，透明回报给用户
        detail_lines: list[str] = []
        for r in aligned_results:
            if r.get("used_native_audio"):
                detail_lines.append(
                    f"第 {r['shot_index']} 镜：保留原生人声 0ms 对口型（原开口 `{r.get('native_speech_start_sec')}s~{r.get('native_speech_end_sec')}s`，精剪至 `{r['exact_duration_sec']}s`）"
                )
            elif r.get("native_speech_start_sec") is not None:
                detail_lines.append(
                    f"第 {r['shot_index']} 镜：探测真实开口 `{r['native_speech_start_sec']}s~{r['native_speech_end_sec']}s` → 自动裁头 `{r['auto_trim_start_sec']}s` + 微变速 `{r['video_pts_multiplier']}x` 贴合固定声线"
                )
            else:
                detail_lines.append(f"第 {r['shot_index']} 镜：无原生人声轨，已按固定声线标准对齐（`{r['exact_duration_sec']}s`）")

        plan["usage_logs"] = usage_logs
        plan["f0_report"] = f0_report
        trace.extend(steps)
        messages.append({
            "id": f"msg_{len(messages) + 1}",
            "role": "assistant",
            "created_at": _now_hms(),
            "duration_sec": round(time.perf_counter() - t0, 1),
            "content": (
                f"✅ 已以 **¥0 本地重对齐** 切换至【{mode_labels[mode]}】，生成 **v{version_num}** 新版成片（总时长 `{stitched['video_duration_sec']}s`，音画漂移 `{stitched['av_drift_sec']}s`）：\n"
                + "\n".join(f"- {ln}" for ln in detail_lines)
            ),
            "thinking_steps": steps,
            "artifacts": [
                {
                    "type": "video_delivery",
                    "title": f"{plan.get('title', '短剧')} · 口型优化成片（v{version_num} · {mode_labels[mode]}）",
                    "data": {
                        "video_url": qa_report["video_url"],
                        "version": version_num,
                        "qa_report": qa_report,
                        "segments": segments,
                    },
                }
            ],
            "questions": [],
        })

        run.plan_json = plan
        run.steps_trace_json = trace
        run.messages_json = messages
        run.qa_report_json = qa_report
        run.status = "COMPLETED"
        run.current_stage = "completed"
        await db.commit()
        await db.refresh(run)
        return run

    async def cancel_session(self, db: AsyncSession, run_id: int, reason: str = "") -> AgentRun:
        """手动结束/终止对话任务：立即取消内存中的后台协程，并同步取消关联的底层 VideoTask。"""
        run = await db.scalar(select(AgentRun).where(AgentRun.id == run_id))
        if not run:
            raise ValueError("Agent 对话会话不存在")

        bg_task = _ACTIVE_RUN_TASKS.pop(run_id, None)
        if bg_task and not bg_task.done():
            bg_task.cancel()

        if run.task_id:
            linked_task = await db.scalar(select(VideoTask).where(VideoTask.id == run.task_id))
            if linked_task and linked_task.status != "COMPLETED":
                linked_task.status = "CANCELLED"
                linked_task.locked_by = None
                linked_task.locked_at = None
                linked_task.progress_message = "用户已在 Skill Agent 对话台手动结束任务"

        messages = copy.deepcopy(run.messages_json or [])
        trace = copy.deepcopy(run.steps_trace_json or [])
        note = f"（{reason.strip()}）" if reason.strip() else ""
        if run.status != "CANCELLED":
            trace.append({
                "time": _now_hms(),
                "step": "manual_cancel",
                "status": "done",
                "message": f"用户已手动结束任务{note}",
            })
            messages.append({
                "id": f"msg_{len(messages) + 1}",
                "role": "assistant",
                "created_at": _now_hms(),
                "content": f"⏹️ 已手动结束该任务{note}，不会再继续调用任何付费模型。已完成的历史素材仍保留，如需清理记录可点击右上角「删除对话」。",
            })

        run.status = "CANCELLED"
        run.current_stage = "cancelled"
        run.pending_questions_json = []
        run.messages_json = messages
        run.steps_trace_json = trace
        await db.commit()
        await db.refresh(run)
        return run

    async def delete_session(self, db: AsyncSession, run_id: int) -> None:
        """终止并删除指定的 Agent 会话记录。"""
        run = await db.scalar(select(AgentRun).where(AgentRun.id == run_id))
        if not run:
            raise ValueError("Agent 对话会话不存在")
        bg_task = _ACTIVE_RUN_TASKS.pop(run_id, None)
        if bg_task and not bg_task.done():
            bg_task.cancel()
        if run.task_id:
            linked_task = await db.scalar(select(VideoTask).where(VideoTask.id == run.task_id))
            if linked_task and linked_task.status not in ("COMPLETED", "CANCELLED"):
                linked_task.status = "CANCELLED"
                linked_task.locked_by = None
                linked_task.locked_at = None
                linked_task.progress_message = "关联对话已删除，任务自动结束"
        await db.delete(run)
        await db.commit()
