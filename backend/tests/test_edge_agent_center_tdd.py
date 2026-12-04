"""TDD：验证「己方中心统一平台 + 客户 Mac mini 轻量边端执行器（1.本地渲染 2.多店铺防关联发布 3.本地私有存储）」完整闭环。"""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import get_settings
from app.services.license_guard import generate_ed25519_keypair, sign_license_payload

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR / "deploy" / "mac_mini"))
from edge_agent import EdgeAgentRunner  # noqa: E402


@pytest.mark.asyncio
async def test_center_platform_and_mac_mini_edge_agent_full_lifecycle(tmp_path: Path, monkeypatch):
    priv_b64, pub_b64 = generate_ed25519_keypair()
    now = datetime.now(UTC)
    mac_a = "mac-client-a-hardware-fp-111111111111"
    mac_b = "mac-client-b-hardware-fp-222222222222"

    lic_a_path = tmp_path / "client_a.lic"
    lic_a_path.write_text(
        json.dumps(
            sign_license_payload(
                priv_b64,
                {
                    "license_id": "lic-edge-a",
                    "client_id": "client_a",
                    "machine_id": mac_a,
                    "issued_at": (now - timedelta(minutes=1)).isoformat().replace("+00:00", "Z"),
                    "expires_at": (now + timedelta(days=90)).isoformat().replace("+00:00", "Z"),
                },
            )
        ),
        encoding="utf-8",
    )

    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'edge_center.sqlite3'}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(tmp_path / "center_storage"))
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")
    monkeypatch.setenv("AUTH_ENFORCEMENT_MODE", "required")
    monkeypatch.setenv("LICENSE_PUBLIC_KEY_B64", pub_b64)
    monkeypatch.setenv("DEFAULT_ADMIN_USERNAME", "admin")
    monkeypatch.setenv("DEFAULT_ADMIN_PASSWORD", "admin123")

    from app.core.database import get_session_factory, init_db, reset_engine
    from app.main import create_app
    from app.services.auth_service import seed_default_admin_user

    get_settings.cache_clear()
    reset_engine()
    await init_db()
    async with get_session_factory()() as db:
        await seed_default_admin_user(db)

    app = create_app(start_worker=False)
    transport = ASGITransport(app=app)

    try:
        async with AsyncClient(transport=transport, base_url="http://center.test") as client:
            r_login = await client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
            assert r_login.status_code == 200
            admin_hdrs = {"Authorization": f"Bearer {r_login.json()['access_token']}"}

            # 1) 创建客户 A（汽车清洁）与客户 B，给客户 A 绑定一个美区 TK 防关联店铺（每日上限 1 条便于测试上限）
            ca_id = (
                await client.post(
                    "/api/clients",
                    headers=admin_hdrs,
                    json={"name": "汽车清洁客户A", "product_category": "automotive_care"},
                )
            ).json()["id"]
            cb_id = (
                await client.post(
                    "/api/clients",
                    headers=admin_hdrs,
                    json={"name": "美妆客户B", "product_category": "beauty_personal_care"},
                )
            ).json()["id"]

            store_a_id = (
                await client.post(
                    f"/api/clients/{ca_id}/stores",
                    headers=admin_hdrs,
                    json={
                        "store_name": "US-TK-AutoCare-01",
                        "platform": "tiktok_us",
                        "proxy_profile_tag": "isp-us-tx-static-01",
                        "daily_post_limit": 1,
                    },
                )
            ).json()["id"]

            # 2) 在中心平台绑定客户 A 的 Mac mini 轻节点（local_only 私有本地存储）与客户 B 的节点
            r_n1 = await client.post(
                "/api/edge/nodes/register",
                headers=admin_hdrs,
                json={
                    "machine_id": mac_a,
                    "client_id": ca_id,
                    "node_name": "客户A-MacMini",
                    "local_storage_policy": "local_only",
                },
            )
            assert r_n1.status_code == 200
            await client.post(
                "/api/edge/nodes/register",
                headers=admin_hdrs,
                json={"machine_id": mac_b, "client_id": cb_id, "node_name": "客户B-MacMini"},
            )

            # 3) 派发 1 条客户 B 的渲染任务 + 1 条客户 A 的本地渲染任务
            jb_id = (
                await client.post(
                    "/api/edge/jobs",
                    headers=admin_hdrs,
                    json={"client_id": cb_id, "job_type": "render_video", "title": "客户B保密视频"},
                )
            ).json()["id"]
            ja_id = (
                await client.post(
                    "/api/edge/jobs",
                    headers=admin_hdrs,
                    json={
                        "client_id": ca_id,
                        "job_type": "render_video",
                        "title": "汽车内饰泡沫清洁剂 15s 成片",
                        "payload": {"duration_sec": 2},
                    },
                )
            ).json()["id"]

            # 4) 客户 A 的 Mac mini 轻节点运行一轮：只领到客户 A 的任务（绝不串领客户 B），本机 FFmpeg 渲染落盘私有保险箱并回传 SHA-256
            vault_a = tmp_path / "client_a_mac_mini_vault"
            runner_a = EdgeAgentRunner(
                server_url="http://center.test",
                vault_dir=vault_a,
                license_path=lic_a_path,
                machine_id_override=mac_a,
                transport=transport,
            )
            done_a = await runner_a.run_once()
            assert done_a is not None
            assert done_a["id"] == ja_id
            assert done_a["status"] == "COMPLETED"
            assert done_a["local_output_path"] is not None
            assert Path(done_a["local_output_path"]).exists()
            assert len(done_a["local_output_sha256"] or "") == 64
            # local_only 策略确保中心平台不保存公网成片 URL，视频物理留在客户 Mac mini 本地
            assert done_a["preview_video_url"] is None

            # 再次拉取为空（绝不能领到客户 B 的 jb_id！）
            assert await runner_a.run_once() is None
            b_jobs = (await client.get(f"/api/edge/jobs?client_id={cb_id}", headers=admin_hdrs)).json()
            assert next(j for j in b_jobs if j["id"] == jb_id)["status"] == "PENDING"

            # 5) 需求 2：多店铺防关联发布门禁 -> 违规文案直接 422 拦截，合规文案放行，超日发上限 429 拦截
            r_bad_pub = await client.post(
                "/api/edge/jobs",
                headers=admin_hdrs,
                json={
                    "client_id": ca_id,
                    "job_type": "store_publish",
                    "store_id": store_a_id,
                    "title": "Buy on WhatsApp www.offplatform.com!",
                    "payload": {"caption": "DM WhatsApp www.offplatform.com"},
                },
            )
            assert r_bad_pub.status_code == 422

            r_ok_pub = await client.post(
                "/api/edge/jobs",
                headers=admin_hdrs,
                json={
                    "client_id": ca_id,
                    "job_type": "store_publish",
                    "store_id": store_a_id,
                    "title": "Foam Car Interior Cleaner Demo",
                    "payload": {
                        "caption": "Easy spray and wipe car interior cleaner. Tap the yellow cart!",
                        "local_video_path": done_a["local_output_path"],
                    },
                },
            )
            assert r_ok_pub.status_code == 200, r_ok_pub.text
            pub_done = await runner_a.run_once()
            assert pub_done is not None and pub_done["status"] == "COMPLETED"
            assert pub_done["publish_receipt"]["proxy_profile_tag"] == "isp-us-tx-static-01"

            # 同日第 2 条发布触发店铺日发上限 1 条 -> HTTP 429 防 CHR 限流
            r_limit = await client.post(
                "/api/edge/jobs",
                headers=admin_hdrs,
                json={
                    "client_id": ca_id,
                    "job_type": "store_publish",
                    "store_id": store_a_id,
                    "title": "Second post same day",
                    "payload": {"caption": "Clean dashboard fast!"},
                },
            )
            assert r_limit.status_code == 429

            # 6) 管理员一键远程吊销客户 A 的 Mac mini 轻节点 -> 再次心跳/领单立即 403
            r_rev = await client.post(
                f"/api/edge/nodes/{mac_a}/revoke",
                headers=admin_hdrs,
                json={"reason": "合作到期"},
            )
            assert r_rev.status_code == 200
            with pytest.raises(Exception):
                await runner_a.heartbeat()
    finally:
        reset_engine()
        get_settings.cache_clear()


def test_edge_agent_nuitka_build_script_check():
    sh = ROOT_DIR / "deploy" / "mac_mini" / "build_edge_agent_nuitka.sh"
    assert subprocess.run(["bash", "-n", str(sh)], check=False).returncode == 0
    assert subprocess.run(["bash", str(sh), "--check"], check=False).returncode == 0
