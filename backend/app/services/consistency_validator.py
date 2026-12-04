import copy
import math
import re
from typing import Any

from app.services.drama_audio_service import pick_default_voice

_RISKY_SLEEPWEAR_PATTERNS = (
    (
        re.compile(
            r"\b(?:lace\s+|silk\s+|satin\s+|cream-white\s+|champagne\s+|sheer\s+)*(?:camisole|slip\s+dress|nightgown|lingerie|negligee|spaghetti[\s-]*strap\w*|sleep\s*shorts|silk\s+sleepwear|sleepwear|pajamas|pyjamas|bathrobe)\b",
            re.IGNORECASE,
        ),
        "modest long-sleeve collared cotton home loungewear shirt buttoned up and full-length trousers",
    ),
    (
        re.compile(r"吊带睡裙|吊带睡衣|蕾丝睡裙|蕾丝睡衣|真丝睡裙|性感睡衣|丝绸睡衣|睡裙|浴袍"),
        "得体长袖翻领纯棉居家休闲服套装与长裤",
    ),
)


def sanitize_commercial_modest_attire(text: str) -> str:
    """
    商业广告/短剧得体居家服护栏（根治任务 #28 因生成蕾丝吊带睡裙被 Google Flow omni-1.2-flash 判 PUBLIC_ERROR_UNSAFE_GENERATION 拒生视频的问题）：
    将易生成暴露吊带/短裤的泛化睡衣词统一转写为得体长袖翻领居家套装长裤，保留全部剧情动作与道具词。
    """
    out = (text or "").strip()
    if not out:
        return out
    for pat, repl in _RISKY_SLEEPWEAR_PATTERNS:
        out = pat.sub(repl, out)
    return out


def _estimate_chinese_or_en_speech_sec(text: str) -> float:
    clean = (text or "").strip()
    if not clean:
        return 0.0
    # 中文约 4.2 字/秒，英文按空格词数估算，加上首尾 0.6s 停顿留白
    cjk_chars = sum(1 for ch in clean if "\u4e00" <= ch <= "\u9fff")
    if cjk_chars >= len(clean) * 0.3:
        return round(len(clean) / 4.2 + 0.65, 2)
    words = len(clean.split())
    return round(words / 2.6 + 0.65, 2)


def validate_and_repair_drama_blueprint(
    blueprint: dict[str, Any],
    tts_engine: str = "gemini_tts",
    language: str = "zh-CN",
    render_strategy: str = "all_ai",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """
    确定性剧情一致性审计与自动修复器（根治人物漂移、声音撞车、台词超界、因果断层与静镜割裂）：
    1. 声音对比度校验：严禁任意两个角色共享同一个 voice_id，发现撞音色自动分配差异化声线；
    2. 角色出场交叉校验：扫描 scene_summary / first_frame_prompt / last_frame_prompt / dialogues，
       自动补齐漏填的 character_names，杜绝纯文生人像或忽 2 人忽 1 人；
    3. 固定场景补齐：确保每镜绑定固定场景 location_name，防房间墙面/家具串场；
    4. 台词时长防截断校验：估算每镜台词总耗时，若超过设定 duration_sec 则自动拉长镜头时长；
    5. 因果动作闭环校验：拦截首镜跳过“起因动作”直接画“吃痛/出血结果”的断层分镜，自动补全起因动作与搭档同框；
    6. 全镜 AI 动态一致性校验：all_ai 策略下强制全部镜头为 ai_video 并补全演进型尾帧提示词。
    """
    data = copy.deepcopy(blueprint)
    fixes: list[str] = []
    checks: list[dict[str, Any]] = []

    characters: list[dict[str, Any]] = data.setdefault("characters", [])
    locations: list[dict[str, Any]] = data.setdefault("locations", [])
    shots: list[dict[str, Any]] = data.setdefault("shots", [])

    # 1) 声音唯一性校验与自动修复
    used_voices: set[str] = set()
    male_i, female_i = 0, 0
    voice_collisions = 0
    for ch in characters:
        if ch.get("appearance_prompt"):
            orig_ap = str(ch["appearance_prompt"])
            modest_ap = sanitize_commercial_modest_attire(orig_ap)
            if modest_ap != orig_ap:
                ch["appearance_prompt"] = modest_ap
                fixes.append(f"角色【{ch.get('name', '未命名')}】服装描述已自动升级为得体长袖居家套装，防止触发视频模型画面风控误杀")
        gender = ch.get("gender") if ch.get("gender") in ("male", "female", "neutral") else "female"
        role_type = ch.get("role_type") or "protagonist"
        vid = (ch.get("voice_id") or "").strip()

        if not vid or vid in used_voices:
            if vid in used_voices:
                voice_collisions += 1
            # 轮询分配一个未占用的不同音色（传入角色名/年龄段/风格以便优先匹配花甲奶奶等高反差海螺音色）
            char_hint = f"{ch.get('name', '')} {ch.get('age_range', '')} {ch.get('voice_style_prompt', '')}"
            picked = ""
            for attempt in range(8):
                cand = pick_default_voice(
                    gender,
                    role_type,
                    attempt if attempt == 0 else ((male_i if gender == "male" else female_i) + attempt),
                    tts_engine,
                    language,
                    character_hint=char_hint if attempt == 0 else "",
                )
                if cand not in used_voices:
                    picked = cand
                    break
            picked = picked or pick_default_voice("male" if gender == "female" else "female", role_type, 0, tts_engine, language)
            old_v = vid or "(空)"
            ch["voice_id"] = picked
            fixes.append(f"角色【{ch.get('name', '未命名')}】音色由 {old_v} 自动切换为独立声线 {picked}，避免角色串音")
        used_voices.add(ch["voice_id"])
        if gender == "male":
            male_i += 1
        else:
            female_i += 1

    checks.append({
        "rule": "多角色声音差异化（严禁撞音色）",
        "status": "fixed" if voice_collisions > 0 else "passed",
        "detail": f"共 {len(characters)} 个角色，已分配 {len(used_voices)} 个互不重复声线",
    })

    # 2) 确保至少存在一个固定主场景
    if not locations:
        locations.append({
            "name": "主剧情固定场景",
            "location_prompt": "Consistent cinematic indoor room setting with warm natural lighting, empty establishing shot",
        })
        fixes.append("剧本未声明固定场景，已自动补充默认固定场景锚点以防背景漂移")
    default_loc_name = locations[0]["name"]
    loc_names = {loc["name"] for loc in locations if loc.get("name")}

    on_screen_chars = [c for c in characters if c.get("role_type") != "narrator" and c.get("name")]
    char_names_set = {c["name"] for c in on_screen_chars}

    # 3) 逐镜交叉校验角色绑定、场景绑定、因果动作闭环、全动态一致性与台词时长防截断
    cast_repairs = 0
    loc_repairs = 0
    dur_repairs = 0
    causal_repairs = 0
    mode_repairs = 0

    reaction_markers = ("痛", "疼", "剪到", "夹到", "伤到", "受伤", "剪伤", "划伤", "出血", "wince", "pain", "bleed", "bleeding", "ouch")
    setup_action_markers = (
        "carefully clipping",
        "trimming",
        "cutting his nails",
        "cutting nails",
        "holding an old",
        "holding a traditional",
        "metal nail clipper",
        "nail clipper",
        "剪指甲",
        "正用传统",
    )

    for idx, shot in enumerate(shots, start=1):
        shot.setdefault("shot_index", idx)
        explicit = [nm for nm in (shot.get("character_names") or []) if nm in char_names_set]
        dlgs = shot.get("dialogues") or []
        combined_text = " ".join([
            str(shot.get("scene_summary") or ""),
            str(shot.get("first_frame_prompt") or ""),
            str(shot.get("last_frame_prompt") or ""),
            " ".join(str(d.get("speaker") or "") for d in dlgs),
            " ".join(str(d.get("text") or "") for d in dlgs),
        ])
        lower_txt = combined_text.lower()

        # 补齐文本/说话人中提及但漏绑的非旁白角色
        for ch in on_screen_chars:
            nm = ch["name"]
            if nm not in explicit and (
                nm.lower() in lower_txt
                or any(str(d.get("speaker") or "").strip() == nm for d in dlgs)
            ):
                explicit.append(nm)
                cast_repairs += 1
                fixes.append(f"镜头 {shot['shot_index']} 自动补绑漏填角色【{nm}】，防止该镜头人物换脸换衣")

        shot["character_names"] = explicit

        # 补齐固定场景绑定
        loc_nm = (shot.get("location_name") or "").strip()
        if not loc_nm or loc_nm not in loc_names:
            shot["location_name"] = default_loc_name
            loc_repairs += 1
            fixes.append(f"镜头 {shot['shot_index']} 自动绑定固定场景【{default_loc_name}】，锁定房间布局")

        # 商业得体服装护栏：防止蕾丝吊带睡衣在首尾帧被画成暴露画面导致 omni-1.2-flash 报 UNSAFE_GENERATION
        for f_key in ("first_frame_prompt", "last_frame_prompt"):
            if shot.get(f_key):
                shot[f_key] = sanitize_commercial_modest_attire(str(shot[f_key]))

        # 补齐首帧描述（严禁空首帧导致纯文生视频）
        if not (shot.get("first_frame_prompt") or "").strip():
            shot["first_frame_prompt"] = (
                f"Cinematic vertical 9:16 still in {shot['location_name']}: {shot.get('scene_summary', '')}"
            )
            fixes.append(f"镜头 {shot['shot_index']} 补全首帧锁定描述，杜绝纯文生视频漂移")

        # 因果动作闭环校验（修复任务 #17 类缺陷：严禁前期冲突镜跳过“给对方剪指甲”起因动作直接画“手指吃痛/出血”结果！
        # 注意：跳过商品登场/卖点展示镜（include_product=True 或包含“不伤肉/不伤手/无痛”等否定卖点词），防止误伤第 4 幕神器特写！）
        ff_low = str(shot.get("first_frame_prompt") or "").lower()
        clean_for_reaction = lower_txt
        for neg in ("不伤肉", "不伤手", "不伤人", "不会伤", "无痛", "不痛", "no injury", "painless"):
            clean_for_reaction = clean_for_reaction.replace(neg, "")
        is_product_showcase_shot = bool(shot.get("include_product")) or int(shot.get("act_number") or 1) >= 4
        has_reaction = (not is_product_showcase_shot) and any(m in clean_for_reaction for m in reaction_markers)
        has_setup_in_first = any(m in ff_low for m in setup_action_markers)
        prev_had_setup = (
            idx > 1
            and any(
                m in (
                    str(shots[idx - 2].get("first_frame_prompt") or "")
                    + " "
                    + str(shots[idx - 2].get("scene_summary") or "")
                ).lower()
                for m in setup_action_markers
            )
        )
        if has_reaction and not has_setup_in_first and not prev_had_setup:
            # 将缺少起因动作的首帧重塑为「起因动作起点 -> 尾帧结果反应」，同时补齐参与互动的搭档角色同框
            partner_chars = [c for c in on_screen_chars if c["name"] not in explicit]
            if partner_chars:
                partner_nm = partner_chars[0]["name"]
                explicit.append(partner_nm)
                shot["character_names"] = explicit
                cast_repairs += 1
            orig_first = str(shot.get("first_frame_prompt") or "").strip()
            # 清除首帧里提前剧透的血腥/受伤词，改为清晰的起因动作（对方正手持传统指甲刀小心翼翼修剪）
            sanitized_orig = orig_first.replace("bleeding", "slight pinching discomfort").replace("blood", "discomfort")
            shot["first_frame_prompt"] = (
                f"Medium two-shot in {shot['location_name']} clearly showing the causal setup action BEFORE the reaction: "
                "the partner is leaning close carefully holding a traditional silver manual metal nail clipper to trim the protagonist's fingernails "
                "(both characters and their hands with the manual clipper clearly visible in frame, focused tense expressions, no injury yet)."
            )
            if not (shot.get("last_frame_prompt") or "").strip() or "clipper" not in str(shot.get("last_frame_prompt") or "").lower():
                shot["last_frame_prompt"] = (
                    f"Same camera angle and bedroom layout continuing directly from the starting frame: "
                    f"the manual clipper slips slightly causing sudden pinching discomfort; {sanitized_orig}"
                )
            causal_repairs += 1
            fixes.append(
                f"镜头 {shot['shot_index']} 检测到因果断层（跳过起因动作直接展示吃痛/受伤结果），已自动将首帧重构为双人剪指甲起因动作，尾帧承接吃痛反应"
            )

        # 全镜 AI 动态一致性校验（all_ai 强制全镜 ai_video，杜绝 FFmpeg 静态运镜割裂剧情）
        has_on_screen_dlg = any(
            str(d.get("text") or "").strip()
            and str(d.get("speaker") or "").strip().lower() not in ("旁白", "画外音", "narrator", "voiceover", "")
            for d in dlgs
        )
        if (render_strategy == "all_ai" or has_on_screen_dlg) and shot.get("render_mode") != "ai_video":
            shot["render_mode"] = "ai_video"
            mode_repairs += 1
            fixes.append(f"镜头 {shot['shot_index']} 已强制切换为 ai_video（Flow Omni 1.2 Flash 动态演绎），避免 FFmpeg 静图场景割裂")
        if shot.get("render_mode") == "ai_video" and not (shot.get("last_frame_prompt") or "").strip():
            shot["last_frame_prompt"] = (
                f"Same location and framing continuing smoothly from the opening frame of shot {shot['shot_index']}: "
                f"natural expressive progression completing the action ({shot.get('scene_summary', '')})."
            )

        # 含商品镜头刚体持品与同人连续性校验（根治任务 #28 第 5 幕首帧单人持品、尾帧突增第二人且漏写商品导致中途变形成剃须刀的问题）
        if bool(shot.get("include_product")) and shot.get("render_mode") == "ai_video":
            lf_raw = str(shot.get("last_frame_prompt") or "").strip()
            ff_raw_check = str(shot.get("first_frame_prompt") or "").strip()
            # 检查首帧只出现 1 位角色但尾帧突然写了另一位角色名字的情况，统一锁回首帧同人机位
            ff_mentioned = [c["name"] for c in on_screen_chars if c["name"].lower() in ff_raw_check.lower()]
            lf_mentioned = [c["name"] for c in on_screen_chars if c["name"].lower() in lf_raw.lower()]
            if len(ff_mentioned) == 1 and len(lf_mentioned) > 1:
                only_nm = ff_mentioned[0]
                shot["character_names"] = [only_nm]
                for extra_nm in lf_mentioned:
                    if extra_nm != only_nm:
                        lf_raw = re.sub(re.escape(extra_nm), "camera", lf_raw, flags=re.IGNORECASE)
                fixes.append(
                    f"镜头 {shot['shot_index']} 含商品特写已统一首尾帧为单人【{only_nm}】同机位，防止跨人转镜引发手中商品变形"
                )
            rigid_tail_suffix = (
                " Keep the EXACT same product held steadily in the exact same hand/position and orientation facing camera "
                "as the starting frame — NO switching hands, NO vertical rotation, NO morphing."
            )
            if "same hand" not in lf_raw.lower() and "rigid" not in lf_raw.lower():
                shot["last_frame_prompt"] = (lf_raw.rstrip(".") + "." + rigid_tail_suffix).strip()

        # 校验单镜台词总耗时与视频时长匹配，防止超界截断
        total_speech_sec = sum(_estimate_chinese_or_en_speech_sec(str(d.get("text") or "")) for d in dlgs)
        cur_dur = int(shot.get("duration_sec") or 4)
        if total_speech_sec > cur_dur:
            max_cap = 10 if shot.get("render_mode") == "ai_video" else 12
            new_dur = max(cur_dur, min(max_cap, int(math.ceil(total_speech_sec + 0.4))))
            if new_dur > cur_dur:
                shot["duration_sec"] = new_dur
                dur_repairs += 1
                fixes.append(
                    f"镜头 {shot['shot_index']} 台词预计耗时 {total_speech_sec:.1f}s 超出原 {cur_dur}s，"
                    f"已自动拉长至 {new_dur}s 防截断"
                )

    checks.extend([
        {
            "rule": "因果动作闭环（严禁跳过起因直接给结果）",
            "status": "fixed" if causal_repairs > 0 else "passed",
            "detail": f"已校验 {len(shots)} 个分镜的动作因果链，自动修复 {causal_repairs} 处断层",
        },
        {
            "rule": "全镜 AI 动态一致性（Flow Omni 统一演绎）",
            "status": "fixed" if mode_repairs > 0 else "passed",
            "detail": f"渲染策略={render_strategy}，已将 {mode_repairs} 个静态镜升级为 ai_video",
        },
        {
            "rule": "全镜头人物定妆绑定（禁止纯文生人像）",
            "status": "fixed" if cast_repairs > 0 else "passed",
            "detail": f"共审计 {len(shots)} 个镜头，自动补全 {cast_repairs} 处漏绑角色",
        },
        {
            "rule": "固定场景空镜锚定（防房间串场）",
            "status": "fixed" if loc_repairs > 0 else "passed",
            "detail": f"共 {len(locations)} 处固定场景，自动补齐 {loc_repairs} 个镜头场景绑定",
        },
        {
            "rule": "台词耗时与镜头时长匹配（防音画超界）",
            "status": "fixed" if dur_repairs > 0 else "passed",
            "detail": f"自动扩展 {dur_repairs} 个偏短镜头时长，保障 Audio-First 零吞字",
        },
    ])

    audit_report = {
        "passed": True,
        "auto_fixed_count": len(fixes),
        "fixes": fixes,
        "checks": checks,
        "character_count": len(characters),
        "distinct_voice_count": len(used_voices),
        "location_count": len(locations),
        "shot_count": len(shots),
    }
    return data, audit_report
