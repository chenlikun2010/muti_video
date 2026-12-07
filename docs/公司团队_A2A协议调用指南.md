# AI 电商视频工厂 · 公司团队 A2A（v0.3）协议调用指南

本文档面向公司内部同事及各类外部 Agent（Grok Bot / Coze / Dify / 自研脚本 / OpenAI Function Calling），说明如何通过标准 **Google A2A v0.3 协议** 统一调用云端入口 **`https://video.fckvip.cn`**，并由后台自动调度绑定的 **Mac mini 轻节点**（本机 Google Flow + FFmpeg + 云端 CLIProxy 兜底）生成视频。

---

## 一、接入端点与鉴权说明

| 端点 | 方法 | 鉴权 | 说明 |
|---|---|---|---|
| `https://video.fckvip.cn/.well-known/agent-card.json` | `GET` | 无需 | 标准 Google A2A v0.3 Agent Card 自动发现 |
| `https://video.fckvip.cn/.well-known/agent.json` | `GET` | 无需 | 兼容 A2A v0.2 发现路径 |
| `https://video.fckvip.cn/api/a2a/tools-schema` | `GET` | 无需 | 导出 OpenAI / Grok Function Calling 工具定义 |
| `https://video.fckvip.cn/a2a` | `POST` | **必填** | JSON-RPC 2.0 统一主端点（支持 `message/send`、`message/stream`、`tasks/get`、`tasks/cancel`、`tasks/pushNotificationConfig/set\|get`） |
| `https://video.fckvip.cn/api/a2a/tasks` | `GET` | **必填** | 查询近期 A2A 创建的任务列表与状态 |

### 鉴权请求头（二选一）
```http
Authorization: Bearer <分配给你的 A2A_API_KEY>
```
或：
```http
X-API-Key: <分配给你的 A2A_API_KEY>
```

> **管理员增删同事 Key**：在云服务器 `/opt/muti_video/.env` 中修改 `A2A_API_KEYS="同事A:sk-xxx,同事B:sk-yyy"` 后执行 `systemctl restart aivf-backend.service` 即生效；未携带或错误 Key 一律返回 `401`。

---

## 二、支持的 6 大 A2A 能力（`skill_id`）

| `skill_id` | 对应工作台 | 典型场景 | 关键必填字段（`DataPart`） |
|---|---|---|---|
| `slideshow_video` | 图文视频工坊 | 多图轮播 + 动效运镜 + AI 配音字幕 | `product_name`, `product_description`, `product_image_urls` 或 `FilePart` |
| `single_product_ugc` | 单品视频创作工作台 | 女主播手持产品口播带货（默认 Flow 原生人声 0ms 对口型，支持 10 语种） | `product_name`, `product_description`, `product_image_urls`/`FilePart`（可选 `language`, `aspect_ratio`, `host_preset`） |
| `product_short_drama` | 产品剧情短剧创作台 | 多角色锁脸 + 固定场景 + 商品锁品短剧 | `product_name`, `story_idea`, `product_image_urls`/`FilePart` |
| `ai_video_skill_agent` | AI 视频 Skill 对话 Agent | 自然语言一句话驱动全自动制片（`short-drama-video` / `manju-laoli-skill` / `ecommerce-short-drama`） | `skill_name`（可选）, `message`（剧情或需求描述） |
| `smart_video_editing` | 素材智能剪辑工坊 | 导入实拍/口播视频自动去废片、声学切点、遮跳剪包装，导出 MP4 + 剪映 FCPXML / Premiere XML | `product_name`, `source_video_urls`（或 `FilePart`） |
| `task_review_control` | 审帧放行/重绘控制 | 当 `auto_approve=false` 卡点审帧时，远程放行或打回重绘 | `a2a_task_id`, `action`（`approve` / `regenerate`） |

> **底层 Mac mini 自动调度说明**：调用方只需对接 `https://video.fckvip.cn/a2a`，云端收到任务后会自动经由 WSS 通道调度在线的 Mac mini 轻节点执行 Google Flow 生视频与本机渲染，调用方无需感知 Mac mini 内网地址或翻墙网络。

---

## 三、标准调用示例（`curl`）

### 1. 自动发现 Agent Card（验证连通性）
```bash
curl -sS https://video.fckvip.cn/.well-known/agent-card.json | jq '{protocolVersion, name, url, skills: [.skills[].id]}'
```

### 2. 提交「单品带货视频」任务（`message/send`）
> 图片支持公网 `product_image_urls`，或通过 A2A `FilePart`（`file.bytes` base64）直接内联上传。

```bash
curl -sS -X POST https://video.fckvip.cn/a2a \
  -H "Authorization: Bearer <你的A2A_API_KEY>" \
  -H "Content-Type: application/json" \
  -d '{
    "jsonrpc": "2.0",
    "id": "req-001",
    "method": "message/send",
    "params": {
      "message": {
        "role": "user",
        "parts": [
          {
            "kind": "text",
            "text": "帮我制作一条 15 秒美区 TikTok 英文单品带货视频，主打 660ml 便携搅拌杯强力榨汁与免洗自清洁"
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
              "auto_approve": true,
              "product_image_urls": [
                "https://你的商品图公网URL.jpg"
              ]
            }
          }
        ]
      }
    }
  }'
```

返回结果中会包含 `result.id`（即 `a2a_task_id`，例如 `a2a-xxxxxxxx`）和初始状态 `submitted` / `working`。

### 3. 提交「图文视频」任务（`slideshow_video`）
```bash
curl -sS -X POST https://video.fckvip.cn/a2a \
  -H "Authorization: Bearer <你的A2A_API_KEY>" \
  -H "Content-Type: application/json" \
  -d '{
    "jsonrpc": "2.0",
    "id": "req-002",
    "method": "message/send",
    "params": {
      "message": {
        "role": "user",
        "parts": [
          {
            "kind": "data",
            "data": {
              "skill_id": "slideshow_video",
              "product_name": "660ml Portable Blender Cup",
              "product_description": "Portable USB-C blender cup for gym and office.",
              "platform": "tiktok",
              "language": "en",
              "aspect_ratio": "9:16",
              "auto_approve": true,
              "product_image_urls": ["https://你的商品图公网URL.jpg"]
            }
          }
        ]
      }
    }
  }'
```

### 4. 查询任务进度与成片下载链接（`tasks/get`）
```bash
curl -sS -X POST https://video.fckvip.cn/a2a \
  -H "Authorization: Bearer <你的A2A_API_KEY>" \
  -H "Content-Type: application/json" \
  -d '{
    "jsonrpc": "2.0",
    "id": "req-003",
    "method": "tasks/get",
    "params": {
      "id": "a2a-xxxxxxxx"
    }
  }'
```
当 `result.status.state == "completed"` 时，成品视频公网地址位于 `result.artifacts[]` 中（`mimeType: "video/mp4"` 的 `uri` 字段），可直接下载或预览。

### 5. 取消任务（`tasks/cancel`）
```bash
curl -sS -X POST https://video.fckvip.cn/a2a \
  -H "Authorization: Bearer <你的A2A_API_KEY>" \
  -H "Content-Type: application/json" \
  -d '{
    "jsonrpc": "2.0",
    "id": "req-004",
    "method": "tasks/cancel",
    "params": {
      "id": "a2a-xxxxxxxx"
    }
  }'
```

### 6. 注册 Webhook 主动推送（`tasks/pushNotificationConfig/set`）
无需轮询时，可配置成片完成后的主动回调地址：
```bash
curl -sS -X POST https://video.fckvip.cn/a2a \
  -H "Authorization: Bearer <你的A2A_API_KEY>" \
  -H "Content-Type: application/json" \
  -d '{
    "jsonrpc": "2.0",
    "id": "req-005",
    "method": "tasks/pushNotificationConfig/set",
    "params": {
      "id": "a2a-xxxxxxxx",
      "pushNotificationConfig": {
        "url": "https://你的回调服务/webhook/a2a",
        "token": "你的回调校验Token"
      }
    }
  }'
```

---

## 四、Python 极速接入模板（公司脚本/Bot 直接复用）

```python
import base64
import time
import httpx

BASE_URL = "https://video.fckvip.cn"
A2A_KEY = "你的A2A_API_KEY"
HEADERS = {"Authorization": f"Bearer {A2A_KEY}"}

# 1) 本地商品图转 base64 通过 FilePart 提交（无需额外图床）
img_b64 = base64.b64encode(open("product.jpg", "rb").read()).decode("ascii")

payload = {
    "jsonrpc": "2.0",
    "id": "py-1",
    "method": "message/send",
    "params": {
        "message": {
            "role": "user",
            "parts": [
                {
                    "kind": "data",
                    "data": {
                        "skill_id": "single_product_ugc",
                        "product_name": "660ml Portable Blender Cup",
                        "product_description": "USB-C 6-blade blender cup, crushes ice in 30s.",
                        "platform": "tiktok",
                        "language": "en",
                        "aspect_ratio": "9:16",
                        "auto_approve": True,
                    },
                },
                {
                    "kind": "file",
                    "file": {
                        "name": "product.jpg",
                        "mimeType": "image/jpeg",
                        "bytes": img_b64,
                    },
                },
            ],
        }
    },
}

with httpx.Client(base_url=BASE_URL, timeout=60) as client:
    r = client.post("/a2a", headers=HEADERS, json=payload)
    r.raise_for_status()
    task_id = r.json()["result"]["id"]
    print("已提交 A2A 任务:", task_id)

    # 2) 轮询直到完成
    while True:
        st = client.post(
            "/a2a",
            headers=HEADERS,
            json={"jsonrpc": "2.0", "id": "py-2", "method": "tasks/get", "params": {"id": task_id}},
        ).json()["result"]
        state = st["status"]["state"]
        print("当前状态:", state, st["status"].get("message"))
        if state in ("completed", "failed", "canceled"):
            print("最终产物:", st.get("artifacts"))
            break
        time.sleep(8)
```
