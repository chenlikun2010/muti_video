---
name: ecommerce-short-drama
mode: drama_story
title: 电商剧情微短剧（高一致多角色对白成片）
description: |
  将故事创意、多幕剧本或带货剧情与商品实拍图结合，产出人物不换脸、服装不突变、场景不串场、
  多角色声音反差鲜明、对白与画面严丝合缝、情绪匹配动态 BGM 的竖屏（9:16）或横屏成片。
  触发词包括："短剧"、"剧情"、"故事"、"霸总"、"婆婆"、"小姐姐"、"对话"、"不同声音"、"拍成连续剧"、"雨夜捡猫"。
triggers:
  - 短剧
  - 剧情
  - 故事
  - 霸总
  - 婆婆
  - 小姐姐
  - 对话
  - 不同声音
  - 连续剧
  - 雨夜捡猫
  - drama
  - dialogue
default_config:
  aspect_ratio: "9:16"
  resolution: "720p"
  render_strategy: "hybrid"
  tts_engine: "gemini_tts"
  bgm_mode: "mood_auto"
  require_casting_review: true
  require_frame_review: true
  target_shot_count: 8
---

# 电商剧情微短剧 Skill（人物一致性强化版）

本 Skill 面向“故事/剧情 + 多角色中文或英文对白 + 可选商品植入”的视频成片生产，针对传统短剧脚本容易出现的 **人物换脸、服装漂移、人数忽多忽少、音画不同步、角色声音雷同** 五大顽疾，强制执行以下 5 条不可妥协的工程铁律。

## 五大一致性工程铁律（必须严格执行）

1. **严禁纯文生人物镜头（Zero Pure Text-to-Video for Characters）**
   - 原版参考脚本中第 2、4 段采用纯文字生视频（无定妆参考图）是人物换脸的根本原因。
   - 本 Skill 强制规定：**任何包含人物出镜的镜头，必须先通过 Nano Banana 2.1（14 图融合）锁定首帧与尾帧，再交给 Omni Flash 1.2 生成动态视频**；绝不允许跳过定妆照纯文生人像。
2. **角色定妆照 + 固定场景定景照 + 商品实拍图「三重资产圣经」**
   - 拆解剧本后先建立 `characters`（每位出镜角色 1 张 3:4 定妆照）与 `locations`（每处反复出现的固定场景 1 张空镜定景照），详见 `references/consistency-guide.md`。
   - 前期未出现商品的冲突戏必须设 `include_product=false`，杜绝商品提前穿帮。
3. **精确编号绑定 + 自动人数交叉校验**
   - 传给生图模型的参考图必须按 `Image 1 / Image 2 / Image 3...` 逐一显式标注角色外貌、睡衣/服装面料与场景结构，并声明精确人数（`EXACT PEOPLE COUNT`）。
   - 解析剧本后必须运行确定性 `ConsistencyValidator` 交叉扫描台词与画面描述，自动补全 AI 导演漏填的出场角色与场景。
4. **尾帧强制锚定首帧（Tail-Frame First-Anchor Lock）**
   - 生成或重抽任意镜头的尾帧时，必须将该镜已确认的**首帧作为 `Image 1` 锚点**传入，禁止镜面翻转、禁止左右站位互换、禁止更换服装与家具布局，仅微调人物表情与手部动作。
5. **Audio-First 先配音定轨 + 绝对时间轴混音 + `check_mix.py` 交付质检门禁**
   - 每位角色必须分配互不重复的专属 `voice_id`（优先 `gemini-3.8-flash-lite-tts` 情绪演戏声线，支持免费 `Edge-TTS` 降级）。
   - 先合成每镜对白并用 `ffprobe` 测得精确秒数，再反向锁定对应镜头视频时长；最终总装遵循 `references/audio-mixing.md`（绝对时间轴 `adelay` + `dropout_transition=0` + `normalize=0` + EBU R128 响度规范），交付前必须通过 `scripts/check_mix.py` 自动质检（零重叠、零超界、音画时长差 `< 0.15s`）。

## 标准执行流程（供 Skill Agent 调度）

1. **意图与脚本解析**：读取用户故事、角色冲突与商品卖点，生成结构化节拍分镜（单镜最多 1 位主说角色）。
2. **一致性自检与自动修复**：调用 `ConsistencyValidator` 校验角色绑定完整性、声音差异化（严禁撞音色）、场景补齐与台词/时长匹配度。
3. **卡点 A（选角定妆与试听）**：生成角色定妆照、固定场景定景照与角色试听音频，支持微调重抽或上传真人照。
4. **Audio-First 配音 + 14 图融合锁首尾帧**：按精确编号打包参考图锁定全部首尾关键帧，尾帧自动锚定首帧。
5. **卡点 B（分镜审帧放行） → 混合视频渲染 → 三轨零漂移总装**：核心戏份走 Omni Flash 1.2，盖章/静景走 FFmpeg 省钱运镜，本地 FFmpeg 合成三轨音频与分色字幕。
6. **交付前自动化 QA 验收**：运行 `scripts/check_mix.py` 检查每句对白峰值音量、重叠、超界与音画时长差，写入 Agent 运行质检报告。

## 参考资料与配套脚本
- 人物与场景一致性规范：`references/consistency-guide.md`
- 音频同步与三轨混音规范：`references/audio-mixing.md`
- 实战案例与漂移根治对照：`references/worked-example.md`
- 独立混音脚本：`scripts/align_and_mux.py`
- 独立质检脚本：`scripts/check_mix.py`
