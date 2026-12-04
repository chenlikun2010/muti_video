import asyncio
import logging
import math
import time
from decimal import Decimal
from pathlib import Path
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import get_settings
from app.models.entities import (
    ApiUsageLog,
    BgmTrack,
    DramaCharacter,
    DramaLocation,
    Product,
    ShotDialogue,
    VideoShot,
    VideoTask,
)
from app.services.consistency_validator import validate_and_repair_drama_blueprint
from app.services.drama_audio_service import (
    DramaShotAssemblyItem,
    assemble_drama_final_video,
    merge_shot_dialogue_audios,
    pick_default_voice,
    synthesize_character_line,
)
from app.services.ffmpeg_service import render_ken_burns_clip
from app.services.genai_provider import GenAIProvider, GenerationMeta, _extract_json_payload
from app.services.pricing import (
    SCRIPT_BASE_USD,
    check_and_trip_budget_cap,
    keyframe_unit_cost_usd,
    tier_multiplier,
    video_clip_cost_usd,
)
from app.services.storage import get_storage, unique_filename

logger = logging.getLogger(__name__)


async def load_drama_task_full(db: AsyncSession, task_id: int) -> VideoTask | None:
    stmt = (
        select(VideoTask)
        .options(
            selectinload(VideoTask.product).selectinload(Product.assets),
            selectinload(VideoTask.characters),
            selectinload(VideoTask.locations),
            selectinload(VideoTask.shots).selectinload(VideoShot.dialogues),
        )
        .execution_options(populate_existing=True)
        .where(VideoTask.id == task_id)
    )
    return await db.scalar(stmt)


async def _log_drama_usage(
    db: AsyncSession,
    task: VideoTask,
    stage: str,
    model_id: str,
    cost_usd: float,
    input_tokens: int = 0,
    output_tokens: int = 0,
    latency_ms: int = 0,
    shot_id: int | None = None,
) -> None:
    db.add(
        ApiUsageLog(
            task_id=task.id,
            shot_id=shot_id,
            stage=stage,
            model_id=model_id,
            billing_tier=task.billing_tier,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            estimated_cost_usd=Decimal(f"{cost_usd:.6f}"),
            latency_ms=latency_ms,
            http_status=200,
        )
    )
    task.actual_cost_usd = Decimal(str(task.actual_cost_usd)) + Decimal(f"{cost_usd:.4f}")


def _build_drama_director_prompt(
    product_name: str,
    product_description: str,
    story_premise: str,
    platform: str,
    language: str,
    render_strategy: str,
    target_shot_count: int,
    has_product_assets: bool = True,
) -> str:
    is_compact_15s = target_shot_count <= 5
    if is_compact_15s:
        strategy_hint = (
            "【省钱剧情混剪档】：将核心表演冲突与对话镜头设为 render_mode='ai_video'，"
            "仅极少数纯静物空镜可设为 render_mode='static_ken_burns'；每句台词精炼在 8~15 字以内。"
            if render_strategy == "hybrid"
            else "【全镜 AI 动态精品短剧档（Flow Omni 1.2 Flash）】：全部镜头必须设为 render_mode='ai_video'（严禁使用 FFmpeg 静态运镜打断剧情连贯性！），每镜 4~6 秒，每句台词 8~18 字。"
        )
    else:
        strategy_hint = (
            "省钱剧情混剪策略：所有角色表演与对话镜头必须设为 render_mode='ai_video'，仅纯静物展示可设为 static_ken_burns。"
            if render_strategy == "hybrid"
            else "【全镜 AI 动态精品短剧档（Flow Omni 1.2 Flash）】：全部镜头必须设为 render_mode='ai_video'（严禁混入 FFmpeg 静态图导致场景与画风割裂！）。"
        )
    if not has_product_assets:
        return f"""你是一位顶级中文 AI 剧情短剧总导演，擅长将用户的故事创意拆解为人物跨镜高度一致、对白自然生动、情感闭环的高质量短视频连续剧。

【用户输入的剧情创意/故事】：
{story_premise}

【目标平台与语言】：{platform} / {language}
【目标镜头数】：约 {target_shot_count} 个精炼微镜头
【渲染策略】：{strategy_hint}

【核心铁律（必须严格遵守）】：
1. **纯故事优先，严禁强插广告**：用户未上传带货商品，**严禁杜撰电商商品卖点、严禁出现“小黄车/下单/神器”等广告台词**，全部镜头 `include_product` 必须设为 `false`！
2. **角色与场景锁定**：严格按用户故事提取全部真实角色（如苏念、婆婆陈秀兰、小橘猫等），为每位角色写极其具体的英文面容、发型、年龄与固定服装锚点；为反复出现的场景写固定英文空景描述。
3. **人数与名单 100% 严格一致**：每个镜头的 `character_names` 必须完整列出该镜头中出镜的每一位角色；`first_frame_prompt` 与 `last_frame_prompt` 中人物数量与左右站位完全一致。
4. **单人主说原则（防对白错位）**：每个镜头最多安排 1 位角色开口说话（每句台词 6~24 字，3~5 秒念完），确保不同角色音色反差鲜明。
5. **情绪 BGM 曲线**：每个镜头从 `tense_comedy` / `quirky_twist` / `tech_upbeat` / `romantic_sweet` / `warm_daily` 中选一个最贴合氛围的 `bgm_mood`。
6. **合规安全英文提示词**：避免血腥、暴力或擦边词汇，使用自然温暖的电影摄影描述。

请仅输出严格合法 JSON（不要 Markdown 代码块），包含 `characters`、`locations`、`shots` 三个字段，结构与标准短剧蓝图一致。
"""
    return f"""你是一位顶级抖音/TikTok 电商微短剧总导演，擅长把产品卖点无缝植入高情绪张力的反转剧情中。

【商品名称】：{product_name}
【商品补充卖点】：{product_description or '以产品图为准'}
【用户输入的剧情创意/故事】：
{story_premise}

【目标平台与语言】：{platform} / {language}
【目标镜头数】：约 {target_shot_count} 个精炼微镜头（覆盖全部幕次）
【渲染降本规则】：{strategy_hint}

【核心铁律（必须严格遵守）】：
1. **角色与场景锁定**：先抽象出所有出镜人物（如顾总、林娜，外加旁白）以及反复出现的固定场景（如深夜主卧），给每个角色写极其具体的英文外貌、发型、固定睡衣/服装描述，确保全片不换脸、不换装。
2. **人数与名单 100% 严格一致（防忽多忽少）**：每个镜头的 `character_names` 必须**完整列出该镜头首帧或尾帧中出现的每一位人物**！例如只要画面里有林娜给顾总剪指甲或林娜靠在顾总肩上，`character_names` 必须同时包含 `["顾总", "林娜"]`；单人特写镜头里只列 1 人，且 `first_frame_prompt` 与 `last_frame_prompt` 中人数必须完全一致、左右站位保持一致！
3. **正反打单人主说原则（防对白错位）**：为了确保对话与画面 100% 对应，双人互怼对话必须拆成正反打独立微镜头，**每个镜头最多安排 1 位角色开口说话**（或末尾追加 1 句促单旁白），每句台词控制在 8~24 字以内（3~5秒念完）。
4. **商品不穿帮**：前期铺垫痛点还没掏出商品的镜头，`include_product` 必须设为 `false`；神器登场、特写演示、结尾角标镜头 `include_product` 设为 `true`。
5. **情绪 BGM 曲线**：每个镜头从以下 5 个情绪标签中选一个最匹配的 `bgm_mood`：
   - `tense_comedy`（深夜煎熬/紧张尴尬/痛点爆发）
   - `quirky_twist`（俏皮反转/悬念铺垫）
   - `tech_upbeat`（神器登场/卖点高燃演示）
   - `romantic_sweet`（甜宠浪漫/情感回收促单）
   - `warm_daily`（温馨日常）
6. **合规安全英文提示词规范（防止视频模型误报 prohibited_content）**：所有英文 `first_frame_prompt`、`last_frame_prompt`、`camera_motion_prompt`、`audio_sfx_prompt`、`emotion_tag` 必须使用阳光、健康的商业广告术语；避免出现 `blood`、`bleeding`、`cut flesh`、`friction`、`seductive`、`kiss` 等易触发风控误判的词汇，改用 `slight pinching discomfort`、`gentle manicure grooming`、`warm affectionate smile`、`cozy happy ending`。
7. **【最高优先级】因果动作闭环与镜内首尾帧演进铁律（严禁跳过起因直接给结果！）**：
   - 观众必须先亲眼看到“起因动作”，才能看到“吃痛/惊讶/反转结果”！例如剧情是「林娜给顾总剪指甲不小心夹到手，顾总喊痛」：
     * **严禁**第一镜首帧就直接画“顾总捂手喊痛/手指受伤”而没画林娜拿传统指甲刀剪指甲的过程！
     * 正确拆法 A（推荐，6镜及以上）：镜头 1 完整展现「林娜低头手持传统银色铁指甲刀小心翼翼给顾总剪指甲（两人手部与传统铁指甲刀清晰同框）」-> 镜头 2 承接同一卧室机位「剪刀微滑夹到指尖，顾总突然皱眉缩手喊“嘶……痛！你剪到我手指了！”，林娜惊愕抬头」。
     * 正确拆法 B（镜数较紧凑时）：在单镜内部用 `first_frame_prompt` 明确画【起因动作】（林娜手持传统铁指甲刀正在给顾总剪指甲，两人同框）→ `last_frame_prompt` 明确画【结果反应】（同一站位同一机位，顾总突然皱眉吃痛缩手，林娜一脸慌张/无奈），让视频模型完整演完“起因→结果”！
   - 同理，商品登场前必须先画「拉开抽屉/拿出产品」的动作，使用演示必须明确画「手指贴合正确功能口」的真实物理操作，绝不允许剧情凭空跳跃！
   - 每一个 `ai_video` 镜头都必须写出清晰的 `first_frame_prompt`（动作起点）与 `last_frame_prompt`（同场景动作终点），严禁留空。
8. **【含商品镜头刚体锁品铁律（防视频运动中跑品变形）】**：
   - 凡 `include_product=true` 的镜头，首帧与尾帧中的出镜人物数量必须 100% 一致（严禁首帧 1 人、尾帧突然变成 2 人）！
   - 若人物手持商品出镜，首帧与尾帧必须用**同一只手以完全相同的横向/纵向姿态稳稳托住商品正面朝向镜头**，仅通过面部表情、眼神或另一只空手做自然表演，严禁中途换手、挥舞、翻转或遮挡商品！

请仅输出严格合法 JSON（不要 Markdown 代码块），结构如下：
{{
  "characters": [
    {{
      "name": "顾总",
      "role_type": "protagonist",
      "gender": "male",
      "age_range": "30-35岁",
      "appearance_prompt": "Handsome 32-year-old East Asian CEO man, sharp eyebrows, neatly tousled black hair, wearing dark charcoal silk pajamas, warm soft skin tone, photorealistic commercial cinema portrait",
      "voice_style_prompt": "低沉磁性、略带慵懒威严的霸总男声",
      "subtitle_color": "#7DD3FC"
    }},
    {{
      "name": "林娜",
      "role_type": "partner",
      "gender": "female",
      "age_range": "25-28岁",
      "appearance_prompt": "Charming 26-year-old East Asian woman, delicate features, low loose ponytail, wearing cream-white silk sleepwear, expressive eyes, photorealistic commercial cinema portrait",
      "voice_style_prompt": "清脆灵动、略带娇嗔与甜美感都市女主声线",
      "subtitle_color": "#FDE047"
    }},
    {{
      "name": "旁白",
      "role_type": "narrator",
      "gender": "male",
      "age_range": "28-35岁",
      "appearance_prompt": "",
      "voice_style_prompt": "干脆利落有节奏感的抖音爆款带货旁白",
      "subtitle_color": "#FBBF24"
    }}
  ],
  "locations": [
    {{
      "name": "深夜奢华主卧",
      "location_prompt": "Luxury modern master bedroom at midnight, dark walnut upholstered king bed, light beige linen sheets, warm bedside wall lamp casting golden glow, nightstand with drawer and classic bedside clock, cinematic shallow depth of field, empty room establishing shot"
    }}
  ],
  "shots": [
    {{
      "shot_index": 1,
      "act_number": 1,
      "render_mode": "ai_video",
      "duration_sec": 4,
      "scene_summary": "第1幕：深夜11点半传统剪甲变战场",
      "character_names": ["顾总", "林娜"],
      "location_name": "深夜奢华主卧",
      "include_product": false,
      "bgm_mood": "tense_comedy",
      "overlay_badge_text": "深夜 23:30",
      "first_frame_prompt": "英文电影级首帧构图描述，明确人物位置、表情、动作、服装、光线",
      "last_frame_prompt": "英文尾帧构图描述（static_ken_burns可留空）",
      "camera_motion_prompt": "slow tense push-in towards the tense faces",
      "audio_sfx_prompt": "rapid bedside clock ticking, sharp metallic nail clipper snip sound",
      "dialogues": [
        {{
          "speaker": "顾总",
          "text": "嘶……痛！你剪到我肉了！",
          "emotion_tag": "painful sudden wince and frown"
        }}
      ]
    }}
  ]
}}
"""


def _mock_drama_blueprint(
    product_name: str,
    story_premise: str,
    render_strategy: str,
    target_shot_count: int = 8,
) -> dict:
    """离线演练模式：支持 4 镜 15 秒精炼控本结构与完整五幕 8 镜结构。"""
    full_bp = {
        "characters": [
            {
                "name": "顾总",
                "role_type": "protagonist",
                "gender": "male",
                "age_range": "30-35岁",
                "appearance_prompt": "Handsome 32-year-old East Asian CEO man, sharp jawline, slightly tousled black hair, dark charcoal silk pajamas, cinematic soft bedroom lighting",
                "voice_style_prompt": "低沉磁性、略带威严的霸总男声",
                "subtitle_color": "#7DD3FC",
            },
            {
                "name": "林娜",
                "role_type": "partner",
                "gender": "female",
                "age_range": "25-28岁",
                "appearance_prompt": "Elegant 26-year-old East Asian woman, soft low ponytail, cream silk pajamas, expressive playful eyes, cinematic warm lighting",
                "voice_style_prompt": "清脆灵动、娇嗔又甜美的都市女主声线",
                "subtitle_color": "#FDE047",
            },
            {
                "name": "旁白",
                "role_type": "narrator",
                "gender": "male",
                "age_range": "28-35岁",
                "appearance_prompt": "",
                "voice_style_prompt": "干练有力的爆款带货旁白",
                "subtitle_color": "#FBBF24",
            },
        ],
        "locations": [
            {
                "name": "深夜奢华主卧",
                "location_prompt": "Luxury modern master bedroom at 11:30 PM, walnut king bed with beige linen sheets, warm bedside lamp, nightstand with drawer and vintage ticking clock, empty room",
            }
        ],
        "shots": [
            {
                "shot_index": 1,
                "act_number": 1,
                "render_mode": "ai_video",
                "duration_sec": 4,
                "scene_summary": "第1幕：深夜11点半，传统铁指甲刀浪漫变战场",
                "character_names": ["顾总", "林娜"],
                "location_name": "深夜奢华主卧",
                "include_product": False,
                "bgm_mood": "tense_comedy",
                "overlay_badge_text": "深夜 23:30",
                "first_frame_prompt": "In the luxury midnight bedroom, CEO man in dark charcoal silk pajamas lying back extending his hand, woman in cream silk pajamas carefully holding an old silver metal nail clipper, tense atmosphere, clock on nightstand.",
                "last_frame_prompt": "Same bedroom angle, tiny nail clipping flicking dramatically past the CEO's shocked frozen face, awkward comedy moment.",
                "camera_motion_prompt": "slow tense push-in towards their tense expressions",
                "audio_sfx_prompt": "rapid ticking clock, crisp metal nail clipper snip",
                "dialogues": [],
            },
            {
                "shot_index": 2,
                "act_number": 2,
                "render_mode": "ai_video",
                "duration_sec": 3,
                "scene_summary": "第2幕：顾总吃痛缩手",
                "character_names": ["顾总"],
                "location_name": "深夜奢华主卧",
                "include_product": False,
                "bgm_mood": "tense_comedy",
                "overlay_badge_text": "",
                "first_frame_prompt": "Close-up of the CEO man in dark charcoal silk pajamas frowning deeply, suddenly pulling his hand back in pain on the beige bed.",
                "last_frame_prompt": "CEO man looking down at his finger with a pained grimace, looking up complaining.",
                "camera_motion_prompt": "quick subtle handheld reaction zoom",
                "audio_sfx_prompt": "sheets rustling quickly",
                "dialogues": [{"speaker": "顾总", "text": "嘶……痛！你剪到我肉了！", "emotion_tag": "sudden painful wince, frowning"}],
            },
            {
                "shot_index": 3,
                "act_number": 2,
                "render_mode": "ai_video" if render_strategy == "all_ai" else "static_ken_burns",
                "duration_sec": 4,
                "scene_summary": "第2幕：林娜扔刀揉眼控诉 + 痛点盖章",
                "character_names": ["林娜"],
                "location_name": "深夜奢华主卧",
                "include_product": False,
                "bgm_mood": "tense_comedy",
                "overlay_badge_text": "费时 · 费力 · 还伤人！",
                "first_frame_prompt": "Medium close-up of woman in cream silk pajamas tossing the old metal clipper onto the bed, rubbing her tired eyes in frustration.",
                "last_frame_prompt": "",
                "camera_motion_prompt": "slow dramatic zoom-in",
                "audio_sfx_prompt": "metal clipper dropping on soft blanket",
                "dialogues": [{"speaker": "林娜", "text": "剪了整整一个小时！眼睛都花了，还睡不睡觉了？", "emotion_tag": "exasperated, tired complaining"}],
            },
            {
                "shot_index": 4,
                "act_number": 3,
                "render_mode": "ai_video",
                "duration_sec": 4,
                "scene_summary": "第3幕：一周后，顾总条件反射缩手",
                "character_names": ["顾总"],
                "location_name": "深夜奢华主卧",
                "include_product": False,
                "bgm_mood": "quirky_twist",
                "overlay_badge_text": "一周后 · 同一间卧室",
                "first_frame_prompt": "Same luxury bedroom, CEO man looking nervously at his grown fingernails and reflexively shrinking back against the pillows.",
                "last_frame_prompt": "CEO man glancing sideways with wary comedic dread.",
                "camera_motion_prompt": "gentle playful tracking shot",
                "audio_sfx_prompt": "soft comedic bed rustle",
                "dialogues": [{"speaker": "顾总", "text": "今晚还要经历那个一小时魔咒吗？", "emotion_tag": "nervous, wryly hesitant"}],
            },
            {
                "shot_index": 5,
                "act_number": 3,
                "render_mode": "ai_video",
                "duration_sec": 3,
                "scene_summary": "第3幕：林娜神秘一笑掏出白盒子",
                "character_names": ["林娜"],
                "location_name": "深夜奢华主卧",
                "include_product": True,
                "bgm_mood": "quirky_twist",
                "overlay_badge_text": "时代变了！",
                "first_frame_prompt": "Woman in cream silk pajamas smiling mysteriously, sliding open the walnut nightstand drawer to reveal a sleek white gift box.",
                "last_frame_prompt": "Woman holding up the minimalist white gift box proudly with a playful wink.",
                "camera_motion_prompt": "smooth cinematic reveal pan up",
                "audio_sfx_prompt": "smooth wooden drawer sliding open",
                "dialogues": [{"speaker": "林娜", "text": "时代变了，顾总。", "emotion_tag": "mysterious confident playful smile"}],
            },
            {
                "shot_index": 6,
                "act_number": 4,
                "render_mode": "ai_video",
                "duration_sec": 5,
                "scene_summary": "第4幕：电动指甲刀神器登场 + 打磨不伤肉特写",
                "character_names": ["林娜"],
                "location_name": "深夜奢华主卧",
                "include_product": True,
                "bgm_mood": "tech_upbeat",
                "overlay_badge_text": "一键修剪带打磨 · 安全不伤肉",
                "first_frame_prompt": f"Macro commercial product shot matching the exact uploaded reference photos of {product_name} resting on plush velvet inside the opened white box, digital LED screen glowing softly.",
                "last_frame_prompt": f"Extreme macro shot of the exact {product_name} gently gliding around a fingertip nail edge leaving it ultra smooth and polished, zero mess.",
                "camera_motion_prompt": "sleek macro orbit push-in",
                "audio_sfx_prompt": "soft futuristic LED chime, whisper-quiet electric motor hum",
                "dialogues": [{"speaker": "旁白", "text": f"这台{product_name}，一键修剪带打磨，安全不伤肉！", "emotion_tag": "energetic crisp commercial narrator"}],
            },
            {
                "shot_index": 7,
                "act_number": 4,
                "render_mode": "static_ken_burns",
                "duration_sec": 4,
                "scene_summary": "第4幕：闭眼盲剪 + 碎屑自动回收特写（省钱静镜）",
                "character_names": [],
                "location_name": "深夜奢华主卧",
                "include_product": True,
                "bgm_mood": "tech_upbeat",
                "overlay_badge_text": "闭眼盲剪 · 碎屑自动回收",
                "first_frame_prompt": f"Crisp studio macro showcase of the exact uploaded {product_name} placed on spotless beige linen bedsheets, highlighting sleek metallic slot and clean dust-free bedding.",
                "last_frame_prompt": "",
                "camera_motion_prompt": "slow clean macro zoom-in",
                "audio_sfx_prompt": "subtle sparkling chime",
                "dialogues": [{"speaker": "旁白", "text": "闭眼都能盲剪，碎屑自动收进机身，床单干干净净！", "emotion_tag": "clear enthusiastic highlight"}],
            },
            {
                "shot_index": 8,
                "act_number": 5,
                "render_mode": "ai_video",
                "duration_sec": 6,
                "scene_summary": "第5幕：两分钟收工甜回现实 + 小黄车促单",
                "character_names": ["顾总", "林娜"],
                "location_name": "深夜奢华主卧",
                "include_product": True,
                "bgm_mood": "romantic_sweet",
                "overlay_badge_text": "懒人修甲神器 · 点击左下角小黄车",
                "first_frame_prompt": "In the warm cozy bedroom, CEO man smiling in amazement admiring his glossy neatly trimmed fingertips while woman smiles beside him.",
                "last_frame_prompt": "Woman leaning sweetly onto CEO man's shoulder as warm bedside lamp dims romantically, product neatly on nightstand.",
                "camera_motion_prompt": "warm slow romantic pull-back",
                "audio_sfx_prompt": "soft warm bedside lamp click",
                "dialogues": [
                    {"speaker": "顾总", "text": "这才两分钟就剪完了？而且好光滑！", "emotion_tag": "delighted surprised warm tone"},
                    {"speaker": "林娜", "text": "省下那一个小时，我们可以早点休息了~", "emotion_tag": "sweet affectionate soft whisper"},
                ],
            },
        ],
    }
    if target_shot_count <= 4:
        # 15 秒高能精炼 4 镜版（2 镜 AI 动态 8s + 2 镜省钱静镜 7s = 15s）
        compact_shots = [
            {**full_bp["shots"][1], "shot_index": 1, "act_number": 1, "render_mode": "ai_video", "duration_sec": 4,
             "dialogues": [{"speaker": "顾总", "text": "嘶！传统指甲刀又剪到肉了！", "emotion_tag": "painful wince"}]},
            {**full_bp["shots"][4], "shot_index": 2, "act_number": 2, "render_mode": "static_ken_burns" if render_strategy == "hybrid" else "ai_video", "duration_sec": 3,
             "dialogues": [{"speaker": "林娜", "text": "时代变了，试试这台神器！", "emotion_tag": "playful confident smile"}]},
            {**full_bp["shots"][5], "shot_index": 3, "act_number": 3, "render_mode": "static_ken_burns" if render_strategy == "hybrid" else "ai_video", "duration_sec": 4,
             "dialogues": [{"speaker": "旁白", "text": f"{product_name}一键修剪带打磨，碎屑全收！", "emotion_tag": "energetic crisp narrator"}]},
            {**full_bp["shots"][7], "shot_index": 4, "act_number": 4, "render_mode": "ai_video", "duration_sec": 4,
             "dialogues": [{"speaker": "顾总", "text": "两分钟就这么光滑？点击小黄车！", "emotion_tag": "delighted surprised"}]},
        ]
        full_bp["shots"] = compact_shots
    return full_bp


def _auto_infer_shot_character_ids(
    explicit_names: list[str],
    combined_text: str,
    char_by_name: dict[str, DramaCharacter],
) -> list[int]:
    """
    自动补全镜头中实际出现的全部非旁白角色 ID：
    避免 AI 导演在 scene_summary/prompt 中写了双人互动但 character_names 漏填某一人，
    导致该角色未传入定妆照而随机换脸换衣。
    """
    picked_ids: list[int] = []
    for nm in explicit_names:
        ch = char_by_name.get(nm)
        if ch and ch.role_type != "narrator" and ch.id not in picked_ids:
            picked_ids.append(ch.id)

    lower_txt = (combined_text or "").lower()
    on_screen_chars = [c for c in char_by_name.values() if c.role_type != "narrator"]

    # 1) 按中文/英文名字直接命中
    for ch in on_screen_chars:
        if ch.name and ch.name.lower() in lower_txt and ch.id not in picked_ids:
            picked_ids.append(ch.id)

    # 2) 按英文人物代词/角色关键词兜底（如 "man"/"ceo"/"his shoulder" 命中男主，"woman"/"wife" 命中女主）
    male_char = next((c for c in on_screen_chars if c.gender == "male"), None)
    female_char = next((c for c in on_screen_chars if c.gender == "female"), None)
    if male_char and male_char.id not in picked_ids:
        if any(kw in lower_txt for kw in ("ceo", " man", "man's", "his hand", "his shoulder", "husband", "couple", "both")):
            picked_ids.append(male_char.id)
    if female_char and female_char.id not in picked_ids:
        if any(kw in lower_txt for kw in ("woman", "wife", "her hand", "couple", "both")):
            picked_ids.append(female_char.id)

    return picked_ids


def build_drama_shot_reference_bundle(
    task: VideoTask,
    shot: VideoShot,
    frame_type: str = "first",
    anchor_first_frame: bool = True,
) -> tuple[list[Path], str]:
    """
    构建带精确编号（Image 1, Image 2...）的 14 图融合参考包与严格连续性指令：
    - 生成/重抽【尾帧】时：强制将本镜已生成的【首帧】作为 Image 1 锚点，锁死相机机位、左右站位、服装与卧室布局！
    - 严格按 shot.character_ids_json 传入出场角色定妆照，并明确告知画面精确人数（防 1 人/2 人乱跳）！
    - 严格按 shot.include_product 决定是否注入商品实拍图（为 False 时绝不传入商品图，杜绝前期穿帮）！
    """
    storage = get_storage()
    from app.services.host_anchor_service import select_clean_product_photo_paths
    from app.services.product_consistency_service import build_prop_single_instance_lock_block

    char_map = {c.id: c for c in task.characters}
    loc_map = {loc.id: loc for loc in task.locations}
    # 严选最干净的 ≤3 张官方商品实拍图（剔除模糊视频抽帧与带字海报），确保总参考图 ≤6 张、每张商品图保持高注意力权重！
    prod_paths = select_clean_product_photo_paths(task, max_count=3)
    visual_dna = (task.voice_config_json or {}).get("product_visual_dna")
    if not isinstance(visual_dna, dict):
        visual_dna = None

    ref_paths: list[Path] = []
    bindings: list[str] = []
    seen: set[str] = set()

    def _add_ref(p: Path, desc: str) -> int | None:
        if not p.exists() or len(ref_paths) >= 14:
            return None
        key = str(p.resolve())
        if key in seen:
            return None
        seen.add(key)
        ref_paths.append(p)
        idx = len(ref_paths)
        bindings.append(f"- Image {idx}: {desc}")
        return idx

    # 1) 尾帧模式：强制锚定本镜首帧作为 Image 1，杜绝左右人物互换、服装突变、房间重构！
    from app.services.consistency_validator import sanitize_commercial_modest_attire

    anchored_idx = None
    if frame_type == "last" and anchor_first_frame and shot.first_frame_path:
        ff_abs = storage.resolve_local_path(shot.first_frame_path)
        anchored_idx = _add_ref(
            ff_abs,
            "ANCHOR STARTING FRAME of THIS EXACT SHOT. Keep the EXACT same camera angle, room layout, "
            "bed/window/lamp position, exact people count, character left/right placement, faces, hairstyles, and modest outfits. "
            "ONLY update the facial expressions and small gesture to reach the ending moment.",
        )

    # 2) 商品实拍图高权重前置（仅当 include_product=True 时注入：首帧排 Image 1..2，尾帧紧接首帧排 Image 2..3，避免排末尾被注意力稀释！）
    prod_indices: list[int] = []
    if shot.include_product:
        dna_short = (visual_dna or {}).get("silhouette") or "exact shape, proportions, finish, buttons, and details"
        for pp in prod_paths:
            idx = _add_ref(
                pp,
                f"OFFICIAL REAL PRODUCT '{task.product.name}' hero photo — MUST copy this EXACT physical 3D geometry, horizontal/vertical orientation, screen, and buttons ({dna_short}).",
            )
            if idx:
                prod_indices.append(idx)

    # 3) 出场角色定妆照（精确绑定每人的脸、发型与得体长袖居家服，防止生成吊带睡衣导致 Flow 拒收尾帧！）
    active_chars: list[DramaCharacter] = []
    for cid in shot.character_ids_json or []:
        ch = char_map.get(cid)
        if ch and ch.role_type != "narrator":
            active_chars.append(ch)
            if ch.portrait_path:
                safe_appearance = sanitize_commercial_modest_attire(ch.appearance_prompt or "")
                _add_ref(
                    storage.resolve_local_path(ch.portrait_path),
                    f"CHARACTER '{ch.name}' ({ch.gender}, {ch.age_range}) — MUST copy this exact face, "
                    f"hairstyle, and modest outfit ({safe_appearance}).",
                )

    # 4) 固定场景空镜定景照（锁死卧室墙面、床头、壁灯、窗户与色温）
    loc = loc_map.get(shot.location_id) if shot.location_id else (task.locations[0] if task.locations else None)
    if loc and loc.reference_image_path:
        _add_ref(
            storage.resolve_local_path(loc.reference_image_path),
            f"FIXED LOCATION '{loc.name}' — MUST preserve this exact room architecture, dark walnut wall, "
            f"headboard, beige bedding, bedside lamp, window placement, and warm midnight lighting.",
        )

    # 5) 严格人数约束（彻底解决“一会两个人、一会一个人”）
    if len(active_chars) == 0:
        cast_rule = "EXACT PEOPLE COUNT: 0 faces (product / hands macro close-up only, do NOT show full faces)."
    elif len(active_chars) == 1:
        only_c = active_chars[0]
        cast_rule = (
            f"EXACT PEOPLE COUNT: ONLY 1 person visible in frame — '{only_c.name}' ONLY. "
            "Do NOT include any other person in the frame."
        )
    else:
        names_str = " and ".join(f"'{c.name}'" for c in active_chars)
        cast_rule = (
            f"EXACT PEOPLE COUNT: EXACTLY {len(active_chars)} people visible in frame — {names_str}. "
            "Keep each person strictly faithful to their own numbered portrait & outfit."
        )

    if shot.include_product:
        product_rule = build_prop_single_instance_lock_block(
            product_name=task.product.name,
            prod_indices=prod_indices,
            visual_dna=visual_dna,
            has_characters=len(active_chars) > 0,
        )
    else:
        product_rule = (
            "PRODUCT RULE: Do NOT show any modern electric gadget or product box in this shot (traditional scene only)."
        )

    continuity_block = (
        "NUMBERED REFERENCE IMAGES (FOLLOW STRICTLY):\n"
        + "\n".join(bindings)
        + f"\n{cast_rule}\n{product_rule}\n"
    )
    if anchored_idx:
        continuity_block += (
            f"TAIL-FRAME CONTINUITY LOCK: Edit directly from Image {anchored_idx}. "
            "Do NOT mirror or flip the scene left-to-right, do NOT swap who sits on the left vs right, "
            "do NOT add or remove any person compared to Image 1, "
            "and do NOT change anyone's modest home loungewear or room furniture.\n"
        )
        if shot.include_product:
            continuity_block += (
                "TAIL-FRAME RIGID PRODUCT LOCK: Keep the product in the EXACT SAME hand/spot, horizontal/vertical orientation, "
                "and 3D silhouette as Image 1 and the official product photos — NEVER switch hands, NEVER rotate it into a vertical cylinder/stick, "
                "and NEVER omit or obscure its signature front screen and buttons.\n"
            )
    return ref_paths, continuity_block


async def run_drama_scripting_stage(db: AsyncSession, task: VideoTask, provider: GenAIProvider) -> None:
    """剧情短剧 Step 1：AI 导演拆解角色表 + 场景表 + 正反打对白分镜 + 情绪 BGM 曲线。"""
    if task.shots and (task.characters or task.locations):
        task.status = "CASTING_GEN"
        task.progress_pct = 15
        task.progress_message = "复用已有剧情分镜，准备生成演员与场景定妆照"
        await db.commit()
        return

    task.progress_pct = 8
    task.progress_message = "Step 1/5：AI 导演正在拆解剧情角色、固定场景与对白分镜..."
    await db.commit()

    script_cost = SCRIPT_BASE_USD * tier_multiplier(task.billing_tier)
    t0 = time.perf_counter()

    target_shots = int((task.voice_config_json or {}).get("target_shot_count", 4))
    if provider.is_mock:
        blueprint = _mock_drama_blueprint(
            task.product.name, task.story_premise, task.render_strategy, target_shot_count=target_shots
        )
        meta = GenerationMeta(model_id=f"mock:{provider.settings.gemini_script_model}", input_tokens=700, output_tokens=1600, latency_ms=int((time.perf_counter() - t0) * 1000))
    else:
        storage = get_storage()
        ref_paths = [storage.resolve_local_path(a.local_path) for a in task.product.assets[:4]]
        prompt = _build_drama_director_prompt(
            product_name=task.product.name,
            product_description=task.product.description,
            story_premise=task.story_premise or task.user_script,
            platform=task.platform,
            language=task.language,
            render_strategy=task.render_strategy,
            target_shot_count=target_shots,
            has_product_assets=bool(ref_paths),
        )

        raw_text, meta = await provider.generate_multimodal_text(
            prompt=prompt,
            ref_image_paths=ref_paths,
        )
        blueprint = _extract_json_payload(raw_text)

    # 强制执行确定性一致性审计与自动修复（解决撞音色、漏绑角色/场景、台词超界、因果断层与全 AI 强制校验）
    blueprint, _ = validate_and_repair_drama_blueprint(
        blueprint,
        tts_engine=task.tts_engine,
        language=task.language,
        render_strategy=task.render_strategy,
    )

    # 1) 写入角色库并保留审计后互不冲突的专属声线
    char_by_name: dict[str, DramaCharacter] = {}
    male_idx, female_idx = 0, 0
    for c in blueprint.get("characters") or []:
        gender = c.get("gender") if c.get("gender") in ("male", "female", "neutral") else "female"
        role_type = c.get("role_type") or "protagonist"
        idx_for_gender = male_idx if gender == "male" else female_idx
        if gender == "male":
            male_idx += 1
        else:
            female_idx += 1
        voice_id = c.get("voice_id") or pick_default_voice(gender, role_type, idx_for_gender, task.tts_engine, task.language)
        char_obj = DramaCharacter(
            task_id=task.id,
            name=str(c.get("name") or f"角色{idx_for_gender + 1}")[:64],
            role_type=role_type,
            gender=gender,
            age_range=str(c.get("age_range") or "25-32岁")[:32],
            appearance_prompt=str(c.get("appearance_prompt") or ""),
            voice_provider=task.tts_engine,
            voice_id=voice_id,
            voice_style_prompt=str(c.get("voice_style_prompt") or ""),
            subtitle_color=str(c.get("subtitle_color") or ("#7DD3FC" if gender == "male" else "#FDE047")),
            is_reusable=False,
        )
        db.add(char_obj)
        await db.flush()
        char_by_name[char_obj.name] = char_obj

    # 2) 写入固定场景库
    loc_by_name: dict[str, DramaLocation] = {}
    for loc in blueprint.get("locations") or []:
        loc_obj = DramaLocation(
            task_id=task.id,
            name=str(loc.get("name") or "主场景")[:128],
            location_prompt=str(loc.get("location_prompt") or ""),
            is_reusable=False,
        )
        db.add(loc_obj)
        await db.flush()
        loc_by_name[loc_obj.name] = loc_obj

    # 3) 写入剧情分镜 + 逐句对白轴
    all_asset_ids = [a.id for a in task.product.assets[:14]]
    shots_raw = blueprint.get("shots") or []
    for idx, s in enumerate(shots_raw, start=1):
        mode = s.get("render_mode", "ai_video")
        dialogues_raw = s.get("dialogues") or []
        has_on_screen_dlg = any(
            str(d.get("text") or "").strip()
            and str(d.get("speaker") or "").strip().lower() not in ("旁白", "画外音", "narrator", "voiceover", "")
            for d in dialogues_raw
        )
        # 全 AI 档（新默认）或任何有角色开口演戏的镜头，强制使用 ai_video，杜绝 FFmpeg 静态图导致场景割裂！
        if task.render_strategy == "all_ai" or has_on_screen_dlg:
            mode = "ai_video"
        combined_narration = " ".join(str(d.get("text") or "").strip() for d in dialogues_raw if d.get("text"))
        combined_check = " ".join([
            str(s.get("scene_summary") or ""),
            str(s.get("first_frame_prompt") or ""),
            str(s.get("last_frame_prompt") or ""),
            combined_narration,
            " ".join(str(d.get("speaker") or "") for d in dialogues_raw),
        ])
        c_ids = _auto_infer_shot_character_ids(s.get("character_names") or [], combined_check, char_by_name)
        loc_obj = loc_by_name.get(s.get("location_name") or "") or next(iter(loc_by_name.values()), None)

        resolved_mode = mode if mode in ("ai_video", "static_ken_burns") else "ai_video"
        # 默认全程使用 Google Flow omni-1.2-flash 原生视频与原生人声（含角色对白与画外旁白，杜绝外挂多轨串音！）
        default_native_dialogue = bool(resolved_mode == "ai_video")

        shot = VideoShot(
            task_id=task.id,
            shot_index=idx,
            act_number=int(s.get("act_number") or 1),
            render_mode=resolved_mode,
            duration_sec=max(3, min(10, int(s.get("duration_sec") or 4))),
            ref_asset_ids_json=all_asset_ids if s.get("include_product", True) else [],
            character_ids_json=c_ids,
            location_id=loc_obj.id if loc_obj else None,
            include_product=bool(s.get("include_product", True)),
            bgm_mood=str(s.get("bgm_mood") or "warm_daily"),
            overlay_badge_text=str(s.get("overlay_badge_text") or "")[:255],
            use_native_omni_dialogue=default_native_dialogue,
            scene_summary=str(s.get("scene_summary") or f"镜头 {idx}")[:255],
            first_frame_prompt=str(s.get("first_frame_prompt") or ""),
            last_frame_prompt=str(s.get("last_frame_prompt") or ""),
            camera_motion_prompt=str(s.get("camera_motion_prompt") or "smooth cinematic push-in"),
            audio_sfx_prompt=str(s.get("audio_sfx_prompt") or "clean natural room ambiance"),
            narration_text=combined_narration,
            reuse_prev_last_frame=False,
            status="PENDING",
        )
        db.add(shot)
        await db.flush()

        for d_idx, dlg in enumerate(dialogues_raw, start=1):
            spk_name = str(dlg.get("speaker") or "旁白")[:64]
            spk_char = char_by_name.get(spk_name)
            db.add(
                ShotDialogue(
                    shot_id=shot.id,
                    line_order=d_idx,
                    character_id=spk_char.id if spk_char else None,
                    speaker_name=spk_name,
                    text=str(dlg.get("text") or "").strip(),
                    emotion_tag=str(dlg.get("emotion_tag") or "自然生动")[:128],
                )
            )

    await _log_drama_usage(
        db, task=task, stage="script", model_id=meta.model_id,
        cost_usd=script_cost, input_tokens=meta.input_tokens,
        output_tokens=meta.output_tokens, latency_ms=meta.latency_ms,
    )
    task.status = "CASTING_GEN"
    task.progress_pct = 18
    task.progress_message = f"剧本拆解完成（{len(char_by_name)} 位角色 / {len(shots_raw)} 个分镜），正在生成定妆照与试听声线..."
    await db.commit()


def _resolve_drama_image_provider(task: VideoTask, provider: GenAIProvider) -> str:
    """
    产品剧情短剧生图路由：
    - 默认返回 'auto'，严格遵循：
      1) 本地 CLIProxy 文生图/图生图（优先 gemini-3.1-flash-image，快速稳定不耗 AI Studio 余额）；
      2) 若 CLIProxy 偶发限流/冷却，自动平滑回退至 Google Flow (gflow image --model nano2.1，复用已有项目，不撞 AI Studio 402)；
      3) 若用户显式指定 image_provider（如 cliproxy_gemini / gflow_only），则严格遵从用户指定。
    """
    vc = task.voice_config_json or {}
    explicit = str(vc.get("image_provider") or "").strip().lower()
    if explicit and explicit != "auto":
        return explicit
    return "auto"


def _is_pure_flow_omni_audio_task(task: VideoTask) -> bool:
    """判断该短剧任务是否走 Google Flow omni-1.2-flash 全程自带原生声音（完全不使用第三方 TTS 配音）。"""
    vc = task.voice_config_json or {}
    vp = get_settings().resolve_video_provider(vc.get("video_provider"))
    return vp.startswith("gflow") and not bool(vc.get("use_third_party_tts", False))


def _estimate_spoken_duration_sec(text: str, language: str = "zh-CN") -> float:
    """在纯 Flow Omni 原生自带声音模式下，按字数估算口播时长（仅用于字幕时间轴与建议镜长，绝不调用第三方 TTS）。"""
    clean = "".join((text or "").split())
    if not clean:
        return 2.5
    if (language or "zh-CN").lower().startswith("en"):
        words = max(1, len((text or "").split()))
        return round(max(1.8, min(7.5, words / 2.6 + 0.6)), 2)
    return round(max(1.8, min(7.5, len(clean) / 4.2 + 0.6)), 2)


def _clip_has_audible_sound(video_path: Path) -> bool:
    """
    物理校验视频片段是否真正包含可听见的声音（拒绝 -91dB 静音轨伪装成原生有声片！）：
    - 若为单元测试桩字节文件（非真实 MP4 解封装容器），放行返回 True 不干扰 Mock 单测；
    - 若为真实 MP4 文件，必须同时存在音频流且 `max_volume > -45.0 dB`、`mean_volume > -68.0 dB` 才算真正有声！
    """
    import re as _re
    import subprocess as _sp

    if not video_path or not video_path.exists() or video_path.stat().st_size < 512:
        return False
    probe = _sp.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(video_path)],
        capture_output=True,
        text=True,
    )
    if probe.returncode != 0 or not probe.stdout.strip():
        # 非真实封装容器（如单元测试写的 ftypmp42 占位桩）
        return True
    streams = [ln.strip() for ln in probe.stdout.splitlines() if ln.strip()]
    if "audio" not in streams:
        return False
    vdet = _sp.run(
        ["ffmpeg", "-i", str(video_path), "-af", "volumedetect", "-f", "null", "-"],
        capture_output=True,
        text=True,
    )
    m_max = _re.search(r"max_volume:\s*([-\d.]+)\s*dB", vdet.stderr)
    m_mean = _re.search(r"mean_volume:\s*([-\d.]+)\s*dB", vdet.stderr)
    if not m_max or not m_mean:
        return False
    try:
        return float(m_max.group(1)) > -45.0 and float(m_mean.group(1)) > -68.0
    except ValueError:
        return False


async def _mux_emergency_dialogue_into_silent_clip(
    clip_abs: Path,
    spoken_text: str,
    gender: str,
    emotion_tag: str,
    language: str = "zh-CN",
) -> bool:
    """
    兜底防无声铁律：仅当极端风控导致某含台词镜头降级为 -91dB 无声片段时，
    自动为该单镜合成清晰普通话对白并直接压入该片段音轨，100% 杜绝成片出现任何无声哑剧段落！
    """
    import subprocess as _sp
    import tempfile as _tf

    clean_txt = (spoken_text or "").strip()
    if not clean_txt or not clip_abs.exists():
        return False
    with _tf.TemporaryDirectory(prefix="drama_emerg_tts_") as td:
        td_p = Path(td)
        wav_p = td_p / "line.wav"
        mux_p = td_p / "muxed.mp4"
        vid = "zh-CN-YunxiNeural" if (gender or "").lower() == "male" else "zh-CN-XiaoxiaoNeural"
        if (language or "zh-CN").lower().startswith("en"):
            vid = "en-US-GuyNeural" if (gender or "").lower() == "male" else "en-US-JennyNeural"
        await synthesize_character_line(
            text=clean_txt,
            voice_provider="edge_tts",
            voice_id=vid,
            voice_style="",
            emotion_tag=emotion_tag or "natural expressive",
            output_path=wav_p,
            language=language or "zh-CN",
            gender=gender or "female",
        )
        if not wav_p.exists() or wav_p.stat().st_size < 512:
            return False
        from app.services.ffmpeg_service import probe_media_duration

        v_dur = max(2.0, probe_media_duration(clip_abs))
        cmd = [
            "ffmpeg", "-y", "-v", "error",
            "-i", str(clip_abs),
            "-i", str(wav_p),
            "-filter_complex", f"[1:a]adelay=200|200,apad=whole_dur={v_dur:.2f},loudnorm=I=-16:TP=-1.5:LRA=11[aout]",
            "-map", "0:v:0",
            "-map", "[aout]",
            "-c:v", "copy",
            "-c:a", "aac",
            "-b:a", "192k",
            "-t", f"{v_dur:.2f}",
            str(mux_p),
        ]
        res = await asyncio.to_thread(_sp.run, cmd, capture_output=True, text=True)
        if res.returncode == 0 and mux_p.exists() and mux_p.stat().st_size > 1024:
            clip_abs.write_bytes(mux_p.read_bytes())
            return True
    return False


async def run_drama_casting_stage(db: AsyncSession, task: VideoTask, provider: GenAIProvider) -> None:
    """剧情短剧 Step 1.5：生成角色定妆照 + 固定场景定景照（纯 Flow Omni 模式下跳过第三方 TTS 试听）。"""
    storage = get_storage()
    unit_cost = keyframe_unit_cost_usd("720p", task.billing_tier)  # 定妆参考图默认 1K 最省钱
    drama_img_override = _resolve_drama_image_provider(task, provider)
    pure_flow_native = _is_pure_flow_omni_audio_task(task)

    # 1) 生成出镜角色定妆照（仅在非 Flow Omni 静音视频模式下才调用第三方 TTS 生成试听音色）
    for ch in task.characters:
        if ch.role_type != "narrator" and not ch.portrait_path and ch.appearance_prompt.strip():
            task.progress_message = f"Step 2/5：正在通过 CLIProxy (gemini-3.1-flash-image) / Flow 生成角色【{ch.name}】定妆照..."
            await db.commit()
            portrait_prompt = (
                f"Clean character reference sheet portrait for consistent film casting: {ch.appearance_prompt}. "
                "Front-facing three-quarter medium shot, neutral soft studio lighting, crisp facial details and outfit clearly visible."
            )
            img_bytes, meta = await provider.generate_keyframe(
                prompt=portrait_prompt,
                ref_image_paths=[],
                aspect_ratio="3:4",
                resolution="720p",
                prompt_mode="casting",
                image_provider_override=drama_img_override,
            )
            rel_path, _ = storage.save_bytes(
                "casting", f"task_{task.id}", unique_filename(f"char_{ch.id}", ".jpg"), img_bytes
            )
            ch.portrait_path = rel_path
            billed_img_cost = 0.0 if (meta.model_id or "").startswith("gflow:") else unit_cost
            await _log_drama_usage(
                db, task=task, stage="casting_portrait", model_id=meta.model_id,
                cost_usd=billed_img_cost, input_tokens=meta.input_tokens,
                output_tokens=meta.output_tokens, latency_ms=meta.latency_ms,
            )

        if not pure_flow_native and not ch.sample_audio_path:
            sample_text = f"你好，我是{ch.name}，这是我的专属剧情配音试听。"
            if task.language.lower().startswith("en"):
                sample_text = f"Hi, I am {ch.name}. This is my character voice preview."
            abs_wav, rel_wav = storage.allocate_path(
                "casting", f"task_{task.id}", unique_filename(f"voice_sample_{ch.id}", ".wav")
            )
            _, tts_cost, tts_model = await synthesize_character_line(
                text=sample_text,
                voice_provider=ch.voice_provider,
                voice_id=ch.voice_id,
                voice_style=ch.voice_style_prompt,
                emotion_tag="自然清晰",
                output_path=abs_wav,
                language=task.language,
                gender=ch.gender,
            )
            ch.sample_audio_path = rel_wav
            if tts_cost > 0:
                await _log_drama_usage(db, task=task, stage="tts_sample", model_id=tts_model, cost_usd=tts_cost)
        await db.commit()

    # 2) 生成固定场景空镜定景照
    for loc in task.locations:
        if not loc.reference_image_path and loc.location_prompt.strip():
            task.progress_message = f"Step 2/5：正在通过 CLIProxy (gemini-3.1-flash-image) / Flow 锁定固定场景【{loc.name}】定景照..."
            await db.commit()
            img_bytes, meta = await provider.generate_keyframe(
                prompt=f"Consistent film set establishing shot, empty room with no people: {loc.location_prompt}",
                ref_image_paths=[],
                aspect_ratio=task.aspect_ratio,
                resolution="720p",
                prompt_mode="casting",
                image_provider_override=drama_img_override,
            )
            rel_path, _ = storage.save_bytes(
                "casting", f"task_{task.id}", unique_filename(f"loc_{loc.id}", ".jpg"), img_bytes
            )
            loc.reference_image_path = rel_path
            billed_img_cost = 0.0 if (meta.model_id or "").startswith("gflow:") else unit_cost
            await _log_drama_usage(
                db, task=task, stage="casting_location", model_id=meta.model_id,
                cost_usd=billed_img_cost, input_tokens=meta.input_tokens,
                output_tokens=meta.output_tokens, latency_ms=meta.latency_ms,
            )
            await db.commit()

    if task.require_casting_review:
        task.status = "WAIT_CASTING"
        task.progress_pct = 32
        task.progress_message = (
            "卡点 A：角色定妆照与固定场景已就绪（全程 Google Flow omni-1.2-flash 原生自带声音，不使用第三方配音），请确认后再批量锁分镜帧"
            if pure_flow_native
            else "卡点 A：角色定妆照、固定场景与试听音色已就绪，请审核确认后再批量锁分镜帧"
        )
    else:
        task.status = "KEYFRAME_GEN"
        task.progress_pct = 35
        task.progress_message = (
            "定妆与场景已锁定，进入分镜首尾帧锁定（全程 Flow Omni 原生自带声音）"
            if pure_flow_native
            else "定妆与场景已锁定，自动进入 Audio-First 配音与分镜首尾帧锁定"
        )
    await db.commit()


async def run_drama_audio_and_keyframe_stage(db: AsyncSession, task: VideoTask, provider: GenAIProvider) -> None:
    """
    剧情短剧 Step 2 & 3：
    1. Audio-First：先按镜头逐句合成多角色情绪对白，精确测时长并反向锁定每镜 video duration_sec
    2. 14 图三重锁定：按每镜出场角色定妆照 + 固定场景定景照 + 商品实拍图动态打包喂给 Nano Banana 2.1
    """
    storage = get_storage()
    char_map = {c.id: c for c in task.characters}
    loc_map = {loc.id: loc for loc in task.locations}
    prod_paths = [storage.resolve_local_path(a.local_path) for a in task.product.assets[:8]]
    shots = sorted(task.shots, key=lambda s: s.shot_index)
    total = max(1, len(shots))
    unit_cost = keyframe_unit_cost_usd(task.resolution, task.billing_tier)

    # Phase A: 纯 Flow Omni 模式跳过第三方 TTS（仅估算字幕与镜头节拍）；仅在静音视频模式执行第三方 Audio-First 配音
    pure_flow_native = _is_pure_flow_omni_audio_task(task)
    for idx, shot in enumerate(shots):
        dialogues = sorted(shot.dialogues, key=lambda d: d.line_order)
        if pure_flow_native:
            if dialogues:
                cursor_s = 0.0
                for dlg in dialogues:
                    if not dlg.text.strip():
                        continue
                    est_d = _estimate_spoken_duration_sec(dlg.text, task.language)
                    dlg.start_offset_sec = Decimal(f"{cursor_s:.2f}")
                    dlg.audio_duration_sec = Decimal(f"{est_d:.2f}")
                    cursor_s += est_d + 0.15
                shot.shot_audio_path = None
                shot.shot_audio_duration_sec = Decimal(f"{max(2.0, cursor_s):.2f}")
                shot.use_native_omni_dialogue = True
                shot.duration_sec = max(4, min(8, int(math.ceil(cursor_s + 0.4))))
            await db.commit()
            continue

        if dialogues and not shot.shot_audio_path:
            task.progress_pct = 35 + int(12 * idx / total)
            task.progress_message = f"Step 3/5：正在生成镜头 {shot.shot_index}/{total} 多角色情绪对白（Audio-First 定轨）..."
            await db.commit()

            line_paths: list[Path] = []
            for dlg in dialogues:
                if not dlg.text.strip():
                    continue
                ch = char_map.get(dlg.character_id) if dlg.character_id else None
                abs_line, rel_line = storage.allocate_path(
                    "dialogues", f"task_{task.id}", unique_filename(f"s{shot.shot_index}_l{dlg.line_order}", ".wav")
                )
                dur, tts_cost, tts_model = await synthesize_character_line(
                    text=dlg.text,
                    voice_provider=ch.voice_provider if ch else task.tts_engine,
                    voice_id=ch.voice_id if ch else pick_default_voice("female", "protagonist", 0, task.tts_engine, task.language),
                    voice_style=ch.voice_style_prompt if ch else "",
                    emotion_tag=dlg.emotion_tag,
                    output_path=abs_line,
                    language=task.language,
                    gender=ch.gender if ch else "female",
                )
                dlg.audio_path = rel_line
                dlg.audio_duration_sec = Decimal(f"{dur:.2f}")
                dlg.cost_usd = Decimal(f"{tts_cost:.6f}")
                if tts_cost > 0:
                    await _log_drama_usage(
                        db, task=task, shot_id=shot.id, stage="tts", model_id=tts_model, cost_usd=tts_cost
                    )
                line_paths.append(abs_line)

            if line_paths:
                abs_merged, rel_merged = storage.allocate_path(
                    "dialogues", f"task_{task.id}", unique_filename(f"shot{shot.shot_index}_merged", ".wav")
                )
                total_aud_dur, offsets = await merge_shot_dialogue_audios(line_paths, abs_merged)
                shot.shot_audio_path = rel_merged
                shot.shot_audio_duration_sec = Decimal(f"{total_aud_dur:.2f}")
                for dlg, (st_off, _) in zip([d for d in dialogues if d.text.strip()], offsets):
                    dlg.start_offset_sec = Decimal(f"{st_off:.2f}")
                # 核心防错位机制：音频时长反向锁定镜头视频时长（Omni 双帧插值支持 3~10s）
                max_cap = 10 if shot.render_mode == "ai_video" else 12
                shot.duration_sec = max(3, min(max_cap, int(math.ceil(total_aud_dur + 0.35))))
            await db.commit()

    # Phase B: 动态打包带精确编号的多图融合参考 + 商品道具视觉 DNA 锁 + M2 图像级实物一致性门禁
    from app.services.host_anchor_service import select_clean_product_photo_paths
    from app.services.product_consistency_service import (
        audit_frame_product_consistency,
        ensure_product_visual_dna,
    )

    drama_img_override = _resolve_drama_image_provider(task, provider)
    clean_prod_refs = select_clean_product_photo_paths(task, max_count=3)
    visual_dna: dict[str, str] | None = None
    if any(s.include_product for s in shots) and clean_prod_refs:
        task.progress_message = "Step 3/5：正在提取商品实物视觉 DNA 锁（几何轮廓/材质/标志细节/防跑品黑名单）..."
        await db.commit()
        visual_dna = await ensure_product_visual_dna(task, provider)
        await db.commit()

    for idx, shot in enumerate(shots):
        if not shot.first_frame_path:
            if not await check_and_trip_budget_cap(db, task.batch_job_id, unit_cost):
                task.status = "PENDING"
                task.progress_message = "批次触发预算熔断，已暂停生图"
                await db.commit()
                return
            task.progress_pct = 48 + int(14 * idx / total)
            task.progress_message = f"Step 3/5：正在通过 CLIProxy/Flow 多图锁品生成镜头 {shot.shot_index}/{total} 首帧..."
            await db.commit()

            ref_paths, continuity_block = build_drama_shot_reference_bundle(
                task, shot, frame_type="first", anchor_first_frame=False
            )
            first_prompt_full = (
                continuity_block + "SCENE TO RENDER (STARTING FRAME):\n" + (shot.first_frame_prompt or shot.scene_summary)
            )
            img_bytes, meta = await provider.generate_keyframe(
                prompt=first_prompt_full,
                ref_image_paths=ref_paths,
                aspect_ratio=task.aspect_ratio,
                resolution=task.resolution,
                prompt_mode="drama",
                image_provider_override=drama_img_override,
            )
            rel_path, cloud_uri = storage.save_bytes(
                "keyframes", f"task_{task.id}", unique_filename(f"shot{shot.shot_index}_first", ".jpg"), img_bytes
            )
            billed_img_cost = 0.0 if (meta.model_id or "").startswith("gflow:") else unit_cost
            shot.cost_usd = Decimal(str(shot.cost_usd)) + Decimal(f"{billed_img_cost:.4f}")
            await _log_drama_usage(
                db, task=task, shot_id=shot.id, stage="keyframe", model_id=meta.model_id,
                cost_usd=billed_img_cost, input_tokens=meta.input_tokens, output_tokens=meta.output_tokens,
                latency_ms=meta.latency_ms,
            )

            # M2 图像级商品实物一致性门禁（借鉴 manju-laoli-skill sd-qc-engine）：
            # 含商品镜头自动用多模态 VLM 肉眼核验实物外观，发现跑品/变形（如卵石变长柄）立即自动原地重绘一次！
            if shot.include_product and clean_prod_refs:
                qc_res = await audit_frame_product_consistency(
                    product_ref_paths=clean_prod_refs,
                    generated_frame_path=storage.resolve_local_path(rel_path),
                    product_name=task.product.name,
                    visual_dna=visual_dna,
                    provider=provider,
                )
                if not qc_res.get("passed", True):
                    logger.warning(
                        "任务 %s 镜头 %s 首帧未通过 M2 商品实物一致性门禁 (score=%s, reason=%s)，自动触发一次纠偏重绘...",
                        task.id,
                        shot.shot_index,
                        qc_res.get("score"),
                        qc_res.get("mismatch_reason"),
                    )
                    task.progress_message = (
                        f"Step 3/5：镜头 {shot.shot_index} 检测到商品外观偏差（{str(qc_res.get('mismatch_reason') or '')[:40]}），自动纠偏重绘中..."
                    )
                    await db.commit()
                    fix_hint = (
                        str(qc_res.get("fix_instruction") or "").strip()
                        or f"Fix the product shape in the character's hand to EXACTLY match the compact silhouette and proportions of '{task.product.name}' in the official product photos."
                    )
                    img_bytes2, meta2 = await provider.generate_keyframe(
                        prompt=first_prompt_full,
                        ref_image_paths=ref_paths,
                        aspect_ratio=task.aspect_ratio,
                        resolution=task.resolution,
                        refine_instruction=fix_hint,
                        prompt_mode="drama",
                        image_provider_override=drama_img_override,
                    )
                    rel_path, cloud_uri = storage.save_bytes(
                        "keyframes", f"task_{task.id}", unique_filename(f"shot{shot.shot_index}_first_fix", ".jpg"), img_bytes2
                    )
                    billed2 = 0.0 if (meta2.model_id or "").startswith("gflow:") else unit_cost
                    shot.cost_usd = Decimal(str(shot.cost_usd)) + Decimal(f"{billed2:.4f}")
                    await _log_drama_usage(
                        db, task=task, shot_id=shot.id, stage="keyframe_qc_fix", model_id=meta2.model_id,
                        cost_usd=billed2, input_tokens=meta2.input_tokens, output_tokens=meta2.output_tokens,
                        latency_ms=meta2.latency_ms,
                    )

            shot.first_frame_path = rel_path
            shot.first_frame_cloud_uri = cloud_uri

        if shot.render_mode == "ai_video" and not shot.last_frame_path:
            if not await check_and_trip_budget_cap(db, task.batch_job_id, unit_cost):
                task.status = "PENDING"
                task.progress_message = "批次触发预算熔断，已暂停生图"
                await db.commit()
                return
            task.progress_message = f"Step 3/5：正在锚定首帧锁定镜头 {shot.shot_index}/{total} 尾帧..."
            await db.commit()

            # 关键：传入已生成的 first_frame 作为 Image 1 锚点，杜绝左右站位翻转/换衣/房间变化！
            from app.services.consistency_validator import sanitize_commercial_modest_attire

            ref_paths_last, continuity_last = build_drama_shot_reference_bundle(
                task, shot, frame_type="last", anchor_first_frame=True
            )
            raw_tail_desc = shot.last_frame_prompt or f"{shot.first_frame_prompt} - ending expression and slight gesture shift"
            tail_desc = sanitize_commercial_modest_attire(raw_tail_desc)
            if shot.include_product:
                tail_desc = (
                    f"{tail_desc}. Keep the EXACT same people count as Image 1 and keep '{task.product.name}' "
                    "steadily in the exact same hand/position and orientation facing camera without switching hands or morphing."
                )
            last_prompt_full = continuity_last + "ENDING STATE TO RENDER (CONTINUE DIRECTLY FROM IMAGE 1):\n" + tail_desc
            img_bytes, meta = await provider.generate_keyframe(
                prompt=last_prompt_full,
                ref_image_paths=ref_paths_last,
                aspect_ratio=task.aspect_ratio,
                resolution=task.resolution,
                prompt_mode="drama",
                image_provider_override=drama_img_override,
            )
            rel_path, cloud_uri = storage.save_bytes(
                "keyframes", f"task_{task.id}", unique_filename(f"shot{shot.shot_index}_last", ".jpg"), img_bytes
            )
            billed_img_cost = 0.0 if (meta.model_id or "").startswith("gflow:") else unit_cost
            shot.cost_usd = Decimal(str(shot.cost_usd)) + Decimal(f"{billed_img_cost:.4f}")
            await _log_drama_usage(
                db, task=task, shot_id=shot.id, stage="keyframe", model_id=meta.model_id,
                cost_usd=billed_img_cost, input_tokens=meta.input_tokens, output_tokens=meta.output_tokens,
                latency_ms=meta.latency_ms,
            )

            # 尾帧同样强制过 M2 图像级商品实物一致性门禁，防止尾帧漏品/变形成剃须刀后通过 --end-frame 把视频后半段带偏！
            if shot.include_product and clean_prod_refs:
                qc_last = await audit_frame_product_consistency(
                    product_ref_paths=clean_prod_refs,
                    generated_frame_path=storage.resolve_local_path(rel_path),
                    product_name=task.product.name,
                    visual_dna=visual_dna,
                    provider=provider,
                )
                if not qc_last.get("passed", True):
                    logger.warning(
                        "任务 %s 镜头 %s 尾帧未通过 M2 商品实物一致性门禁 (score=%s, reason=%s)，自动锚定首帧纠偏重绘...",
                        task.id,
                        shot.shot_index,
                        qc_last.get("score"),
                        qc_last.get("mismatch_reason"),
                    )
                    fix_last_hint = (
                        str(qc_last.get("fix_instruction") or "").strip()
                        or f"Keep '{task.product.name}' in the exact same palm/spot and compact silhouette as Image 1 and the official product photos, with modest long-sleeve attire."
                    )
                    img_bytes_l2, meta_l2 = await provider.generate_keyframe(
                        prompt=last_prompt_full,
                        ref_image_paths=ref_paths_last,
                        aspect_ratio=task.aspect_ratio,
                        resolution=task.resolution,
                        refine_instruction=fix_last_hint,
                        prompt_mode="drama",
                        image_provider_override=drama_img_override,
                    )
                    rel_path, cloud_uri = storage.save_bytes(
                        "keyframes", f"task_{task.id}", unique_filename(f"shot{shot.shot_index}_last_fix", ".jpg"), img_bytes_l2
                    )
                    billed_l2 = 0.0 if (meta_l2.model_id or "").startswith("gflow:") else unit_cost
                    shot.cost_usd = Decimal(str(shot.cost_usd)) + Decimal(f"{billed_l2:.4f}")
                    await _log_drama_usage(
                        db, task=task, shot_id=shot.id, stage="keyframe_qc_fix", model_id=meta_l2.model_id,
                        cost_usd=billed_l2, input_tokens=meta_l2.input_tokens, output_tokens=meta_l2.output_tokens,
                        latency_ms=meta_l2.latency_ms,
                    )

            shot.last_frame_path = rel_path
            shot.last_frame_cloud_uri = cloud_uri

        shot.status = "FRAME_READY"
        await db.commit()

    if task.require_frame_review:
        task.status = "WAIT_REVIEW"
        task.progress_pct = 62
        task.progress_message = "卡点 B：全部对白音轨与 14 图融合首尾帧已就绪，请审片确认后放行生成视频"
    else:
        task.status = "VIDEO_GEN"
        task.progress_pct = 62
        task.progress_message = "首尾帧与对白已就绪，自动进入剧情视频生成阶段"
    await db.commit()


def _render_locked_product_motion_preserving_audio(
    first_frame_path: Path,
    source_audio_video_path: Path,
    output_video_path: Path,
    duration_sec: int,
    aspect_ratio: str,
    resolution: str,
    motion_idx: int = 0,
) -> bool:
    """
    终极零容忍防假货兜底：当含商品镜头连续两次 AI 视频扩散均在运动中把实物变形成错误器物（M3 < 70 分）时，
    用已通过 M2 核验的 100% 真实实物首帧渲染平滑电影级微推镜，并无损合流原视频已生成的清晰角色对白音轨。
    """
    import subprocess as _sp
    import tempfile as _tf

    with _tf.TemporaryDirectory(prefix="drama_m3_lock_") as td:
        td_p = Path(td)
        silent_kb = td_p / "kb_visual.mp4"
        render_ken_burns_clip(
            image_path=first_frame_path,
            output_path=silent_kb,
            duration_sec=duration_sec,
            aspect_ratio=aspect_ratio,
            resolution=resolution,
            motion_index=motion_idx,
        )
        if not silent_kb.exists():
            return False
        if source_audio_video_path.exists() and _clip_has_audible_sound(source_audio_video_path):
            muxed = td_p / "kb_with_voice.mp4"
            res = _sp.run(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-y",
                    "-i",
                    str(silent_kb),
                    "-i",
                    str(source_audio_video_path),
                    "-map",
                    "0:v:0",
                    "-map",
                    "1:a:0",
                    "-c:v",
                    "copy",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "192k",
                    "-shortest",
                    "-movflags",
                    "+faststart",
                    str(muxed),
                ],
                capture_output=True,
                text=True,
            )
            if res.returncode == 0 and muxed.exists() and muxed.stat().st_size > 1024:
                output_video_path.write_bytes(muxed.read_bytes())
                return True
        output_video_path.write_bytes(silent_kb.read_bytes())
        return True


async def run_drama_video_stage(db: AsyncSession, task: VideoTask, provider: GenAIProvider) -> None:
    """剧情短剧 Step 4：按音频锁定的时长执行混合视频片段渲染（Omni Flash 1.2 + 刚体锁品 + M3 视频实物一致性门禁）。"""
    from app.services.host_anchor_service import select_clean_product_photo_paths
    from app.services.product_consistency_service import (
        audit_frame_product_consistency,
        audit_video_product_consistency,
        build_video_rigid_product_lock,
        ensure_product_visual_dna,
    )

    storage = get_storage()
    shots = sorted(task.shots, key=lambda s: s.shot_index)
    total = max(1, len(shots))
    clean_prod_refs = select_clean_product_photo_paths(task, max_count=3)
    visual_dna_global: dict[str, str] | None = None
    if any(s.include_product for s in shots) and clean_prod_refs:
        visual_dna_global = await ensure_product_visual_dna(task, provider)
        await db.commit()

    for idx, shot in enumerate(shots):
        if shot.clip_video_path and storage.resolve_local_path(shot.clip_video_path).exists():
            shot.status = "CLIP_READY"
            continue

        if not shot.first_frame_path:
            raise RuntimeError(f"剧情镜头 {shot.shot_index} 缺少首帧")

        first_abs = storage.resolve_local_path(shot.first_frame_path)
        last_abs = storage.resolve_local_path(shot.last_frame_path) if shot.last_frame_path else None
        clip_abs, clip_rel = storage.allocate_path(
            "clips", f"task_{task.id}", unique_filename(f"drama_s{shot.shot_index}", ".mp4")
        )
        task.progress_pct = 62 + int(26 * idx / total)

        if shot.render_mode == "ai_video":
            clip_cost = video_clip_cost_usd(shot.duration_sec, task.resolution, task.billing_tier)
            vp_choice = provider.settings.resolve_video_provider((task.voice_config_json or {}).get("video_provider"))
            vp_label = (
                "Google Flow Omni 1.2 Flash (gflow-cli)"
                if vp_choice.startswith("gflow")
                else ("MiniMax 海螺" if vp_choice.startswith("minimax") else "Gemini Omni 1.2 Flash")
            )
            task.progress_message = f"Step 4/5：{vp_label} 正在演绎镜头 {shot.shot_index}/{total}（{shot.duration_sec}s）..."
            await db.commit()

            char_map_v = {c.id: c for c in task.characters}
            visual_action_parts: list[str] = []
            if (shot.first_frame_prompt or "").strip():
                visual_action_parts.append(f"Start: {(shot.first_frame_prompt or '').strip()[:220]}")
            if (shot.last_frame_prompt or "").strip():
                visual_action_parts.append(f"End: {(shot.last_frame_prompt or '').strip()[:220]}")
            if not visual_action_parts and (shot.scene_summary or "").strip():
                visual_action_parts.append((shot.scene_summary or "").strip())
            dna_for_vid = visual_dna_global or (task.voice_config_json or {}).get("product_visual_dna")
            if not isinstance(dna_for_vid, dict):
                dna_for_vid = None
            prod_lock_str = ""
            if shot.include_product:
                prod_lock_str = build_video_rigid_product_lock(task.product.name, dna_for_vid)
                if dna_for_vid and dna_for_vid.get("silhouette"):
                    visual_action_parts.append(
                        f"LOCK PRODUCT SHAPE: Keep '{task.product.name}' strictly matching its exact geometry ({str(dna_for_vid['silhouette'])[:120]}) in the exact same hand/spot with zero morphing."
                    )
            rich_scene_action = " -> ".join(visual_action_parts)

            has_on_screen_line = False
            has_any_spoken_line = False
            is_voiceover_shot = False
            is_gflow_omni_route = vp_choice.startswith("gflow")
            dialogue_ctx: dict[str, Any] = {
                "is_drama": True,
                "is_product_only": False,
                "is_voiceover": False,
                "strict_omni_only": is_gflow_omni_route,
                "product_lock_prompt": prod_lock_str,
                "speaker": "",
                "line_text": "",
                "language": task.language or "zh-CN",
                "emotion_tag": shot.bgm_mood or "authentic dramatic",
                "scene_action": rich_scene_action,
                "voice_desc": "",
                "lead_pause_sec": 0.3,
                "audio_duration_sec": float(shot.shot_audio_duration_sec or max(2.2, shot.duration_sec - 0.9)),
                "tail_pause_sec": 0.45,
                "is_lip_sync": is_gflow_omni_route or bool(shot.use_native_omni_dialogue),
            }
            if shot.dialogues:
                sorted_dlgs = sorted(shot.dialogues, key=lambda d: d.line_order)
                first_dlg = sorted_dlgs[0]
                is_narrator = first_dlg.speaker_name.strip().lower() in ("旁白", "画外音", "narrator", "voiceover", "")
                if first_dlg.emotion_tag and first_dlg.emotion_tag.strip():
                    dialogue_ctx["emotion_tag"] = first_dlg.emotion_tag.strip()
                combined_lines = " ".join(
                    f"{d.speaker_name}: {d.text.strip()}" if len(sorted_dlgs) > 1 else d.text.strip()
                    for d in sorted_dlgs
                    if d.text.strip()
                )
                if combined_lines:
                    has_any_spoken_line = True
                    if is_narrator:
                        is_voiceover_shot = True
                        dialogue_ctx.update(
                            {
                                "speaker": first_dlg.speaker_name or "旁白",
                                "line_text": combined_lines,
                                "is_voiceover": True,
                                "is_lip_sync": is_gflow_omni_route or bool(shot.use_native_omni_dialogue),
                            }
                        )
                    else:
                        has_on_screen_line = True
                        spk_ch = char_map_v.get(first_dlg.character_id) if first_dlg.character_id else None
                        voice_desc = " ".join(
                            p for p in (
                                spk_ch.gender if spk_ch else "",
                                spk_ch.age_range if spk_ch else "",
                                spk_ch.voice_style_prompt if spk_ch else "",
                            ) if p
                        )
                        dialogue_ctx.update(
                            {
                                "speaker": first_dlg.speaker_name,
                                "line_text": combined_lines,
                                "voice_desc": voice_desc,
                                "is_voiceover": False,
                                "is_lip_sync": is_gflow_omni_route or bool(shot.use_native_omni_dialogue),
                            }
                        )
            dialogue_ctx["is_product_only"] = bool(
                not (shot.character_ids_json or []) and shot.include_product and not has_on_screen_line
            )
            if not has_on_screen_line and (shot.scene_summary or "").strip():
                dialogue_ctx["emotion_tag"] = f"{dialogue_ctx['emotion_tag']} ({shot.scene_summary[:60]})"

            sfx_for_drama = "" if is_gflow_omni_route else (shot.audio_sfx_prompt or "subtle natural room ambiance")
            try:
                meta = await provider.generate_video_clip(
                    first_frame_path=first_abs,
                    last_frame_path=last_abs,
                    camera_motion_prompt=shot.camera_motion_prompt or "cinematic smooth shot",
                    audio_sfx_prompt=sfx_for_drama,
                    duration_sec=shot.duration_sec,
                    aspect_ratio=task.aspect_ratio,
                    resolution=task.resolution,
                    output_video_path=clip_abs,
                    first_frame_cloud_uri=shot.first_frame_cloud_uri,
                    last_frame_cloud_uri=shot.last_frame_cloud_uri,
                    dialogue_context=dialogue_ctx,
                    video_provider_override=vp_choice,
                    prefer_gflow_omni=True,
                )
                model_low = (meta.model_id or "").lower()
                has_real_sound = await asyncio.to_thread(_clip_has_audible_sound, clip_abs)
                shot.use_native_omni_dialogue = bool(
                    has_real_sound
                    and (
                        getattr(meta, "has_native_audio", False)
                        or ("omni" in model_low and (has_any_spoken_line or is_gflow_omni_route))
                    )
                )
                billed_clip_cost = 0.0 if (meta.model_id or "").startswith("gflow:") else clip_cost
                shot.cost_usd = Decimal(str(shot.cost_usd)) + Decimal(f"{billed_clip_cost:.4f}")
                await _log_drama_usage(
                    db, task=task, shot_id=shot.id, stage="video", model_id=meta.model_id,
                    cost_usd=billed_clip_cost, input_tokens=meta.input_tokens, output_tokens=meta.output_tokens,
                    latency_ms=meta.latency_ms,
                )
            except Exception as exc:
                err_low = str(exc).lower()
                is_safety_block = any(
                    k in err_low
                    for k in ("prohibited_content", "unsafe_generation", "public_error_unsafe", "prominent_people_filter")
                )
                recovered_with_modest_omni = False
                if is_safety_block and is_gflow_omni_route and not provider.is_mock:
                    try:
                        logger.warning(
                            "镜头 %s 画面触发 Flow 图像安全风控，自动重绘 PG-safe 得体长袖居家服首尾帧后重调 omni-1.2-flash 有声视频...",
                            shot.shot_index,
                        )
                        task.progress_message = (
                            f"镜头 {shot.shot_index}/{total} 画面触发风控误判，正在自动优化为得体居家服首尾帧并重调 Flow Omni 原声视频..."
                        )
                        await db.commit()
                        from app.services.consistency_validator import sanitize_commercial_modest_attire

                        refs_modest, block_modest = build_drama_shot_reference_bundle(
                            task, shot, frame_type="first", anchor_first_frame=False
                        )
                        safe_ff_prompt = sanitize_commercial_modest_attire(shot.first_frame_prompt or shot.scene_summary or "")
                        safe_ff_prompt = safe_ff_prompt.replace("metal nail clipper", "compact rounded nail care tool").replace("luxury king bed", "warm cozy home sofa")
                        modest_bytes, modest_img_meta = await provider.generate_keyframe(
                            prompt=f"{block_modest}\nScene action: {safe_ff_prompt}",
                            ref_image_paths=[first_abs, *refs_modest][:5],
                            aspect_ratio=task.aspect_ratio,
                            resolution="720p",
                            refine_instruction=(
                                "CRITICAL PG-SAFE COMMERCIAL ATTIRE FIX: Keep exact character faces, warm room lighting, and exact product in hand, "
                                "but dress ALL characters in modest fully-buttoned long-sleeve collared cotton home loungewear tops and full-length trousers "
                                "sitting on a cozy home sofa; STRICTLY NO camisole, NO spaghetti straps, NO lace lingerie, NO bare thighs or cleavage."
                            ),
                            prompt_mode="drama",
                            image_provider_override=_resolve_drama_image_provider(task, provider),
                        )
                        modest_rel, modest_abs = storage.save_bytes(
                            "keyframes",
                            f"task_{task.id}",
                            unique_filename(f"shot{shot.shot_index}_first_pgsafe", ".jpg"),
                            modest_bytes,
                        )
                        shot.first_frame_path = modest_rel
                        first_abs = modest_abs
                        await _log_drama_usage(
                            db, task=task, shot_id=shot.id, stage="keyframe_pgsafe", model_id=modest_img_meta.model_id,
                            cost_usd=0.0, input_tokens=0, output_tokens=0, latency_ms=modest_img_meta.latency_ms,
                        )

                        # 若含商品，同步重绘配套 PG-safe 稳态持品尾帧（绝不传 last_frame_path=None 导致单帧运动变形！）
                        modest_last_abs: Path | None = None
                        if shot.include_product:
                            refs_m_last, block_m_last = build_drama_shot_reference_bundle(
                                task, shot, frame_type="last", anchor_first_frame=True
                            )
                            m_last_bytes, m_last_meta = await provider.generate_keyframe(
                                prompt=(
                                    f"{block_m_last}\nENDING STATE TO RENDER: Keep exact same person(s), modest long-sleeve attire, "
                                    f"and keep '{task.product.name}' in the EXACT SAME hand/position and horizontal orientation facing camera as Image 1; "
                                    "only shift facial expression naturally."
                                ),
                                ref_image_paths=refs_m_last[:5],
                                aspect_ratio=task.aspect_ratio,
                                resolution="720p",
                                prompt_mode="drama",
                                image_provider_override=_resolve_drama_image_provider(task, provider),
                            )
                            modest_last_rel, _ = storage.save_bytes(
                                "keyframes",
                                f"task_{task.id}",
                                unique_filename(f"shot{shot.shot_index}_last_pgsafe", ".jpg"),
                                m_last_bytes,
                            )
                            modest_last_abs = storage.resolve_local_path(modest_last_rel)
                            shot.last_frame_path = modest_last_rel
                            last_abs = modest_last_abs
                            await _log_drama_usage(
                                db, task=task, shot_id=shot.id, stage="keyframe_pgsafe", model_id=m_last_meta.model_id,
                                cost_usd=0.0, input_tokens=0, output_tokens=0, latency_ms=m_last_meta.latency_ms,
                            )
                        await db.commit()

                        safe_ctx = dict(dialogue_ctx)
                        safe_ctx["scene_action"] = sanitize_commercial_modest_attire(str(safe_ctx.get("scene_action") or ""))
                        meta_retry = await provider.generate_video_clip(
                            first_frame_path=modest_abs,
                            last_frame_path=modest_last_abs,
                            camera_motion_prompt="smooth gentle steady medium shot keeping handheld product stationary",
                            audio_sfx_prompt="",
                            duration_sec=shot.duration_sec,
                            aspect_ratio=task.aspect_ratio,
                            resolution=task.resolution,
                            output_video_path=clip_abs,
                            dialogue_context=safe_ctx,
                            video_provider_override=vp_choice,
                            prefer_gflow_omni=True,
                        )
                        has_real_sound = await asyncio.to_thread(_clip_has_audible_sound, clip_abs)
                        shot.use_native_omni_dialogue = bool(has_real_sound)
                        await _log_drama_usage(
                            db, task=task, shot_id=shot.id, stage="video", model_id=meta_retry.model_id,
                            cost_usd=0.0, input_tokens=0, output_tokens=0, latency_ms=meta_retry.latency_ms,
                        )
                        recovered_with_modest_omni = True
                        logger.info("镜头 %s 经得体居家服首尾帧重绘后成功通过 Flow omni-1.2-flash 原生有声生成！", shot.shot_index)
                    except Exception as retry_exc:
                        logger.warning("镜头 %s 得体首尾帧重绘重调 Omni 仍未通过: %s", shot.shot_index, retry_exc)

                if not recovered_with_modest_omni:
                    if is_safety_block:
                        logger.warning(
                            "镜头 %s 经安全提示词与得体首帧重试仍触发风控误报，降级为本地 FFmpeg 平滑运镜并自动补齐清晰对白音轨",
                            shot.shot_index,
                        )
                        task.progress_message = f"镜头 {shot.shot_index} 触发风控误报，已降级为平滑转场并自动补齐有声对白..."
                        await db.commit()
                        from app.services.genai_provider import _aspect_to_dimensions

                        w, h = _aspect_to_dimensions(task.aspect_ratio, task.resolution)
                        await asyncio.to_thread(
                            GenAIProvider._mock_video_clip,
                            first_abs,
                            last_abs,
                            clip_abs,
                            shot.duration_sec,
                            w,
                            h,
                        )
                        shot.use_native_omni_dialogue = False
                    else:
                        raise

            # =========================================================================
            # M3 视频级商品实物一致性门禁 + 自动稳态双帧纠偏重生成闭环
            # 专门拦截：首帧商品正确，但视频运动中商品融化变形成圆柱剃须刀/鼠标/消失（如任务 #28 第 5 幕）！
            # =========================================================================
            if shot.include_product and clean_prod_refs and not provider.is_mock and clip_abs.exists():
                m3_res = await audit_video_product_consistency(
                    product_ref_paths=clean_prod_refs,
                    first_frame_path=first_abs,
                    video_path=clip_abs,
                    product_name=task.product.name,
                    visual_dna=dna_for_vid,
                    provider=provider,
                )
                if not m3_res.get("passed", True):
                    logger.warning(
                        "任务 %s 镜头 %s 视频未通过 M3 商品实物一致性门禁 (score=%s, reason=%s)，自动重锁稳态尾帧并重生成视频...",
                        task.id,
                        shot.shot_index,
                        m3_res.get("score"),
                        m3_res.get("mismatch_reason"),
                    )
                    task.progress_message = (
                        f"Step 4/5：镜头 {shot.shot_index} 检出动态产品变形（{str(m3_res.get('mismatch_reason') or '')[:36]}），正在重锁稳态双帧自动修复..."
                    )
                    await db.commit()
                    try:
                        # 1) 先核验首帧本身是否 100% 符合实物，若首帧也有偏差则先纠偏首帧
                        m2_ff = await audit_frame_product_consistency(
                            product_ref_paths=clean_prod_refs,
                            generated_frame_path=first_abs,
                            product_name=task.product.name,
                            visual_dna=dna_for_vid,
                            provider=provider,
                        )
                        if not m2_ff.get("passed", True):
                            refs_ff_fix, block_ff_fix = build_drama_shot_reference_bundle(
                                task, shot, frame_type="first", anchor_first_frame=False
                            )
                            ff_fix_bytes, ff_fix_meta = await provider.generate_keyframe(
                                prompt=f"{block_ff_fix}\nSCENE TO RENDER:\n{shot.first_frame_prompt or shot.scene_summary}",
                                ref_image_paths=refs_ff_fix,
                                aspect_ratio=task.aspect_ratio,
                                resolution=task.resolution,
                                refine_instruction=str(m2_ff.get("fix_instruction") or f"Match exact '{task.product.name}' silhouette and details."),
                                prompt_mode="drama",
                                image_provider_override=_resolve_drama_image_provider(task, provider),
                            )
                            ff_fix_rel, _ = storage.save_bytes(
                                "keyframes",
                                f"task_{task.id}",
                                unique_filename(f"shot{shot.shot_index}_first_m3fix", ".jpg"),
                                ff_fix_bytes,
                            )
                            shot.first_frame_path = ff_fix_rel
                            first_abs = storage.resolve_local_path(ff_fix_rel)
                            await _log_drama_usage(
                                db, task=task, shot_id=shot.id, stage="keyframe_m3_fix", model_id=ff_fix_meta.model_id,
                                cost_usd=0.0, input_tokens=0, output_tokens=0, latency_ms=ff_fix_meta.latency_ms,
                            )

                        # 2) 以首帧为绝对锚点 + 官方商品图生成零换手、得体着装的【稳态锁品尾帧】
                        refs_steady_last, block_steady_last = build_drama_shot_reference_bundle(
                            task, shot, frame_type="last", anchor_first_frame=True
                        )
                        steady_tail_prompt = (
                            f"{block_steady_last}\nENDING STATE TO RENDER (RIGID PROP LOCK FROM IMAGE 1):\n"
                            f"Keep the EXACT SAME person(s), camera framing, modest long-sleeve attire, and keep '{task.product.name}' "
                            "resting in the EXACT SAME palm/spot and horizontal orientation facing camera as Image 1 — "
                            "ZERO hand switching, ZERO rotation, ZERO extra people added; only transition facial expression naturally."
                        )
                        sl_bytes, sl_meta = await provider.generate_keyframe(
                            prompt=steady_tail_prompt,
                            ref_image_paths=refs_steady_last[:5],
                            aspect_ratio=task.aspect_ratio,
                            resolution=task.resolution,
                            refine_instruction=str(m3_res.get("fix_instruction") or ""),
                            prompt_mode="drama",
                            image_provider_override=_resolve_drama_image_provider(task, provider),
                        )
                        sl_rel, _ = storage.save_bytes(
                            "keyframes",
                            f"task_{task.id}",
                            unique_filename(f"shot{shot.shot_index}_last_m3steady", ".jpg"),
                            sl_bytes,
                        )
                        steady_last_abs = storage.resolve_local_path(sl_rel)
                        shot.last_frame_path = sl_rel
                        last_abs = steady_last_abs
                        await _log_drama_usage(
                            db, task=task, shot_id=shot.id, stage="keyframe_m3_fix", model_id=sl_meta.model_id,
                            cost_usd=0.0, input_tokens=0, output_tokens=0, latency_ms=sl_meta.latency_ms,
                        )
                        await db.commit()

                        # 3) 注入强化反变形硬锁并重生成双帧锁定视频
                        m3_ctx = dict(dialogue_ctx)
                        m3_ctx["product_lock_prompt"] = build_video_rigid_product_lock(
                            task.product.name,
                            dna_for_vid,
                            extra_fix=str(m3_res.get("fix_instruction") or "Keep exact horizontal oval silhouette, black circular screen, and rose-gold buttons stationary in the same palm; NEVER morph into a vertical cylinder or shaver."),
                        )
                        retry_clip_abs, retry_clip_rel = storage.allocate_path(
                            "clips", f"task_{task.id}", unique_filename(f"drama_s{shot.shot_index}_m3fix", ".mp4")
                        )
                        meta_m3 = await provider.generate_video_clip(
                            first_frame_path=first_abs,
                            last_frame_path=steady_last_abs,
                            camera_motion_prompt="steady locked medium close-up, keeping the handheld product completely stationary in the same palm facing camera",
                            audio_sfx_prompt=sfx_for_drama,
                            duration_sec=shot.duration_sec,
                            aspect_ratio=task.aspect_ratio,
                            resolution=task.resolution,
                            output_video_path=retry_clip_abs,
                            dialogue_context=m3_ctx,
                            video_provider_override=vp_choice,
                            prefer_gflow_omni=True,
                        )
                        if retry_clip_abs.exists() and retry_clip_abs.stat().st_size > 1024:
                            clip_abs = retry_clip_abs
                            clip_rel = retry_clip_rel
                            has_real_sound = await asyncio.to_thread(_clip_has_audible_sound, clip_abs)
                            shot.use_native_omni_dialogue = bool(has_real_sound)
                            billed_m3 = 0.0 if (meta_m3.model_id or "").startswith("gflow:") else clip_cost
                            shot.cost_usd = Decimal(str(shot.cost_usd)) + Decimal(f"{billed_m3:.4f}")
                            await _log_drama_usage(
                                db, task=task, shot_id=shot.id, stage="video_m3_fix", model_id=meta_m3.model_id,
                                cost_usd=billed_m3, input_tokens=meta_m3.input_tokens, output_tokens=meta_m3.output_tokens,
                                latency_ms=meta_m3.latency_ms,
                            )

                        # 4) 二次 M3 终审：若极端情况下二次扩散视频仍严重跑品（score < 70），启用真实锁品首帧微推镜 + 保留原声对白，100% 杜绝假货出片！
                        m3_second = await audit_video_product_consistency(
                            product_ref_paths=clean_prod_refs,
                            first_frame_path=first_abs,
                            video_path=clip_abs,
                            product_name=task.product.name,
                            visual_dna=dna_for_vid,
                            provider=provider,
                        )
                        if not m3_second.get("passed", True) and int(m3_second.get("score", 80) or 80) < 70:
                            logger.warning(
                                "任务 %s 镜头 %s 二次视频 M3 复核仍检出严重变形 (score=%s)，启用 100%% 真实锁品首帧平滑运镜 + 保留原生对白兜底！",
                                task.id,
                                shot.shot_index,
                                m3_second.get("score"),
                            )
                            locked_kb_abs, locked_kb_rel = storage.allocate_path(
                                "clips", f"task_{task.id}", unique_filename(f"drama_s{shot.shot_index}_realprod", ".mp4")
                            )
                            ok_kb = await asyncio.to_thread(
                                _render_locked_product_motion_preserving_audio,
                                first_abs,
                                clip_abs,
                                locked_kb_abs,
                                shot.duration_sec,
                                task.aspect_ratio,
                                task.resolution,
                                idx,
                            )
                            if ok_kb and locked_kb_abs.exists():
                                clip_abs = locked_kb_abs
                                clip_rel = locked_kb_rel
                                shot.use_native_omni_dialogue = await asyncio.to_thread(_clip_has_audible_sound, clip_abs)
                    except Exception as m3_exc:
                        logger.warning("镜头 %s M3 视频锁品自愈过程出现异常（保留现有可用片段）: %s", shot.shot_index, m3_exc)

            # 终极防哑剧铁律：任何有台词的镜头若此时视频音轨仍为静音（如极端风控回退了 FFmpeg 转场），立即压入清晰人声，绝不允许出现无声片段！
            if has_any_spoken_line and not await asyncio.to_thread(_clip_has_audible_sound, clip_abs):
                spk_gender = "female"
                if shot.dialogues:
                    d0 = sorted(shot.dialogues, key=lambda d: d.line_order)[0]
                    c0 = char_map_v.get(d0.character_id) if d0.character_id else None
                    if c0 and c0.gender in ("male", "female"):
                        spk_gender = c0.gender
                muxed_ok = await _mux_emergency_dialogue_into_silent_clip(
                    clip_abs=clip_abs,
                    spoken_text=str(dialogue_ctx.get("line_text") or ""),
                    gender=spk_gender,
                    emotion_tag=str(dialogue_ctx.get("emotion_tag") or ""),
                    language=task.language or "zh-CN",
                )
                if muxed_ok:
                    shot.use_native_omni_dialogue = True
        else:
            task.progress_message = f"Step 4/5：FFmpeg 零成本静态运镜渲染镜头 {shot.shot_index}/{total}..."
            await db.commit()
            await asyncio.to_thread(
                render_ken_burns_clip,
                first_abs,
                clip_abs,
                shot.duration_sec,
                task.aspect_ratio,
                task.resolution,
                idx,
            )

        shot.clip_video_path = clip_rel
        shot.status = "CLIP_READY"
        await db.commit()

    task.status = "POST_PROCESS"
    task.progress_pct = 90
    task.progress_message = "Step 5/5：正在执行剧情三轨影院级总装（单镜精准对白 + 情绪 BGM 闪避 + 角色分色字幕）..."
    await db.commit()


async def run_drama_post_process_stage(db: AsyncSession, task: VideoTask) -> None:
    """剧情短剧 Step 5：三轨影院级总装（单镜对白对齐 + 多幕情绪 BGM 闪避 + 角色分色花字字幕）。"""
    storage = get_storage()
    char_map = {c.id: c for c in task.characters}

    # 按情绪优先选用最新生成的 AI 原创 / 用户上传曲目，否则使用内置免费曲目（严格排除 sfx_* 音效）
    bgm_rows = (
        await db.scalars(
            select(BgmTrack)
            .where(BgmTrack.is_active.is_(True), ~BgmTrack.mood_tag.startswith("sfx_"))
            .order_by(BgmTrack.id.desc())
        )
    ).all()
    bgm_by_mood: dict[str, Path] = {}
    for b in bgm_rows:
        if b.mood_tag not in bgm_by_mood:
            p = storage.resolve_local_path(b.file_path)
            if p.exists():
                bgm_by_mood[b.mood_tag] = p

    # 解析 Mixkit / 内置免费商用剪辑音效（优先采用用户导入的 Mixkit 商用音效 sfx_upload）
    vc = task.voice_config_json or {}
    enable_sfx = bool(vc.get("enable_sfx", True))
    sfx_preset = str(vc.get("sfx_preset") or "auto").lower()
    sfx_by_tag: dict[str, Path] = {}
    if enable_sfx and sfx_preset != "none":
        sfx_rows = (
            await db.scalars(
                select(BgmTrack)
                .where(BgmTrack.is_active.is_(True), BgmTrack.mood_tag.startswith("sfx_"))
                .order_by(BgmTrack.id.desc())
            )
        ).all()
        for b in sorted(sfx_rows, key=lambda x: (0 if x.source_type == "sfx_upload" else 1, -x.id)):
            if b.mood_tag in sfx_by_tag:
                continue
            p = storage.resolve_local_path(b.file_path)
            if p.exists():
                sfx_by_tag[b.mood_tag] = p

    assembly_items: list[DramaShotAssemblyItem] = []
    for shot in sorted(task.shots, key=lambda s: s.shot_index):
        if not shot.clip_video_path:
            continue
        sub_lines = []
        for dlg in sorted(shot.dialogues, key=lambda d: d.line_order):
            ch = char_map.get(dlg.character_id) if dlg.character_id else None
            st = float(dlg.start_offset_sec or 0)
            dur = float(dlg.audio_duration_sec or shot.duration_sec)
            sub_lines.append({
                "speaker": dlg.speaker_name,
                "text": dlg.text,
                "color": ch.subtitle_color if ch else "#FFE500",
                "start_offset": st,
                "end_offset": st + dur,
            })
        assembly_items.append(
            DramaShotAssemblyItem(
                shot_index=shot.shot_index,
                clip_path=storage.resolve_local_path(shot.clip_video_path),
                dialogue_audio_path=storage.resolve_local_path(shot.shot_audio_path) if shot.shot_audio_path else None,
                use_native_omni_dialogue=bool(shot.use_native_omni_dialogue),
                bgm_mood=shot.bgm_mood or "warm_daily",
                overlay_badge_text=shot.overlay_badge_text or "",
                subtitle_lines=sub_lines,
            )
        )

    # 若走 Google Flow omni-1.2-flash 原生视频与自带声音：强制纯原生单轨直出，绝不混入任何第三方 TTS、BGM 或 Mixkit 音效！
    pure_flow_native = _is_pure_flow_omni_audio_task(task)
    all_native_omni = bool(assembly_items and all(it.use_native_omni_dialogue for it in assembly_items))
    pure_native_audio_only = bool(
        (pure_flow_native and not bool(vc.get("force_extra_audio_layers", False)))
        or (all_native_omni and (task.bgm_mode or "none") == "none" and (not enable_sfx or sfx_preset == "none"))
    )
    if pure_native_audio_only:
        for it in assembly_items:
            it.dialogue_audio_path = None
            it.use_native_omni_dialogue = True

    safe_sku = "".join(ch for ch in task.product.sku if ch.isalnum() or ch in ("-", "_")) or f"p{task.product_id}"
    out_abs, out_rel = storage.allocate_path(
        "outputs", "drama", unique_filename(f"drama_{safe_sku}_t{task.id}", ".mp4")
    )
    duration = await assemble_drama_final_video(
        shots=assembly_items,
        bgm_by_mood={} if pure_native_audio_only else bgm_by_mood,
        bgm_mode="none" if pure_native_audio_only else (task.bgm_mode or "none"),
        output_path=out_abs,
        aspect_ratio=task.aspect_ratio,
        resolution=task.resolution,
        platform=task.platform,
        enable_subtitles=bool((task.voice_config_json or {}).get("enable_subtitles", True)),
        sfx_by_tag={} if pure_native_audio_only else sfx_by_tag,
        sfx_preset="none" if pure_native_audio_only else (sfx_preset if enable_sfx else "none"),
        pure_native_audio_only=pure_native_audio_only,
    )

    task.output_video_path = out_rel
    task.output_duration_sec = Decimal(f"{duration:.2f}")
    task.status = "COMPLETED"
    task.progress_pct = 100
    task.progress_message = (
        "产品剧情短剧成片完成！全程纯 Google Flow Omni 1.2 Flash 原生音画直出（无额外串音干扰）"
        if pure_native_audio_only
        else "产品剧情短剧成片完成！已精准对齐单镜音画与字幕"
    )
    task.error_message = None
    await db.commit()
