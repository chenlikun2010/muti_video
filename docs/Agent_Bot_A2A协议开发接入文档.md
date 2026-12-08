# AI 视频创作工厂 · Agent / Bot A2A（v0.3）开发接入文档

本文档面向 **公司内部 Agent / Bot 开发同事**（飞书/企微/钉钉 Bot、Grok Bot、Coze、Dify、LangGraph、自研 Agent 等），提供通过标准 **Google A2A（Agent-to-Agent v0.3）协议** 接入 AI 视频生成与智能剪辑服务的完整接口规范、状态机、Webhook 回调协议及 Python / TypeScript 接入代码。

---

## 一、服务地址与鉴权

### 1.1 生产环境端点

| 用途 | 方法与完整 URL | 鉴权 | 说明 |
|---|---|---|---|
| **Agent Card 自动发现（v0.3）** | `GET https://video.fckvip.cn/.well-known/agent-card.json` | 无需 | 返回协议版本、能力声明与 6 大 Skill 清单 |
| **Agent Card 兼容路径（v0.2）** | `GET https://video.fckvip.cn/.well-known/agent.json` | 无需 | 兼容旧版 A2A 客户端发现 |
| **Function Calling Schema** | `GET https://video.fckvip.cn/api/a2a/tools-schema` | 无需 | 直接导出 OpenAI / Grok 兼容的 `tools` JSON 定义 |
| **A2A JSON-RPC 2.0 主入口** | `POST https://video.fckvip.cn/a2a` | **必填** | 支持 `message/send`、`message/stream`、`tasks/get`、`tasks/cancel`、`tasks/pushNotificationConfig/set\|get` |
| **任务观测列表** | `GET https://video.fckvip.cn/api/a2a/tasks?limit=30` | **必填** | 查看近期通过 A2A 创建的任务列表与状态 |

### 1.2 鉴权方式（二选一）

所有 `POST /a2a` 与 `GET /api/a2a/tasks` 请求必须在 HTTP Header 中携带管理员分配的 `A2A_API_KEY`：

```http
Authorization: Bearer <你的_A2A_API_KEY>
```

或：

```http
X-API-Key: <你的_A2A_API_KEY>
```

- 未携带或密钥错误：返回 HTTP `401`。
- 限流保护：默认每个调用方每小时最多创建 `30` 条视频任务（超限返回错误码 `-32000`）。

> **底层算力说明**：Bot 只需对接公网域名 `https://video.fckvip.cn`，云端会自动经由 WSS 通道调度在线的 Mac mini 算力节点执行视频生成与渲染，Bot 端无需关心内网拓扑或代理配置。

---

## 二、Bot 接入推荐架构（3 种拿结果方式）

视频生成属于**长耗时异步任务**（图文视频约 30~60 秒；AI 真人带货/短剧视频约 2~6 分钟），Bot 端可按自身架构选择以下任意一种方式获取结果：

| 模式 | 适用场景 | 推荐度 | 说明 |
|---|---|---|---|
| **1. Webhook 主动回调** | 飞书/企微/钉钉 Bot、服务端 Agent | ★★★★★ **生产首选** | `message/send` 时传入 `pushNotificationConfig`，任务到达终态（`completed`/`failed`/`canceled`）或卡点（`input-required`）时云端主动 `POST` 推送完整结果，零轮询开销 |
| **2. SSE 流式推送** | 需要实时展示进度条的对话界面 | ★★★★☆ | 调用 `method: "message/stream"`，服务端通过 `text/event-stream` 实时推送 `status-update` 事件（单连接最长 180s，可通过 `stream_max_sec` 调至最高 600s） |
| **3. 定时轮询** | 脚本、无公网回调地址的本地 Bot | ★★★☆☆ | `message/send` 拿回 `result.id` 后，每 `8~15` 秒调用一次 `tasks/get` |

---

## 三、支持的 6 大能力（`skill_id`）与参数速查

### 3.1 能力清单

| `skill_id` | 中文名称 | 典型场景 | 预计耗时 | 是否需要商品图 |
|---|---|---|---|---|
| `slideshow_video` | 图文视频工坊 | 多图轮播 + 动效运镜 + AI 配音字幕（零视频模型费） | 30~60 秒 | **是** |
| `single_product_ugc` | 单品视频创作工作台 | 女主播手持产品口播带货（默认原生人声 0ms 对口型，支持多语种） | 2~5 分钟 | **是** |
| `product_short_drama` | 产品剧情短剧创作台 | 多角色锁脸 + 固定场景 + 商品自然植入短剧 | 3~6 分钟 | **是** |
| `ai_video_skill_agent` | AI 视频 Skill 对话 Agent | 自然语言一句话驱动全自动制片（短剧/品牌广告/漫剧） | 3~6 分钟 | 可选（纯故事无需图） |
| `smart_video_editing` | 素材智能剪辑工坊 | 导入实拍/口播视频自动去废片、声学切点、遮跳剪包装，导出 MP4 + 剪映 FCPXML / Premiere XML | 1~3 分钟 | 需传原视频 |
| `task_review_control` | 审片放行 / 重绘 / 重装 | 当 `auto_approve=false` 停在 `input-required` 时远程放行或重绘 | 即时 | 否（传 `taskId`） |

### 3.2 通用 `DataPart` 参数说明

在 `params.message.parts` 中通过 `{"kind": "data", "data": { ... }}` 传递结构化参数（同时兼容 A2A v0.2 的 `"type": "data"`）：

| 字段 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `skill_id` | `string` | 自动推断 | 建议**显式指定**上述 6 个 `skill_id` 之一 |
| `product_name` | `string` | - | 商品名称（电商类工作台必填） |
| `product_description` | `string` | - | 商品核心卖点与描述 |
| `platform` | `string` | `"douyin"` | 目标平台：`douyin` / `tiktok` / `xiaohongshu` / `wechat_channels` |
| `language` | `string` | `"zh"` | 口播/字幕语种：`zh` / `en` / `ja` / `ko` / `es` / `fr` / `de` / `th` / `vi` / `id` |
| `aspect_ratio` | `string` | `"9:16"` | 画幅比例：`9:16`（竖屏）/ `16:9`（横屏）/ `1:1` |
| `auto_approve` | `boolean` | `true` | **`true`**：全自动直出成片（Bot 推荐）；**`false`**：在审帧/剪辑单阶段暂停并返回 `input-required` |
| `product_image_urls` | `string[]` | `[]` | 商品图公网 HTTP/HTTPS URL 列表（单张 ≤ 15MB） |
| `webhook_url` | `string` | - | 快捷回调地址（等价于 `configuration.pushNotificationConfig.url`） |
| `webhook_token` | `string` | - | 快捷回调验签 Token（等价于 `configuration.pushNotificationConfig.token`） |

#### 单品带货（`single_product_ugc`）专属常用参数

| 字段 | 类型 | 可选值 / 默认值 | 说明 |
|---|---|---|---|
| `presentation_mode` | `string` | `"female_host_ugc"`（默认） / `"product_showcase"` | `female_host_ugc`=女主播手持口播；`product_showcase`=纯手部锁品实拍 |
| `host_preset_id` | `string` | `"crisp_influencer"`（默认） / `"gentle_daily"` / `"chic_office"` / `"warm_mom"` | 内置女主播人设风格 |
| `audio_sync_mode` | `string` | `"native_audio"`（默认） / `"tts_voiceover"` | `native_audio`=Flow 原生人声 0ms 对口型；`tts_voiceover`=后续统一配音 + BGM |
| `host_portrait_url` | `string` | 可选 | 自定义女主播/模特照片公网 URL |

#### 素材传入的两种方式（二选一或混用）

1. **公网 URL（推荐）**：在 `data.product_image_urls` / `data.source_video_urls` 中传公网 `https://` 地址。
   - 安全限制：生产环境禁止拉取内网/本机 IP（如 `127.0.0.1`、`10.x`、`192.168.x`），否则返回 `-32602`；单图上限 `15MB`，单视频上限 `100MB`。
2. **A2A `FilePart` 内联 Base64（无需图床）**：在 `parts` 中增加：
   ```json
   {
     "kind": "file",
     "file": {
       "name": "product.jpg",
       "mimeType": "image/jpeg",
       "bytes": "<Base64编码字符串>"
     },
     "metadata": { "role": "main" }
   }
   ```
   `metadata.role` 可选值：`main`（商品主图）、`ref_video`（参考使用视频）、`host_portrait`（自定义主播照）、`source_video`（智能剪辑原视频）、`logo`（品牌透明底 Logo）。

---

## 四、核心接口协议与请求/响应示例

### 4.1 提交视频任务（`message/send`）

#### 请求示例（单品女主播口播带货 + Webhook 回调）

```json
POST https://video.fckvip.cn/a2a
Authorization: Bearer <你的_A2A_API_KEY>
Content-Type: application/json

{
  "jsonrpc": "2.0",
  "id": "bot-req-001",
  "method": "message/send",
  "params": {
    "configuration": {
      "pushNotificationConfig": {
        "url": "https://your-bot.company.com/webhooks/video-factory",
        "token": "your-webhook-verify-secret"
      }
    },
    "message": {
      "role": "user",
      "messageId": "msg-20261208-001",
      "parts": [
        {
          "kind": "text",
          "text": "帮我制作一条 15 秒美区 TikTok 英文单品带货视频，突出 660ml 便携搅拌杯 30 秒碎冰和一键自清洁"
        },
        {
          "kind": "data",
          "data": {
            "skill_id": "single_product_ugc",
            "product_name": "660ml Portable Blender Cup",
            "product_description": "USB-C rechargeable 6-blade portable blender cup, crushes ice in 30 seconds, one-click self-cleaning.",
            "platform": "tiktok",
            "language": "en",
            "aspect_ratio": "9:16",
            "presentation_mode": "female_host_ugc",
            "audio_sync_mode": "native_audio",
            "auto_approve": true,
            "product_image_urls": [
              "https://cdn.company.com/products/blender-main.jpg"
            ]
          }
        }
      ]
    }
  }
}
```

#### 同步响应示例

```json
{
  "jsonrpc": "2.0",
  "id": "bot-req-001",
  "result": {
    "id": "a2a-8f3c2a1b9d4e5f60",
    "contextId": "ctx-7a1b2c3d4e5f",
    "kind": "task",
    "status": {
      "state": "submitted",
      "timestamp": "2026-12-08T04:10:00Z",
      "message": {
        "role": "agent",
        "parts": [
          { "kind": "text", "text": "任务已提交，正在排队生成剧本与关键帧..." }
        ]
      }
    },
    "artifacts": []
  }
}
```

> 请持久化保存 `result.id`（即 `a2a_task_id`），用于后续查询、取消、Webhook 关联或审片放行。

---

### 4.2 查询进度与获取成片（`tasks/get`）

#### 请求示例

```json
POST https://video.fckvip.cn/a2a
Authorization: Bearer <你的_A2A_API_KEY>
Content-Type: application/json

{
  "jsonrpc": "2.0",
  "id": "bot-req-002",
  "method": "tasks/get",
  "params": {
    "id": "a2a-8f3c2a1b9d4e5f60"
  }
}
```

#### 完成态（`completed`）响应结构与成片提取方式

当 `result.status.state == "completed"` 时，从 `result.artifacts` 中读取交付物（**所有文件均为公网可直接访问/下载的绝对 URL，不返回 Base64**）：

```json
{
  "jsonrpc": "2.0",
  "id": "bot-req-002",
  "result": {
    "id": "a2a-8f3c2a1b9d4e5f60",
    "contextId": "ctx-7a1b2c3d4e5f",
    "kind": "task",
    "status": {
      "state": "completed",
      "timestamp": "2026-12-08T04:13:20Z",
      "message": {
        "role": "agent",
        "parts": [
          { "kind": "text", "text": "视频已生成并通过质检，可直接下载播放。" }
        ]
      }
    },
    "artifacts": [
      {
        "name": "final_video",
        "parts": [
          {
            "kind": "file",
            "file": {
              "name": "final.mp4",
              "mimeType": "video/mp4",
              "uri": "https://video.fckvip.cn/media/outputs/xxx/final.mp4"
            }
          }
        ]
      },
      {
        "name": "qc_contact_sheet",
        "parts": [
          {
            "kind": "file",
            "file": {
              "name": "qc_sheet.jpg",
              "mimeType": "image/jpeg",
              "uri": "https://video.fckvip.cn/media/outputs/xxx/qc_sheet.jpg"
            }
          }
        ]
      },
      {
        "name": "delivery_summary",
        "parts": [
          {
            "kind": "data",
            "data": {
              "output_video_url": "https://video.fckvip.cn/media/outputs/xxx/final.mp4",
              "duration_sec": 15.2,
              "qc_passed": true,
              "web_detail_url": "https://video.fckvip.cn/tasks/123"
            }
          }
        ]
      }
    ]
  }
}
```

> **Bot 解析建议**：优先读取 `artifacts` 中 `name == "final_video"` 的 `parts[0].file.uri`（或 `name == "delivery_summary"` 中的 `parts[0].data.output_video_url`），即可拿到成片 MP4 的公网直链，直接发送给用户或回传至 IM 平台。

---

### 4.3 Webhook 回调协议（服务端主动推送）

当任务注册了 `pushNotificationConfig`（可在 `message/send` 时传入，也可事后通过 `tasks/pushNotificationConfig/set` 补充），在状态流转到以下 4 个关键状态时，云端会自动 `POST` 推送到你的回调 URL：

- **触发状态**：`input-required`、`completed`、`failed`、`canceled`（同一状态去重，不重复推送）。
- **超时时间**：默认 12 秒，请你的 Webhook 接口收到后立即返回 HTTP `200`，耗时业务异步处理。
- **回调请求头**：
  ```http
  Content-Type: application/json
  X-A2A-Notification-Token: <你注册时提供的 token>
  Authorization: Bearer <你注册时提供的 token>
  ```
- **回调请求体**：与 `tasks/get` 返回的 `result` 对象**完全一致**（包含 `id`、`contextId`、`status`、`artifacts`）。

---

### 4.4 其他常用控制方法

- **取消任务（`tasks/cancel`）**：
  ```json
  { "jsonrpc": "2.0", "id": "c-1", "method": "tasks/cancel", "params": { "id": "a2a-8f3c2a1b9d4e5f60" } }
  ```
- **事后绑定/修改 Webhook（`tasks/pushNotificationConfig/set`）**：
  ```json
  {
    "jsonrpc": "2.0",
    "id": "w-1",
    "method": "tasks/pushNotificationConfig/set",
    "params": {
      "id": "a2a-8f3c2a1b9d4e5f60",
      "pushNotificationConfig": {
        "url": "https://your-bot.company.com/webhooks/video-factory",
        "token": "your-webhook-verify-secret"
      }
    }
  }
  ```
- **审片放行（仅当 `auto_approve=false` 且状态为 `input-required` 时使用）**：
  ```json
  {
    "jsonrpc": "2.0",
    "id": "r-1",
    "method": "message/send",
    "params": {
      "id": "a2a-8f3c2a1b9d4e5f60",
      "message": {
        "role": "user",
        "parts": [
          { "kind": "text", "text": "确认放行" },
          { "kind": "data", "data": { "skill_id": "task_review_control", "action": "approve" } }
        ]
      }
    }
  }
  ```

---

## 五、状态机与错误码速查

### 5.1 A2A 任务状态（`status.state`）

| 状态值 | 含义 | Bot 处理建议 |
|---|---|---|
| `submitted` | 已接收排队 | 继续等待回调或轮询 |
| `working` | 正在生成剧本 / 关键帧 / 视频 / 合成 | 可将 `status.message.parts[0].text` 透传给用户作为进度提示 |
| `input-required` | 暂停等待确认（仅 `auto_approve=false` 或 `interactive=true` 时出现） | 提示用户审帧，再调用 `message/send` 放行 |
| `completed` | 已完成（终态） | 从 `artifacts` 提取 `final_video` URL 交付 |
| `failed` | 执行失败（终态） | 读取 `status.message.parts[0].text` 展示失败原因 |
| `canceled` | 已取消（终态） | 停止等待 |

### 5.2 常见错误码

| 错误位置 | 码值 | 含义与排查 |
|---|---|---|
| HTTP 状态码 | `401` | 缺少或错误的 `A2A_API_KEY` |
| HTTP 状态码 | `503` | A2A 服务未启用 |
| JSON-RPC `error.code` | `-32700` / `-32600` | 非法 JSON 或缺少 `"jsonrpc": "2.0"` |
| JSON-RPC `error.code` | `-32601` | 不支持的 `method` 名 |
| JSON-RPC `error.code` | `-32602` | 参数缺失、素材超限或命中内网 IP 防 SSRF 拦截 |
| JSON-RPC `error.code` | `-32001` | `a2a_task_id` 不存在 |
| JSON-RPC `error.code` | `-32004` | 拉取远程商品图/视频 URL 失败（请确认外链公网可读且无防盗链） |
| JSON-RPC `error.code` | `-32603` | 服务端内部异常 |

---

## 六、开箱即用接入代码

### 6.1 Python（异步 Bot / FastAPI Webhook 示例）

```python
import httpx
from fastapi import FastAPI, Header, HTTPException, Request

A2A_BASE = "https://video.fckvip.cn"
A2A_API_KEY = "向管理员获取的_A2A_API_KEY"
WEBHOOK_SECRET = "your-webhook-verify-secret"

async def submit_video_task(
    *,
    skill_id: str,
    prompt: str,
    product_name: str,
    product_description: str,
    image_urls: list[str],
    webhook_url: str,
    language: str = "zh",
    aspect_ratio: str = "9:16",
) -> str:
    payload = {
        "jsonrpc": "2.0",
        "id": "bot-submit",
        "method": "message/send",
        "params": {
            "configuration": {
                "pushNotificationConfig": {
                    "url": webhook_url,
                    "token": WEBHOOK_SECRET,
                }
            },
            "message": {
                "role": "user",
                "parts": [
                    {"kind": "text", "text": prompt},
                    {
                        "kind": "data",
                        "data": {
                            "skill_id": skill_id,
                            "product_name": product_name,
                            "product_description": product_description,
                            "language": language,
                            "aspect_ratio": aspect_ratio,
                            "auto_approve": True,
                            "product_image_urls": image_urls,
                        },
                    },
                ],
            },
        },
    }
    async with httpx.AsyncClient(base_url=A2A_BASE, timeout=60.0) as client:
        resp = await client.post(
            "/a2a",
            headers={"Authorization": f"Bearer {A2A_API_KEY}"},
            json=payload,
        )
        resp.raise_for_status()
        body = resp.json()
        if "error" in body:
            raise RuntimeError(f"A2A error: {body['error']}")
        return body["result"]["id"]


def extract_video_url(task_obj: dict) -> str | None:
    for art in task_obj.get("artifacts") or []:
        if art.get("name") == "final_video":
            for p in art.get("parts") or []:
                uri = (p.get("file") or {}).get("uri")
                if uri:
                    return uri
        if art.get("name") == "delivery_summary":
            for p in art.get("parts") or []:
                url = (p.get("data") or {}).get("output_video_url")
                if url:
                    return url
    return None


# Bot 端 Webhook 接收路由
app = FastAPI()

@app.post("/webhooks/video-factory")
async def on_video_webhook(
    request: Request,
    x_a2a_notification_token: str | None = Header(default=None),
):
    if x_a2a_notification_token != WEBHOOK_SECRET:
        raise HTTPException(status_code=401, detail="invalid webhook token")
    task_obj = await request.json()
    task_id = task_obj.get("id")
    state = (task_obj.get("status") or {}).get("state")
    if state == "completed":
        video_url = extract_video_url(task_obj)
        # TODO: 根据 task_id 找到对应群聊/用户，把 video_url 发回 Bot 对话框
        print(f"[DONE] task={task_id} video_url={video_url}")
    elif state == "failed":
        msg = ((task_obj.get("status") or {}).get("message") or {}).get("parts", [{}])[0].get("text", "")
        print(f"[FAIL] task={task_id} reason={msg}")
    return {"ok": True}
```

### 6.2 TypeScript / Node.js（Bot 调用示例）

```ts
const A2A_BASE = "https://video.fckvip.cn";
const A2A_API_KEY = process.env.A2A_API_KEY!;

export async function createVideoTask(params: {
  skillId: "single_product_ugc" | "slideshow_video" | "product_short_drama" | "ai_video_skill_agent";
  prompt: string;
  productName?: string;
  productDescription?: string;
  imageUrls?: string[];
  webhookUrl?: string;
  webhookToken?: string;
}) {
  const res = await fetch(`${A2A_BASE}/a2a`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${A2A_API_KEY}`,
    },
    body: JSON.stringify({
      jsonrpc: "2.0",
      id: `req-${Date.now()}`,
      method: "message/send",
      params: {
        ...(params.webhookUrl
          ? {
              configuration: {
                pushNotificationConfig: {
                  url: params.webhookUrl,
                  token: params.webhookToken,
                },
              },
            }
          : {}),
        message: {
          role: "user",
          parts: [
            { kind: "text", text: params.prompt },
            {
              kind: "data",
              data: {
                skill_id: params.skillId,
                product_name: params.productName,
                product_description: params.productDescription,
                auto_approve: true,
                product_image_urls: params.imageUrls ?? [],
              },
            },
          ],
        },
      },
    }),
  });
  if (!res.ok) throw new Error(`HTTP ${res.status}: ${await res.text()}`);
  const data = await res.json();
  if (data.error) throw new Error(`A2A Error ${data.error.code}: ${data.error.message}`);
  return data.result; // { id, contextId, status, artifacts }
}
```

### 6.3 LLM Function Calling 快速挂载

如果你的 Agent 框架支持 OpenAI / Grok Function Calling，可直接拉取：

```bash
curl -sS https://video.fckvip.cn/api/a2a/tools-schema
```

将返回的 `tools` 数组直接注入 LLM 的 `tools` 参数，在 Tool Executor 中把模型吐出的参数转发至 `POST https://video.fckvip.cn/a2a` 即可完成零手写 Schema 接入。

---

## 七、5 分钟联调自测清单

拿到 `A2A_API_KEY` 后，按以下 3 步即可确认链路通畅：

```bash
# 1. 验证 Agent Card 可发现（预期返回 protocolVersion: "0.3.0" 与 6 个 skills）
curl -sS https://video.fckvip.cn/.well-known/agent-card.json | jq '{protocolVersion, url, skills: [.skills[].id]}'

# 2. 验证鉴权有效（预期返回 {"total": ..., "tasks": [...]}）
curl -sS -H "Authorization: Bearer <你的_A2A_API_KEY>" \
  "https://video.fckvip.cn/api/a2a/tasks?limit=5"

# 3. 发起一条最快的「图文视频（slideshow_video）」端到端测试（约 30~60 秒出片）
curl -sS -X POST https://video.fckvip.cn/a2a \
  -H "Authorization: Bearer <你的_A2A_API_KEY>" \
  -H "Content-Type: application/json" \
  -d '{
    "jsonrpc": "2.0",
    "id": "smoke-1",
    "method": "message/send",
    "params": {
      "message": {
        "role": "user",
        "parts": [
          {"kind": "text", "text": "做一条测试图文种草视频"},
          {"kind": "data", "data": {
            "skill_id": "slideshow_video",
            "product_name": "测试搅拌杯",
            "product_description": "便携充电榨汁杯，30秒碎冰",
            "auto_approve": true,
            "product_image_urls": ["https://替换为公网可访问的商品图URL.jpg"]
          }}
        ]
      }
    }
  }'
```
