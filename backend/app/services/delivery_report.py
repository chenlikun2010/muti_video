from datetime import datetime
from typing import Any


def build_delivery_deviation_report(
    task: Any,
    skill_name: str,
    mix_report: dict[str, Any],
    f0_report: dict[str, Any],
    usage_logs: list[Any],
    provider_priority: str,
) -> tuple[str, list[dict[str, str]], dict[str, list[str]]]:
    """
    自动生成中文《成片交付说明与偏差报告》（Output Contract & Deviation Report）：
    - 透明披露实际使用的图片/视频/TTS/BGM 模型（含 MiniMax 优先及自动回退 Google 的详细明细）；
    - 汇总 check_mix.py 电平/漂移校验 + f0_check.py 声学基频反差校验；
    - 列出全部降级/workaround 与已知偏差，并给出最小成本局部优化建议。
    返回 (markdown_text, deviations_list, models_used_by_stage)。
    """
    models_by_stage: dict[str, list[str]] = {}
    fallback_events: list[str] = []
    for log in usage_logs:
        stage = str(getattr(log, "stage", "unknown") or "unknown")
        model_id = str(getattr(log, "model_id", "") or "")
        if not model_id:
            continue
        bucket = models_by_stage.setdefault(stage, [])
        if model_id not in bucket:
            bucket.append(model_id)
        if model_id.startswith("fallback:"):
            fallback_events.append(f"{stage} 阶段触发回退 -> {model_id}")

    deviations: list[dict[str, str]] = []

    # 1) 检查 MiniMax -> Google 自动回退偏差
    if fallback_events:
        deviations.append({
            "severity": "info",
            "title": "媒体模型触发自动回退（MiniMax -> Google Gemini）",
            "detail": f"共触发 {len(fallback_events)} 次自动兜底回退（如 MiniMax 额度不足或接口限制），任务已平滑切至 Google Gemini 完成，未中断成片。",
            "suggestion": "如需继续优先使用 MiniMax，请检查 MiniMax 开放平台账户余额/套餐额度。",
        })

    # 2) 检查静音/后期配音模型口型说明
    minimax_video_used = any(
        "minimax" in m.lower() for m in models_by_stage.get("video", [])
    )
    non_native_shots = [s.shot_index for s in task.shots if not getattr(s, "use_native_omni_dialogue", False)]
    if minimax_video_used or non_native_shots:
        deviations.append({
            "severity": "info",
            "title": "后期独立多声线配音（杜绝串音，口型为近似同步）",
            "detail": (
                f"本片共 {len(non_native_shots)} 个镜头采用「独立角色分轨 TTS + 零漂移母带对齐」方案"
                f"（优先保证多角色绝不串音、音画 0 漂移）；"
                + ("其中视频主镜由 MiniMax Hailuo 静音模型生成，" if minimax_video_used else "")
                + "特写嘴型可能与后期配音存在轻微误差。"
            ),
            "suggestion": "如对某个正面特写镜头要求 100% 原生口型同步，可在审核页单独将该镜切换为原生对白模式重出。",
        })

    # 3) 检查静态运镜降级镜头
    static_shots = [s.shot_index for s in task.shots if getattr(s, "render_mode", "") == "static_ken_burns"]
    if static_shots:
        deviations.append({
            "severity": "info",
            "title": "省钱混剪静态运镜镜头清单",
            "detail": f"镜头 {', '.join(f'#{i}' for i in static_shots)} 使用高清关键帧 + FFmpeg 平滑运镜（¥0 视频算力成本）。",
            "suggestion": "如需增强某镜动态表现力，可在任务页单独将该镜改为 AI 动态视频重渲染。",
        })

    # 4) 检查 Edge-TTS 回退
    edge_used = any("edge-tts" in m.lower() for m in models_by_stage.get("tts", []))
    if edge_used:
        deviations.append({
            "severity": "warning",
            "title": "部分台词使用了免费 Edge-TTS 兜底",
            "detail": "检测到本片包含 Edge-TTS 合成台词（可能因主 TTS 引擎临时异常或主动选择免费配音）。",
            "suggestion": "可在任务详情页针对单句点击「重配该句」切换回 Gemini 3.8 TTS 情绪演技声线。",
        })

    # 5) 检查 F0 基频量化反差
    if f0_report.get("speaker_count", 0) >= 2:
        if not f0_report.get("distinct_ok", True):
            deviations.append({
                "severity": "warning",
                "title": "角色间基频 ΔF0 偏近（潜在听感撞音风险）",
                "detail": (
                    f"角色中位数最小基频差 ΔF0 = {f0_report.get('min_speaker_delta_hz')} Hz"
                    f"（推荐 ≥ {f0_report.get('threshold_median_hz', 15.0)} Hz）。"
                ),
                "suggestion": "建议在卡点 A 为其中一个角色更换不同音色族 voice_id 或拉大语速/音高参数后仅重配该角色台词（无需重生成视频）。",
            })
        elif f0_report.get("weak_pairs"):
            wp = f0_report["weak_pairs"][0]
            deviations.append({
                "severity": "warning",
                "title": "存在单句基频较近配对（整体声线合格，局部可再加强）",
                "detail": (
                    f"最薄弱配对：{wp['speaker_a']}({wp['file_a']}, {wp['f0_a_hz']}Hz) vs "
                    f"{wp['speaker_b']}({wp['file_b']}, {wp['f0_b_hz']}Hz)，ΔF0 = {wp['delta_hz']}Hz。"
                ),
                "suggestion": "只需在任务页重配这 1 句并点击「一键重拼零漂移成片」（¥0 视频费）。",
            })

    # 6) 检查 check_mix 告警
    if not mix_report.get("ok", True):
        deviations.append({
            "severity": "error",
            "title": "混音质检检出异常项（check_mix.py）",
            "detail": "；".join(mix_report.get("problems") or ["存在音画漂移或电平异常"]),
            "suggestion": "请点击「一键零漂移重拼成片」或微调重叠句的起止偏移。",
        })

    # 生成可读中文 Markdown 报告
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    qa_pass = bool(mix_report.get("ok", False)) and bool(f0_report.get("distinct_ok", True))
    on_screen_chars = [c for c in task.characters if getattr(c, "role_type", "") != "narrator"]
    portrait_locked = sum(1 for c in on_screen_chars if getattr(c, "portrait_path", None))
    loc_locked = sum(1 for loc in task.locations if getattr(loc, "reference_image_path", None))

    lines: list[str] = [
        f"# 成片交付说明与偏差报告 · 任务 #{task.id}",
        "",
        f"> 生成时间：{now_str} ｜ 选用 Skill：`{skill_name}` ｜ 媒体引擎策略：`{provider_priority}`",
        "",
        "## 一、一句话交付结论",
        "",
        f"- **成片状态**：{'✅ 交付质检全部通过' if qa_pass else '⚠️ 已成片，但存在待关注偏差（见第五节）'}",
        f"- **成片参数**：画幅 `{task.aspect_ratio}` ｜ 分辨率 `{task.resolution}` ｜ 视频时长 `{mix_report.get('video_duration_sec', 0)}s` ｜ 音频时长 `{mix_report.get('audio_duration_sec', 0)}s` ｜ **音画漂移 `{mix_report.get('av_drift_sec', 0)}s`**",
        f"- **人物与场景锁定**：出镜角色定妆锁定 `{portrait_locked}/{len(on_screen_chars)}`，固定空场景锁定 `{loc_locked}/{len(task.locations)}`",
        f"- **音频响度标准**：逐句 EBU R128 `loudnorm=I=-19:TP=-2:LRA=7` + 音效豁免归一化 + 母带总线 `loudnorm=I=-16:TP=-1.5:LRA=11`",
        "",
        "## 二、实际调用模型与回退明细",
        "",
        "| 环节 | 实际使用模型 | 说明 |",
        "| :--- | :--- | :--- |",
    ]
    stage_labels = {
        "scripting": "剧本拆解",
        "casting": "角色定妆 / 场景定景",
        "keyframe": "首尾关键帧锁定",
        "video": "AI 动态视频生成",
        "tts": "多角色分轨配音",
        "bgm": "情绪配乐",
    }
    if models_by_stage:
        for st, mlist in models_by_stage.items():
            label = stage_labels.get(st, st)
            note = "包含 MiniMax -> Google 自动回退" if any(m.startswith("fallback:") for m in mlist) else "主通道直出"
            lines.append(f"| {label} | `{'`, `'.join(mlist)}` | {note} |")
    else:
        lines.append("| 全流程 | 离线演练 / 默认流水线 | 未记录外部计费调用 |")

    lines.extend([
        "",
        "## 三、多角色声学基频（ΔF0）量化验收",
        "",
    ])
    speaker_medians = f0_report.get("speaker_medians") or {}
    if speaker_medians:
        lines.extend([
            "| 角色 | 实测基频 F0 中位数 |",
            "| :--- | :--- |",
        ])
        for spk, f0_val in speaker_medians.items():
            lines.append(f"| {spk} | `{f0_val} Hz` |")
        if f0_report.get("min_speaker_delta_hz") is not None:
            status_txt = "✅ 音色声学反差鲜明" if f0_report.get("distinct_ok") else "⚠️ 基频偏近，建议拉大音高差"
            lines.append("")
            lines.append(
                f"- **角色间最小中位数 ΔF0**：`{f0_report['min_speaker_delta_hz']} Hz`（阈值 ≥ `{f0_report.get('threshold_median_hz', 15.0)} Hz`）→ {status_txt}"
            )
        if f0_report.get("worst_single_pair"):
            wp = f0_report["worst_single_pair"]
            lines.append(
                f"- **最薄弱单句配对**：{wp['speaker_a']} (`{wp['f0_a_hz']} Hz`) vs {wp['speaker_b']} (`{wp['f0_b_hz']} Hz`)，ΔF0 = `{wp['delta_hz']} Hz`"
            )
    else:
        lines.append("- 本片无多角色人声样本或仅含单角色对白。")

    lines.extend([
        "",
        "## 四、混音逐句质检（check_mix.py）",
        "",
        f"- 逐句检测条数：`{len(mix_report.get('lines') or [])}` 条 ｜ 告警项：`{len(mix_report.get('problems') or [])}` 项",
    ])
    if mix_report.get("problems"):
        for prob in mix_report["problems"]:
            lines.append(f"  - ⚠️ `{prob}`")
    else:
        lines.append("- ✅ 无电平异常、无台词重叠、无超时越界。")

    lines.extend([
        "",
        "## 五、偏差披露与低成本优化建议",
        "",
    ])
    if not deviations:
        lines.append("- ✅ 本片未检出降级或偏差项，所有镜头均按最高一致性与音画标准交付。")
    else:
        for idx, dev in enumerate(deviations, 1):
            badge = {"error": "🔴", "warning": "🟡", "info": "🔵"}.get(dev["severity"], "🔵")
            lines.append(f"{idx}. {badge} **{dev['title']}**")
            lines.append(f"   - **实测情况**：{dev['detail']}")
            lines.append(f"   - **优化建议**：{dev['suggestion']}")

    return "\n".join(lines), deviations, models_by_stage
