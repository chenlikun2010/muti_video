---
name: short-drama-video
title: AI 真人剧情短剧 / 连续剧（Flow Omni 原生音画 · 对话交互式 Skill）
mode: short_drama_skill
description: |
  基于对话与结构化选择确认，将任意故事创意（如《雨夜捡猫》）产出为真实真人演员出演（拒绝 3D/CG 卡通感）、
  人物跨段绝不换脸、服装/场景高度统一、默认使用 Google Flow omni-1.2-flash 原生带音频 0ms 对口型直出
  （默认不使用 MiniMax 音频）、附带完整《交付说明与偏差报告》的竖屏/横屏 AI 真人短剧成片。绝不强插电商商品广告或带货旁白。
triggers:
  - 雨夜捡猫
  - 流浪猫
  - 婆婆
  - 小姐姐
  - 连续剧
  - 故事做成视频
  - AI短片
  - 老人和年轻人
  - 不同声音
  - 短剧
  - 剧情
  - 对话
default_config:
  aspect_ratio: "9:16"
  resolution: "720p"
  segment_count: 5
  segment_duration_sec: 6
  video_provider: "gflow_first"
  audio_sync_mode: "native_audio"
  tts_engine: "edge_tts"
  visual_style: "photorealistic_live_action"
---

# AI 真人剧情短剧 / 连续剧（对话交互式 Skill · Flow Omni 原生音画）

本 Skill 严格遵循「真人实拍电影质感 + 角色/场景锁定 + Google Flow `omni-1.2-flash` 原生带音频视频直出 + 零漂移合成 + 偏差报告交付」的对话式制片流程：

1. **默认真人实拍（严禁默认 3D/CG）**：角色定妆照、场景空镜与每段锁定首帧默认采用 **真实人类演员实拍摄影质感（Photorealistic live-action human actors）**，除非用户主动要求动漫/3D 风格。
2. **默认 Google Flow `omni-1.2-flash` 原生音频（默认不用 MiniMax 音频）**：视频默认通过 Google Flow `omni-1.2-flash` 原生输出清晰中文对白与 0ms 对口型；试听与单镜降级兜底默认使用免费 Edge-TTS，不默认调用 MiniMax 音频。
3. **生图优先 CLIProxy `gemini-3.1-flash-image`（兜底 Google Flow `nano2.1`）**：定妆照、固定空场景与每段锁定首帧全量锚定，彻底杜绝跨段换脸、变装、串场。
4. **全流程逐镜可局部返工**：成片后支持任意定妆/场景/首帧重画替换、单镜动作/口型返工与时间微调。
