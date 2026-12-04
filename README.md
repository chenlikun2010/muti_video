# 电商 AI 视频批量制作系统（抖音 · TikTok 极速低成本版）

基于 **Google GenAI 双模型原生串联流水线（Nano Banana 2.1 首尾关键帧锁定 × Omni Flash 1.2 动态音画同出）+ 本地 FFmpeg 零成本混剪总装**，专为个人开发者与电商团队打造。

详细设计文档见：[系统设计需求说明书.md](docs/系统设计需求说明书.md)

---

## 核心特性
- **商品一致性锁死**：支持单商品上传最多 **14 张参考图**（主图/多角度/Logo特写/材质/模特/场景），由 `gemini-nano-banana-2.1` 锁定首尾关键帧，彻底杜绝商品变形与 Logo 乱码。
- **极致降本组合拳**：
  - 默认 **极速省钱混剪档**（核心 5 秒 AI 动态主镜 + 静态高精度关键帧本地 FFmpeg Ken Burns 平滑运镜），单条 12 秒成片成本压低至约 **¥1.8 ~ ¥3.0**。
  - 内置 **人工审帧防火墙**：先花几毛钱锁定首尾帧，人工核对无误后再放行生成视频，支持单帧微调重抽或本地实拍图 0 成本替换。
  - **Batch 半价异步通道（50% OFF）** + **批次预算熔断上限** + **断点续传防重复扣费**。
- **抖音 / TikTok 深度适配**：默认 `9:16` 竖屏，内置中文（抖音）与英文（TikTok）爆款模板、免费 `Edge-TTS` 配音及防遮挡安全区花字字幕。
- **零固定中间件成本**：直接使用**你自己的 MySQL 8.0+ 连接**兼作业务库与持久化任务队列（`FOR UPDATE SKIP LOCKED`），无需 Redis / RabbitMQ。
- **Day 1 → Day 2 平滑演进**：默认使用 Google AI Studio API Key，未来起量时只需改 `.env` 中 `GEMINI_ENTERPRISE=true` 即可切换 Vertex AI + GCS `gs://` 内网零拷贝。

---

## 快速启动指南（本地电脑）

### 1. 配置环境变量（MySQL 与 Gemini API Key）
```bash
cp .env.example .env
```
编辑 `.env`，填入你自己的 MySQL 连接信息和 Google AI Studio API Key：
```env
MYSQL_HOST=127.0.0.1
MYSQL_PORT=3306
MYSQL_USER=root
MYSQL_PASSWORD=没密码
MYSQL_DATABASE=ai_video_factory

GEMINI_API_KEY=你的_Google_AI_Studio_Key
# 如果想先零费用体验完整流程（不调用付费 API），可临时设为 true：
MOCK_AI_MODE=false
```
> 提示：请先在你的 MySQL 中创建好对应数据库：`CREATE DATABASE IF NOT EXISTS ai_video_factory CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;`（表 `aiv_*` 将在后端首次启动时自动创建）。

### 2. 启动 Python FastAPI 后端（端口 8000）
```bash
cd backend
uv venv && source .venv/bin/activate
uv pip install -e ".[dev]"
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```
后端启动后，接口文档位于 `http://127.0.0.1:8000/docs`。

### 3. 启动 Next.js 前端工作台（端口 3000）
```bash
cd frontend
npm install
npm run dev
```
浏览器打开 `http://localhost:3000` 即可开始批量生产商品短视频！
