# Grok Bot 通过 Google A2A 协议接入 AI 视频创作工厂指南

本文档面向 **Grok Bot** 及所有兼容 **Google A2A（Agent-to-Agent v0.3）** 协议的外部机器人/编排平台，说明如何将本系统部署至公网并一键调用五大视频创作工作台：

1. **`slideshow_video`** —— 图文视频工坊（零 AI 视频费、30~60s 锁品轮播种草）
2. **`single_product_ugc`** —— 单品视频创作工作台（女主播手持口播 A-Roll+B-Roll / 纯锁品实拍，默认 Flow `omni-1.2-flash` 原生中文人声 0ms 对口型，支持参考视频与自定义主播照）
3. **`product_short_drama`** —— 产品剧情短剧创作台（锁脸多角色/固定场景多幕带货短剧）
4. **`ai_video_skill_agent`** —— AI 视频 Skill 对话 Agent（自动路由 `short-drama-video` / `manju-laoli-skill` 漫剧老李 / `ecommerce-short-drama` / `ecommerce-product-showcase` / `smart-video-editing`）
5. **`smart_video_editing`** —— 素材智能剪辑工坊（导入 1~多段实拍/口播视频 + 产品描述 -> 声学能量谷切点检测 + EDL 脚本生成 + 100%/114% 遮跳剪与毛玻璃卖点卡包装 + 精剪 MP4 / 粗剪 MP4 / 剪映 FCPXML / Premiere XML / 剪辑单全套交付）
6. **`task_review_control`** —— 审片放行、单镜重绘、自然语言修订剪辑单、零成本重新合成与取消控制

> **默认行为**：A2A 接入默认开启 **`auto_approve=true`（全自动直出成片）**，无需人工点审片墙即可一键交付最终 MP4 公网链接与 FFmpeg 质检报告；如某条任务希望人工把关，传入 `"auto_approve": false` 即可在审帧阶段进入 `input-required` 状态。

---

## 一、公网部署配置（`.env`）

将本系统部署到公网（建议使用 Nginx / Caddy / Cloudflare Tunnel 反向代理，HTTPS 域名例如 `https://video.yourdomain.com`）时，在根目录 `.env` 中增加以下配置：

```env
# 启用 A2A 协议（默认 true）
A2A_ENABLED=true

# 公网可访问的后端基地址（Agent Card、成片 MP4 URL、抽帧质检图 URL 均基于此拼接）
A2A_PUBLIC_BASE_URL=https://video.yourdomain.com

# 公网可访问的前端详情页基地址（交付摘要中的 web_detail_url 指向此处）
A2A_WEB_BASE_URL=https://video.yourdomain.com

# Bearer 鉴权密钥（支持多调用方，格式：调用方名称:密钥，逗号分隔）
# 生产公网部署务必填写强随机密钥！
A2A_API_KEYS=grok-bot:sk-grok-replace-with-strong-secret

# 默认全自动直出成片（不卡审片防火墙）
A2A_DEFAULT_AUTO_APPROVE=true

# 生产环境保持 false，禁止拉取内网/本机 IP 素材防 SSRF
A2A_ALLOW_PRIVATE_URLS=false

# 单调用方每小时任务数上限，防止外部 Bot 异常循环刷爆积分
A2A_MAX_TASKS_PER_HOUR=30
```

### Nginx 反向代理参考（前后端同域）

```nginx
server {
    listen 443 ssl http2;
    server_name video.yourdomain.com;

    # A2A 发现页、JSON-RPC/SSE 主入口与媒体静态文件直通 FastAPI (:8000)
    location ~ ^/(\.well-known/|a2a|api/|media/|health) {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Forwarded-Host $host;
        proxy_buffering off;          # 确保 message/stream SSE 实时推送不缓冲
        proxy_read_timeout 600s;
    }

    # 前端工作台与任务详情页指向 Next.js (:3000)
    location / {
        proxy_pass http://127.0.0.1:3000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

---

## 二、标准端点清单

| 方法与路径 | 是否需鉴权 | 说明 |
| :--- | :--- | :--- |
| `GET /.well-known/agent-card.json` | 否 | Google A2A v0.3 标准 Agent Card（自动发现 6 大 Skill 与传输能力） |
| `GET /.well-known/agent.json` | 否 | 兼容旧版 A2A v0.2 发现路径 |
| `GET /api/a2a/tools-schema` | 否 | 导出 xAI Grok / OpenAI Function Calling 工具定义 JSON |
| `POST /a2a` | 是 (`Bearer`) | JSON-RPC 2.0 主入口：`message/send`、`message/stream`、`tasks/get`、`tasks/cancel`、`tasks/pushNotificationConfig/set`、`tasks/pushNotificationConfig/get` |
| `GET /api/a2a/tasks` | 是 (`Bearer`) | 查询近期 A2A 任务列表 |

---

## 三、五大工作台 JSON-RPC 调用示例

以下所有请求均发送到 `POST https://video.yourdomain.com/a2a`，请求头携带：

```http
Content-Type: application/json
Authorization: Bearer sk-grok-replace-with-strong-secret
```

### 1. 单品视频创作工作台（女主播手持产品口播带货 · 默认原生人声）

支持同时传商品实拍图、实拍使用参考视频和可选自定义女主播照，并可登记 `pushNotificationConfig` 在成片完成后主动回调 Grok Bot：

```json
{
  "jsonrpc": "2.0",
  "id": "req-single-001",
  "method": "message/send",
  "params": {
    "configuration": {
      "pushNotificationConfig": {
        "url": "https://grok-bot.yourdomain.com/hooks/video-done",
        "token": "grok-webhook-verify-token"
      }
    },
    "message": {
      "role": "user",
      "messageId": "msg-001",
      "parts": [
        {
          "kind": "text",
          "text": "给这款打磨一体电动指甲刀生成一条 15 秒温柔居家小姐姐手持口播带货视频，重点突出防飞溅与老人小孩安全好用"
        },
        {
          "kind": "data",
          "data": {
            "skill_id": "single_product_ugc",
            "product_name": "打磨一体电动指甲刀",
            "presentation_mode": "female_host_ugc",
            "host_preset_id": "gentle_daily",
            "audio_sync_mode": "native_audio",
            "auto_approve": true
          }
        },
        {
          "kind": "file",
          "file": {
            "name": "main.jpg",
            "mimeType": "image/jpeg",
            "uri": "https://cdn.yourdomain.com/products/nail-clipper-main.jpg"
          },
          "metadata": { "role": "main" }
        },
        {
          "kind": "file",
          "file": {
            "name": "usage_demo.mp4",
            "mimeType": "video/mp4",
            "uri": "https://cdn.yourdomain.com/products/nail-clipper-usage.mp4"
          },
          "metadata": { "role": "ref_video" }
        }
      ]
    }
  }
}
```

> 如需切换为「后续统一配音 + 曲库 BGM 合成」，只需将 `audio_sync_mode` 改为 `"tts_voiceover"`。

### 2. 图文视频工坊（零 AI 视频费 · 快速出片）

```json
{
  "jsonrpc": "2.0",
  "id": "req-slide-001",
  "method": "message/send",
  "params": {
    "message": {
      "role": "user",
      "parts": [
        { "kind": "text", "text": "做一条 4 张卡片的极简奶油风图文种草视频，开启女声配音" },
        {
          "kind": "data",
          "data": {
            "skill_id": "slideshow_video",
            "product_name": "便携香薰加湿器",
            "slide_count": 4,
            "visual_style": "cream_minimal",
            "enable_tts": true,
            "auto_approve": true,
            "product_image_urls": [
              "https://cdn.yourdomain.com/products/humidifier-1.jpg",
              "https://cdn.yourdomain.com/products/humidifier-2.jpg"
            ]
          }
        }
      ]
    }
  }
}
```

### 3. 产品剧情短剧创作台（锁脸多角色带货短剧）

```json
{
  "jsonrpc": "2.0",
  "id": "req-drama-001",
  "method": "message/send",
  "params": {
    "message": {
      "role": "user",
      "parts": [
        { "kind": "text", "text": "深夜剪指甲乱飞引发夫妻爆笑吐槽，随后拿出电动指甲刀瞬间安静反转种草" },
        {
          "kind": "data",
          "data": {
            "skill_id": "product_short_drama",
            "product_name": "打磨一体电动指甲刀",
            "target_shot_count": 4,
            "auto_approve": true,
            "product_image_urls": [
              "https://cdn.yourdomain.com/products/nail-clipper-main.jpg"
            ]
          }
        }
      ]
    }
  }
}
```

### 4. AI 视频 Skill 对话 Agent（支持纯故事无商品图）

```json
{
  "jsonrpc": "2.0",
  "id": "req-skill-001",
  "method": "message/send",
  "params": {
    "message": {
      "role": "user",
      "parts": [
        { "kind": "text", "text": "拍一条 35 秒的古风玄幻短剧《剑冢觉醒》，雨夜古剑冢废脉少年觉醒剑魂反转" },
        {
          "kind": "data",
          "data": {
            "skill_id": "ai_video_skill_agent",
            "skill_name": "manju-laoli-skill",
            "auto_approve": true
          }
        }
      ]
    }
  }
}
```

### 5. 素材智能剪辑工坊（导入实拍/口播视频 + 产品描述 -> 智能剪辑与工程交付）

支持通过 `data.source_video_urls` 或标准 `FilePart` 传入 1~多段原视频，并可选附带 `.srt` 字幕、品牌透明底 PNG Logo 与产品图：

```json
{
  "jsonrpc": "2.0",
  "id": "req-smart-edit-001",
  "method": "message/send",
  "params": {
    "configuration": {
      "pushNotificationConfig": {
        "url": "https://grok-bot.yourdomain.com/hooks/video-done",
        "token": "grok-webhook-verify-token"
      }
    },
    "message": {
      "role": "user",
      "parts": [
        {
          "kind": "text",
          "text": "请把这段电动指甲刀实拍素材智能剪辑成 30 秒高转化抖音带货精剪片，突出一键修剪打磨一体、防飞溅储屑与低噪不伤肉"
        },
        {
          "kind": "data",
          "data": {
            "skill_id": "smart_video_editing",
            "product_name": "打磨一体电动指甲刀",
            "brand_name": "极简护甲",
            "audio_mode": "auto",
            "visual_theme": "douyin_punchy",
            "target_duration_sec": 30,
            "auto_approve": true,
            "source_video_urls": [
              "https://cdn.yourdomain.com/raw/nail-clipper-raw-1.mp4"
            ],
            "logo_url": "https://cdn.yourdomain.com/brand/logo.png"
          }
        }
      ]
    }
  }
}
```

> **多轮剪辑修订**：若传入 `"auto_approve": false`，系统在完成声学切点分析与 EDL 脚本生成后进入 `input-required` 状态并返回 `review_preview`（完整 `edl_segments` 与章节清单）；Grok Bot 可向同一 `taskId` 发送自然语言修订意见（如 `"删掉第2段，把第1段卖点改成超静音不伤肉"`），确认无误后回复 `"确认放行"` 即可一键渲染精剪 MP4、粗剪 MP4、剪映 FCPXML、Premiere XML 与剪辑单。

### 6. 查询进度与获取成片链接（`tasks/get`）

```json
{
  "jsonrpc": "2.0",
  "id": "req-get-001",
  "method": "tasks/get",
  "params": { "id": "a2a-xxxxxxxxxxxxxxxx" }
}
```

成片完成（`status.state == "completed"`）后，`result.artifacts` 中包含：
- `name == "final_video"`：`parts[0].file.uri` 即公网可直接播放/下载的 MP4 链接；
- `name == "qc_contact_sheet"`：`parts[0].file.uri` 即 FFmpeg 抽帧总览质检图；
- `name == "smart_edit_deliverables"`（仅素材智能剪辑工坊）：包含粗剪 MP4、剪映 `.fcpxml`、Premiere `.xml`、剪辑单 `.md` 与章节发布文案 `.txt` 公网下载链接；
- `name == "delivery_summary"`：包含 `output_video_url`、`duration_sec`、`actual_cost_usd`、`qc_passed`、`integrated_lufs` 与 `web_detail_url`。

---

## 四、Grok Bot 最小 Python 接入示例

```python
import time
import httpx

A2A_BASE = "https://video.yourdomain.com"
API_KEY = "sk-grok-replace-with-strong-secret"
HEADERS = {"Authorization": f"Bearer {API_KEY}"}

# 1. 自动发现 Agent Card
card = httpx.get(f"{A2A_BASE}/.well-known/agent-card.json", timeout=15).json()
print("Connected Agent:", card["name"], "Skills:", [s["id"] for s in card["skills"]])

# 2. 全自动提交单品女主播口播视频任务
resp = httpx.post(
    f"{A2A_BASE}/a2a",
    headers=HEADERS,
    json={
        "jsonrpc": "2.0",
        "id": "1",
        "method": "message/send",
        "params": {
            "message": {
                "role": "user",
                "parts": [
                    {"kind": "text", "text": "生成 15 秒女主播手持口播带货视频"},
                    {
                        "kind": "data",
                        "data": {
                            "skill_id": "single_product_ugc",
                            "product_name": "电动指甲刀",
                            "auto_approve": True,
                            "product_image_urls": ["https://cdn.yourdomain.com/main.jpg"],
                        },
                    },
                ],
            }
        },
    },
    timeout=60,
).json()
task_id = resp["result"]["id"]

# 3. 轮询直到 completed（生产更推荐使用 pushNotificationConfig Webhook 回调免轮询）
while True:
    st = httpx.post(
        f"{A2A_BASE}/a2a",
        headers=HEADERS,
        json={"jsonrpc": "2.0", "id": "2", "method": "tasks/get", "params": {"id": task_id}},
        timeout=30,
    ).json()["result"]
    state = st["status"]["state"]
    print("State:", state, st["status"]["message"]["parts"][0]["text"])
    if state in ("completed", "failed", "canceled"):
        break
    time.sleep(10)
```
