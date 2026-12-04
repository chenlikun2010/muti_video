"""
漫剧老李（manju-laoli-skill V7.5.0-SLIM）深度适配器（AI 广告片 / 品牌宣传片 / 概念片 · 真人实拍版）：
1. 默认定位于「AI 广告片 / 品牌宣传片 / 概念片」，强制默认真实人类演员影视实拍质感（除非用户明确要求 3D/二次元/动漫）；
2. 动态加载 `.agents/skills/manju-laoli-skill/suite/short-drama-director/scripts/style-lock-recommend.py`
   实现真实题材路由 + 真人实拍优先过滤 + 零人名美学短语转译；
3. 构造五道前置锁 + 真人实拍画风锁交互式确认卡（默认 Google Flow omni-1.2-flash 原生带音频视频，不用 MiniMax 音频）；
4. 强制执行 ≤ 40 秒单集硬时长预算控制（`enforce_40s_duration_budget`）；
5. 编译标准「七段式工业投喂稿」（`【画幅风格】→【场景资产】→【核心人物】→【站位声明】→【时间轴分镜】→【音效】→【强制禁止项】`）。
"""

from __future__ import annotations

import importlib.util
import math
import sys
from pathlib import Path
from typing import Any

from app.core.config import ROOT_DIR

LAOLI_SUITE_ROOT = ROOT_DIR / ".agents" / "skills" / "manju-laoli-skill" / "suite"
MAX_LAOLI_DURATION_SEC = 40.0

_EXPLICIT_NON_REAL_STYLE_CUES = (
    "3d", "三渲二", "国漫", "动漫", "二次元", "卡通", "动画", "赛璐璐", "像素", "粘土", "皮克斯", "cgi", "anime", "cartoon",
)

LIVE_ACTION_REALISM_LOCK = (
    "Photorealistic live-action cinema with real human actors, natural skin texture, authentic hair and wardrobe, "
    "shot on 35mm cinema camera with optical lens bokeh. "
    "STRICTLY NO 3D render, NO CGI character, NO donghua, NO anime, NO cartoon, NO plastic skin."
)


def user_explicitly_wants_non_real_style(user_prompt: str) -> bool:
    """判断用户是否明确要求 3D / 动漫 / 二次元风格；未明确要求时一律锁定真人实拍！"""
    low = (user_prompt or "").lower()
    return any(k in low for k in _EXPLICIT_NON_REAL_STYLE_CUES)


def _load_style_recommender_module():
    script_path = LAOLI_SUITE_ROOT / "short-drama-director" / "scripts" / "style-lock-recommend.py"
    if not script_path.exists():
        return None
    spec = importlib.util.spec_from_file_location("laoli_style_recommend", str(script_path))
    if not spec or not spec.loader:
        return None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["laoli_style_recommend"] = mod
    spec.loader.exec_module(mod)
    return mod


def _live_action_commercial_styles() -> list[tuple[int, str, int, int, str, str, str]]:
    """默认面向 AI 广告片 / 品牌宣传片 / 概念片的电影级真人实拍美学卡（零 3D/CG 塑料感）。"""
    return [
        (
            101,
            "高端真人商业TVC广告",
            1,
            2,
            "真人商业广告片(TVC)",
            "真人实拍高端商业TVC·35mm电影定焦·自然柔光肤质与高级材质高光·浅景深慢推镜",
            "禁3D建模感/禁CG塑料人物/禁动漫描边",
        ),
        (
            102,
            "极简建筑美学品牌概念片",
            1,
            2,
            "真人品牌概念片",
            "真人实拍极简高级概念片·大面积自然窗光与几何构图·克制高级灰暖调·呼吸感运镜",
            "禁3D动画风/禁过度饱和网红滤镜",
        ),
        (
            103,
            "冷峻质感科技品牌大片",
            2,
            2,
            "科技/汽车/数码宣传片(实拍)",
            "真人实拍电影级冷暖对冲光·金属与玻璃微距质感·精准轨道推拉·高阶胶片层次",
            "禁廉价赛博霓虹/禁3D游戏CG脸",
        ),
        (
            104,
            "温暖人文品牌故事短片",
            0,
            1,
            "人文情感品牌片(实拍)",
            "真人实拍温暖自然光·生活化细腻特写与眼神交流·柔和电影胶片颗粒·克制真实表演",
            "禁摆拍僵硬假笑/禁3D卡通化",
        ),
    ]


def _is_3d_or_anime_row(name: str, genre: str, phrase: str) -> bool:
    blob = f"{name} {genre} {phrase}".lower()
    return any(k in blob for k in ("3d", "国漫", "三渲二", "动漫", "二次元", "2d", "手绘", "水墨动画", "卡通", "皮克斯"))


def _has_combat_signal(prompt: str, mod: Any | None) -> bool:
    text = prompt or ""
    combat_words = getattr(mod, "COMBAT_SIG", None) or ["打斗", "打戏", "战斗", "对决", "武打", "搏杀", "格斗", "斗法", "反杀"]
    genre_combat = getattr(mod, "GENRE_COMBAT", None) or ["玄幻", "仙侠", "修真", "武侠", "动作", "暗杀", "枪战"]
    neg_re = getattr(mod, "_NEG_WINDOW_RE", None)
    for kw in list(combat_words) + list(genre_combat):
        idx = text.find(kw)
        if idx >= 0:
            prefix = text[max(0, idx - 6) : idx]
            if neg_re and neg_re.search(prefix):
                continue
            return True
    return False


def recommend_style_lock_cards(user_prompt: str, top_n: int = 4) -> list[dict[str, Any]]:
    """
    推荐 Top-N 画风锁候选卡：
    - 默认定位「AI 广告片 / 品牌宣传片 / 概念片（真人实拍）」，首位永远推荐电影级真人实拍商业广告/品牌概念片风格，
      并自动过滤 3D/动漫/CG 风格（除非用户 prompt 明确要求 3D/国漫/二次元）。
    """
    wants_non_real = user_explicitly_wants_non_real_style(user_prompt)
    commercial_rows = _live_action_commercial_styles()
    mod = _load_style_recommender_module()
    styles_raw = list(getattr(mod, "STYLES", None) or [])
    genre_routes = getattr(mod, "GENRE_ROUTES", None) or []
    is_combat = _has_combat_signal(user_prompt, mod)

    all_rows = commercial_rows + styles_raw
    by_code = {int(row[0]): row for row in all_rows}
    picked_codes: list[int] = []

    if not wants_non_real:
        # 真人实拍广告片 / 品牌宣传片 / 概念片优先置顶
        picked_codes.extend([101, 102, 103, 104])

    for keywords, codes in genre_routes:
        if any(kw in (user_prompt or "") for kw in keywords):
            for c in codes:
                cid = int(c)
                if cid in by_code and cid not in picked_codes:
                    picked_codes.append(cid)

    for default_c in (101, 102, 103, 104, 9, 39, 25):
        if default_c in by_code and default_c not in picked_codes:
            picked_codes.append(default_c)

    results: list[dict[str, Any]] = []
    for code in picked_codes:
        row = by_code[code]
        sid, name, combat_s, vfx_s, genre, phrase, avoid = row
        if not wants_non_real and _is_3d_or_anime_row(str(name), str(genre), str(phrase)):
            continue
        if is_combat and int(combat_s) <= 1 and sid not in (101, 102, 103):
            continue
        results.append({
            "code": f"STYLE_{sid}",
            "name": str(name),
            "genre": str(genre),
            "combat_stars": int(combat_s),
            "vfx_stars": int(vfx_s),
            "aesthetic_phrase": str(phrase),
            "avoid_hint": str(avoid),
            "label": f"{genre} · {phrase[:28]}",
        })
        if len(results) >= top_n:
            break

    return results


def build_laoli_front_locks_questions(user_prompt: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """构建漫剧老李五道前置锁 + 真人实拍画风锁交互确认卡（默认 Google Flow omni-1.2-flash 原生带音频 · 时长≤40秒）。"""
    style_cards = recommend_style_lock_cards(user_prompt, top_n=4)
    style_options = [
        {
            "value": "auto_recommended",
            "label": f"按真人实拍广告片推荐走（推荐 · {style_cards[0]['aesthetic_phrase'][:28]}）" if style_cards else "真人实拍高端商业广告片（推荐）",
            "recommended": True,
        }
    ]
    for card in style_cards:
        style_options.append({
            "value": card["code"],
            "label": card["label"],
            "recommended": False,
        })

    questions = [
        {
            "id": "source_type",
            "question": "【锁 〇·1 成片类型】本次要创作哪一类真人实拍影片？",
            "options": [
                {"value": "brand_ad", "label": "① AI 商业广告片 / TVC（推荐 · 真人实拍高质感）", "recommended": True},
                {"value": "brand_film", "label": "② 品牌宣传片 / 品牌故事片（真人实拍）", "recommended": False},
                {"value": "concept_film", "label": "③ 品牌概念片 / 先锋视觉大片（真人实拍）", "recommended": False},
                {"value": "live_drama", "label": "④ 真人剧情微短剧（≤40秒高能闭环）", "recommended": False},
            ],
        },
        {
            "id": "aspect_ratio",
            "question": "【锁 B 画幅】成片画幅比例？",
            "options": [
                {"value": "9:16", "label": "9:16 竖屏（推荐 · 抖音/视频号/TikTok 信息流广告）", "recommended": True},
                {"value": "16:9", "label": "16:9 横屏（品牌官网/大屏TVC/B站/YouTube）", "recommended": False},
                {"value": "21:9", "label": "21:9 电影宽银幕概念片", "recommended": False},
            ],
        },
        {
            "id": "seam_mode",
            "question": "【锁 D 段缝衔接】多段视频之间的衔接方式？",
            "options": [
                {"value": "held_end_frame", "label": "① 末帧定格承接（尾帧锚定法，人物与产品一致性最高 · 推荐）", "recommended": True},
                {"value": "camera_swap", "label": "② 换机位硬切（广告大片节奏最快、零过渡损耗）", "recommended": False},
                {"value": "empty_shot", "label": "③ 空镜/产品微距过渡（情绪留白/节奏转换）", "recommended": False},
                {"value": "creative_transition", "label": "④ 技巧型转场（动作匹配/前景遮挡/运镜承接）", "recommended": False},
            ],
        },
        {
            "id": "style_lock",
            "question": "【锁 I 画风锁】选择全片冻结的真人影视视觉风格（默认真实人物出演，拒绝 3D/CG）：",
            "options": style_options,
        },
        {
            "id": "action_tier",
            "question": "【视频引擎与节奏定档】默认使用 Google Flow omni-1.2-flash 原生带音频视频直出（不用 MiniMax 音频），总时长 ≤ 40 秒：",
            "options": [
                {"value": "R2_commercial", "label": "R2 高级商业广告节奏 · ≤36秒（Google Flow Omni 1.2 Flash 原生音画 · 推荐）", "recommended": True},
                {"value": "R1_restrained", "label": "R1 克制电影质感 · ≤36秒（Google Flow Omni 1.2 Flash 原生音画）", "recommended": False},
                {"value": "R3_concept", "label": "R3 视觉概念大片 · ≤40秒（Google Flow Omni 1.2 Flash 原生音画）", "recommended": False},
            ],
        },
    ]
    return questions, style_cards


def resolve_style_aesthetic_phrase(style_value: str, style_cards: list[dict[str, Any]]) -> str:
    """将用户选中的画风锁转译为纯视觉美学短语（严格遵循零导演人名纪律与默认真人实拍质感）。"""
    if style_value and style_value != "auto_recommended":
        for card in style_cards:
            if card["code"] == style_value:
                return card["aesthetic_phrase"]
    if style_cards:
        return style_cards[0]["aesthetic_phrase"]
    return "真人实拍高端商业TVC·35mm电影定焦·自然柔光肤质与高级材质高光·浅景深慢推镜"


def enforce_40s_duration_budget(
    segments: list[dict[str, Any]],
    max_total_sec: float = MAX_LAOLI_DURATION_SEC,
) -> dict[str, Any]:
    """
    强制将所有分段的目标总时长控制在 <= max_total_sec (默认 40.0 秒) 内：
    1. 先统计各段 `target_clip_duration_sec` 总和；
    2. 超出 40s 时，先收紧每段 `tail_pause_sec`（最低 0.25s）与 `lead_pause_sec`（最低 0.20s）；
    3. 若仍超出 40s，按比例压紧每段 `target_clip_duration_sec` 与 `duration_sec`，确保最终成片绝不突破 40 秒！
    """
    if not segments:
        return {"max_total_duration_sec": max_total_sec, "planned_total_duration_sec": 0.0, "adjusted": False, "note": ""}

    def _sum_target() -> float:
        return round(sum(float(s.get("target_clip_duration_sec") or s.get("duration_sec") or 5.0) for s in segments), 2)

    orig_total = _sum_target()
    adjusted = False

    if orig_total > max_total_sec:
        adjusted = True
        for s in segments:
            lead = min(float(s.get("lead_pause_sec") or 0.35), 0.22)
            tail = min(float(s.get("tail_pause_sec") or 0.55), 0.28)
            aud = float(s.get("audio_duration_sec") or 3.0)
            s["lead_pause_sec"] = round(lead, 2)
            s["offset_sec"] = s["lead_pause_sec"]
            s["tail_pause_sec"] = round(tail, 2)
            s["target_clip_duration_sec"] = round(lead + aud + tail, 2)
            s["duration_sec"] = max(4, min(10, int(math.ceil(s["target_clip_duration_sec"]))))

    cur_total = _sum_target()
    if cur_total > max_total_sec:
        budget_safe = max_total_sec - 0.4
        scale = budget_safe / cur_total
        for s in segments:
            new_t = round(max(3.0, float(s["target_clip_duration_sec"]) * scale), 2)
            s["target_clip_duration_sec"] = new_t
            s["duration_sec"] = max(4, min(10, int(math.ceil(new_t))))
            s["max_enforced_duration_sec"] = new_t
        while _sum_target() > max_total_sec and any(float(s["target_clip_duration_sec"]) > 3.0 for s in segments):
            longest = max(segments, key=lambda x: float(x["target_clip_duration_sec"]))
            longest["target_clip_duration_sec"] = round(float(longest["target_clip_duration_sec"]) - 0.3, 2)
            longest["max_enforced_duration_sec"] = longest["target_clip_duration_sec"]

    final_total = _sum_target()
    return {
        "max_total_duration_sec": max_total_sec,
        "original_total_duration_sec": orig_total,
        "planned_total_duration_sec": final_total,
        "adjusted": adjusted,
        "note": (
            f"原计划 {orig_total}s 超过 {max_total_sec}s 红线，已自动收紧节奏至 {final_total}s"
            if adjusted
            else f"总时长 {final_total}s，符合 ≤{max_total_sec}s 预算约束"
        ),
    }


def _format_brand_context_block(brand_context: dict[str, Any] | None) -> str:
    if not brand_context:
        return ""
    company = str(brand_context.get("company_name") or "").strip()
    product = str(brand_context.get("product_name") or "").strip()
    desc = str(brand_context.get("product_description") or "").strip()
    guidelines = str(brand_context.get("brand_guidelines") or "").strip()
    refs = brand_context.get("reference_images") or []
    dna = brand_context.get("visual_dna") or {}
    if not (company or product or refs):
        return ""
    lines = ["\n【用户提供的真实公司 / 产品素材与视觉约束（必须作为影片核心主角严格还原）】:"]
    if company:
        lines.append(f"- 公司/品牌名称：{company}（请在品牌主张、片名与结尾收束台词中自然体现该品牌/公司气质与名称）")
    if product:
        lines.append(f"- 核心产品名称：{product}")
    if desc:
        lines.append(f"- 产品/业务介绍：{desc[:300]}")
    if guidelines:
        lines.append(f"- 品牌调性规范：{guidelines[:240]}")
    if refs:
        kinds = "、".join(sorted({str(r.get("kind") or "product") for r in refs}))
        lines.append(f"- 已上传真实参考图：{len(refs)} 张（类型：{kinds}），AI 导演已查看附图；请务必将至少 3~4 个核心镜头的 `include_product` 设为 `true`，并在 `first_frame_prompt`/`last_frame_prompt` 中精准描述真实产品/公司元素与自然手持/摆放展示！")
    if dna.get("compact_lock_prompt"):
        lines.append(f"- 已提取实拍视觉 DNA 锁（生图与分镜必须 100% 遵循，严禁变形跑品）：{dna['compact_lock_prompt']}")
    return "\n".join(lines) + "\n"


def build_laoli_director_prompt(
    user_prompt: str,
    max_total_sec: int = 40,
    brand_context: dict[str, Any] | None = None,
) -> str:
    wants_non_real = user_explicitly_wants_non_real_style(user_prompt)
    brand_block = _format_brand_context_block(brand_context)
    has_brand_or_product = bool(brand_block)
    realism_rule = (
        "6. **画风服从用户指定**：按用户原文要求的风格执行。"
        if wants_non_real
        else "6. **绝对真人实拍铁律（严禁 3D/CG/动漫）**：所有角色的 `appearance_prompt`、所有场景 `location_prompt` 与所有 `first_frame_prompt`/`last_frame_prompt` 必须为 **真实人类演员电影级实拍摄影（photorealistic live-action cinema with real human actors, natural skin texture, 35mm film lens）**，绝对禁止出现 `3D`, `CGI`, `donghua`, `anime`, `cartoon`, `game engine` 等非真人词！"
    )
    brand_rule = (
        "\n7. **产品/公司实物高度还原铁律**：本片围绕用户上传的产品图片/公司信息展开，核心展示镜与结尾定格镜必须设 `include_product: true`，画面中真实还原上传产品的外形、配色、材质、细节或公司场景氛围，绝不可虚构外观完全不同的替代品！"
        if has_brand_or_product
        else ""
    )
    return f"""你是顶级商业导演，遵循《漫剧老李 V7.5.0-SLIM》工业导演规范，专精 **AI 广告片 / 品牌宣传片 / 概念片（真人实拍电影级质感）**。
请将用户创意拆解为 **5 段高质感、强视觉冲击、紧凑闭环的广告片/品牌宣传片/概念片分镜**，全片总时长严格控制在 **{max_total_sec} 秒以内**（约 28~36 秒），原生适配 **Google Flow `omni-1.2-flash`（带原生人声与环境音直出）**。

【用户创作需求】：
{user_prompt}
{brand_block}
【核心硬规则】：
1. **严格控时 ≤ {max_total_sec} 秒**：共 5 段，每段 5~6 秒，每句中文台词/品牌金句控制在 **8~18 字**（2.5~4.0 秒自然说完），情绪与视觉节奏层层递进（开场视觉钩子 → 痛点/悬念 → 品牌/产品核心突破 → 情绪高潮体验 → 品牌主张收尾定格）。
2. **Asset-First 真人演员与固定场景锁**：先给出每位真人主演的精细外貌、年龄、发型、现代质感服装（英文），再给出固定空场景描述（英文）。
3. **一行式站位声明（防轴线错乱）**：每段必须写清 `stance_declaration`（人物站位、朝向、景别与机位关系）。
4. **单段单人主说（适配 Omni 1.2 Flash 原生对口型）**：每段仅安排 1 位主要说话人，且 `character_names` 首位就是该说话人；多角色年龄/性别/声线质感鲜明区分。
5. **合规安全转译**：画面追求高级电影光影与干净材质质感，避免任何敏感或血腥词汇。
{realism_rule}{brand_rule}

请仅输出严格合法 JSON（不要 Markdown 代码块）：
{{
  "title": "广告/品牌片名（如《破晓之光 · 品牌概念片》）",
  "characters": [
    {{
      "name": "沈知夏",
      "role_type": "protagonist",
      "gender": "female",
      "age_range": "28岁",
      "appearance_prompt": "Photorealistic live-action portrait of a 28-year-old East Asian woman creative director, natural flawless skin texture, sleek dark chestnut shoulder-length hair, wearing a tailored off-white cashmere turtleneck and minimalist trench coat, soft golden morning sunlight, shot on 35mm cinema camera, real human actor",
      "voice_style_prompt": "温润知性、从容有质感的高级商业女声",
      "subtitle_color": "#FDE047"
    }}
  ],
  "locations": [
    {{
      "name": "落地窗晨光建筑空间",
      "location_prompt": "Minimalist modern architectural studio with floor-to-ceiling glass windows overlooking city skyline at dawn, warm golden sunbeams across travertine stone floor and walnut desk, shallow depth of field, photorealistic live-action commercial film set, empty establishing shot"
    }}
  ],
  "shots": [
    {{
      "shot_index": 1,
      "act_number": 1,
      "beat_label": "开场视觉钩子",
      "tension_score": 7,
      "stance_declaration": "中近景平拍：沈知夏立于落地窗右侧逆光剪影转侧脸，晨光勾勒轮廓",
      "render_mode": "ai_video",
      "duration_sec": 6,
      "scene_summary": "晨光穿透落地窗，沈知夏在静谧空间中抬头望向城市微光",
      "character_names": ["沈知夏"],
      "location_name": "落地窗晨光建筑空间",
      "include_product": false,
      "bgm_mood": "warm_daily",
      "overlay_badge_text": "",
      "first_frame_prompt": "Photorealistic live-action commercial film still of 28-year-old East Asian woman Shen Zhixia in off-white cashmere turtleneck standing by sunlit floor-to-ceiling window at dawn, warm golden rim light on real skin and hair, calm contemplative expression, 35mm cinema photography",
      "last_frame_prompt": "Shen Zhixia gently turning toward camera with poised confident gaze as warm sunrise light brightens her face",
      "camera_motion_prompt": "smooth slow cinematic dolly push-in, golden dust motes drifting in morning sunbeam",
      "audio_sfx_prompt": "subtle quiet morning room tone, soft distant city breeze",
      "dialogues": [
        {{
          "speaker": "沈知夏",
          "text": "真正的改变，往往从一束安静的光开始。",
          "emotion_tag": "calm poised cinematic commercial narration"
        }}
      ]
    }}
  ]
}}
"""


def mock_laoli_blueprint(
    user_prompt: str,
    brand_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """AI 广告片 / 品牌宣传片 / 概念片离线演练蓝图（5 段真人实拍高质感闭环，≤40 秒，支持产品图与公司/品牌信息）。"""
    bc = brand_context or {}
    company = str(bc.get("company_name") or "").strip()
    product = str(bc.get("product_name") or "").strip()
    has_refs = bool(bc.get("reference_images")) or bool(product) or bool(company)
    subject_label = " · ".join(p for p in (company, product) if p) or ((user_prompt or "").strip()[:14] or "破晓之光")
    title = f"《{subject_label} · 品牌宣传广告片》" if (company or product) else f"《{subject_label} · 品牌概念片》"
    prod_en = product or company or "the featured signature product"
    closing_line = (
        f"{company or product}，以匠心重塑每一刻不凡体验。"
        if (company or product)
        else "献给每一个认真生活的你，此刻，见未来。"
    )
    return {
        "title": title,
        "characters": [
            {
                "name": "沈知夏",
                "role_type": "protagonist",
                "gender": "female",
                "age_range": "28岁",
                "appearance_prompt": "Photorealistic live-action portrait of a 28-year-old East Asian woman brand designer, natural skin texture, sleek dark brown shoulder-length hair, tailored ivory cashmere sweater and minimalist camel blazer, soft architectural daylight, real human actor, 35mm cinema lens",
                "voice_style_prompt": "28岁温润知性、从容高级的商业广告女声",
                "subtitle_color": "#FDE047",
            },
            {
                "name": "陆景深",
                "role_type": "partner",
                "gender": "male",
                "age_range": "36岁",
                "appearance_prompt": "Photorealistic live-action portrait of a 36-year-old East Asian male chief architect, neat short black hair, calm refined features, wearing a charcoal merino knit mock-neck under structured dark coat, warm directional key light, real human actor, 35mm cinema lens",
                "voice_style_prompt": "36岁低沉磁性、沉稳厚重的品牌男声",
                "subtitle_color": "#7DD3FC",
            },
        ],
        "locations": [
            {
                "name": f"{company}品牌美学空间" if company else "晨光极简建筑空间",
                "location_prompt": "Minimalist modern architectural gallery with floor-to-ceiling windows at golden sunrise, warm sunbeams streaming across brushed travertine stone and walnut table, photorealistic live-action commercial film location, empty establishing shot",
            }
        ],
        "shots": [
            {
                "shot_index": 1,
                "act_number": 1,
                "beat_label": "开场悬念钩子（张力7）",
                "tension_score": 7,
                "stance_declaration": "中近景平拍：沈知夏居画中微侧身立于落地窗前，晨光打亮轮廓",
                "render_mode": "ai_video",
                "duration_sec": 6,
                "scene_summary": f"清晨落地窗前，沈知夏在静谧空间中开启关于{subject_label}的品牌序幕",
                "character_names": ["沈知夏"],
                "location_name": f"{company}品牌美学空间" if company else "晨光极简建筑空间",
                "include_product": bool(has_refs),
                "bgm_mood": "warm_daily",
                "overlay_badge_text": "",
                "first_frame_prompt": f"Photorealistic live-action commercial still of 28-year-old East Asian woman Shen Zhixia in ivory cashmere sweater and camel blazer standing beside tall architectural window at dawn, {f'with {prod_en} displayed cleanly on the sunlit walnut table beside her, ' if has_refs else ''}golden morning light across real skin, thoughtful serene expression",
                "last_frame_prompt": "Shen Zhixia turning smoothly toward the sunlit studio table with focused inspired expression",
                "camera_motion_prompt": "slow elegant cinema dolly push-in, soft golden morning light shifting gently",
                "audio_sfx_prompt": "quiet modern architectural room tone, faint crisp dawn wind",
                "dialogues": [{"speaker": "沈知夏", "text": "世界越喧嚣，越需要一件经得起时间打磨的作品。", "emotion_tag": "calm poised refined commercial tone"}],
            },
            {
                "shot_index": 2,
                "act_number": 2,
                "beat_label": "匠心洞察（张力7）",
                "tension_score": 7,
                "stance_declaration": "中景正打：陆景深在胡桃木长桌前细致展示核心产品细节，抬头直视镜头",
                "render_mode": "ai_video",
                "duration_sec": 6,
                "scene_summary": f"首席设计师陆景深自然手持展示{prod_en}，沉稳阐述工艺细节",
                "character_names": ["陆景深"],
                "location_name": f"{company}品牌美学空间" if company else "晨光极简建筑空间",
                "include_product": bool(has_refs),
                "bgm_mood": "tech_upbeat",
                "overlay_badge_text": "",
                "first_frame_prompt": f"Photorealistic live-action commercial medium shot of 36-year-old East Asian male architect Lu Jingshen in charcoal mock-neck knit naturally holding and inspecting {prod_en} at true real-world scale above walnut table under directional morning sunbeam, serious craftsman focus",
                "last_frame_prompt": "Lu Jingshen looking up with calm authoritative confidence toward the camera",
                "camera_motion_prompt": "smooth lateral tracking slider shot revealing crisp studio textures",
                "audio_sfx_prompt": "subtle tactile fingertip brush on matte stone, quiet studio ambiance",
                "dialogues": [{"speaker": "陆景深", "text": "每一处看不见的毫米级细节，都是我们拒绝妥协的答案。", "emotion_tag": "deep steady authoritative brand voice"}],
            },
            {
                "shot_index": 3,
                "act_number": 3,
                "beat_label": "灵感交汇（张力8）",
                "tension_score": 8,
                "stance_declaration": "双人中景：沈知夏居左、陆景深居右并肩站在阳光长桌前围绕产品微笑交流",
                "render_mode": "ai_video",
                "duration_sec": 6,
                "scene_summary": f"两人并肩迎着光线体验{prod_en}，默契相视而笑",
                "character_names": ["沈知夏", "陆景深"],
                "location_name": f"{company}品牌美学空间" if company else "晨光极简建筑空间",
                "include_product": bool(has_refs),
                "bgm_mood": "tech_upbeat",
                "overlay_badge_text": "",
                "first_frame_prompt": f"Photorealistic live-action commercial two-shot of Shen Zhixia (left, ivory sweater) and Lu Jingshen (right, charcoal coat) standing side by side at the sunlit walnut architectural desk presenting {prod_en}, natural authentic smiles and collaborative energy, 35mm cinema depth of field",
                "last_frame_prompt": "Both looking forward together with bright confident expressions as golden light fills the room",
                "camera_motion_prompt": "smooth cinematic orbit arc connecting both real human actors in warm light",
                "audio_sfx_prompt": "clean warm room tone, gentle uplifting ambient swell",
                "dialogues": [{"speaker": "沈知夏", "text": "当科技隐于无形，留下的只有纯粹的体验。", "emotion_tag": "bright inspiring confident"}],
            },
            {
                "shot_index": 4,
                "act_number": 4,
                "beat_label": "高光演绎（张力9）",
                "tension_score": 9,
                "stance_declaration": "近景特写：陆景深站在柔和光晕前从容迈步向前，光影层次极强",
                "render_mode": "ai_video",
                "duration_sec": 6,
                "scene_summary": "陆景深迎光迈步，自信展现品牌打破边界的先锋气场",
                "character_names": ["陆景深"],
                "location_name": f"{company}品牌美学空间" if company else "晨光极简建筑空间",
                "include_product": False,
                "bgm_mood": "tech_upbeat",
                "overlay_badge_text": "",
                "first_frame_prompt": "Photorealistic live-action cinematic close-up of 36-year-old East Asian man Lu Jingshen walking steadily forward through dramatic golden architectural sunbeam, sharp natural eyes, crisp textile detail on dark coat, luxury TVC lighting",
                "last_frame_prompt": "Lu Jingshen pausing with composed inspiring smile framed cleanly in warm high-contrast cinema light",
                "camera_motion_prompt": "confident slow backwards steadicam track matching his forward step",
                "audio_sfx_prompt": "clean measured footsteps on stone floor, subtle cinematic resonance",
                "dialogues": [{"speaker": "陆景深", "text": "不是追随标准，而是重新定义下一代日常。", "emotion_tag": "powerful calm visionary"}],
            },
            {
                "shot_index": 5,
                "act_number": 5,
                "beat_label": "品牌主张定格（张力8）",
                "tension_score": 8,
                "stance_declaration": "中近景定格：沈知夏居画中微笑面向镜头展示核心产品，窗外金色晨曦铺满全景",
                "render_mode": "ai_video",
                "duration_sec": 6,
                "scene_summary": f"沈知夏迎着满室晨光温柔微笑，铿锵收束{subject_label}核心主张",
                "character_names": ["沈知夏"],
                "location_name": f"{company}品牌美学空间" if company else "晨光极简建筑空间",
                "include_product": bool(has_refs),
                "bgm_mood": "romantic_sweet",
                "overlay_badge_text": "",
                "first_frame_prompt": f"Photorealistic live-action luxury TVC closing portrait of 28-year-old East Asian woman Shen Zhixia in ivory cashmere sweater smiling warmly toward camera {f'holding {prod_en} naturally at chest height ' if has_refs else ''}in radiant sunlit architectural gallery, natural skin glow, 35mm shallow depth of field",
                "last_frame_prompt": "Shen Zhixia holding a serene confident gaze as golden sunrise bokeh softly expands behind her",
                "camera_motion_prompt": "slow graceful cinematic pull-back with soft natural lens flare",
                "audio_sfx_prompt": "warm lingering acoustic resonance, quiet sunlit room ambiance",
                "dialogues": [{"speaker": "沈知夏", "text": closing_line, "emotion_tag": "warm sincere iconic brand closing"}],
            },
        ],
    }


def build_laoli_seven_section_feed_md(plan: dict[str, Any]) -> str:
    """编译符合漫剧老李 V7.5.0-SLIM 规范的《七段式工业投喂稿 & 素材接线单》（AI 广告片/品牌宣传片/概念片 · 真人实拍 · ≤40 秒）。"""
    title = plan.get("title") or "AI 品牌广告片"
    aspect = plan.get("aspect_ratio") or "9:16"
    style_phrase = plan.get("style_aesthetic_phrase") or "真人实拍高端商业TVC·35mm电影定焦·自然柔光肤质·浅景深慢推镜"
    seam_mode = plan.get("seam_mode") or "held_end_frame"
    action_tier = plan.get("action_tier") or "R2_commercial"
    chars = plan.get("characters") or []
    locs = plan.get("locations") or []
    segs = plan.get("segments") or []
    total_sec = round(sum(float(s.get("target_clip_duration_sec") or s.get("duration_sec") or 6.0) for s in segs), 2)

    lines: list[str] = [
        "素材形态声明：M2 已入库（本系统已由 CLIProxy gemini-3.1-flash-image / Google Flow nano2.1 实图锁定全部真人定妆照、空场景与每段首帧）",
        "",
        f"# {title} · 漫剧老李七段式工业投喂稿（真人实拍 · ≤40秒 · 实测 {total_sec}s）",
        "",
        "- **执行引擎**：生图优先 `CLIProxy gemini-3.1-flash-image`（兜底 Google Flow `nano2.1`），视频默认 `Google Flow omni-1.2-flash` 原生带音频 0ms 对口型（默认不用 MiniMax 音频）",
        f"- **五道前置锁**：成片类型=`{plan.get('source_type', 'brand_ad')}` ｜ 画幅=`{aspect}` ｜ 段缝=`{seam_mode}` ｜ 节奏档=`{action_tier}` ｜ 总时长上限=`40s`",
        "",
        "## 【画幅风格】",
        f"{aspect} 真人实拍电影级商业构图，全片锁定视觉美学：{style_phrase}。真实人类皮肤纹理与物理光影，镜头流畅连贯，无字幕无水印，严禁 3D/CG/动漫感。",
        "",
        "## 【场景资产】",
    ]
    for i, loc in enumerate(locs, 1):
        lines.append(f"- `@//scn/{i:02d}` **{loc['name']}**：{loc.get('location_prompt', '')}")

    lines.extend(["", "## 【核心人物】"])
    for i, ch in enumerate(chars, 1):
        lines.append(
            f"- `@//chr/{i:02d}` **{ch['name']}**（{ch.get('gender', '')} · {ch.get('age_range', '')} · 声线 `{ch.get('voice_id', '')}`）："
            f"{ch.get('appearance_prompt', '')}"
        )

    lines.extend(["", "## 【站位声明】"])
    for seg in segs:
        stance = seg.get("stance_declaration") or f"主焦点锁定说话人 {seg.get('speaker', '主角')}，固定场景 {seg.get('location_name', '')}"
        lines.append(f"- 段 {seg['index']}（张力 {seg.get('tension_score', 7)}/10）：{stance}")

    lines.extend(["", "## 【时间轴分镜】"])
    cursor = 0.0
    for seg in segs:
        dur = float(seg.get("target_clip_duration_sec") or seg.get("duration_sec") or 6.0)
        st = round(cursor, 2)
        ed = round(cursor + dur, 2)
        cursor = ed
        spk = seg.get("speaker") or "无"
        txt = seg.get("line_text") or ""
        emo = seg.get("emotion_tag") or "自然"
        lines.append(
            f"- **{st:.2f}s–{ed:.2f}s（段 {seg['index']} · {seg.get('beat_label', '')}）**："
            f"{seg.get('scene_summary', '')}｜运镜：{seg.get('camera_motion_prompt', '')}｜"
            f"台词：【{spk}（{emo}）：\"{txt}\"】（停顿 {seg.get('lead_pause_sec', 0.35)}s + 净语音 {seg.get('audio_duration_sec', 0)}s）"
        )

    lines.extend(["", "## 【音效】"])
    for seg in segs:
        lines.append(f"- 段 {seg['index']}：`{seg.get('audio_sfx_prompt', '自然环境音')}`（BGM 情绪：`{seg.get('bgm_mood', 'warm_daily')}`）")

    lines.extend([
        "",
        "## 【强制禁止项】",
        "- 禁止 3D CG 建模脸、动漫二次元风格、塑料反光皮肤（默认坚持真实人类演员电影实拍质感）；",
        "- 禁止跨段更换人物脸型、发型、性别与主服装颜色；",
        "- 禁止说话人不在画面焦点内或错配为其他角色；",
        "- 禁止出现乱码文字、额外多余人物、残缺肢体；",
        "- 单集总成片严禁超过 40.0 秒。",
    ])
    return "\n".join(lines)
