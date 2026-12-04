"""Google A2A (Agent-to-Agent) 协议 HTTP / JSON-RPC 2.0 / SSE 路由层。

暴露标准端点：
- GET  /.well-known/agent-card.json   (标准 Google A2A v0.3 Agent Card 自动发现)
- GET  /.well-known/agent.json        (兼容旧版 A2A v0.2 Agent Card 发现路径)
- POST /a2a                           (JSON-RPC 2.0 主入口：message/send, message/stream, tasks/get, tasks/cancel, tasks/pushNotificationConfig/set|get)
- GET  /api/a2a/tools-schema          (导出 xAI Grok / OpenAI Function Calling 工具定义，方便双模接入)
- GET  /api/a2a/tasks                 (查看外部 Agent 创建的 A2A 任务列表)
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db, get_session_factory
from app.models.entities import A2ATaskBinding
from app.services.a2a_service import (
    A2AError,
    build_agent_card,
    build_grok_tools_schema,
    handle_a2a_message_send,
    handle_a2a_push_config_get,
    handle_a2a_push_config_set,
    handle_a2a_tasks_cancel,
    handle_a2a_tasks_get,
    serialize_a2a_task,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Google A2A 协议 (外部 Agent / Grok Bot 对接)"])


def _request_base_url(request: Request) -> str:
    fwd_proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip()
    fwd_host = (request.headers.get("x-forwarded-host") or "").split(",")[0].strip()
    if fwd_proto and fwd_host:
        return f"{fwd_proto}://{fwd_host}"
    return str(request.base_url).rstrip("/")


def _authenticate_a2a_caller(request: Request) -> str:
    """
    Bearer Token 鉴权：
    - 当 .env 配置了 A2A_API_KEYS 时，严格校验 Authorization: Bearer <token>（也兼容 X-API-Key）；
    - 未配置 A2A_API_KEYS 时（本地开发），允许开放调用并读取 X-A2A-Caller 标识。
    """
    settings = get_settings()
    if not settings.a2a_enabled:
        raise HTTPException(status_code=503, detail="A2A 协议服务已在配置中禁用")

    key_map = settings.a2a_api_key_map
    if not key_map:
        return (request.headers.get("x-a2a-caller") or "grok-bot").strip()[:64] or "grok-bot"

    auth_hdr = (request.headers.get("authorization") or "").strip()
    token = ""
    if auth_hdr.lower().startswith("bearer "):
        token = auth_hdr[7:].strip()
    elif request.headers.get("x-api-key"):
        token = str(request.headers.get("x-api-key") or "").strip()

    if not token or token not in key_map:
        raise HTTPException(
            status_code=401,
            detail="A2A 鉴权失败：请携带有效的 Authorization: Bearer <A2A_API_KEY>",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return key_map[token]


def _jsonrpc_ok(rpc_id: Any, result: Any) -> JSONResponse:
    return JSONResponse(
        content={
            "jsonrpc": "2.0",
            "id": rpc_id,
            "result": result,
        }
    )


def _jsonrpc_err(rpc_id: Any, code: int, message: str, data: Any = None, status_code: int = 200) -> JSONResponse:
    err_obj: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err_obj["data"] = data
    return JSONResponse(
        status_code=status_code,
        content={
            "jsonrpc": "2.0",
            "id": rpc_id,
            "error": err_obj,
        },
    )


@router.get("/.well-known/agent-card.json")
@router.get("/.well-known/agent.json")
async def get_a2a_agent_card(request: Request):
    """标准 Google A2A Agent Card 发现接口（无需鉴权，供 Grok Bot 等外部 Agent 自动发现能力）。"""
    return build_agent_card(_request_base_url(request))


@router.get("/api/a2a/tools-schema")
async def get_grok_tools_schema(request: Request):
    """导出 Grok Bot / OpenAI Function Calling 兼容工具清单。"""
    return build_grok_tools_schema(_request_base_url(request))


@router.get("/api/a2a/tasks")
async def list_a2a_tasks(
    request: Request,
    limit: int = 30,
    db: AsyncSession = Depends(get_db),
):
    """列出近期通过 A2A 协议创建的任务（便于管理观测与调试）。"""
    _authenticate_a2a_caller(request)
    base = _request_base_url(request)
    rows = (
        await db.scalars(
            select(A2ATaskBinding).order_by(A2ATaskBinding.created_at.desc()).limit(max(1, min(100, limit)))
        )
    ).all()
    items = [await serialize_a2a_task(db, row, base) for row in rows]
    return {"total": len(items), "tasks": items}


@router.post("/a2a")
async def a2a_jsonrpc_endpoint(request: Request, db: AsyncSession = Depends(get_db)):
    """Google A2A JSON-RPC 2.0 统一主端点（支持 message/send, message/stream, tasks/get, tasks/cancel, pushNotificationConfig）。"""
    caller_name = _authenticate_a2a_caller(request)
    base_url = _request_base_url(request)

    try:
        body = await request.json()
    except Exception:
        return _jsonrpc_err(None, -32700, "无效的 JSON 请求体", status_code=400)

    if not isinstance(body, dict) or body.get("jsonrpc") != "2.0":
        return _jsonrpc_err(body.get("id") if isinstance(body, dict) else None, -32600, "必须符合 JSON-RPC 2.0 规范", status_code=400)

    rpc_id = body.get("id")
    method = str(body.get("method") or "").strip()
    params = body.get("params") or {}
    if not isinstance(params, dict):
        return _jsonrpc_err(rpc_id, -32602, "params 必须为 JSON 对象")

    try:
        # 1) 同步提交 / 多轮交互（兼容 v0.3 message/send 与 v0.2 tasks/send）
        if method in ("message/send", "tasks/send"):
            result = await handle_a2a_message_send(db, params, caller_name=caller_name, base_url=base_url)
            return _jsonrpc_ok(rpc_id, result)

        # 2) SSE 流式进度推送（兼容 v0.3 message/stream 与 v0.2 tasks/sendSubscribe）
        if method in ("message/stream", "tasks/sendSubscribe"):
            initial_task = await handle_a2a_message_send(db, params, caller_name=caller_name, base_url=base_url)
            a2a_task_id = initial_task["id"]
            poll_sec = max(1.0, min(10.0, float(params.get("stream_poll_sec") or 2.0)))
            max_wait_sec = max(3.0, min(600.0, float(params.get("stream_max_sec") or 180.0)))

            async def _sse_gen():
                # 首包立刻推送当前状态快照
                first_event = {
                    "jsonrpc": "2.0",
                    "id": rpc_id,
                    "result": {
                        "kind": "status-update",
                        "taskId": a2a_task_id,
                        "contextId": initial_task["contextId"],
                        "status": initial_task["status"],
                        "final": initial_task["status"]["state"] in ("completed", "failed", "canceled", "input-required"),
                        "task": initial_task,
                    },
                }
                yield f"data: {json.dumps(first_event, ensure_ascii=False)}\n\n"
                if first_event["result"]["final"]:
                    return

                elapsed = 0.0
                last_sig = (
                    initial_task["status"]["state"],
                    (initial_task.get("status", {}).get("message", {}).get("parts", [{}])[0] or {}).get("text", ""),
                )
                factory = get_session_factory()
                while elapsed < max_wait_sec:
                    await asyncio.sleep(poll_sec)
                    elapsed += poll_sec
                    if await request.is_disconnected():
                        break
                    async with factory() as poll_db:
                        binding = await poll_db.scalar(
                            select(A2ATaskBinding).where(A2ATaskBinding.a2a_task_id == a2a_task_id)
                        )
                        if not binding:
                            break
                        cur_task = await serialize_a2a_task(poll_db, binding, base_url)
                    cur_state = cur_task["status"]["state"]
                    cur_txt = (cur_task.get("status", {}).get("message", {}).get("parts", [{}])[0] or {}).get("text", "")
                    is_final = cur_state in ("completed", "failed", "canceled", "input-required")
                    if (cur_state, cur_txt) != last_sig or is_final:
                        last_sig = (cur_state, cur_txt)
                        evt = {
                            "jsonrpc": "2.0",
                            "id": rpc_id,
                            "result": {
                                "kind": "status-update",
                                "taskId": a2a_task_id,
                                "contextId": cur_task["contextId"],
                                "status": cur_task["status"],
                                "final": is_final,
                                "task": cur_task,
                            },
                        }
                        yield f"data: {json.dumps(evt, ensure_ascii=False)}\n\n"
                        if is_final:
                            return

            return StreamingResponse(_sse_gen(), media_type="text/event-stream")

        # 3) 查询任务状态与成片 Artifacts
        if method == "tasks/get":
            result = await handle_a2a_tasks_get(db, params, base_url=base_url)
            return _jsonrpc_ok(rpc_id, result)

        # 4) 取消任务
        if method == "tasks/cancel":
            result = await handle_a2a_tasks_cancel(db, params, base_url=base_url)
            return _jsonrpc_ok(rpc_id, result)

        # 5) Webhook 主动推送配置
        if method in ("tasks/pushNotificationConfig/set", "tasks/pushNotification/set"):
            result = await handle_a2a_push_config_set(db, params)
            return _jsonrpc_ok(rpc_id, result)

        if method in ("tasks/pushNotificationConfig/get", "tasks/pushNotification/get"):
            result = await handle_a2a_push_config_get(db, params)
            return _jsonrpc_ok(rpc_id, result)

        return _jsonrpc_err(rpc_id, -32601, f"不支持的 A2A 方法: {method}")
    except A2AError as exc:
        return _jsonrpc_err(rpc_id, exc.code, exc.message, data=exc.data)
    except Exception as exc:
        logger.exception("处理 A2A 请求 (%s) 异常: %s", method, exc)
        return _jsonrpc_err(rpc_id, -32603, f"服务器内部异常: {str(exc)[:300]}")
