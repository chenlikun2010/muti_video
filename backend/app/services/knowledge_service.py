"""出海客户知识库双引擎服务（Tencent WeKnora 无头 BFF 适配层 + 内置 MySQL 轻量检索兜底）。

核心设计：
- 用户在咱们系统统一登录操作，前端永不直连或登录 WeKnora 页面；
- FastAPI 服务端持有 WeKnora `X-API-Key`，通过 `/api/v1/knowledge-bases` 与 `hybrid-search` 无头透传；
- 当未配置或未启动 WeKnora Docker 时，自动平滑使用 MySQL `aiv_client_kb_docs` 完成文档存储与多语种关键词混合检索，
  并始终合并全局预装的《美区 TikTok 风控政策共享库（2026.12版）》。
"""

from __future__ import annotations

import logging
import re
from typing import Any

import httpx
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.entities import ClientKbDoc, ClientProfile

logger = logging.getLogger(__name__)


class WeKnoraHeadlessClient:
    """Tencent WeKnora `/api/v1` 无头 REST API 适配客户端（仅后端调用，屏蔽外部登录）。"""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = (base_url or "").strip().rstrip("/")
        self.api_key = (api_key or "").strip()
        self._transport = transport

    @property
    def is_configured(self) -> bool:
        return bool(self.base_url and self.api_key)

    def _headers(self) -> dict[str, str]:
        return {
            "X-API-Key": self.api_key,
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

    def _client(self, timeout: float = 20.0) -> httpx.AsyncClient:
        kwargs: dict[str, Any] = {"timeout": timeout}
        if self._transport is not None:
            kwargs["transport"] = self._transport
        return httpx.AsyncClient(**kwargs)

    async def create_knowledge_base(self, name: str, description: str = "") -> str:
        """调用 POST /api/v1/knowledge-bases 为单个出海客户创建独立隔离知识库，返回 kb_id。"""
        settings = get_settings()
        payload: dict[str, Any] = {
            "name": name[:120],
            "description": description[:400],
            "chunking_config": {"chunk_size": 800, "chunk_overlap": 120},
        }
        if (settings.weknora_default_embedding_model_id or "").strip():
            payload["embedding_model_id"] = settings.weknora_default_embedding_model_id.strip()

        async with self._client() as client:
            resp = await client.post(
                f"{self.base_url}/api/v1/knowledge-bases",
                headers=self._headers(),
                json=payload,
            )
            resp.raise_for_status()
            data = resp.json()
            kb_obj = data.get("data") if isinstance(data.get("data"), dict) else data
            kb_id = str(kb_obj.get("id") or kb_obj.get("kb_id") or "").strip()
            if not kb_id:
                raise RuntimeError(f"WeKnora 建库成功但未返回 id: {data}")
            return kb_id

    async def upload_text_document(self, kb_id: str, title: str, content_text: str) -> str:
        """向 WeKnora 指定知识库上传文本文档（multipart/form-data），返回 doc_id。"""
        safe_name = re.sub(r"[^A-Za-z0-9\u4e00-\u9fff._-]+", "_", title or "doc")[:64] + ".md"
        files = {"file": (safe_name, content_text.encode("utf-8"), "text/markdown")}
        headers = {
            "X-API-Key": self.api_key,
            "Authorization": f"Bearer {self.api_key}",
        }
        async with self._client(timeout=30.0) as client:
            resp = await client.post(
                f"{self.base_url}/api/v1/knowledge-bases/{kb_id}/knowledge/file",
                headers=headers,
                files=files,
            )
            resp.raise_for_status()
            data = resp.json()
            doc_obj = data.get("data") if isinstance(data.get("data"), dict) else data
            return str(doc_obj.get("id") or doc_obj.get("knowledge_id") or "").strip()

    async def hybrid_search(self, kb_id: str, query: str, top_k: int = 5) -> list[dict[str, Any]]:
        """调用 GET /api/v1/knowledge-bases/:id/hybrid-search 执行向量 + BM25 混合检索。"""
        async with self._client() as client:
            resp = await client.get(
                f"{self.base_url}/api/v1/knowledge-bases/{kb_id}/hybrid-search",
                headers=self._headers(),
                params={"query_text": query, "match_count": max(1, min(20, top_k))},
            )
            resp.raise_for_status()
            data = resp.json()
            raw_list = data.get("data") if isinstance(data.get("data"), list) else (data.get("results") or [])
            results: list[dict[str, Any]] = []
            for item in raw_list:
                if not isinstance(item, dict):
                    continue
                results.append(
                    {
                        "source": "weknora",
                        "doc_id": str(item.get("knowledge_id") or item.get("id") or ""),
                        "title": str(item.get("knowledge_title") or item.get("title") or "WeKnora 片段"),
                        "category": str(item.get("category") or "weknora_kb"),
                        "score": float(item.get("score") or item.get("similarity") or 0.8),
                        "snippet": str(item.get("content") or item.get("snippet") or "")[:800],
                    }
                )
            return results


def _resolve_weknora_client(
    client_profile: ClientProfile,
    transport: httpx.AsyncBaseTransport | None = None,
) -> WeKnoraHeadlessClient | None:
    settings = get_settings()
    base_url = (client_profile.weknora_base_url or settings.weknora_base_url or "").strip()
    api_key = (client_profile.weknora_api_key or settings.weknora_api_key or "").strip()
    if not base_url or not api_key:
        return None
    return WeKnoraHeadlessClient(base_url=base_url, api_key=api_key, transport=transport)


def _tokenize_query(text: str) -> list[str]:
    low = (text or "").lower()
    en_words = re.findall(r"[a-z0-9_]{2,}", low)
    zh_chunks = re.findall(r"[\u4e00-\u9fff]{2,}", low)
    # 中文 2-gram 切词提升零依赖检索召回率
    zh_bigrams: list[str] = []
    for ch in zh_chunks:
        zh_bigrams.append(ch)
        for i in range(max(0, len(ch) - 1)):
            zh_bigrams.append(ch[i : i + 2])
    return list(dict.fromkeys(en_words + zh_bigrams))[:40]


def _score_doc_relevance(doc: ClientKbDoc, query: str, tokens: list[str]) -> float:
    haystack = f"{doc.title}\n{' '.join(doc.tags_json or [])}\n{doc.content_text}".lower()
    if not tokens:
        return 0.5
    score = 0.0
    q_low = (query or "").strip().lower()
    if q_low and q_low in haystack:
        score += 4.0
    title_low = (doc.title or "").lower()
    for tok in tokens:
        if tok in title_low:
            score += 2.0
        elif tok in haystack:
            score += 1.0
    return round(score / max(1.0, len(tokens) * 0.6), 3)


class KnowledgeService:
    """统一客户知识库服务：屏蔽 WeKnora 与 MySQL 底层差异，提供建库、入库、混合检索与创作上下文注入。"""

    def __init__(self, weknora_transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._weknora_transport = weknora_transport

    async def provision_client_kb(self, db: AsyncSession, client_profile: ClientProfile) -> dict[str, Any]:
        """若客户选择 weknora 且服务端已配置 WeKnora 地址与密钥，则自动在 WeKnora 无头建库并保存 kb_id。"""
        if (client_profile.kb_provider or "builtin_mysql").lower() != "weknora":
            return {"engine": "builtin_mysql", "weknora_kb_id": client_profile.weknora_kb_id, "synced": False}
        wk = _resolve_weknora_client(client_profile, transport=self._weknora_transport)
        if wk is None:
            return {"engine": "builtin_mysql_fallback", "weknora_kb_id": None, "synced": False, "note": "未配置 WEKNORA_BASE_URL/API_KEY，已自动降级为内置 MySQL 知识库"}
        if client_profile.weknora_kb_id:
            return {"engine": "weknora", "weknora_kb_id": client_profile.weknora_kb_id, "synced": True}
        try:
            kb_id = await wk.create_knowledge_base(
                name=f"{client_profile.code}-{client_profile.name}",
                description=f"出海客户 {client_profile.name}（品牌：{client_profile.brand_name}）专属隔离知识库",
            )
            client_profile.weknora_kb_id = kb_id
            await db.commit()
            return {"engine": "weknora", "weknora_kb_id": kb_id, "synced": True}
        except Exception as exc:
            logger.warning("WeKnora 无头建库失败，自动回退内置 MySQL 知识库: %s", exc)
            return {"engine": "builtin_mysql_fallback", "weknora_kb_id": None, "synced": False, "error": str(exc)[:200]}

    async def add_client_document(
        self,
        db: AsyncSession,
        client_profile: ClientProfile,
        *,
        title: str,
        content_text: str,
        category: str = "product_truth",
        tags: list[str] | None = None,
        source_type: str = "manual_note",
    ) -> ClientKbDoc:
        weknora_doc_id: str | None = None
        if (client_profile.kb_provider or "builtin_mysql").lower() == "weknora":
            if not client_profile.weknora_kb_id:
                await self.provision_client_kb(db, client_profile)
            wk = _resolve_weknora_client(client_profile, transport=self._weknora_transport)
            if wk and client_profile.weknora_kb_id:
                try:
                    weknora_doc_id = await wk.upload_text_document(
                        client_profile.weknora_kb_id,
                        title=title,
                        content_text=content_text,
                    )
                except Exception as exc:
                    logger.warning("同步文档到 WeKnora 失败（已保留本地 MySQL 副本）: %s", exc)

        doc = ClientKbDoc(
            client_id=client_profile.id,
            category=category,
            title=title.strip()[:255],
            content_text=content_text.strip(),
            source_type="weknora_sync" if weknora_doc_id else source_type,
            weknora_doc_id=weknora_doc_id,
            tags_json=list(tags or []),
            is_shared=False,
        )
        db.add(doc)
        await db.commit()
        await db.refresh(doc)
        return doc

    async def hybrid_retrieve(
        self,
        db: AsyncSession,
        client_id: int,
        query: str,
        *,
        top_k: int = 5,
        include_shared_policy: bool = True,
    ) -> dict[str, Any]:
        """双引擎混合检索：优先调 WeKnora hybrid-search，兜底 MySQL 检索，并合并美区风控共享政策片段。"""
        client_profile = await db.scalar(select(ClientProfile).where(ClientProfile.id == client_id))
        if not client_profile:
            return {"engine": "none", "hits": []}

        hits: list[dict[str, Any]] = []
        used_engine = "builtin_mysql"

        if (client_profile.kb_provider or "builtin_mysql").lower() == "weknora" and client_profile.weknora_kb_id:
            wk = _resolve_weknora_client(client_profile, transport=self._weknora_transport)
            if wk:
                try:
                    wk_hits = await wk.hybrid_search(client_profile.weknora_kb_id, query=query, top_k=top_k)
                    if wk_hits:
                        hits.extend(wk_hits)
                        used_engine = "weknora"
                except Exception as exc:
                    logger.warning("WeKnora 混合检索失败，自动回退 MySQL 轻量检索: %s", exc)

        # 若未命中 WeKnora（或需补充美区风控共享库），查询 MySQL 知识库文档
        cond = (
            or_(ClientKbDoc.client_id == client_id, ClientKbDoc.is_shared.is_(True))
            if include_shared_policy
            else (ClientKbDoc.client_id == client_id)
        )
        docs = (await db.scalars(select(ClientKbDoc).where(cond))).all()
        tokens = _tokenize_query(query)
        scored_local: list[dict[str, Any]] = []
        for d in docs:
            # WeKnora 已返回客户私有文档时，MySQL 侧仅补齐全局共享风控文档，避免重复
            if used_engine == "weknora" and not d.is_shared:
                continue
            sc = _score_doc_relevance(d, query, tokens)
            if sc > 0 or not tokens:
                scored_local.append(
                    {
                        "source": "shared_policy" if d.is_shared else "builtin_mysql",
                        "doc_id": str(d.id),
                        "title": d.title,
                        "category": d.category,
                        "is_shared": d.is_shared,
                        "score": sc,
                        "snippet": (d.content_text or "")[:800],
                    }
                )
        scored_local.sort(key=lambda x: x["score"], reverse=True)
        hits.extend(scored_local[:top_k])
        hits.sort(key=lambda x: x["score"], reverse=True)
        return {
            "engine": used_engine,
            "client_id": client_id,
            "query": query,
            "hits": hits[: max(top_k, 6)],
        }

    async def build_creation_rag_context(
        self,
        db: AsyncSession,
        client_id: int,
        product_name: str,
        product_description: str = "",
    ) -> str:
        """为分镜脚本生成拼装紧凑、高密度的《客户知识库 + 美区合规上下文》。"""
        q = f"{product_name} {product_description[:200]} 卖点 合规 红线".strip()
        res = await self.hybrid_retrieve(db, client_id=client_id, query=q, top_k=4, include_shared_policy=True)
        if not res["hits"]:
            return ""
        lines = ["【客户专属知识库与美区 TikTok 合规上下文（严禁违背）】"]
        for idx, h in enumerate(res["hits"][:4], start=1):
            lines.append(f"{idx}. [{h['category']}] {h['title']}: {h['snippet'][:320]}")
        return "\n".join(lines)
