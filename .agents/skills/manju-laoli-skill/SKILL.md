---
name: manju-laoli-skill
title: 漫剧老李 · AI 广告片 / 品牌宣传片 / 概念片（真人实拍 · Flow Omni 原生音画）
mode: manju_laoli_director
description: |
  集成 GitHub 工业级「漫剧老李 V7.5.0-SLIM」全流程导演套装（1 总控 short-drama-director + 10 专业子技能 sd-*-engine，完整规则库位于 suite/），
  默认定位于「AI 广告片 / 品牌宣传片 / 概念片」（同步兼容高质感真人短剧）：严格执行五道前置锁 + 真人实拍画风锁（拒绝默认 3D/CG/塑料感）、
  Asset-First 真人演员/场景/产品锁定、七段式工业投喂稿生成、单集总时长硬限制 ≤40 秒，
  生图优先 CLIProxy gemini-3.1-flash-image（兜底 Google Flow nano2.1），视频默认调用 Google Flow omni-1.2-flash 原生带音频 0ms 对口型直出（默认不使用 MiniMax 音频）。
triggers:
  - 广告片
  - 品牌宣传片
  - 宣传片
  - 概念片
  - 品牌片
  - 商业大片
  - tvc
  - 漫剧
  - 老李
  - 七段式
  - 画风锁
  - manju
  - laoli
default_config:
  aspect_ratio: "9:16"
  resolution: "720p"
  max_total_duration_sec: 40
  segment_count: 5
  video_provider: "gflow_first"
  audio_sync_mode: "native_audio"
  tts_engine: "edge_tts"
  visual_style: "photorealistic_live_action"
---

# 漫剧老李 · AI 广告片 / 品牌宣传片 / 概念片（真人实拍 · ≤40 秒 · Google Flow Omni 原生音画）

本 Skill 完整内置上游仓库 `lixiaoxiao9888-create/manju-laoli-skill`（V7.5.0-SLIM，1 总控 + 10 子技能，位于 `suite/`），默认聚焦 **AI 广告片 / 品牌宣传片 / 概念片** 的电影级**真人实拍**制作，并与本系统的 **Google Flow `omni-1.2-flash` 原生音频直出 + CLIProxy `gemini-3.1-flash-image` 锁人锁品 + 逐镜局部返工台** 深度融合。

## 集成后的核心工程约束

1. **默认真人实拍画风（严禁默认 3D/CG）**：除非用户明确指定 3D/二次元/国漫风格，全片默认使用 **真实人类演员实拍电影质感**（Photorealistic live-action human actors, 35mm cinema lens, natural skin texture），严禁输出 3D 建模感、CG 塑料人或动漫卡通人物。
2. **默认 Google Flow `omni-1.2-flash` 原生带音频视频**：视频生成默认走 Google Flow `omni-1.2-flash` 直接输出带原生人声与环境音的同步视频（默认不调用 MiniMax 视频与 MiniMax 音频）；单镜遇平台偶发审核误报时自动平滑切 Google Flow `veo-lite` 并用免费 Edge-TTS 兜底补声。
3. **硬时长上限 ≤ 40 秒**：默认 5 段紧凑高质感广告/概念片分镜，总时长自动通过 `enforce_40s_duration_budget` 压实在 40 秒以内。
4. **五道前置锁 + I 画风锁**：支持素材来源、画幅、段缝衔接、真人电影商业画风锁与节奏档位交互确认；交付层严格遵守零导演人名转译原则。
5. **双轨交付**：同时产出 **可播放 ≤40 秒原生音画 MP4 成片**、**中文《交付说明与偏差报告》** 以及标准 **《七段式工业投喂稿》**。
