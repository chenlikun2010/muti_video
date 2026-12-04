---
name: smart-video-editing
mode: smart_edit
title: 素材智能剪辑与产品脚本包装（Claude Video Editing 规范）
description: |
  集成开源 yomislight/claude-video-editing 工业级视频剪辑规范与全流程：
  支持用户导入实拍产品视频 / 口播长短视频（及可选 SRT 字幕、产品图/品牌 Logo），结合产品描述自动完成
  声学包络能量谷切点检测、多模态镜头语义编目、重讲/废片剔除与气口压缩、生成结构化剪辑脚本与 EDL 剪辑单、
  100%/114% 推近轮换遮跳剪、HyperFrames 毛玻璃卖点卡与进度清单包装、EBU R128 -24dB 相对响度配乐混音、
  -14 LUFS 成片响度标准化、FFmpeg 自动化物理质检，并同步导出粗剪/精剪 MP4、剪映 FCPXML、Premiere XML 与剪辑单。
triggers:
  - 智能剪辑
  - 视频剪辑
  - 粗剪
  - 精剪
  - 剪辑脚本
  - 导入视频
  - 口播剪辑
  - 实拍剪辑
  - 去气口
  - 剪辑单
  - edl
  - claude-video-editing
  - video-edit-rules
default_config:
  aspect_ratio: "9:16"
  resolution: "1080p"
  audio_mode: "auto"
  visual_theme: "claude_cyber"
  target_duration_sec: 30
  bgm_mode: "mood_auto"
  enable_sfx: true
---

# 素材智能剪辑与产品脚本包装 Skill（Claude Video Editing 规范）

本 Skill 深度融合 [`yomislight/claude-video-editing`](https://github.com/yomislight/claude-video-editing) 的七角色协同流水线（剪辑师、听写员、动画师、资料员、音效师、质检员）与电商产品实拍素材创作需求，为用户提供「**导入原片 + 输入产品描述 → 生成剪辑脚本与 EDL → 一键智能精剪出片**」的完整能力。

## 一、核心剪辑铁律（源自 `video-edit-rules`）

1. **声学包络切点吸附与防切字（粗剪规范）**
   - 优先使用用户提供的 `.srt` 字幕；未提供时自动执行 10ms RMS 声学能量包络检测与多模态逐段识别。
   - **重讲去重**：同一句台词或同一产品动作录了多遍时，自动保留最后一遍最完整流畅的镜头，剔除晃动、黑场、失焦与口误 NG 段。
   - **气口与停顿压缩**：句内超过 `0.25s` 的冗长静音压缩至 `0.12s`，句间保留 `0.16~0.20s` 自然呼吸感；切点自动吸附至能量低谷并预留 `0.06s` 护字垫片，绝不切碎句尾字，拼轨处施加 `8ms` 采样级线性淡入淡出消除爆音。
2. **双音轨自适应模式**
   - **保留原片人声精剪（`keep_original`）**：适用于真人口播测评、创始人讲解、直播切片，原汁原味保留真声并去气口。
   - **AI 产品脚本配音对齐（`ai_voiceover`）**：适用于手机随手拍的无口播产品开箱/操作演示视频，结合产品卖点自动撰写高转化口播脚本，生成拟真 TTS 配音并按配音时长反向裁剪对齐最佳实拍镜头。
3. **视觉节奏与 HyperFrames 动效包装**
   - **冷开场（Cold Open）**：前 3~5 秒优先前置最具视觉冲击力的产品核心效果镜头，前 20 秒每 3~5 秒切换一次景别或弹出信息卡。
   - **遮跳剪景别轮换**：连续同机位剪切自动在 `100%` 标准景别与 `114%` 缓推近景别间交替，自然掩盖跳剪。
   - **说到什么就出什么**：仅在提到具体产品卖点、核心参数、使用步骤时弹出左右交替毛玻璃关键词卡（`kw` / `tiles`）或顶部步骤进度条，绝不堆砌遮挡主体与人脸的无意义文字。
   - **品牌标识固定位**：若上传了品牌 Logo 或产品角标，全片固定同一安全区坐标，不遮挡字幕与核心主体。
4. **声音与混音工程规范**
   - 严禁滑稽/古怪配乐；使用 FFmpeg `ebur128` 实测人声与 BGM 响度，动态将 BGM 锁定在人声下方 **-24 dB**（宁可轻，绝不抢人声）。
   - 仅在卖点卡片弹出与章节切换处点缀克制的动作音效（`ping` / `whoosh` / `click`），同一时刻不叠两个音效。
   - 成片统一执行 EBU R128 响度标准化（`-14 LUFS`，真峰值 `≤ -1.5 dBFS`）。
5. **渲染后全项质检与工程交付**
   - 自动运行 `ffprobe` 流校验、`blackdetect` 黑屏检测、`freezedetect` 定格检测、`silencedetect` 异常长静音检测与缩略图总览接触表生成。
   - 每次剪辑同步交付：**精剪成片 MP4**、**纯粗剪对比 MP4**、**剪映/FCPX `.fcpxml`**、**Premiere `.xml`**、**`剪辑单.md`** 与 **`标题及章节详情.txt`**（章节从 `0:00` 起逐行排列）。
