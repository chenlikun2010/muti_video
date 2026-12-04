"""TDD：验证统一登录 + 出海客户管理台 + 美区风控共享库预装 + WeKnora 无头适配 + 美区创作前合规预检。"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import get_settings
from app.services.knowledge_service import KnowledgeService
from app.services.us_tiktok_compliance import run_us_tiktok_compliance_preflight


def test_us_tiktok_compliance_preflight_all_six_redlines():
    # 1) 药用功效 + 站外引流 PII -> blocked
    r1 = run_us_tiktok_compliance_preflight(
        text="This serum cures acne overnight and bleaches skin! Contact us on WhatsApp or https://myshop.com",
        product_name="Glow Serum",
        product_category="beauty_personal_care",
    )
    assert r1["passed"] is False
    assert r1["risk_level"] == "blocked"
    codes1 = {v["rule_code"] for v in r1["violations"]}
    assert "US_TK_MEDICAL_CLAIM" in codes1
    assert "US_TK_BUYER_PII_OFFPLATFORM" in codes1
    assert "[REMOVED_OFFPLATFORM]" in r1["sanitized_suggestion"]

    # 2) 保健品禁售成分（caffeine）+ 法定 FDA 免责声明
    r2 = run_us_tiktok_compliance_preflight(
        text="Daily focus gummies with natural caffeine boost",
        product_name="Focus Gummies",
        product_category="supplements",
    )
    assert r2["passed"] is False
    assert any(v["rule_code"] == "US_TK_PROHIBITED_ITEM" for v in r2["violations"])
    assert any("FDA" in d for d in r2["required_disclaimers"])

    # 3) 母婴童模禁令
    r3 = run_us_tiktok_compliance_preflight(
        text="Cute baby model wearing our organic cotton bib",
        product_name="Organic Bib",
        product_category="baby_maternity",
    )
    assert r3["passed"] is False
    assert any(v["rule_code"] == "US_TK_BABY_CHILD_MODEL" for v in r3["violations"])

    # 4) 客户自定义禁用词
    r4 = run_us_tiktok_compliance_preflight(
        text="Better than CompetitorX, super smooth daily trimmer",
        product_name="Electric Nail Trimmer",
        client_rules={"forbidden_words": ["CompetitorX"]},
    )
    assert r4["passed"] is False
    assert any(v["rule_code"] == "US_TK_CLIENT_CUSTOM_FORBIDDEN" for v in r4["violations"])

    # 5) 合规安全文案 -> passed=True, low risk
    r5 = run_us_tiktok_compliance_preflight(
        text="Quiet automatic nail trimmer with built-in clippings collector. Tap the yellow cart below!",
        product_name="Electric Nail Trimmer",
        product_category="electronics",
    )
    assert r5["passed"] is True
    assert r5["risk_level"] == "low"
    assert r5["score"] == 100


@pytest.mark.asyncio
async def test_unified_login_client_isolation_shared_policy_and_weknora_headless(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'kb_auth.sqlite3'}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(tmp_path / "storage"))
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")
    monkeypatch.setenv("AUTH_ENFORCEMENT_MODE", "required")
    monkeypatch.setenv("AUTH_JWT_SECRET", "test-jwt-secret-999")
    monkeypatch.setenv("DEFAULT_ADMIN_USERNAME", "admin")
    monkeypatch.setenv("DEFAULT_ADMIN_PASSWORD", "admin123")

    from app.core.database import get_session_factory, init_db, reset_engine
    from app.main import create_app
    from app.models.entities import ClientProfile
    from app.services.auth_service import seed_default_admin_user
    from app.services.us_tiktok_compliance import seed_us_tiktok_risk_policy_kb

    get_settings.cache_clear()
    reset_engine()
    await init_db()
    async with get_session_factory()() as db:
        await seed_default_admin_user(db)
        seeded = await seed_us_tiktok_risk_policy_kb(db)
        assert seeded == 6

    app = create_app(start_worker=False)

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 1) required 模式下未登录访问 /api/clients 必须返回 401
            assert (await client.get("/api/clients")).status_code == 401

            # 2) 管理员统一登录
            r_login = await client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
            assert r_login.status_code == 200, r_login.text
            admin_token = r_login.json()["access_token"]
            admin_hdrs = {"Authorization": f"Bearer {admin_token}"}

            # 3) 校验预装 6 份美区风控共享库文档
            r_pol = await client.get("/api/clients/shared-policies", headers=admin_hdrs)
            assert r_pol.status_code == 200
            assert len(r_pol.json()) == 6

            # 4) 创建客户 A（个护）与客户 B（保健品），并为客户 A 添加 2 个防关联海外店铺 + 1 份私有卖点文档
            r_c1 = await client.post(
                "/api/clients",
                headers=admin_hdrs,
                json={
                    "name": "美区个护客户A",
                    "brand_name": "QuietTrim",
                    "product_category": "electronics",
                    "forbidden_words": ["ForbiddenBrandA"],
                },
            )
            assert r_c1.status_code == 200, r_c1.text
            c1_id = r_c1.json()["id"]

            r_c2 = await client.post(
                "/api/clients",
                headers=admin_hdrs,
                json={"name": "美区保健品客户B", "brand_name": "VitaB", "product_category": "supplements"},
            )
            assert r_c2.status_code == 200
            c2_id = r_c2.json()["id"]

            r_st = await client.post(
                f"/api/clients/{c1_id}/stores",
                headers=admin_hdrs,
                json={
                    "store_name": "US-TK-Store-01",
                    "platform": "tiktok_us",
                    "proxy_profile_tag": "isp-us-la-01",
                    "daily_post_limit": 3,
                },
            )
            assert r_st.status_code == 200

            r_doc = await client.post(
                f"/api/clients/{c1_id}/kb/docs",
                headers=admin_hdrs,
                json={
                    "category": "product_truth",
                    "title": "QuietTrim 电动指甲刀核心卖点",
                    "content_text": "低噪 42dB 防飞溅储屑仓，适合老人与居家日常修剪。",
                },
            )
            assert r_doc.status_code == 200

            # 5) 混合检索：同时召回客户 A 私有卖点 + 美区风控共享库
            r_search = await client.post(
                f"/api/clients/{c1_id}/kb/search",
                headers=admin_hdrs,
                json={"query": "防飞溅 AHR 货不对板", "top_k": 5},
            )
            assert r_search.status_code == 200
            hits = r_search.json()["hits"]
            assert any("QuietTrim" in h["title"] for h in hits)
            assert any(h["source"] == "shared_policy" for h in hits)

            # 6) 为客户 A 创建独立账号，验证严格多租户隔离（只能看客户 A，跨访问客户 B 返回 403）
            r_u = await client.post(
                "/api/auth/users",
                headers=admin_hdrs,
                json={
                    "username": "client_a_user",
                    "password": "password123",
                    "display_name": "客户A运营",
                    "role": "client_user",
                    "client_id": c1_id,
                },
            )
            assert r_u.status_code == 200
            r_ul = await client.post("/api/auth/login", json={"username": "client_a_user", "password": "password123"})
            assert r_ul.status_code == 200
            user_hdrs = {"Authorization": f"Bearer {r_ul.json()['access_token']}"}

            r_u_list = await client.get("/api/clients", headers=user_hdrs)
            assert r_u_list.status_code == 200
            assert [c["id"] for c in r_u_list.json()] == [c1_id]

            # 越权访问客户 B 知识库必须 403！
            r_forbid = await client.get(f"/api/clients/{c2_id}/kb/docs", headers=user_hdrs)
            assert r_forbid.status_code == 403

            # 7) 通过预检 API 验证客户 A 自定义禁用词联动
            r_pf = await client.post(
                "/api/clients/compliance/preflight",
                headers=user_hdrs,
                json={"text": "Better than ForbiddenBrandA", "client_id": c1_id},
            )
            assert r_pf.status_code == 200
            assert r_pf.json()["passed"] is False

            # 7.5) 验证客户产品中心多租户隔离 + sync_to_kb 自动入库 + 跨客户修改/删除 403 + 管理员认领历史商品
            r_pa = await client.post(
                "/api/products",
                headers=user_hdrs,
                json={
                    "sku": "AUTO-CLEAN-01",
                    "name": "汽车内饰泡沫清洁剂",
                    "category": "automotive_care",
                    "description": "中性配方免水洗，去油膜不伤真皮",
                    "sync_to_kb": True,
                },
            )
            assert r_pa.status_code == 200, r_pa.text
            pa_id = r_pa.json()["id"]
            assert r_pa.json()["client_id"] == c1_id

            # 管理员为客户 B 建商品 + 建一个历史未归属商品
            r_pb = await client.post(
                "/api/products",
                headers=admin_hdrs,
                json={"sku": "VITA-B-01", "name": "客户B复合维生素", "client_id": c2_id},
            )
            assert r_pb.status_code == 200
            pb_id = r_pb.json()["id"]

            r_legacy = await client.post(
                "/api/products",
                headers=admin_hdrs,
                json={"sku": "LEGACY-01", "name": "历史未归属商品"},
            )
            assert r_legacy.status_code == 200
            legacy_id = r_legacy.json()["id"]

            # 客户 A 调 GET /api/products（五大工作台复用列表）只能看到自己的产品，绝不串出客户 B 或历史未归属商品
            r_list_a = await client.get("/api/products", headers=user_hdrs)
            assert r_list_a.status_code == 200
            assert [p["id"] for p in r_list_a.json()] == [pa_id]

            # 客户 A 越权修改/删除客户 B 商品必须 403
            assert (await client.patch(f"/api/products/{pb_id}", headers=user_hdrs, json={"name": "hack"})).status_code == 403
            assert (await client.delete(f"/api/products/{pb_id}", headers=user_hdrs)).status_code == 403

            # 客户 A 自己可正常更新产品，且 sync_to_kb 同步写入的内容可在客户知识库中直接检索到
            assert (await client.patch(f"/api/products/{pa_id}", headers=user_hdrs, json={"description": "升级版去油膜配方"})).status_code == 200
            r_kb_prod = await client.post(
                f"/api/clients/{c1_id}/kb/search",
                headers=user_hdrs,
                json={"query": "汽车内饰泡沫清洁剂 去油膜", "top_k": 5},
            )
            assert r_kb_prod.status_code == 200
            assert any("汽车内饰泡沫清洁剂" in h["title"] for h in r_kb_prod.json()["hits"])

            # 管理员一键认领历史未归属商品到客户 A -> 客户 A 立刻可见
            r_claim = await client.post(
                f"/api/clients/{c1_id}/products/claim",
                headers=admin_hdrs,
                json={"product_ids": [legacy_id]},
            )
            assert r_claim.status_code == 200
            assert legacy_id in r_claim.json()["claimed_ids"]
            r_list_a2 = await client.get("/api/products", headers=user_hdrs)
            assert set(p["id"] for p in r_list_a2.json()) == {pa_id, legacy_id}

        # 8) 验证 WeKnora 无头 BFF 适配器（模拟 WeKnora /api/v1 建库 + 上传文档 + hybrid-search）
        wk_calls: list[str] = []

        def _mock_weknora(request: httpx.Request) -> httpx.Response:
            wk_calls.append(f"{request.method} {request.url.path}")
            assert request.headers.get("X-API-Key") == "sk-weknora-headless-key"
            if request.method == "POST" and request.url.path == "/api/v1/knowledge-bases":
                return httpx.Response(200, json={"data": {"id": "wk-kb-us-001"}})
            if request.method == "POST" and request.url.path == "/api/v1/knowledge-bases/wk-kb-us-001/knowledge/file":
                return httpx.Response(200, json={"data": {"id": "wk-doc-777"}})
            if request.method == "GET" and request.url.path == "/api/v1/knowledge-bases/wk-kb-us-001/hybrid-search":
                return httpx.Response(
                    200,
                    json={
                        "data": [
                            {
                                "knowledge_id": "wk-doc-777",
                                "knowledge_title": "WeKnora 精排卖点",
                                "score": 0.95,
                                "content": "CE/FCC certified quiet motor, zero splash.",
                            }
                        ]
                    },
                )
            return httpx.Response(404, json={"error": "not found"})

        async with get_session_factory()() as db:
            wk_cli = ClientProfile(
                code="CLI-WK-01",
                name="WeKnora 测试客户",
                brand_name="WKBrand",
                kb_provider="weknora",
                weknora_base_url="http://weknora.internal:8080",
                weknora_api_key="sk-weknora-headless-key",
            )
            db.add(wk_cli)
            await db.commit()
            await db.refresh(wk_cli)

            svc = KnowledgeService(weknora_transport=httpx.MockTransport(_mock_weknora))
            prov = await svc.provision_client_kb(db, wk_cli)
            assert prov["engine"] == "weknora"
            assert prov["weknora_kb_id"] == "wk-kb-us-001"

            doc = await svc.add_client_document(
                db, wk_cli, title="产品手册", content_text="CE/FCC certified quiet motor", category="product_truth"
            )
            assert doc.weknora_doc_id == "wk-doc-777"
            assert doc.source_type == "weknora_sync"

            res = await svc.hybrid_retrieve(db, wk_cli.id, "quiet motor AHR", top_k=4)
            assert res["engine"] == "weknora"
            assert any(h["source"] == "weknora" for h in res["hits"])
            assert any(h["source"] == "shared_policy" for h in res["hits"])
    finally:
        reset_engine()
        get_settings.cache_clear()


def test_office_and_pdf_document_parsers_and_automotive_care_category():
    import io
    import openpyxl
    from docx import Document
    from pptx import Presentation
    from pypdf import PdfWriter
    from app.services.doc_parser_service import extract_document_text

    # 1) Word (.docx)
    doc = Document()
    doc.add_paragraph("Car Interior Foam Cleaner - pH neutral formula safe for leather")
    t = doc.add_table(rows=1, cols=2)
    t.cell(0, 0).text = "SKU"
    t.cell(0, 1).text = "AUTO-FOAM-500ML"
    buf_docx = io.BytesIO()
    doc.save(buf_docx)
    txt_docx, meta_docx = extract_document_text("car_cleaner_manual.docx", buf_docx.getvalue())
    assert "pH neutral" in txt_docx and "AUTO-FOAM-500ML" in txt_docx
    assert meta_docx["format"] == "docx"

    # 2) Excel (.xlsx)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "汽车清洁SKU表"
    ws.append(["SKU", "卖点"])
    ws.append(["CAR-WAX-01", "疏水镀膜喷雾，一喷一擦增亮"])
    buf_xlsx = io.BytesIO()
    wb.save(buf_xlsx)
    txt_xlsx, meta_xlsx = extract_document_text("sku_list.xlsx", buf_xlsx.getvalue())
    assert "疏水镀膜喷雾" in txt_xlsx and "汽车清洁SKU表" in txt_xlsx
    assert meta_xlsx["format"] == "xlsx"

    # 3) PPT (.pptx)
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "Car Wash Spray Pitch"
    slide.placeholders[1].text = "Zero water spots, UV protection for US summer"
    buf_pptx = io.BytesIO()
    prs.save(buf_pptx)
    txt_pptx, meta_pptx = extract_document_text("pitch.pptx", buf_pptx.getvalue())
    assert "Car Wash Spray Pitch" in txt_pptx and "Zero water spots" in txt_pptx
    assert meta_pptx["format"] == "pptx"

    # 4) PDF (.pdf) — 最小合法带文本流 PDF
    pdf_bytes = (
        b"%PDF-1.4\n"
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n"
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 300 144] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n"
        b"4 0 obj << /Length 58 >> stream\nBT /F1 12 Tf 20 100 Td (Ceramic Car Coating Spray 500ml) Tj ET\nendstream endobj\n"
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n"
        b"xref\n0 6\n0000000000 65535 f \n0000000009 00000 n \n0000000058 00000 n \n0000000115 00000 n \n0000000241 00000 n \n0000000350 00000 n \n"
        b"trailer << /Size 6 /Root 1 0 R >>\nstartxref\n420\n%%EOF"
    )
    txt_pdf, meta_pdf = extract_document_text("coating_spec.pdf", pdf_bytes)
    assert "Ceramic Car Coating Spray 500ml" in txt_pdf
    assert meta_pdf["format"] == "pdf"

    # 5) 汽车清洁类目合规预检提示
    pf_auto = run_us_tiktok_compliance_preflight(
        text="Spray on dashboard and wipe clean with microfiber towel. Tap the yellow cart!",
        product_name="Interior Car Cleaner",
        product_category="automotive_care",
    )
    assert pf_auto["passed"] is True
    assert any("SDS" in d for d in pf_auto["required_disclaimers"])

