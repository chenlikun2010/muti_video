"""TDD：验证「先调用云端 API 鉴权，否则无法进入系统」全局门禁 + 账号/Mac mini 轻节点联动熔断。"""

from __future__ import annotations

from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import get_settings


@pytest.mark.asyncio
async def test_global_cloud_auth_guard_and_account_edge_node_kill_switch(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'auth_guard.sqlite3'}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(tmp_path / "storage"))
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")
    # 不显式设置 AUTH_ENFORCEMENT_MODE，验证默认即开启强制云端鉴权（required）
    monkeypatch.delenv("AUTH_ENFORCEMENT_MODE", raising=False)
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
        async with AsyncClient(transport=transport, base_url="http://cloud.test") as client:
            # 1) 未登录时：所有核心业务 API 全部被全局中间件强制拦截 (401 AUTH_REQUIRED)
            for protected_path in [
                "/api/dashboard/summary",
                "/api/tasks",
                "/api/products",
                "/api/clients",
                "/api/templates",
                "/api/edge/nodes",
            ]:
                r = await client.get(protected_path)
                assert r.status_code == 401, f"{protected_path} 应被强制拦截，实际返回 {r.status_code}"
                assert r.json()["code"] == "AUTH_REQUIRED"

            # 白名单：/health 与 /api/auth/me 可访问，且 /api/auth/me 告知前端当前为 required 且未登录
            assert (await client.get("/health")).status_code == 200
            r_me_anon = await client.get("/api/auth/me")
            assert r_me_anon.status_code == 200
            assert r_me_anon.json()["authenticated"] is False
            assert r_me_anon.json()["auth_enforcement_mode"] == "required"

            # 2) 错误密码无法通过云端鉴权
            r_bad = await client.post("/api/auth/login", json={"username": "admin", "password": "wrong"})
            assert r_bad.status_code == 401

            # 3) 管理员云端登录成功 -> 全部业务接口放行
            r_admin = await client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
            assert r_admin.status_code == 200
            admin_hdrs = {"Authorization": f"Bearer {r_admin.json()['access_token']}"}

            assert (await client.get("/api/dashboard/summary", headers=admin_hdrs)).status_code == 200
            assert (await client.get("/api/tasks", headers=admin_hdrs)).status_code == 200
            r_me_admin = await client.get("/api/auth/me", headers=admin_hdrs)
            assert r_me_admin.json()["authenticated"] is True
            assert r_me_admin.json()["user"]["role"] == "admin"

            # 4) 创建客户 A + 专属客户账号
            cli_id = (
                await client.post(
                    "/api/clients",
                    headers=admin_hdrs,
                    json={"name": "汽车清洁测试客户", "product_category": "automotive_care"},
                )
            ).json()["id"]
            r_u = await client.post(
                "/api/auth/users",
                headers=admin_hdrs,
                json={
                    "username": "car_owner",
                    "password": "carpassword123",
                    "display_name": "汽车清洁客户账号",
                    "role": "client_user",
                    "client_id": cli_id,
                },
            )
            assert r_u.status_code == 200
            user_id = r_u.json()["id"]

            r_cli_login = await client.post(
                "/api/auth/login",
                json={"username": "car_owner", "password": "carpassword123"},
            )
            assert r_cli_login.status_code == 200
            cli_hdrs = {"Authorization": f"Bearer {r_cli_login.json()['access_token']}"}
            assert (await client.get("/api/dashboard/summary", headers=cli_hdrs)).status_code == 200

            # 5) 管理员停用客户账号 -> 已登录 Token 立即失效 (401)，且无法重新登录 (403)
            r_disable = await client.post(
                f"/api/auth/users/{user_id}/status",
                headers=admin_hdrs,
                json={"is_active": False},
            )
            assert r_disable.status_code == 200
            assert r_disable.json()["is_active"] is False

            assert (await client.get("/api/dashboard/summary", headers=cli_hdrs)).status_code == 401
            r_me_disabled = await client.get("/api/auth/me", headers=cli_hdrs)
            assert r_me_disabled.json()["authenticated"] is False
            assert "停用" in r_me_disabled.json()["revoked_reason"]
            assert (
                await client.post(
                    "/api/auth/login",
                    json={"username": "car_owner", "password": "carpassword123"},
                )
            ).status_code == 403

            # 恢复账号 -> 立即恢复访问
            assert (
                await client.post(
                    f"/api/auth/users/{user_id}/status",
                    headers=admin_hdrs,
                    json={"is_active": True},
                )
            ).status_code == 200
            assert (await client.get("/api/dashboard/summary", headers=cli_hdrs)).status_code == 200

            # 6) 账号 + Mac mini 轻节点联动熔断
            mac_id = "mac-mini-car-client-001"
            r_reg = await client.post(
                "/api/edge/nodes/register",
                headers=admin_hdrs,
                json={
                    "machine_id": mac_id,
                    "client_id": cli_id,
                    "node_name": "客户A-MacMini",
                    "local_storage_policy": "local_only",
                },
            )
            assert r_reg.status_code == 200
            assert (await client.get("/api/dashboard/summary", headers=cli_hdrs)).status_code == 200

            # 管理员在云端吊销该客户的 Mac mini 节点 -> 客户浏览器会话 & 重新登录同步立即熔断 (403)
            r_rev = await client.post(
                f"/api/edge/nodes/{mac_id}/revoke",
                headers=admin_hdrs,
                json={"reason": "月度托管到期未续费"},
            )
            assert r_rev.status_code == 200

            r_kicked = await client.get("/api/dashboard/summary", headers=cli_hdrs)
            assert r_kicked.status_code == 403
            assert r_kicked.json()["code"] == "CLIENT_NODES_REVOKED"
            assert "月度托管到期未续费" in r_kicked.json()["detail"]

            r_me_rev = await client.get("/api/auth/me", headers=cli_hdrs)
            assert r_me_rev.json()["authenticated"] is False
            assert "吊销" in r_me_rev.json()["revoked_reason"]

            r_relogin_rev = await client.post(
                "/api/auth/login",
                json={"username": "car_owner", "password": "carpassword123"},
            )
            assert r_relogin_rev.status_code == 403

            # 管理员恢复 Mac mini 节点授权 -> 客户账号与浏览器会话立即恢复正常
            assert (
                await client.post(f"/api/edge/nodes/{mac_id}/restore", headers=admin_hdrs)
            ).status_code == 200
            assert (await client.get("/api/dashboard/summary", headers=cli_hdrs)).status_code == 200
            assert (
                await client.post(
                    "/api/auth/login",
                    json={"username": "car_owner", "password": "carpassword123"},
                )
            ).status_code == 200
    finally:
        reset_engine()
        get_settings.cache_clear()
