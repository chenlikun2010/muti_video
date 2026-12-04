---
name: ecommerce-product-showcase
mode: standard_ecom
title: 电商极速省钱卖点混剪（12秒爆款主图）
description: |
  针对单一商品快速生成 10~15 秒抖音 / TikTok 带货主图与信息流测款视频。
  采用「1 个 5 秒核心 AI 动态主镜 + 2 个高清关键帧 FFmpeg 静态运镜 + Edge-TTS 免费配音 + 安全区字幕」，
  单条成本压低至约 ¥1.8~¥3.0，适合铺货测款与大批量 SKU 日更。
triggers:
  - 主图
  - 卖点
  - 省钱
  - 带货
  - 测款
  - 保温杯
  - 展示视频
  - 混剪
  - showcase
default_config:
  aspect_ratio: "9:16"
  resolution: "720p"
  render_strategy: "hybrid"
  billing_tier: "batch"
  require_frame_review: true
  shot_count: 3
---

# 电商极速省钱卖点混剪 Skill

当用户只需要围绕商品卖点生成 10~15 秒快节奏带货视频（无多角色剧情冲突与双人对话）时，由 Skill Agent 自动选用本 Skill：

1. **14 图融合锁商品**：将用户上传的多角度商品实拍图喂给 Nano Banana 2.1，锁死外观、颜色与 Logo 文字。
2. **极速混剪降本**：仅核心第 2 镜调用 Omni Flash 1.2 生成 5 秒动态展示，第 1 镜开场钩子与第 3 镜小黄车收尾使用本地 FFmpeg Ken Burns 平滑运镜（¥0）。
3. **人工审帧防火墙**：默认先审 3~4 张 1K 关键帧，确认商品无变形后再放行生成视频。
4. **抖音 / TikTok 安全区字幕与配音**：自动避开右侧互动栏与底部文案区，零额外剪辑 API 成本。
