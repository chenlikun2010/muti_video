"""Google A2A (Agent-to-Agent) 协议核心服务层。

面向 Grok Bot 及任意兼容 Google A2A v0.3 协议的外部 Agent，统一暴露五大创作工作台能力：
1. slideshow_video      — 图文视频工坊（零 AI 视频费，多图锁品轮播 + HyperFrames + 曲库 BGM/配音）
2. single_product_ugc   — 单品视频创作工作台（女主播手持口播 A-Roll+B-Roll / 纯锁品实拍，优先 Flow 原生人声，支持参考视频与自定义主播照）
3. product_short_drama  — 产品剧情短剧创作台（故事梗概/剧本 + 商品图 -> 锁脸多角色短剧）
4. ai_video_skill_agent — AI 视频 Skill 对话 Agent（自动路由 short-drama-video / manju-laoli-skill / ecommerce-short-drama / ecommerce-product-showcase / smart-video-editing）
5. smart_video_editing  — 素材智能剪辑工坊（导入实拍/口播视频 + 产品描述 -> 声学切点/EDL 脚本生成 + 遮跳剪包装 + 精剪/粗剪/剪映 FCPXML/Premiere XML/剪辑单交付）
6. task_review_control  — 审片放行、单帧重绘、自然语言修订剪辑单、零成本重新合成与状态控制

默认策略：
- auto_approve=True（全自动无人值守直出成片），若外部 Agent 显式传入 auto_approve=False 则在成本防火墙卡点或剪辑脚本审阅点返回 A2A `input-required`；
- 所有输出视频、抽帧总览图、关键帧与剪辑工程文件均自动拼接为公网绝对 URL（优先 A2A_PUBLIC_BASE_URL），严禁返回几十 MB Base64 撑爆消息体；
- 支持 A2A Webhook 主动推送（tasks/pushNotificationConfig/set），任务进入 input-required / completed / failed 时自动 POST 回调通知 Grok Bot。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import ipaddress
import logging
import mimetypes
import re
import socket
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import get_settings
from app.models.entities import (
    A2ATaskBinding,
    AgentRun,
    BgmTrack,
    Product,
    ProductAsset,
    SmartEditJob,
    VideoTemplate,
    VideoTask,
)
from app.services.ffmpeg_service import probe_media_duration
from app.services.host_anchor_service import get_host_preset
from app.services.media_qc_service import probe_video_stream_metadata
from app.services.pipeline import redraw_single_keyframe
from app.services.pricing import estimate_cost, keyframe_unit_cost_usd
from app.services.reference_video_service import (
    analyze_reference_video_usage,
    extract_reference_video_keyframes,
)
from app.services.short_drama_skill_engine import (
    ConversationalShortDramaEngine,
    sync_legacy_agent_run_status,
)
from app.services.skill_agent import VideoSkillAgent
from app.services.smart_video_edit_service import (
    analyze_and_generate_smart_script,
    apply_feedback_to_smart_script,
    render_smart_edit_job,
    run_smart_edit_background_pipeline,
    run_smart_edit_background_render,
)
from app.services.storage import get_storage, normalize_uploaded_image, unique_filename

logger = logging.getLogger(__name__)

A2A_PROTOCOL_VERSION = "0.3.0"
MAX_IMAGE_BYTES = 15 * 1024 * 1024
MAX_VIDEO_BYTES = 100 * 1024 * 1024


class A2AError(Exception):
    """带标准 JSON-RPC 错误码的 A2A 业务异常。"""

    def __init__(self, message: str, code: int = -32000, data: Any = None) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.data = data


def _now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def resolve_public_base_url(request_base_url: str = "") -> str:
    settings = get_settings()
    cfg = (settings.a2a_public_base_url or "").strip().rstrip("/")
    if cfg:
        return cfg
    req = (request_base_url or "").strip().rstrip("/")
    if req:
        return req
    return f"http://127.0.0.1:{settings.api_port}"


def resolve_web_base_url(request_base_url: str = "") -> str:
    settings = get_settings()
    cfg = (settings.a2a_web_base_url or "").strip().rstrip("/")
    if cfg:
        return cfg
    pub = (settings.a2a_public_base_url or "").strip().rstrip("/")
    if pub:
        return pub
    if settings.cors_origin_list:
        return settings.cors_origin_list[0].rstrip("/")
    return (request_base_url or "http://localhost:3000").rstrip("/")


def to_public_media_url(rel_or_media_path: str | None, base_url: str) -> str | None:
    if not rel_or_media_path:
        return None
    raw = str(rel_or_media_path).strip()
    if not raw:
        return None
    if raw.startswith(("http://", "https://")):
        return raw
    storage = get_storage()
    media_path = raw if raw.startswith("/media/") else (storage.to_media_url(raw) or "")
    if not media_path:
        return None
    return f"{base_url.rstrip('/')}{media_path}"


def build_agent_card(base_url: str) -> dict[str, Any]:
    """构建标准 Google A2A v0.3 Agent Card，供 Grok Bot 及任意 A2A Client 自动发现五大工作台能力。"""
    settings = get_settings()
    pub = resolve_public_base_url(base_url)
    has_auth = bool(settings.a2a_api_key_map)
    card: dict[str, Any] = {
        "protocolVersion": A2A_PROTOCOL_VERSION,
        "name": "AI 电商短视频与短剧创作工厂 Agent",
        "description": (
            "端到端多模态视频生产 Agent，统一暴露五大专业创作工作台："
            "1) 图文视频工坊（零视频模型费快速种草）"
            "2) 单品视频创作工作台（女主播手持产品口播带货 A-Roll+B-Roll，默认 Flow 原生人声 0ms 对口型，支持参考视频与自定义主播照）"
            "3) 产品剧情短剧创作台（锁脸多角色/固定场景带货短剧）"
            "4) AI 视频 Skill 对话 Agent（short-drama-video / 漫剧老李 / 电商短剧自动化制片）"
            "5) 素材智能剪辑工坊（导入实拍/口播视频 + 产品描述，基于 claude-video-editing 自动声学切点、EDL 脚本生成、遮跳剪包装并导出精剪 MP4/剪映 FCPXML/Premiere XML）。"
            "默认全自动直出成片（auto_approve=true），支持异步轮询、SSE 流式进度与 Webhook 主动回调推送。"
        ),
        "url": f"{pub}/a2a",
        "preferredTransport": "JSONRPC",
        "version": "1.0.0",
        "provider": {
            "organization": "AI Video Factory",
            "url": pub,
        },
        "capabilities": {
            "streaming": True,
            "pushNotifications": True,
            "stateTransitionHistory": True,
        },
        "defaultInputModes": ["text/plain", "application/json", "image/jpeg", "image/png", "video/mp4"],
        "defaultOutputModes": ["text/plain", "application/json", "video/mp4", "image/jpeg"],
        "skills": [
            {
                "id": "slideshow_video",
                "name": "图文视频工坊（零 AI 视频费锁品轮播）",
                "description": (
                    "根据商品实拍图与卖点，生成多张高颜值商业种草图文卡片，通过 HyperFrames (HTML/GSAP) 渲染丝滑运镜、"
                    "卖点字幕与默认曲库轻快 BGM（可选 MiniMax/Gemini/Edge 配音），零视频扩散变形风险，30~60 秒直出成片。"
                ),
                "tags": ["slideshow", "图文视频", "零变形", "HyperFrames", "带货测款"],
                "examples": [
                    "帮我用这 3 张商品图做一个 4 张卡片的图文介绍视频，小红书奶油风，配轻快种草 BGM",
                ],
                "inputModes": ["text/plain", "application/json", "image/jpeg", "image/png"],
                "outputModes": ["video/mp4", "image/jpeg", "application/json"],
            },
            {
                "id": "single_product_ugc",
                "name": "单品视频创作工作台（女主播手持口播 / 纯锁品实拍）",
                "description": (
                    "针对单一商品生成高转化抖音/TikTok 带货短视频。默认采用「女主播手持产品口播带货（female_host_ugc）」"
                    "黄金 4 镜结构（镜头 1 & 末镜 A-Roll 女主播手持自然出镜 + 中间 B-Roll 纯手部锁品实拍特写），"
                    "优先使用 Google Flow omni-1.2-flash 原生中文人声 0ms 对口型，也可切换后续统一配音 + 曲库 BGM 合成。"
                    "支持同时上传商品实拍图、产品实拍使用参考视频与自定义女主播照片。"
                ),
                "tags": ["single_ecom", "单品视频", "女主播口播", "A-Roll", "B-Roll", "参考视频"],
                "examples": [
                    "给这款打磨一体电动指甲刀做一条 15 秒温柔居家小姐姐手持口播带货视频，参考我附上的实拍使用视频",
                ],
                "inputModes": ["text/plain", "application/json", "image/jpeg", "image/png", "video/mp4"],
                "outputModes": ["video/mp4", "image/jpeg", "application/json"],
            },
            {
                "id": "product_short_drama",
                "name": "产品剧情短剧创作台（锁脸多角色带货短剧）",
                "description": (
                    "将故事创意、多幕剧本与商品实拍图结合，先锁定多角色定妆照与固定场景空镜照，确保跨镜绝不换脸换衣不串场，"
                    "多角色声线反差鲜明并自然植入商品，默认全自动直出竖屏/横屏剧情短剧成片。"
                ),
                "tags": ["drama_story", "产品剧情短剧", "多角色锁脸", "带货短剧"],
                "examples": [
                    "拍一条 4 幕夫妻日常反转短剧：老公深夜剪指甲到处乱飞被老婆吐槽，随后掏出电动指甲刀瞬间反转种草",
                ],
                "inputModes": ["text/plain", "application/json", "image/jpeg", "image/png"],
                "outputModes": ["video/mp4", "image/jpeg", "application/json"],
            },
            {
                "id": "ai_video_skill_agent",
                "name": "AI 视频 Skill 对话 Agent（短剧 / 漫剧老李 / TK 英文实拍带货 / 电商 Skill 自动编排）",
                "description": (
                    "调用内置专业视频制作 Skill 库（tiktok-product-video TK 英文实拍带货、short-drama-video、"
                    "manju-laoli-skill 漫剧老李工业流水线、ecommerce-short-drama、ecommerce-product-showcase），"
                    "支持纯故事创意或商品实拍图自动规划分镜并直出成片；也支持传 interactive=true 进行多轮对话式确认。"
                ),
                "tags": ["agent_skill", "Skill Agent", "tiktok-product-video", "漫剧老李", "雨夜捡猫", "剧情短片"],
                "examples": [
                    "用 tiktok-product-video 根据商品实拍图制作 TK 英文带货视频（自然流量版 + 广告版，时长自适应）",
                    "用漫剧老李 Skill 帮我拍一集 35 秒的古风玄幻短剧《剑冢觉醒》",
                    "用 short-drama-video 帮我拍一条《雨夜捡猫》婆媳和解温情短剧",
                ],
                "inputModes": ["text/plain", "application/json", "image/jpeg", "image/png", "video/mp4"],
                "outputModes": ["video/mp4", "image/jpeg", "text/plain", "application/json"],
            },
            {
                "id": "tiktok_product_video",
                "name": "TK 英文实拍带货视频（零 AI 重绘 · 时长自适应 · 双版本交付）",
                "description": (
                    "严格使用真实商品实拍图（可选实拍使用视频），结合英文商品资料自动撰写高转化英文带货脚本，"
                    "根据内容节奏与自然英文语速自适应决定最佳时长（自然流量版 + 快节奏广告版），"
                    "零 AI 改图/生图风险，交付 1080p 成片 MP4、720p 预览、封面图、逐场景接触表与英文发布文案。"
                ),
                "tags": ["tiktok", "tiktok-product-video", "TK英文带货", "实拍带货", "美区TikTok"],
                "examples": [
                    "用这些商品实拍图制作美区 TikTok 英文带货视频，输出自然流量版和快节奏广告版，附封面与英文发布文案",
                ],
                "inputModes": ["text/plain", "application/json", "image/jpeg", "image/png", "video/mp4"],
                "outputModes": ["video/mp4", "image/jpeg", "text/plain", "application/json"],
            },
            {
                "id": "smart_video_editing",
                "name": "素材智能剪辑工坊（导入实拍视频 + 产品描述 -> 智能剪辑与包装）",
                "description": (
                    "集成 yomislight/claude-video-editing 工业级剪辑规范：导入 1~多段实拍产品/口播视频"
                    "（可选 .srt 字幕、品牌 Logo、商品图）与产品描述，自动完成 10ms 声学包络能量谷切点检测、"
                    "多模态镜头语义编目、废片/重讲剔除与气口压缩、生成结构化剪辑脚本与 EDL、"
                    "100%/114% 遮跳剪推近轮换、HyperFrames 毛玻璃卖点卡与进度清单包装、EBU R128 混音标准化，"
                    "并同步交付精剪 MP4、粗剪 MP4、剪映 FCPXML、Premiere XML、剪辑单与章节文案。"
                ),
                "tags": ["smart_edit", "智能剪辑", "claude-video-editing", "EDL", "FCPXML", "Premiere", "口播剪辑"],
                "examples": [
                    "把这段 60 秒电动指甲刀实拍视频按产品卖点智能剪辑成 30 秒高转化抖音带货精剪片，并输出剪映 FCPXML 工程",
                ],
                "inputModes": ["text/plain", "application/json", "video/mp4", "video/quicktime", "image/jpeg", "image/png"],
                "outputModes": ["video/mp4", "image/jpeg", "application/xml", "text/markdown", "application/json"],
            },
            {
                "id": "task_review_control",
                "name": "任务审片放行、单镜重绘与零成本重装",
                "description": (
                    "针对已创建的 A2A 任务（通过相同 taskId 或 data.task_id），执行审片放行（approve）、"
                    "单镜关键帧重绘（redraw）、自然语言修订智能剪辑 EDL（feedback）、"
                    "HyperFrames/FFmpeg 零成本重新合成（reassemble）或进度查询。"
                ),
                "tags": ["review", "approve", "redraw", "reassemble"],
                "examples": [
                    "确认放行生成成片",
                    "重绘镜头 2 首帧：特写放大按键与指示灯细节",
                ],
                "inputModes": ["text/plain", "application/json"],
                "outputModes": ["application/json", "video/mp4", "image/jpeg"],
            },
        ],
    }
    if has_auth:
        card["securitySchemes"] = {
            "bearerAuth": {
                "type": "http",
                "scheme": "bearer",
                "description": "在请求头携带 Authorization: Bearer <A2A_API_KEY>",
            }
        }
        card["security"] = [{"bearerAuth": []}]
    return card


def build_grok_tools_schema(base_url: str) -> dict[str, Any]:
    """导出 OpenAI / xAI Grok Function Calling 兼容工具清单，方便 Grok Bot 既可走原生 A2A 也可直接走 Tool Calling。"""
    pub = resolve_public_base_url(base_url)
    return {
        "a2a_endpoint": f"{pub}/a2a",
        "agent_card_url": f"{pub}/.well-known/agent-card.json",
        "default_auto_approve": bool(get_settings().a2a_default_auto_approve),
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "create_ai_video_via_a2a",
                    "description": (
                        "调用远程 AI 视频工厂（Google A2A 协议）创建并全自动渲染视频，支持五大工作台："
                        "slideshow_video（图文视频工坊）、single_product_ugc（单品女主播口播/锁品视频）、"
                        "product_short_drama（产品剧情短剧）、ai_video_skill_agent（AI 视频 Skill 对话 Agent）、"
                        "smart_video_editing（素材智能剪辑工坊：导入实拍/口播视频 + 产品描述生成脚本并智能精剪包装）。"
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "skill_id": {
                                "type": "string",
                                "enum": [
                                    "slideshow_video",
                                    "single_product_ugc",
                                    "product_short_drama",
                                    "ai_video_skill_agent",
                                    "tiktok_product_video",
                                    "smart_video_editing",
                                ],
                                "description": "选择目标创作工作台",
                            },
                            "prompt": {
                                "type": "string",
                                "description": "视频需求描述、商品卖点或故事创意/剧本（smart_video_editing 模式下作为产品描述或补充剪辑要求）",
                            },
                            "product_name": {"type": "string", "description": "商品名称（带货类与智能剪辑建议提供）"},
                            "product_description": {"type": "string", "description": "可选：详细产品卖点描述（smart_video_editing 使用）"},
                            "brand_name": {"type": "string", "description": "可选：品牌名称（smart_video_editing 包装角标使用）"},
                            "product_image_urls": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "商品实拍图公网 URL 列表",
                            },
                            "source_video_urls": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "仅 smart_video_editing 使用：待智能剪辑的实拍/口播原视频公网 URL 列表（支持多段）",
                            },
                            "srt_url": {
                                "type": "string",
                                "description": "可选（smart_video_editing）：.srt / .vtt 字幕文件公网 URL",
                            },
                            "logo_url": {
                                "type": "string",
                                "description": "可选（smart_video_editing）：品牌 Logo 图片 URL（建议透明底 PNG）",
                            },
                            "audio_mode": {
                                "type": "string",
                                "enum": ["auto", "keep_original", "ai_voiceover"],
                                "default": "auto",
                                "description": "仅 smart_video_editing 使用：auto=自动识别人声保留或AI重配音，keep_original=保留原片人声，ai_voiceover=AI重配音",
                            },
                            "visual_theme": {
                                "type": "string",
                                "enum": ["claude_cyber", "douyin_punchy", "cream_minimal", "studio_luxury"],
                                "default": "claude_cyber",
                                "description": "仅 smart_video_editing 使用：毛玻璃卖点卡与进度清单包装主题",
                            },
                            "target_duration_sec": {
                                "type": "integer",
                                "default": 30,
                                "description": "仅 smart_video_editing 使用：目标精剪成片时长（秒）",
                            },
                            "reference_video_url": {
                                "type": "string",
                                "description": "可选：产品真实使用方式实拍参考视频 URL（用于防动作失真）",
                            },
                            "host_portrait_url": {
                                "type": "string",
                                "description": "可选：自定义女主播/真人模特照片 URL（¥0 锁脸复用）",
                            },
                            "presentation_mode": {
                                "type": "string",
                                "enum": ["female_host_ugc", "product_showcase"],
                                "default": "female_host_ugc",
                            },
                            "host_preset_id": {
                                "type": "string",
                                "enum": ["crisp_influencer", "gentle_daily", "chic_office", "warm_mom"],
                                "default": "crisp_influencer",
                            },
                            "audio_sync_mode": {
                                "type": "string",
                                "enum": ["native_audio", "tts_voiceover"],
                                "default": "native_audio",
                                "description": "native_audio=优先原生人声 0ms 对口型；tts_voiceover=后续统一配音 + 曲库 BGM 合成",
                            },
                            "skill_name": {
                                "type": "string",
                                "enum": [
                                    "auto",
                                    "tiktok-product-video",
                                    "short-drama-video",
                                    "manju-laoli-skill",
                                    "ecommerce-short-drama",
                                    "ecommerce-product-showcase",
                                ],
                                "default": "auto",
                                "description": "仅 ai_video_skill_agent 使用：指定具体 Skill 或 auto 自动路由",
                            },
                            "tiktok_cuts": {
                                "type": "string",
                                "enum": ["both", "organic", "ad"],
                                "default": "both",
                                "description": "仅 tiktok_product_video / tiktok-product-video 使用：both=自然流量+广告双版，organic=仅自然流量版，ad=仅快节奏广告版",
                            },
                            "auto_approve": {
                                "type": "boolean",
                                "default": True,
                                "description": "默认 true 全自动直出成片；false 时在审帧阶段返回 input-required",
                            },
                            "webhook_url": {
                                "type": "string",
                                "description": "可选：任务完成/待审片/失败时主动推送结果的回调 URL",
                            },
                        },
                        "required": ["skill_id", "prompt"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "get_ai_video_task_status",
                    "description": "通过 A2A tasks/get 查询视频生成任务最新进度、成片 MP4 公网 URL 与质检报告。",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "a2a_task_id": {"type": "string", "description": "创建任务时返回的 A2A taskId"},
                        },
                        "required": ["a2a_task_id"],
                    },
                },
            },
        ],
    }


def _is_blocked_private_host(hostname: str) -> bool:
    host = (hostname or "").strip().lower()
    if not host:
        return True
    if host in ("localhost", "localhost.localdomain", "0.0.0.0", "::1"):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None)
        for info in infos:
            addr = info[4][0]
            ip = ipaddress.ip_address(addr)
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                return True
    except Exception:
        return False
    return False


async def _download_remote_file(uri: str, max_bytes: int) -> tuple[bytes, str, str]:
    settings = get_settings()
    parsed = urlparse(uri)
    if parsed.scheme not in ("http", "https"):
        raise A2AError(f"仅支持 http/https 素材外链，收到: {parsed.scheme}", code=-32602)
    if not settings.a2a_allow_private_urls and _is_blocked_private_host(parsed.hostname or ""):
        raise A2AError(
            f"出于安全策略禁止拉取内网地址素材 ({parsed.hostname})，如需本地测试请设置 A2A_ALLOW_PUBLIC/A2A_ALLOW_PRIVATE_URLS=true",
            code=-32602,
        )
    async with httpx.AsyncClient(timeout=45.0, follow_redirects=True) as client:
        resp = await client.get(uri)
        if resp.status_code >= 400:
            raise A2AError(f"下载远程素材失败 (HTTP {resp.status_code}): {uri[:160]}", code=-32004)
        content = resp.content
        if len(content) > max_bytes:
            raise A2AError(f"远程素材体积超过上限 ({len(content)} > {max_bytes} bytes)", code=-32602)
        ctype = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
        fname = Path(parsed.path).name or "remote_asset"
        if not ctype:
            ctype = mimetypes.guess_type(fname)[0] or "application/octet-stream"
        return content, ctype, fname


def _extract_message_parts(message: dict[str, Any]) -> tuple[str, dict[str, Any], list[dict[str, Any]]]:
    """
    同时兼容 Google A2A v0.2 (`type`: text/data/file) 与 v0.3 (`kind`: text/data/file) Part 结构。
    返回：(合并后的文本, 合并后的结构化 Data dict, FilePart 列表)
    """
    texts: list[str] = []
    merged_data: dict[str, Any] = {}
    files: list[dict[str, Any]] = []

    for part in (message.get("parts") or []):
        if not isinstance(part, dict):
            continue
        kind = str(part.get("kind") or part.get("type") or "").strip().lower()
        if kind == "text" or ("text" in part and not kind):
            t = str(part.get("text") or "").strip()
            if t:
                texts.append(t)
        elif kind == "data" or ("data" in part and isinstance(part.get("data"), dict)):
            d = part.get("data")
            if isinstance(d, dict):
                merged_data.update(d)
        elif kind == "file" or ("file" in part and isinstance(part.get("file"), dict)):
            fobj = dict(part.get("file") or {})
            if isinstance(part.get("metadata"), dict):
                fobj.setdefault("metadata", part["metadata"])
            files.append(fobj)

    if isinstance(message.get("metadata"), dict):
        for k, v in message["metadata"].items():
            merged_data.setdefault(k, v)

    return "\n".join(texts).strip(), merged_data, files


def _infer_skill_id(text: str, data: dict[str, Any], has_images: bool, has_video: bool) -> str:
    explicit = str(data.get("skill_id") or data.get("workbench") or "").strip().lower()
    aliases = {
        "slideshow": "slideshow_video",
        "slideshow_video": "slideshow_video",
        "single_ecom": "single_product_ugc",
        "single_product": "single_product_ugc",
        "single_product_ugc": "single_product_ugc",
        "create": "single_product_ugc",
        "drama": "product_short_drama",
        "drama_story": "product_short_drama",
        "product_short_drama": "product_short_drama",
        "agent": "ai_video_skill_agent",
        "agent_skill": "ai_video_skill_agent",
        "ai_video_skill_agent": "ai_video_skill_agent",
        "skill_agent": "ai_video_skill_agent",
        "tiktok_product_video": "tiktok_product_video",
        "tiktok-product-video": "tiktok_product_video",
        "tiktok_real_product": "tiktok_product_video",
        "tk_real_product": "tiktok_product_video",
        "smart_edit": "smart_video_editing",
        "smart-edit": "smart_video_editing",
        "smart_video_edit": "smart_video_editing",
        "smart_video_editing": "smart_video_editing",
        "smart-video-editing": "smart_video_editing",
        "video_editing": "smart_video_editing",
        "review": "task_review_control",
        "task_review_control": "task_review_control",
    }
    if explicit in aliases:
        return aliases[explicit]

    if data.get("action") in ("approve", "redraw", "reassemble", "cancel", "feedback"):
        return "task_review_control"

    if data.get("source_video_urls") or data.get("source_video_url") or data.get("source_video_rel_paths"):
        return "smart_video_editing"

    low = (text or "").lower()
    if any(
        k in low
        for k in (
            "智能剪辑",
            "素材剪辑",
            "精剪",
            "粗剪",
            "fcpxml",
            "premiere",
            "剪映工程",
            "剪辑单",
            "claude-video-editing",
            "smart-video-editing",
            "smart_video_editing",
        )
    ):
        return "smart_video_editing"
    if any(k in low for k in ("tiktok-product-video", "tiktok_product_video", "tk英文带货", "tk 英文带货", "英文实拍带货")):
        return "tiktok_product_video"
    if any(k in low for k in ("漫剧老李", "manju", "雨夜捡猫", "skill agent", "对话agent", "short-drama-video")):
        return "ai_video_skill_agent"
    if any(k in low for k in ("图文视频", "图文轮播", "slideshow", "卡片视频", "幻灯片")):
        return "slideshow_video"
    if any(k in low for k in ("剧情短剧", "短剧", "反转剧情", "多角色", "婆婆", "霸总", "情景剧")):
        return "product_short_drama" if has_images else "ai_video_skill_agent"
    if has_images or has_video or any(k in low for k in ("女主播", "带货", "口播", "单品", "种草")):
        return "single_product_ugc"
    return "ai_video_skill_agent"


async def _resolve_default_preferred_bgm_id(db: AsyncSession) -> int | None:
    rows = (
        await db.scalars(
            select(BgmTrack)
            .where(BgmTrack.is_active.is_(True), ~BgmTrack.mood_tag.startswith("sfx_"))
            .order_by(BgmTrack.id.asc())
        )
    ).all()
    for r in rows:
        if "轻快种草节拍" in (r.name or ""):
            return r.id
    for r in rows:
        if "俏皮轻快" in (r.name or ""):
            return r.id
    return rows[0].id if rows else None


async def _ingest_a2a_product_and_assets(
    db: AsyncSession,
    prompt_text: str,
    data: dict[str, Any],
    file_parts: list[dict[str, Any]],
    require_image_asset: bool,
) -> tuple[Product | None, str, str]:
    """
    将 A2A 传入的商品信息与 FilePart（图片/自定义主播照/实拍参考视频）落库到 Product & ProductAsset。
    返回：(product, reference_video_url, reference_video_usage)
    """
    storage = get_storage()
    existing_product_id = data.get("product_id")
    product: Product | None = None
    if existing_product_id is not None:
        product = await db.scalar(
            select(Product).options(selectinload(Product.assets)).where(Product.id == int(existing_product_id))
        )
        if not product:
            raise A2AError(f"指定的商品 product_id={existing_product_id} 不存在", code=-32602)

    # 汇总所有图片/视频来源（既支持标准 FilePart，也兼容 DataPart 里的 product_image_urls / host_portrait_url / reference_video_url）
    all_files: list[dict[str, Any]] = list(file_parts)
    for idx_u, img_u in enumerate(data.get("product_image_urls") or []):
        if isinstance(img_u, str) and img_u.strip():
            all_files.append(
                {
                    "uri": img_u.strip(),
                    "mimeType": "image/jpeg",
                    "name": f"product_{idx_u}.jpg",
                    "metadata": {"role": "main" if idx_u == 0 else "detail"},
                }
            )
    if isinstance(data.get("host_portrait_url"), str) and data["host_portrait_url"].strip():
        all_files.append(
            {
                "uri": data["host_portrait_url"].strip(),
                "mimeType": "image/jpeg",
                "name": "host_portrait.jpg",
                "metadata": {"role": "host_portrait"},
            }
        )
    if isinstance(data.get("reference_video_url"), str) and data["reference_video_url"].strip():
        all_files.append(
            {
                "uri": data["reference_video_url"].strip(),
                "mimeType": "video/mp4",
                "name": "reference_video.mp4",
                "metadata": {"role": "ref_video"},
            }
        )

    if not product and (all_files or require_image_asset or data.get("product_name")):
        prod_name = str(data.get("product_name") or "").strip()
        if not prod_name:
            first_line = (prompt_text or "").splitlines()[0].strip() if prompt_text else ""
            prod_name = first_line[:36] or "A2A 商品创作"
        sku = str(data.get("sku") or "").strip() or f"A2A-{uuid.uuid4().hex[:6].upper()}"
        product = Product(
            sku=sku,
            name=prod_name,
            category=str(data.get("category") or "A2A 电商视频"),
            description=str(data.get("product_description") or prompt_text or prod_name)[:1200],
            brand_guidelines=str(data.get("brand_guidelines") or ""),
        )
        db.add(product)
        await db.flush()

    ref_video_url = ""
    ref_video_usage = ""
    img_count = 0

    for idx, fobj in enumerate(all_files):
        raw_bytes: bytes | None = None
        mime = str(fobj.get("mimeType") or fobj.get("mime_type") or "").strip().lower()
        fname = str(fobj.get("name") or f"asset_{idx}")
        meta_role = str((fobj.get("metadata") or {}).get("role") or "").strip().lower()

        if fobj.get("bytes"):
            try:
                raw_bytes = base64.b64decode(str(fobj["bytes"]))
            except Exception as exc:
                raise A2AError(f"FilePart.bytes Base64 解码失败: {exc}", code=-32602) from exc
        elif fobj.get("uri"):
            is_vid_hint = mime.startswith("video/") or meta_role == "ref_video" or fname.lower().endswith((".mp4", ".mov", ".webm"))
            raw_bytes, dl_mime, dl_name = await _download_remote_file(
                str(fobj["uri"]),
                max_bytes=MAX_VIDEO_BYTES if is_vid_hint else MAX_IMAGE_BYTES,
            )
            if not mime or mime == "application/octet-stream":
                mime = dl_mime
            if fname.startswith("asset_"):
                fname = dl_name

        if not raw_bytes or product is None:
            continue

        is_video = mime.startswith("video/") or meta_role == "ref_video" or fname.lower().endswith((".mp4", ".mov", ".webm", ".mkv"))
        if is_video:
            if len(raw_bytes) > MAX_VIDEO_BYTES:
                raise A2AError("参考视频超过 100MB 限制", code=-32602)
            ext = Path(fname).suffix.lower()
            if ext not in (".mp4", ".mov", ".webm", ".m4v", ".mkv"):
                ext = ".mp4"
            rel_vid, _ = storage.save_bytes(
                "uploads",
                f"product_{product.id}",
                unique_filename("ref_video", ext),
                raw_bytes,
            )
            vid_abs = storage.resolve_local_path(rel_vid)
            db.add(
                ProductAsset(
                    product_id=product.id,
                    asset_role="ref_video",
                    original_filename=fname[:255],
                    local_path=rel_vid,
                    file_md5=hashlib.md5(raw_bytes).hexdigest(),
                    width=0,
                    height=0,
                    sort_order=90,
                )
            )
            await db.flush()
            try:
                frames_dir = vid_abs.parent / f"ref_frames_{uuid.uuid4().hex[:6]}"
                frame_paths, _ = extract_reference_video_keyframes(vid_abs, frames_dir, max_frames=6)
                ref_video_url = storage.to_media_url(rel_vid) or ""
                ref_video_usage = await analyze_reference_video_usage(
                    frame_paths=frame_paths,
                    product_name=product.name,
                    product_description=product.description,
                )
                for f_idx, fp in enumerate(frame_paths):
                    f_raw = fp.read_bytes()
                    f_norm, f_md5, fw, fh, _ = normalize_uploaded_image(f_raw)
                    f_rel, _ = storage.save_bytes(
                        "uploads",
                        f"product_{product.id}",
                        unique_filename(f"ref_vframe_{f_idx + 1}", ".jpg"),
                        f_norm,
                    )
                    db.add(
                        ProductAsset(
                            product_id=product.id,
                            asset_role="ref_video_frame",
                            original_filename=f"ref_video_frame_{f_idx + 1}.jpg",
                            local_path=f_rel,
                            file_md5=f_md5,
                            width=fw,
                            height=fh,
                            sort_order=50 + f_idx,
                        )
                    )
                await db.flush()
            except Exception as exc:
                logger.warning("A2A 参考视频抽帧解析失败，继续保留原视频路径: %s", exc)
            continue

        if len(raw_bytes) > MAX_IMAGE_BYTES:
            raise A2AError("参考图片超过 15MB 限制", code=-32602)
        try:
            norm_bytes, img_md5, w, h, _ = normalize_uploaded_image(raw_bytes)
        except Exception as exc:
            raise A2AError(f"无法解析上传图片 {fname}: {exc}", code=-32602) from exc

        is_host_img = (
            meta_role == "host_portrait"
            or any(k in fname.lower() for k in ("host_portrait", "host_", "presenter", "主播"))
        )
        role = "host_portrait" if is_host_img else (meta_role if meta_role in ("main", "detail", "front", "hero", "gallery") else ("main" if img_count == 0 else "detail"))
        rel_img, _ = storage.save_bytes(
            "uploads",
            f"product_{product.id}",
            unique_filename(f"a2a_{role}_{img_count}", ".jpg"),
            norm_bytes,
        )
        db.add(
            ProductAsset(
                product_id=product.id,
                asset_role=role,
                original_filename=fname[:255],
                local_path=rel_img,
                file_md5=img_md5,
                width=w,
                height=h,
                sort_order=99 if is_host_img else img_count,
            )
        )
        if not is_host_img:
            img_count += 1

    if product is not None:
        await db.flush()
        # 如果需要商品图但外部没上传任何图（且已有商品也没图），给出清晰参数提示
        prod_full = await db.scalar(
            select(Product).options(selectinload(Product.assets)).where(Product.id == product.id)
        )
        if prod_full is not None:
            product = prod_full
            has_usable_media = any(
                (a.asset_role or "").lower() not in ("host_portrait",)
                for a in (product.assets or [])
            )
            if require_image_asset and not has_usable_media:
                raise A2AError(
                    "该工作台至少需要提供 1 张商品实拍图（通过 FilePart 或 data.product_image_urls / data.product_id）",
                    code=-32602,
                )

    return product, ref_video_url, ref_video_usage


async def _ingest_a2a_smart_edit_media(
    data: dict[str, Any],
    file_parts: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], str | None, str | None, list[str]]:
    """
    将 A2A 传入的素材智能剪辑工坊媒体（原视频多段、可选 .srt 字幕、品牌 Logo、商品参考图）落地到 storage/smart_edit/uploads。
    同时兼容：
    - 标准 A2A FilePart（bytes Base64 或 uri 远程外链）
    - DataPart 中的 source_video_urls / source_video_url / source_video_rel_paths / srt_url / logo_url / product_image_urls
    返回：(source_videos_json, srt_rel_path, logo_rel_path, product_image_rel_paths)
    """
    storage = get_storage()
    src_videos: list[dict[str, Any]] = []
    srt_rel_path: str | None = str(data.get("srt_rel_path") or "").strip() or None
    logo_rel_path: str | None = str(data.get("logo_rel_path") or "").strip() or None
    product_image_rels: list[str] = [
        str(p).strip() for p in (data.get("product_image_rel_paths") or []) if str(p).strip()
    ]

    # 支持直接引用已上传到本系统的相对路径
    for rel in (data.get("source_video_rel_paths") or []):
        rel_str = str(rel or "").strip()
        if not rel_str:
            continue
        local_p = storage.resolve_local_path(rel_str)
        if not local_p.exists():
            raise A2AError(f"指定的原视频路径不存在: {rel_str}", code=-32602)
        dur = await asyncio.to_thread(probe_media_duration, local_p)
        meta = await asyncio.to_thread(probe_video_stream_metadata, local_p)
        if not meta.get("has_video") or dur <= 0.1:
            raise A2AError(f"无法读取有效视频流: {rel_str}", code=-32602)
        src_videos.append(
            {
                "index": len(src_videos),
                "filename": local_p.name,
                "rel_path": rel_str,
                "url": storage.to_media_url(rel_str),
                "duration_sec": round(dur, 2),
                "width": int(meta.get("width") or 0),
                "height": int(meta.get("height") or 0),
                "fps": float(meta.get("fps") or 30.0),
                "has_audio": bool(meta.get("has_audio")),
            }
        )

    all_files: list[dict[str, Any]] = list(file_parts)
    for idx_v, vid_u in enumerate(data.get("source_video_urls") or []):
        if isinstance(vid_u, str) and vid_u.strip():
            all_files.append(
                {
                    "uri": vid_u.strip(),
                    "mimeType": "video/mp4",
                    "name": f"source_{idx_v + 1}.mp4",
                    "metadata": {"role": "source_video"},
                }
            )
    if isinstance(data.get("source_video_url"), str) and data["source_video_url"].strip():
        all_files.append(
            {
                "uri": data["source_video_url"].strip(),
                "mimeType": "video/mp4",
                "name": "source_0.mp4",
                "metadata": {"role": "source_video"},
            }
        )
    if isinstance(data.get("srt_url"), str) and data["srt_url"].strip():
        all_files.append(
            {
                "uri": data["srt_url"].strip(),
                "mimeType": "text/plain",
                "name": "subtitles.srt",
                "metadata": {"role": "srt"},
            }
        )
    if isinstance(data.get("logo_url"), str) and data["logo_url"].strip():
        all_files.append(
            {
                "uri": data["logo_url"].strip(),
                "mimeType": "image/png",
                "name": "brand_logo.png",
                "metadata": {"role": "logo"},
            }
        )
    for idx_i, img_u in enumerate(data.get("product_image_urls") or []):
        if isinstance(img_u, str) and img_u.strip():
            all_files.append(
                {
                    "uri": img_u.strip(),
                    "mimeType": "image/jpeg",
                    "name": f"product_{idx_i}.jpg",
                    "metadata": {"role": "product_image"},
                }
            )

    for idx, fobj in enumerate(all_files):
        raw_bytes: bytes | None = None
        mime = str(fobj.get("mimeType") or fobj.get("mime_type") or "").strip().lower()
        fname = str(fobj.get("name") or f"smart_asset_{idx}")
        meta_role = str((fobj.get("metadata") or {}).get("role") or "").strip().lower()
        ext = Path(fname).suffix.lower()

        is_vid_hint = (
            mime.startswith("video/")
            or meta_role in ("source_video", "video", "raw_video", "input_video")
            or ext in (".mp4", ".mov", ".webm", ".m4v", ".mkv")
        )
        is_srt_hint = (
            meta_role in ("srt", "subtitle", "subtitles")
            or ext in (".srt", ".vtt")
            or mime in ("application/x-subrip", "text/vtt")
        )
        is_logo_hint = meta_role == "logo" or "logo" in fname.lower()

        if fobj.get("bytes"):
            try:
                raw_bytes = base64.b64decode(str(fobj["bytes"]))
            except Exception as exc:
                raise A2AError(f"FilePart.bytes Base64 解码失败: {exc}", code=-32602) from exc
        elif fobj.get("uri"):
            raw_bytes, dl_mime, dl_name = await _download_remote_file(
                str(fobj["uri"]),
                max_bytes=MAX_VIDEO_BYTES if is_vid_hint else MAX_IMAGE_BYTES,
            )
            if not mime or mime == "application/octet-stream":
                mime = dl_mime
            if fname.startswith("smart_asset_"):
                fname = dl_name
                ext = Path(fname).suffix.lower()

        if not raw_bytes:
            continue

        is_video = (
            is_vid_hint
            or mime.startswith("video/")
            or ext in (".mp4", ".mov", ".webm", ".m4v", ".mkv")
        )
        if is_video:
            if len(raw_bytes) > MAX_VIDEO_BYTES:
                raise A2AError("导入的原视频超过 100MB 限制", code=-32602)
            v_ext = ext if ext in (".mp4", ".mov", ".webm", ".m4v", ".mkv") else ".mp4"
            rel_path, _ = storage.save_bytes(
                "smart_edit",
                "uploads/videos",
                unique_filename(Path(fname).stem[:24] or f"a2a_vid_{idx}", v_ext),
                raw_bytes,
            )
            local_p = storage.resolve_local_path(rel_path)
            dur = await asyncio.to_thread(probe_media_duration, local_p)
            meta = await asyncio.to_thread(probe_video_stream_metadata, local_p)
            if not meta.get("has_video") or dur <= 0.1:
                local_p.unlink(missing_ok=True)
                raise A2AError(f"无法读取有效视频流: {fname}", code=-32602)
            src_videos.append(
                {
                    "index": len(src_videos),
                    "filename": fname[:255],
                    "rel_path": rel_path,
                    "url": storage.to_media_url(rel_path),
                    "duration_sec": round(dur, 2),
                    "width": int(meta.get("width") or 0),
                    "height": int(meta.get("height") or 0),
                    "fps": float(meta.get("fps") or 30.0),
                    "has_audio": bool(meta.get("has_audio")),
                }
            )
        elif is_srt_hint or (mime.startswith("text/") and ext in (".srt", ".vtt", ".txt")):
            s_ext = ext if ext in (".srt", ".vtt", ".txt") else ".srt"
            rel_path, _ = storage.save_bytes(
                "smart_edit",
                "uploads/subtitles",
                unique_filename(Path(fname).stem[:24] or "a2a_sub", s_ext),
                raw_bytes,
            )
            srt_rel_path = rel_path
        elif is_logo_hint:
            if len(raw_bytes) > MAX_IMAGE_BYTES:
                raise A2AError("品牌 Logo 图片超过 15MB 限制", code=-32602)
            if ext == ".png" or mime == "image/png":
                rel_path, _ = storage.save_bytes(
                    "smart_edit",
                    "uploads/logos",
                    unique_filename(Path(fname).stem[:24] or "a2a_logo", ".png"),
                    raw_bytes,
                )
            else:
                norm_bytes, _md5, _w, _h, norm_ext = normalize_uploaded_image(raw_bytes)
                rel_path, _ = storage.save_bytes(
                    "smart_edit",
                    "uploads/logos",
                    unique_filename(Path(fname).stem[:24] or "a2a_logo", norm_ext),
                    norm_bytes,
                )
            logo_rel_path = rel_path
        else:
            if len(raw_bytes) > MAX_IMAGE_BYTES:
                raise A2AError("参考图片超过 15MB 限制", code=-32602)
            norm_bytes, _md5, _w, _h, norm_ext = normalize_uploaded_image(raw_bytes)
            rel_path, _ = storage.save_bytes(
                "smart_edit",
                "uploads/product_image",
                unique_filename(Path(fname).stem[:24] or f"a2a_prod_{idx}", norm_ext),
                norm_bytes,
            )
            product_image_rels.append(rel_path)

    if not src_videos:
        raise A2AError(
            "调用 smart_video_editing（素材智能剪辑工坊）至少需要提供 1 段原视频（通过 FilePart 或 data.source_video_urls / data.source_video_url / data.source_video_rel_paths）",
            code=-32602,
        )

    return src_videos, srt_rel_path, logo_rel_path, product_image_rels


async def _enforce_rate_limit(db: AsyncSession, caller_name: str) -> None:
    limit = int(get_settings().a2a_max_tasks_per_hour or 0)
    if limit <= 0:
        return
    cutoff = datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=1)
    cnt = await db.scalar(
        select(func.count(A2ATaskBinding.a2a_task_id)).where(
            A2ATaskBinding.caller_name == caller_name,
            A2ATaskBinding.created_at >= cutoff,
        )
    )
    if int(cnt or 0) >= limit:
        raise A2AError(
            f"调用方 {caller_name} 已达每小时最大任务数上限（{limit} 条/小时），请稍后重试",
            code=-32029,
        )


def _map_internal_to_a2a_state(
    task: VideoTask | None,
    run: AgentRun | None,
    smart_job: SmartEditJob | None = None,
) -> tuple[str, int, str]:
    """将内部 VideoTask / AgentRun / SmartEditJob 状态 1:1 映射为标准 A2A TaskState。"""
    if smart_job is not None:
        sst = (smart_job.status or "ANALYZING").upper()
        pct = int(smart_job.progress_pct or 0)
        msg = smart_job.progress_message or sst
        if sst in ("ANALYZING", "RENDERING"):
            return "working", pct, msg
        if sst == "SCRIPT_READY":
            return "input-required", max(pct, 45), msg
        if sst == "COMPLETED":
            return "completed", 100, msg
        if sst == "FAILED":
            return "failed", pct, smart_job.error_message or msg
        if sst in ("CANCELED", "CANCELLED"):
            return "canceled", pct, msg
        return "working", pct, msg

    if task is not None:
        st = (task.status or "PENDING").upper()
        pct = int(task.progress_pct or 0)
        msg = task.progress_message or st
        if st == "PENDING":
            return "submitted", pct, msg
        if st in ("SCRIPTING", "CASTING_GEN", "KEYFRAME_GEN", "VIDEO_GEN", "POST_PROCESS"):
            return "working", pct, msg
        if st in ("WAIT_CASTING", "WAIT_REVIEW"):
            return "input-required", pct, msg
        if st == "COMPLETED":
            return "completed", 100, msg
        if st == "FAILED":
            return "failed", pct, task.error_message or msg
        if st in ("CANCELED", "CANCELLED"):
            return "canceled", pct, msg
        return "working", pct, msg

    if run is not None:
        rst = (run.status or "RUNNING").upper()
        stage = getattr(run, "current_stage", "") or "init"
        if rst == "PLANNED":
            return "submitted", 10, f"Skill Agent 已完成规划（{run.selected_skill}）"
        if rst == "WAITING_CONFIRM":
            return "input-required", 35, f"Skill Agent ({run.selected_skill}) 等待确认剧本/音色选项后开拍"
        if rst in ("RUNNING", "RENDERING"):
            return "working", 60, f"Skill Agent ({run.selected_skill}) 正在执行阶段：{stage}"
        if rst == "COMPLETED":
            return "completed", 100, f"Skill Agent ({run.selected_skill}) 成片制作完成"
        if rst == "FAILED":
            return "failed", 0, f"Skill Agent ({run.selected_skill}) 执行失败"
        if rst in ("CANCELED", "CANCELLED"):
            return "canceled", 0, "任务已取消"
        return "working", 50, f"Skill Agent 执行中：{stage}"

    return "failed", 0, "未找到关联的底层视频任务"


async def serialize_a2a_task(
    db: AsyncSession,
    binding: A2ATaskBinding,
    base_url: str,
) -> dict[str, Any]:
    """将 A2ATaskBinding + 底层 VideoTask / AgentRun / SmartEditJob 序列化为标准 Google A2A Task JSON。"""
    pub = resolve_public_base_url(base_url)
    web = resolve_web_base_url(base_url)

    smart_job: SmartEditJob | None = None
    if binding.smart_edit_job_id:
        smart_job = await db.scalar(select(SmartEditJob).where(SmartEditJob.id == binding.smart_edit_job_id))

    task: VideoTask | None = None
    if binding.video_task_id:
        task = await db.scalar(
            select(VideoTask)
            .options(
                selectinload(VideoTask.product).selectinload(Product.assets),
                selectinload(VideoTask.shots),
                selectinload(VideoTask.characters),
                selectinload(VideoTask.locations),
            )
            .where(VideoTask.id == binding.video_task_id)
        )

    run: AgentRun | None = None
    if binding.agent_run_id:
        run = await db.scalar(select(AgentRun).where(AgentRun.id == binding.agent_run_id))
        if run is not None:
            await sync_legacy_agent_run_status(db, [run])
            if task is None and run.task_id:
                task = await db.scalar(
                    select(VideoTask)
                    .options(
                        selectinload(VideoTask.product).selectinload(Product.assets),
                        selectinload(VideoTask.shots),
                        selectinload(VideoTask.characters),
                        selectinload(VideoTask.locations),
                    )
                    .where(VideoTask.id == run.task_id)
                )

    a2a_state, pct, msg = _map_internal_to_a2a_state(task, run, smart_job=smart_job)
    artifacts: list[dict[str, Any]] = []

    # 1) 成片视频 Artifact（公网绝对 MP4 URL）
    final_video_url: str | None = None
    final_duration: float | None = None
    qc_report: dict[str, Any] = {}
    sheet_url: str | None = None
    smart_deliverables_urls: dict[str, str] = {}

    if smart_job is not None:
        qc_report = dict(smart_job.qc_report_json or {})
        if smart_job.output_video_path:
            final_video_url = to_public_media_url(smart_job.output_video_path, pub)
        if smart_job.output_duration_sec is not None:
            final_duration = float(smart_job.output_duration_sec)
        if qc_report.get("contact_sheet_url"):
            sheet_url = to_public_media_url(str(qc_report["contact_sheet_url"]), pub)
        deliver = smart_job.deliverables_json or {}
        if smart_job.rough_cut_path:
            u = to_public_media_url(smart_job.rough_cut_path, pub)
            if u:
                smart_deliverables_urls["rough_cut_url"] = u
        for rel_key, out_key in (
            ("fcpxml_rel_path", "fcpxml_url"),
            ("premiere_xml_rel_path", "premiere_xml_url"),
            ("cut_sheet_rel_path", "cut_sheet_url"),
            ("broll_sheet_rel_path", "broll_sheet_url"),
            ("publish_info_rel_path", "publish_info_url"),
        ):
            if deliver.get(rel_key):
                u = to_public_media_url(str(deliver[rel_key]), pub)
                if u:
                    smart_deliverables_urls[out_key] = u
    elif task is not None:
        vc = task.voice_config_json or {}
        qc_report = dict(vc.get("_qc_report") or {})
        if task.output_video_path:
            final_video_url = to_public_media_url(task.output_video_path, pub)
        if task.output_duration_sec is not None:
            final_duration = float(task.output_duration_sec)
        if qc_report.get("contact_sheet_url"):
            sheet_url = to_public_media_url(str(qc_report["contact_sheet_url"]), pub)
    elif run is not None:
        qa = dict(run.qa_report_json or {})
        deliverables = qa.get("deliverables")
        if isinstance(deliverables, list) and deliverables:
            public_deliverables: list[dict[str, Any]] = []
            for d in deliverables:
                if not isinstance(d, dict):
                    continue
                item = dict(d)
                for url_key in ("video_url", "preview_url", "cover_url", "contact_sheet_url"):
                    if item.get(url_key):
                        item[url_key] = to_public_media_url(str(item[url_key]), pub)
                public_deliverables.append(item)
            primary = next((d for d in public_deliverables if d.get("kind") == "organic"), public_deliverables[0])
            if primary.get("video_url"):
                final_video_url = str(primary["video_url"])
            if primary.get("duration_sec") is not None:
                final_duration = float(primary["duration_sec"])
            if primary.get("contact_sheet_url"):
                sheet_url = str(primary["contact_sheet_url"])
            qa["deliverables"] = public_deliverables
            if qa.get("posting_pack_url"):
                qa["posting_pack_url"] = to_public_media_url(str(qa["posting_pack_url"]), pub)
            artifacts.append(
                {
                    "artifactId": f"{binding.a2a_task_id}-tiktok-deliverables",
                    "name": "tiktok_deliverables",
                    "description": "TK 英文实拍带货多版本成片、封面、接触表与英文发布文案清单",
                    "parts": [
                        {
                            "kind": "data",
                            "type": "data",
                            "data": {
                                "deliverables": public_deliverables,
                                "posting_pack_url": qa.get("posting_pack_url"),
                                "warnings": qa.get("warnings") or [],
                            },
                        }
                    ],
                }
            )
            if qa.get("posting_pack_url"):
                artifacts.append(
                    {
                        "artifactId": f"{binding.a2a_task_id}-posting-pack",
                        "name": "posting_pack",
                        "description": "TK 英文发布文案、标签与旁白脚本",
                        "parts": [
                            {
                                "kind": "file",
                                "type": "file",
                                "file": {
                                    "name": "posting-pack.txt",
                                    "mimeType": "text/plain",
                                    "uri": str(qa["posting_pack_url"]),
                                },
                            }
                        ],
                    }
                )
        else:
            if qa.get("output_video_url"):
                final_video_url = to_public_media_url(str(qa["output_video_url"]), pub)
            elif qa.get("output_video_path"):
                p = Path(str(qa["output_video_path"]))
                storage = get_storage()
                try:
                    rel = p.resolve().relative_to(storage.root_dir.resolve()).as_posix()
                    final_video_url = to_public_media_url(rel, pub)
                except Exception:
                    pass
            if qa.get("video_duration_sec") is not None:
                final_duration = float(qa["video_duration_sec"])
        qc_report = qa

    if final_video_url:
        artifacts.append(
            {
                "artifactId": f"{binding.a2a_task_id}-video",
                "name": "final_video",
                "description": "最终渲染完成的短视频成片（MP4，含音频、字幕与 BGM）",
                "parts": [
                    {
                        "kind": "file",
                        "type": "file",
                        "file": {
                            "name": Path(urlparse(final_video_url).path).name or "final_video.mp4",
                            "mimeType": "video/mp4",
                            "uri": final_video_url,
                        },
                    }
                ],
            }
        )

    if sheet_url:
        artifacts.append(
            {
                "artifactId": f"{binding.a2a_task_id}-qc-sheet",
                "name": "qc_contact_sheet",
                "description": "FFmpeg 自动抽帧总览质检接触表（Contact Sheet）",
                "parts": [
                    {
                        "kind": "file",
                        "type": "file",
                        "file": {
                            "name": "qc_contact_sheet.jpg",
                            "mimeType": "image/jpeg",
                            "uri": sheet_url,
                        },
                    }
                ],
            }
        )

    if smart_deliverables_urls:
        eng_parts: list[dict[str, Any]] = []
        file_specs = [
            ("rough_cut_url", "rough_cut.mp4", "video/mp4"),
            ("fcpxml_url", "timeline.fcpxml", "application/xml"),
            ("premiere_xml_url", "timeline_premiere.xml", "application/xml"),
            ("cut_sheet_url", "cut_sheet.md", "text/markdown"),
            ("broll_sheet_url", "broll_sheet.md", "text/markdown"),
            ("publish_info_url", "publish_info.txt", "text/plain"),
        ]
        for key_u, fname_u, mime_u in file_specs:
            if smart_deliverables_urls.get(key_u):
                eng_parts.append(
                    {
                        "kind": "file",
                        "type": "file",
                        "file": {
                            "name": fname_u,
                            "mimeType": mime_u,
                            "uri": smart_deliverables_urls[key_u],
                        },
                        "metadata": {"deliverable_key": key_u},
                    }
                )
        if eng_parts:
            artifacts.append(
                {
                    "artifactId": f"{binding.a2a_task_id}-smart-edit-deliverables",
                    "name": "smart_edit_deliverables",
                    "description": "素材智能剪辑工坊全套工程与文档交付件（粗剪 MP4 / 剪映 FCPXML / Premiere XML / 剪辑单 / 章节文案）",
                    "parts": eng_parts,
                }
            )

    # 2) 待审片（input-required）时返回定妆照 / 首尾关键帧 / 智能剪辑 EDL 脚本或交互提问，方便 Grok Bot 展示给人类确认
    if a2a_state == "input-required":
        preview_parts: list[dict[str, Any]] = []
        if smart_job is not None:
            plan = dict(smart_job.script_plan_json or {})
            preview_parts.append(
                {
                    "kind": "data",
                    "type": "data",
                    "data": {
                        "smart_edit_job_id": smart_job.id,
                        "main_title": plan.get("main_title") or smart_job.title,
                        "summary_copy": plan.get("summary_copy") or "",
                        "audio_mode_resolved": plan.get("audio_mode_resolved") or smart_job.audio_mode,
                        "edl_segments": plan.get("edl_segments") or [],
                        "chapters": plan.get("chapters") or [],
                    },
                }
            )
        if task is not None:
            vc = task.voice_config_json or {}
            if vc.get("host_portrait_url"):
                u = to_public_media_url(str(vc["host_portrait_url"]), pub)
                if u:
                    preview_parts.append(
                        {
                            "kind": "file",
                            "type": "file",
                            "file": {"name": "host_portrait.jpg", "mimeType": "image/jpeg", "uri": u},
                            "metadata": {"role": "host_portrait"},
                        }
                    )
            for s in sorted(task.shots or [], key=lambda x: x.shot_index):
                if s.first_frame_path:
                    u = to_public_media_url(s.first_frame_path, pub)
                    if u:
                        preview_parts.append(
                            {
                                "kind": "file",
                                "type": "file",
                                "file": {"name": f"shot_{s.shot_index}_first.jpg", "mimeType": "image/jpeg", "uri": u},
                                "metadata": {"shot_index": s.shot_index, "frame": "first", "narration": s.narration_text},
                            }
                        )
        if run is not None and run.pending_questions_json:
            preview_parts.append(
                {
                    "kind": "data",
                    "type": "data",
                    "data": {"pending_questions": run.pending_questions_json},
                }
            )
        if preview_parts:
            artifacts.append(
                {
                    "artifactId": f"{binding.a2a_task_id}-review-assets",
                    "name": "review_preview",
                    "description": "待人工审片确认的关键帧/定妆照或交互选项；回复「确认放行」即可继续渲染",
                    "parts": preview_parts,
                }
            )

    # 3) 始终附加结构化交付摘要 DataPart（便于 Grok Bot 精准解析状态、费用、网页直达链接与分镜）
    if smart_job is not None:
        web_url = f"{web}/smart-edit?job={smart_job.id}"
    elif task is not None and (task.task_mode or "") == "drama_story":
        web_url = f"{web}/drama/{task.id}"
    elif task is not None:
        web_url = f"{web}/tasks/{task.id}"
    elif run is not None:
        web_url = f"{web}/agent"
    else:
        web_url = web

    summary_data: dict[str, Any] = {
        "a2a_task_id": binding.a2a_task_id,
        "context_id": binding.context_id,
        "skill_id": binding.skill_id,
        "caller_name": binding.caller_name,
        "state": a2a_state,
        "progress_pct": pct,
        "progress_message": msg,
        "video_task_id": task.id if task else binding.video_task_id,
        "agent_run_id": run.id if run else binding.agent_run_id,
        "smart_edit_job_id": smart_job.id if smart_job else binding.smart_edit_job_id,
        "internal_status": (
            smart_job.status if smart_job else (task.status if task else (run.status if run else "UNKNOWN"))
        ),
        "output_video_url": final_video_url,
        "contact_sheet_url": sheet_url,
        "duration_sec": final_duration,
        "actual_cost_usd": float(task.actual_cost_usd) if task else 0.0,
        "estimated_cost_usd": float(task.estimated_cost_usd) if task else 0.0,
        "web_detail_url": web_url,
        "qc_passed": qc_report.get("passed") if isinstance(qc_report, dict) else None,
        "integrated_lufs": qc_report.get("integrated_lufs") if isinstance(qc_report, dict) else None,
    }
    if smart_deliverables_urls:
        summary_data["smart_edit_deliverables"] = smart_deliverables_urls
    if smart_job is not None:
        plan_s = smart_job.script_plan_json or {}
        summary_data["edl_segment_count"] = len(plan_s.get("edl_segments") or [])
        summary_data["main_title"] = plan_s.get("main_title") or smart_job.title
    if task is not None and task.shots:
        summary_data["shots"] = [
            {
                "shot_index": s.shot_index,
                "render_mode": s.render_mode,
                "status": s.status,
                "narration_text": s.narration_text,
                "first_frame_url": to_public_media_url(s.first_frame_path, pub),
                "clip_video_url": to_public_media_url(s.clip_video_path, pub),
            }
            for s in sorted(task.shots, key=lambda x: x.shot_index)
        ]

    artifacts.append(
        {
            "artifactId": f"{binding.a2a_task_id}-summary",
            "name": "delivery_summary",
            "description": "任务实时进度、费用、质检指标与前端详情页链接",
            "parts": [{"kind": "data", "type": "data", "data": summary_data}],
        }
    )

    status_message = {
        "role": "agent",
        "messageId": f"msg-{uuid.uuid4().hex[:12]}",
        "parts": [
            {"kind": "text", "type": "text", "text": f"[{a2a_state} · {pct}%] {msg}" + (f"\n成片地址：{final_video_url}" if final_video_url else "")},
            {"kind": "data", "type": "data", "data": summary_data},
        ],
    }

    return {
        "id": binding.a2a_task_id,
        "contextId": binding.context_id,
        "kind": "task",
        "status": {
            "state": a2a_state,
            "timestamp": _now_iso(),
            "message": status_message,
        },
        "artifacts": artifacts,
        "history": list(binding.history_json or []),
        "metadata": {
            "skill_id": binding.skill_id,
            "caller_name": binding.caller_name,
            "video_task_id": task.id if task else binding.video_task_id,
            "agent_run_id": run.id if run else binding.agent_run_id,
            "smart_edit_job_id": smart_job.id if smart_job else binding.smart_edit_job_id,
            "web_detail_url": web_url,
            "push_notification_configured": bool(binding.push_webhook_url),
        },
    }


async def _handle_existing_task_followup(
    db: AsyncSession,
    binding: A2ATaskBinding,
    text: str,
    data: dict[str, Any],
    base_url: str,
) -> dict[str, Any]:
    """处理发往已有 A2A taskId 的多轮控制指令：审片放行、单镜重绘、零成本重装、交互式回复或取消。"""
    low = (text or "").lower()
    action = str(data.get("action") or "").strip().lower()
    if not action:
        if any(k in low for k in ("取消", "终止", "cancel", "stop")):
            action = "cancel"
        elif any(k in low for k in ("重绘", "重画", "redraw")):
            action = "redraw"
        elif any(k in low for k in ("重新合成", "重装", "reassemble")):
            action = "reassemble"
        elif any(k in low for k in ("放行", "确认", "通过", "开始生成", "approve", "proceed", "ok")):
            action = "approve"
        else:
            action = "reply"

    # 0) 素材智能剪辑工坊 (SmartEditJob) 多轮控制：放行渲染 / 自然语言修订剪辑单 / 重新合成 / 取消
    if binding.smart_edit_job_id:
        sjob = await db.scalar(select(SmartEditJob).where(SmartEditJob.id == binding.smart_edit_job_id))
        if not sjob:
            raise A2AError(f"关联的智能剪辑任务 #{binding.smart_edit_job_id} 不存在", code=-32001)
        compose_engine = str(data.get("compose_engine") or "auto").strip().lower()
        if action == "cancel":
            if sjob.status not in ("COMPLETED", "FAILED"):
                sjob.status = "CANCELED"
                sjob.progress_message = "已由 A2A Agent 取消智能剪辑任务"
                await db.commit()
            return await serialize_a2a_task(db, binding, base_url)
        if action in ("approve", "reassemble"):
            if bool(data.get("sync", False)):
                done_job = await render_smart_edit_job(db, sjob.id, compose_engine=compose_engine)
                if done_job.task_id and not binding.video_task_id:
                    binding.video_task_id = done_job.task_id
                    await db.commit()
                return await serialize_a2a_task(db, binding, base_url)
            sjob.status = "RENDERING"
            sjob.progress_pct = 55
            sjob.progress_message = "已由 A2A Agent 确认放行，正在执行智能剪辑渲染与交付件导出..."
            sjob.error_message = None
            await db.commit()
            asyncio.create_task(
                run_smart_edit_background_render(sjob.id, compose_engine=compose_engine),
                name=f"a2a-smart-edit-render-{sjob.id}",
            )
            return await serialize_a2a_task(db, binding, base_url)
        # 自然语言反馈修订剪辑脚本/EDL（如“删掉第2段”、“把第1段卖点改成超静音”）
        feedback_text = str(data.get("feedback") or text or "").strip()
        if feedback_text:
            await apply_feedback_to_smart_script(db, sjob.id, feedback_text)
            if bool(data.get("auto_render", False)):
                if bool(data.get("sync", False)):
                    await render_smart_edit_job(db, sjob.id, compose_engine=compose_engine)
                else:
                    sjob.status = "RENDERING"
                    sjob.progress_pct = 55
                    sjob.progress_message = "已根据反馈修订 EDL，正在自动渲染成片..."
                    await db.commit()
                    asyncio.create_task(
                        run_smart_edit_background_render(sjob.id, compose_engine=compose_engine),
                        name=f"a2a-smart-edit-render-{sjob.id}",
                    )
        return await serialize_a2a_task(db, binding, base_url)

    # 1) 交互式 Skill Agent 会话回复
    if binding.agent_run_id and action in ("approve", "reply") and not binding.video_task_id:
        run = await db.scalar(select(AgentRun).where(AgentRun.id == binding.agent_run_id))
        if run and run.status == "WAITING_CONFIRM":
            engine = ConversationalShortDramaEngine()
            answers = dict(data.get("answers") or {}) if isinstance(data.get("answers"), dict) else {}
            if run.skill_mode == "tiktok_real_product" and data.get("tiktok_cuts") in ("both", "organic", "ad"):
                answers["tiktok_cuts"] = str(data["tiktok_cuts"])
            if not answers and action == "approve":
                # 自动采用每个待确认问题的推荐默认项
                for q in (run.pending_questions_json or []):
                    qid = q.get("id")
                    opts = q.get("options") or []
                    if qid and opts:
                        first_opt = opts[0]
                        answers[qid] = first_opt.get("value") if isinstance(first_opt, dict) else first_opt
            reply_msg = "" if (run.skill_mode == "tiktok_real_product" and action == "approve" and answers) else (text or "确认方案，立即开始渲染成片")
            updated_run = await engine.handle_reply(
                db=db,
                run_id=run.id,
                message=reply_msg,
                answers=answers,
                sync=bool(data.get("sync", False)),
            )
            if updated_run.task_id and not binding.video_task_id:
                binding.video_task_id = updated_run.task_id
            await db.commit()
            return await serialize_a2a_task(db, binding, base_url)

    # 2) 底层 VideoTask 审片放行 / 重绘 / 重装 / 取消
    if binding.video_task_id:
        task = await db.scalar(
            select(VideoTask).options(selectinload(VideoTask.shots)).where(VideoTask.id == binding.video_task_id)
        )
        if not task:
            raise A2AError(f"关联的视频任务 #{binding.video_task_id} 不存在", code=-32001)

        if action == "approve":
            if task.status == "WAIT_CASTING":
                task.status = "KEYFRAME_GEN"
                task.progress_message = "已由 A2A Agent 确认定妆照，继续锁定分镜首尾帧"
                await db.commit()
            elif task.status == "WAIT_REVIEW":
                task.status = "VIDEO_GEN"
                task.progress_message = "已由 A2A Agent 审帧放行，排队生成视频片段与成片总装"
                await db.commit()
        elif action == "redraw":
            shot_idx = int(data.get("shot_index") or 1)
            if "shot_index" not in data:
                m = re.search(r"镜头\s*(\d+)|shot\s*(\d+)", text or "", flags=re.I)
                if m:
                    shot_idx = int(m.group(1) or m.group(2))
            shot = next((s for s in task.shots if s.shot_index == shot_idx), None)
            if not shot:
                raise A2AError(f"未找到镜头 {shot_idx}", code=-32602)
            frame_type = str(data.get("frame_type") or ("last" if "尾帧" in (text or "") else "first"))
            instruction = str(data.get("instruction") or text or "优化构图与商品清晰度")
            await redraw_single_keyframe(db, task.id, shot.id, frame_type, instruction)
        elif action == "reassemble":
            compose_engine = str(data.get("compose_engine") or "hyperframes").lower()
            vc = dict(task.voice_config_json or {})
            vc["compose_engine"] = compose_engine
            vc["_force_hyperframes"] = compose_engine == "hyperframes"
            task.voice_config_json = vc
            task.status = "POST_PROCESS"
            task.progress_pct = 86
            task.progress_message = f"已由 A2A Agent 触发 {compose_engine} 零成本重新合成"
            await db.commit()
        elif action == "cancel":
            task.status = "CANCELED"
            task.progress_message = "已由 A2A Agent 取消任务"
            await db.commit()

    return await serialize_a2a_task(db, binding, base_url)


async def handle_a2a_message_send(
    db: AsyncSession,
    params: dict[str, Any],
    caller_name: str,
    base_url: str,
) -> dict[str, Any]:
    """处理标准 Google A2A `message/send` 请求（支持新建四大工作台任务或对已有任务多轮控制）。"""
    settings = get_settings()
    message = params.get("message") or {}
    if not isinstance(message, dict):
        raise A2AError("缺少有效的 params.message 对象", code=-32602)

    config = params.get("configuration") or {}
    push_cfg = config.get("pushNotificationConfig") or {}
    text, data, file_parts = _extract_message_parts(message)

    incoming_task_id = str(
        message.get("taskId") or params.get("id") or data.get("a2a_task_id") or data.get("task_id") or ""
    ).strip()
    incoming_ctx_id = str(message.get("contextId") or data.get("context_id") or "").strip()

    # 若指定了已有 taskId，走多轮控制（审片放行 / 重绘 / 重装 / 取消）
    if incoming_task_id:
        existing = await db.scalar(select(A2ATaskBinding).where(A2ATaskBinding.a2a_task_id == incoming_task_id))
        if existing:
            hist = list(existing.history_json or [])
            hist.append(
                {
                    "role": "user",
                    "messageId": message.get("messageId") or f"u-{uuid.uuid4().hex[:10]}",
                    "parts": [{"kind": "text", "type": "text", "text": text}] if text else [],
                }
            )
            existing.history_json = hist[-20:]
            if isinstance(push_cfg, dict) and push_cfg.get("url"):
                existing.push_webhook_url = str(push_cfg["url"]).strip()
                existing.push_token = str(push_cfg.get("token") or "").strip() or None
            await db.commit()
            return await _handle_existing_task_followup(db, existing, text, data, base_url)

    # 创建新任务前执行频控保护
    await _enforce_rate_limit(db, caller_name)

    has_images = bool(data.get("product_image_urls") or data.get("product_id")) or any(
        not str(f.get("mimeType") or "").startswith("video/") for f in file_parts
    )
    has_video = bool(data.get("reference_video_url")) or any(
        str(f.get("mimeType") or "").startswith("video/") for f in file_parts
    )
    skill_id = _infer_skill_id(text, data, has_images=has_images, has_video=has_video)

    # 默认全自动直出成片（auto_approve=True，除非调用方显式传 False）
    auto_approve = (
        bool(data["auto_approve"])
        if "auto_approve" in data
        else bool(settings.a2a_default_auto_approve)
    )
    require_review = not auto_approve

    platform = str(data.get("platform") or settings.default_platform or "douyin")
    language = str(data.get("language") or ("en-US" if platform == "tiktok" else "zh-CN"))
    aspect_ratio = str(data.get("aspect_ratio") or settings.default_aspect_ratio or "9:16")
    resolution = str(data.get("resolution") or settings.default_resolution or "720p")
    billing_tier = str(data.get("billing_tier") or settings.default_billing_tier or "batch")
    video_provider = settings.resolve_video_provider(data.get("video_provider"))
    tts_engine = settings.resolve_tts_engine(data.get("tts_engine"))
    default_bgm_id = await _resolve_default_preferred_bgm_id(db)

    video_task_id: int | None = None
    agent_run_id: int | None = None
    smart_edit_job_id: int | None = None

    # ------------------------------------------------------------------
    # Skill 1: 图文视频工坊 (slideshow_video)
    # ------------------------------------------------------------------
    if skill_id == "slideshow_video":
        product, _, _ = await _ingest_a2a_product_and_assets(
            db, text, data, file_parts, require_image_asset=True
        )
        assert product is not None
        slide_count = max(3, min(10, int(data.get("slide_count") or 5)))
        slide_dur = max(2, min(8, int(data.get("slide_duration_sec") or 3)))
        est = estimate_cost(
            render_strategy="slideshow_only",
            resolution=resolution,
            billing_tier=billing_tier,
            shot_count=slide_count,
            task_count=1,
        )
        bgm_mode = str(data.get("bgm_mode") or ("specific_track" if default_bgm_id else "mood_auto"))
        bgm_track_id = data.get("bgm_track_id") or (default_bgm_id if bgm_mode == "specific_track" else None)
        task = VideoTask(
            product_id=product.id,
            title=f"[A2A图文] {product.name}"[:128],
            platform=platform,
            language=language,
            aspect_ratio=aspect_ratio,
            resolution=resolution,
            billing_tier=billing_tier,
            render_strategy="slideshow_only",
            require_frame_review=require_review,
            require_casting_review=False,
            task_mode="standard_ecom",
            input_mode="custom_script" if data.get("user_script") else "auto_script",
            user_script=str(data.get("user_script") or text or ""),
            voice_config_json={
                "enable_tts": bool(data.get("enable_tts", False)),
                "tts_engine": tts_engine,
                "voice_name": str(data.get("voice_name") or "Chinese (Mandarin)_Crisp_Girl"),
                "rate": str(data.get("rate") or "+5%"),
                "enable_subtitles": bool(data.get("enable_subtitles", True)),
                "bgm_mode": bgm_mode,
                "bgm_mood": str(data.get("bgm_mood") or "quirky_twist"),
                "bgm_track_id": bgm_track_id,
                "enable_sfx": bool(data.get("enable_sfx", True)),
                "sfx_preset": str(data.get("sfx_preset") or "subtle"),
                "slide_count": slide_count,
                "slide_duration_sec": slide_dur,
                "visual_style": str(data.get("visual_style") or "cream_minimal"),
                "transition_style": str(data.get("transition_style") or "fade"),
                "compose_engine": str(data.get("compose_engine") or "hyperframes"),
                "_a2a_caller": caller_name,
            },
            estimated_cost_usd=Decimal(f"{est.per_task_usd:.4f}"),
            status="PENDING",
            progress_pct=0,
            progress_message=f"已由 {caller_name} 通过 A2A 创建图文视频任务，等待异步渲染",
        )
        db.add(task)
        await db.flush()
        video_task_id = task.id

    # ------------------------------------------------------------------
    # Skill 2: 单品视频创作工作台 (single_product_ugc)
    # ------------------------------------------------------------------
    elif skill_id == "single_product_ugc":
        product, ref_vid_url, ref_vid_usage = await _ingest_a2a_product_and_assets(
            db, text, data, file_parts, require_image_asset=True
        )
        assert product is not None
        presentation_mode = str(data.get("presentation_mode") or "female_host_ugc").strip().lower()
        if presentation_mode not in ("female_host_ugc", "product_showcase"):
            presentation_mode = "female_host_ugc"
        host_preset_id = str(data.get("host_preset_id") or "crisp_influencer")
        preset = get_host_preset(host_preset_id)
        aroll_ai_video = bool(data.get("aroll_ai_video", True))
        audio_sync_mode = str(
            data.get("audio_sync_mode")
            or ("native_audio" if (presentation_mode == "female_host_ugc" and aroll_ai_video) else "tts_voiceover")
        ).strip().lower()
        render_strategy = str(data.get("render_strategy") or "hyperframes_ecom")
        slide_count = max(3, min(6, int(data.get("slide_count") or 4)))
        tpl = await db.scalar(select(VideoTemplate).where(VideoTemplate.platform == platform).limit(1))
        est = estimate_cost(
            render_strategy=render_strategy,
            resolution=resolution,
            billing_tier=billing_tier,
            shot_count=slide_count,
            task_count=1,
        )
        bgm_mode = str(data.get("bgm_mode") or ("specific_track" if default_bgm_id else "mood_auto"))
        bgm_track_id = data.get("bgm_track_id") or (default_bgm_id if bgm_mode == "specific_track" else None)
        from app.services.language_catalog import default_edge_voice_for_language, get_language_spec

        _lang_spec = get_language_spec(language, platform=platform)
        if _lang_spec.code != "zh-CN" and tts_engine == "edge_tts":
            default_voice = default_edge_voice_for_language(language, platform=platform)
        else:
            default_voice = (
                preset["default_minimax_voice"]
                if tts_engine == "minimax_tts"
                else (preset["default_gemini_voice"] if tts_engine == "gemini_tts" else preset["default_edge_voice"])
            )
        task = VideoTask(
            product_id=product.id,
            template_id=tpl.id if tpl else None,
            title=f"[A2A单品] {product.name}"[:128],
            platform=platform,
            language=language,
            aspect_ratio=aspect_ratio,
            resolution=resolution,
            billing_tier=billing_tier,
            render_strategy=render_strategy,
            require_frame_review=require_review,
            require_casting_review=False,
            task_mode="standard_ecom",
            input_mode="custom_script" if data.get("user_script") else "auto_script",
            user_script=str(data.get("user_script") or text or ""),
            voice_config_json={
                "enable_tts": bool(data.get("enable_tts", True)),
                "tts_engine": tts_engine,
                "video_provider": video_provider,
                "audio_sync_mode": audio_sync_mode,
                "voice_name": str(data.get("voice_name") or default_voice),
                "rate": str(data.get("rate") or "+5%"),
                "enable_subtitles": bool(data.get("enable_subtitles", True)),
                "keep_native_sfx": True,
                "bgm_mode": bgm_mode,
                "bgm_mood": str(data.get("bgm_mood") or "quirky_twist"),
                "bgm_track_id": bgm_track_id,
                "enable_sfx": bool(data.get("enable_sfx", True)),
                "sfx_preset": str(data.get("sfx_preset") or "auto"),
                "slide_count": slide_count,
                "slide_duration_sec": 4,
                "visual_style": str(data.get("visual_style") or "warm_home"),
                "transition_style": str(data.get("transition_style") or "fade"),
                "compose_engine": str(data.get("compose_engine") or "hyperframes"),
                "presentation_mode": presentation_mode,
                "host_preset_id": host_preset_id,
                "aroll_ai_video": aroll_ai_video,
                "reference_video_url": ref_vid_url,
                "reference_video_usage": ref_vid_usage,
                "_a2a_caller": caller_name,
            },
            estimated_cost_usd=Decimal(f"{est.per_task_usd:.4f}"),
            status="PENDING",
            progress_pct=0,
            progress_message=f"已由 {caller_name} 通过 A2A 创建单品视频任务，等待全自动执行",
        )
        db.add(task)
        await db.flush()
        video_task_id = task.id

    # ------------------------------------------------------------------
    # Skill 3: 产品剧情短剧创作台 (product_short_drama)
    # ------------------------------------------------------------------
    elif skill_id == "product_short_drama":
        product, _, _ = await _ingest_a2a_product_and_assets(
            db, text, data, file_parts, require_image_asset=True
        )
        assert product is not None
        story_premise = str(data.get("story_premise") or data.get("user_script") or text or "").strip()
        if not story_premise:
            story_premise = f"围绕「{product.name}」创作一部 4 幕温馨反转带货短剧，自然融入商品卖点。"
        target_shots = max(3, min(12, int(data.get("target_shot_count") or 6)))
        render_strategy = str(data.get("render_strategy") or "all_ai")
        ai_shots = max(2, int(round(target_shots * (0.5 if render_strategy == "hybrid" else 0.85))))
        est = estimate_cost(
            render_strategy=render_strategy,
            resolution=resolution,
            billing_tier=billing_tier,
            shot_count=target_shots,
            ai_video_seconds=ai_shots * 4,
            task_count=1,
        )
        extra_usd = 3 * keyframe_unit_cost_usd("720p", billing_tier) + 0.006
        task = VideoTask(
            product_id=product.id,
            title=f"[A2A短剧] {product.name}"[:128],
            platform=platform,
            language=language,
            aspect_ratio=aspect_ratio,
            resolution=resolution,
            billing_tier=billing_tier,
            render_strategy=render_strategy,
            require_casting_review=require_review,
            require_frame_review=require_review,
            task_mode="drama_story",
            story_premise=story_premise,
            tts_engine=tts_engine,
            bgm_mode=str(data.get("bgm_mode") or "mood_auto"),
            input_mode="custom_script",
            user_script=story_premise,
            voice_config_json={
                "enable_tts": True,
                "tts_engine": tts_engine,
                "video_provider": video_provider,
                "audio_sync_mode": str(data.get("audio_sync_mode") or "native_audio"),
                "enable_subtitles": bool(data.get("enable_subtitles", True)),
                "target_shot_count": target_shots,
                "bgm_volume": float(data.get("bgm_volume") or 0.20),
                "_a2a_caller": caller_name,
            },
            estimated_cost_usd=Decimal(f"{est.per_task_usd + extra_usd:.4f}"),
            status="PENDING",
            progress_pct=0,
            progress_message=f"已由 {caller_name} 通过 A2A 创建产品剧情短剧任务，等待全自动执行",
        )
        db.add(task)
        await db.flush()
        video_task_id = task.id

    # ------------------------------------------------------------------
    # Skill 4: 素材智能剪辑工坊 (smart_video_editing)
    # ------------------------------------------------------------------
    elif skill_id == "smart_video_editing":
        src_videos, srt_rel_path, logo_rel_path, prod_img_rels = await _ingest_a2a_smart_edit_media(
            data=data,
            file_parts=file_parts,
        )
        prod_name = str(data.get("product_name") or "").strip()
        if not prod_name:
            first_line = (text or "").splitlines()[0].strip() if text else ""
            prod_name = first_line[:36] or "A2A 智能剪辑视频"
        prod_desc = str(data.get("product_description") or text or prod_name).strip()
        brand_name = str(data.get("brand_name") or "").strip()
        audio_mode = str(data.get("audio_mode") or "auto").strip().lower()
        if audio_mode not in ("auto", "keep_original", "ai_voiceover"):
            audio_mode = "auto"
        visual_theme = str(data.get("visual_theme") or "claude_cyber").strip().lower()
        if visual_theme not in ("claude_cyber", "douyin_punchy", "cream_minimal", "studio_luxury"):
            visual_theme = "claude_cyber"
        bgm_mode_se = str(data.get("bgm_mode") or ("specific_track" if default_bgm_id else "mood_auto"))
        bgm_track_id_se = data.get("bgm_track_id") or (default_bgm_id if bgm_mode_se == "specific_track" else None)
        target_dur_se = max(10, min(180, int(data.get("target_duration_sec") or 30)))
        compose_engine_se = str(data.get("compose_engine") or "auto").strip().lower()
        user_notes_se = str(data.get("user_notes") or "").strip()

        sjob = SmartEditJob(
            title=f"[A2A智能剪辑] {prod_name}"[:250],
            product_id=int(data["product_id"]) if data.get("product_id") is not None else None,
            product_name=prod_name[:255],
            product_description=prod_desc,
            brand_name=brand_name[:128],
            platform=platform,
            aspect_ratio=aspect_ratio,
            resolution=str(data.get("resolution") or "1080p"),
            audio_mode=audio_mode,
            tts_engine=tts_engine,
            voice_name=str(data.get("voice_name") or "zh-CN-XiaoxiaoNeural"),
            visual_theme=visual_theme,
            bgm_mode=bgm_mode_se,
            bgm_track_id=bgm_track_id_se,
            enable_sfx=bool(data.get("enable_sfx", True)),
            target_duration_sec=target_dur_se,
            source_videos_json=src_videos,
            srt_rel_path=srt_rel_path,
            logo_rel_path=logo_rel_path,
            product_image_rel_paths_json=prod_img_rels,
            script_plan_json={"user_notes": user_notes_se} if user_notes_se else {},
            status="ANALYZING",
            progress_pct=5,
            progress_message=f"已由 {caller_name} 通过 A2A 导入 {len(src_videos)} 段原视频，正在解析声学切点与生成剪辑脚本...",
        )
        db.add(sjob)
        await db.flush()
        smart_edit_job_id = sjob.id

    # ------------------------------------------------------------------
    # ------------------------------------------------------------------
    # Skill 5: TK 英文实拍带货视频 (tiktok_product_video) 或 AI 视频 Skill 对话 Agent (ai_video_skill_agent)
    # ------------------------------------------------------------------
    else:
        prompt_for_skill = str(data.get("prompt") or text or "").strip()
        if not prompt_for_skill:
            raise A2AError("调用 ai_video_skill_agent 必须提供故事创意或视频需求文本", code=-32602)
        explicit_skill = "tiktok-product-video" if skill_id == "tiktok_product_video" else str(data.get("skill_name") or "auto").strip()
        is_tiktok_skill = skill_id == "tiktok_product_video" or explicit_skill == "tiktok-product-video"
        if not is_tiktok_skill and explicit_skill == "auto":
            from app.services.skill_loader import SkillRegistry

            routed_skill = SkillRegistry().route_skill(
                prompt_for_skill,
                explicit_skill="auto",
                has_product=bool(data.get("product_id") or has_images),
            )
            if routed_skill.mode == "tiktok_real_product":
                is_tiktok_skill = True

        product, ref_video_url, _ = await _ingest_a2a_product_and_assets(
            db, prompt_for_skill, data, file_parts, require_image_asset=is_tiktok_skill
        )
        interactive = bool(data.get("interactive", False))

        if is_tiktok_skill:
            skill_id = "tiktok_product_video"
            from app.services.tiktok_product_video import TikTokDraftUnavailable, TikTokProductEngine

            ref_videos: list[dict[str, Any]] = []
            if ref_video_url:
                rel_v = ref_video_url[len("/media/"):] if ref_video_url.startswith("/media/") else ref_video_url
                ref_videos.append({"rel_path": rel_v, "label": Path(rel_v).name})
            if isinstance(data.get("reference_videos"), list):
                for rv in data["reference_videos"]:
                    if isinstance(rv, dict) and rv.get("rel_path"):
                        ref_videos.append(rv)

            tk_engine = TikTokProductEngine()
            try:
                run = await tk_engine.start_session(
                    db=db,
                    user_prompt=prompt_for_skill,
                    product_id=product.id if product else None,
                    company_name=str(data.get("company_name") or ""),
                    product_name=str(data.get("product_name") or ""),
                    reference_videos=ref_videos or None,
                )
            except TikTokDraftUnavailable as exc:
                raise A2AError(str(exc), code=-32000) from exc
            except ValueError as exc:
                raise A2AError(str(exc), code=-32602) from exc

            tiktok_cuts = str(data.get("tiktok_cuts") or "both").strip().lower()
            if tiktok_cuts not in ("both", "organic", "ad"):
                tiktok_cuts = "both"
            if not interactive and auto_approve:
                run = await tk_engine.handle_reply(
                    db=db,
                    run_id=run.id,
                    answers={"tiktok_cuts": tiktok_cuts},
                    sync=bool(data.get("sync", False)),
                )
            agent_run_id = run.id
            video_task_id = run.task_id
        elif interactive:
            skill_id = "ai_video_skill_agent"
            # 交互式对话模式（Turn 1 返回 pending_questions，状态为 input-required）
            engine = ConversationalShortDramaEngine()
            run = await engine.start_session(
                db=db,
                user_prompt=prompt_for_skill,
                skill_name=explicit_skill,
                product_id=product.id if product else None,
                tts_engine=tts_engine,
            )
            agent_run_id = run.id
            video_task_id = run.task_id
        else:
            skill_id = "ai_video_skill_agent"
            # 默认全自动无人值守直出模式（经由 VideoSkillAgent 路由 SKILL.md + 5 项一致性审计 + 派发底层 VideoTask）
            agent = VideoSkillAgent()
            run = await agent.start_run(
                db=db,
                user_prompt=prompt_for_skill,
                product_id=product.id if product else None,
                skill_name=explicit_skill,
                platform=platform,
                language=language,
                aspect_ratio=aspect_ratio,
                resolution=resolution,
                render_strategy=str(data.get("render_strategy") or "hybrid"),
                tts_engine=tts_engine,
                bgm_mode=str(data.get("bgm_mode") or "mood_auto"),
                require_casting_review=require_review,
                require_frame_review=require_review,
                auto_execute=True,
            )
            agent_run_id = run.id
            video_task_id = run.task_id
            # 透传 .env / 调用方指定的视频生成路由（如 gflow_first）到 Skill 创建的 VideoTask
            if video_task_id:
                vt = await db.scalar(select(VideoTask).where(VideoTask.id == video_task_id))
                if vt is not None:
                    vc_s = dict(vt.voice_config_json or {})
                    vc_s["video_provider"] = video_provider
                    vc_s["audio_sync_mode"] = str(data.get("audio_sync_mode") or "native_audio")
                    vc_s["_a2a_caller"] = caller_name
                    vt.voice_config_json = vc_s
                    await db.flush()

    a2a_task_id = f"a2a-{uuid.uuid4().hex[:16]}"
    context_id = incoming_ctx_id or f"ctx-{uuid.uuid4().hex[:12]}"
    webhook_url = str(
        (push_cfg.get("url") if isinstance(push_cfg, dict) else "")
        or data.get("webhook_url")
        or ""
    ).strip() or None
    webhook_token = str(
        (push_cfg.get("token") if isinstance(push_cfg, dict) else "")
        or data.get("webhook_token")
        or ""
    ).strip() or None

    binding = A2ATaskBinding(
        a2a_task_id=a2a_task_id,
        context_id=context_id,
        skill_id=skill_id,
        caller_name=caller_name,
        video_task_id=video_task_id,
        agent_run_id=agent_run_id,
        smart_edit_job_id=smart_edit_job_id,
        push_webhook_url=webhook_url,
        push_token=webhook_token,
        request_payload_json={
            "skill_id": skill_id,
            "auto_approve": auto_approve,
            "prompt": text[:1000],
            "data_keys": sorted(list(data.keys())),
        },
        history_json=[
            {
                "role": "user",
                "messageId": message.get("messageId") or f"u-{uuid.uuid4().hex[:10]}",
                "parts": [{"kind": "text", "type": "text", "text": text or f"invoke skill {skill_id}"}],
            }
        ],
    )
    db.add(binding)
    await db.commit()
    await db.refresh(binding)

    if smart_edit_job_id is not None:
        compose_engine_se = str(data.get("compose_engine") or "auto").strip().lower()
        if bool(data.get("sync", False)):
            done_se = await analyze_and_generate_smart_script(db, smart_edit_job_id)
            if auto_approve and done_se.status == "SCRIPT_READY":
                done_se = await render_smart_edit_job(db, smart_edit_job_id, compose_engine=compose_engine_se)
            if done_se.task_id and not binding.video_task_id:
                binding.video_task_id = done_se.task_id
                await db.commit()
        else:
            asyncio.create_task(
                run_smart_edit_background_pipeline(
                    smart_edit_job_id,
                    auto_render=auto_approve,
                    compose_engine=compose_engine_se,
                ),
                name=f"a2a-smart-edit-init-{smart_edit_job_id}",
            )

    return await serialize_a2a_task(db, binding, base_url)


async def handle_a2a_tasks_get(
    db: AsyncSession,
    params: dict[str, Any],
    base_url: str,
) -> dict[str, Any]:
    task_id = str(params.get("id") or params.get("taskId") or "").strip()
    if not task_id:
        raise A2AError("缺少参数 id (a2a_task_id)", code=-32602)
    binding = await db.scalar(select(A2ATaskBinding).where(A2ATaskBinding.a2a_task_id == task_id))
    if not binding:
        raise A2AError(f"A2A 任务不存在: {task_id}", code=-32001)
    return await serialize_a2a_task(db, binding, base_url)


async def handle_a2a_tasks_cancel(
    db: AsyncSession,
    params: dict[str, Any],
    base_url: str,
) -> dict[str, Any]:
    task_id = str(params.get("id") or params.get("taskId") or "").strip()
    if not task_id:
        raise A2AError("缺少参数 id (a2a_task_id)", code=-32602)
    binding = await db.scalar(select(A2ATaskBinding).where(A2ATaskBinding.a2a_task_id == task_id))
    if not binding:
        raise A2AError(f"A2A 任务不存在: {task_id}", code=-32001)
    if binding.video_task_id:
        vt = await db.scalar(select(VideoTask).where(VideoTask.id == binding.video_task_id))
        if vt and vt.status not in ("COMPLETED", "FAILED"):
            vt.status = "CANCELED"
            vt.progress_message = "已由 A2A tasks/cancel 取消"
    if binding.agent_run_id:
        ar = await db.scalar(select(AgentRun).where(AgentRun.id == binding.agent_run_id))
        if ar and ar.status not in ("COMPLETED", "FAILED"):
            ar.status = "CANCELED"
    if binding.smart_edit_job_id:
        sj = await db.scalar(select(SmartEditJob).where(SmartEditJob.id == binding.smart_edit_job_id))
        if sj and sj.status not in ("COMPLETED", "FAILED"):
            sj.status = "CANCELED"
            sj.progress_message = "已由 A2A tasks/cancel 取消"
    await db.commit()
    return await serialize_a2a_task(db, binding, base_url)


async def handle_a2a_push_config_set(
    db: AsyncSession,
    params: dict[str, Any],
) -> dict[str, Any]:
    task_id = str(params.get("id") or params.get("taskId") or "").strip()
    cfg = params.get("pushNotificationConfig") or {}
    if not task_id or not isinstance(cfg, dict) or not cfg.get("url"):
        raise A2AError("需要提供 id 与 pushNotificationConfig.url", code=-32602)
    binding = await db.scalar(select(A2ATaskBinding).where(A2ATaskBinding.a2a_task_id == task_id))
    if not binding:
        raise A2AError(f"A2A 任务不存在: {task_id}", code=-32001)
    binding.push_webhook_url = str(cfg["url"]).strip()
    binding.push_token = str(cfg.get("token") or "").strip() or None
    await db.commit()
    return {
        "taskId": binding.a2a_task_id,
        "pushNotificationConfig": {
            "url": binding.push_webhook_url,
            "token": "***" if binding.push_token else None,
        },
    }


async def handle_a2a_push_config_get(
    db: AsyncSession,
    params: dict[str, Any],
) -> dict[str, Any]:
    task_id = str(params.get("id") or params.get("taskId") or "").strip()
    if not task_id:
        raise A2AError("缺少参数 id (a2a_task_id)", code=-32602)
    binding = await db.scalar(select(A2ATaskBinding).where(A2ATaskBinding.a2a_task_id == task_id))
    if not binding:
        raise A2AError(f"A2A 任务不存在: {task_id}", code=-32001)
    return {
        "taskId": binding.a2a_task_id,
        "pushNotificationConfig": (
            {"url": binding.push_webhook_url, "token": "***" if binding.push_token else None}
            if binding.push_webhook_url
            else None
        ),
    }


async def _post_a2a_webhook_for_binding(db: AsyncSession, binding: A2ATaskBinding | None) -> bool:
    if not binding or not binding.push_webhook_url:
        return False

    payload = await serialize_a2a_task(db, binding, base_url=resolve_public_base_url())
    state = str((payload.get("status") or {}).get("state") or "")
    if state not in ("input-required", "completed", "failed", "canceled"):
        return False
    if binding.last_notified_state == state:
        return False

    headers = {"Content-Type": "application/json"}
    if binding.push_token:
        headers["X-A2A-Notification-Token"] = binding.push_token
        headers["Authorization"] = f"Bearer {binding.push_token}"

    try:
        async with httpx.AsyncClient(timeout=float(get_settings().a2a_webhook_timeout_sec or 12.0)) as client:
            resp = await client.post(binding.push_webhook_url, json=payload, headers=headers)
            if resp.status_code < 400:
                binding.last_notified_state = state
                await db.commit()
                logger.info(
                    "A2A Webhook 推送成功: task=%s state=%s url=%s",
                    binding.a2a_task_id,
                    state,
                    binding.push_webhook_url,
                )
                return True
            logger.warning(
                "A2A Webhook 推送返回非 2xx (HTTP %s): task=%s url=%s",
                resp.status_code,
                binding.a2a_task_id,
                binding.push_webhook_url,
            )
    except Exception as exc:
        logger.warning("A2A Webhook 推送异常: task=%s err=%s", binding.a2a_task_id, exc)
    return False


async def notify_a2a_task_webhook_if_needed(db: AsyncSession, video_task_id: int) -> bool:
    """
    Worker 阶段推进后触发：当关联的 A2A 任务进入关键终态/卡点态（input-required / completed / failed / canceled）
    且登记了 push_webhook_url 时，主动 POST 推送完整 A2A Task Payload 至 Grok Bot 回调地址。
    """
    binding = await db.scalar(
        select(A2ATaskBinding).where(A2ATaskBinding.video_task_id == video_task_id)
    )
    return await _post_a2a_webhook_for_binding(db, binding)


async def notify_a2a_smart_edit_webhook_if_needed(db: AsyncSession, smart_edit_job_id: int) -> bool:
    """
    素材智能剪辑工坊后台流水线到达 SCRIPT_READY / COMPLETED / FAILED / CANCELED 时，
    若有关联 A2A 绑定且配置了 push_webhook_url，自动推送完整 A2A Task Payload。
    """
    binding = await db.scalar(
        select(A2ATaskBinding).where(A2ATaskBinding.smart_edit_job_id == smart_edit_job_id)
    )
    return await _post_a2a_webhook_for_binding(db, binding)
