"""TDD：验证 Mac mini 托管安全四件套全链路：
1. Apple Silicon 硬件指纹采集 + Ed25519 非对称 License 签发、验签、篡改拦截、跨机克隆拦截与过期拦截；
2. 云端统一 API 代理网关（app.gateway_server）：心跳换短期 Token、代理 CLIProxy / MiniMax 自动注入云端真 Key（客户机零真 Key）、配额耗尽 429 拦截、远程一键吊销 403 拦截与续费恢复；
3. 客户端 LicenseEnforcementMiddleware（enforced 模式）：合法授权放行新建任务，换机克隆/吊销时拦截 POST 写接口（HTTP 402）同时保留 GET 历史视频只读访问（体面熔断）；
4. Nuitka 打包脚本、macOS 仅 Web 权限封锁脚本语法/预检与 Next.js 无 SourceMap 生产配置校验。
"""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import get_settings
from app.services.license_guard import (
    collect_apple_hardware_fingerprint,
    generate_ed25519_keypair,
    license_guard,
    sign_license_payload,
    verify_license_dict,
)


def test_apple_hardware_fingerprint_and_ed25519_license_anti_clone_and_anti_tamper():
    fp1 = collect_apple_hardware_fingerprint()
    fp2 = collect_apple_hardware_fingerprint()
    assert fp1.machine_id == fp2.machine_id
    assert len(fp1.machine_id) >= 20
    assert fp1.machine_id.startswith(("mac-", "node-"))

    priv_b64, pub_b64 = generate_ed25519_keypair()
    now = datetime.now(UTC)
    payload = {
        "license_id": "lic-test-001",
        "client_id": "client_us_001",
        "client_name": "美区测试客户",
        "machine_id": fp1.machine_id,
        "max_stores": 8,
        "enabled_modules": ["create", "drama", "smart_edit", "a2a"],
        "issued_at": (now - timedelta(minutes=1)).isoformat().replace("+00:00", "Z"),
        "expires_at": (now + timedelta(days=90)).isoformat().replace("+00:00", "Z"),
    }
    signed = sign_license_payload(priv_b64, payload)

    # 1) 正常本机验签通过
    ok_res = verify_license_dict(signed, pub_b64, fp1.machine_id, now_utc=now)
    assert ok_res.valid is True
    assert ok_res.code == "OK"

    # 2) 防跨机硬盘克隆：换一台 machine_id 立即拒绝
    clone_res = verify_license_dict(signed, pub_b64, "mac-cloned-other-machine-999999", now_utc=now)
    assert clone_res.valid is False
    assert clone_res.code == "MACHINE_MISMATCH"

    # 3) 防篡改过期时间或店铺配额：修改 payload 后 Ed25519 验签失败
    tampered = json.loads(json.dumps(signed))
    tampered["payload"]["max_stores"] = 999
    tamper_res = verify_license_dict(tampered, pub_b64, fp1.machine_id, now_utc=now)
    assert tamper_res.valid is False
    assert tamper_res.code == "INVALID_SIGNATURE"

    # 4) 过期拦截
    expired_res = verify_license_dict(signed, pub_b64, fp1.machine_id, now_utc=now + timedelta(days=91))
    assert expired_res.valid is False
    assert expired_res.code == "EXPIRED"


@pytest.mark.asyncio
async def test_cloud_api_gateway_heartbeat_proxy_quota_and_remote_revoke(tmp_path: Path, monkeypatch):
    priv_b64, pub_b64 = generate_ed25519_keypair()
    fp = collect_apple_hardware_fingerprint()
    now = datetime.now(UTC)
    lic = sign_license_payload(
        priv_b64,
        {
            "license_id": "lic-gw-01",
            "client_id": "client_us_alpha",
            "client_name": "美区 Alpha 品牌",
            "machine_id": fp.machine_id,
            "max_stores": 5,
            "enabled_modules": ["create", "a2a"],
            "issued_at": (now - timedelta(minutes=1)).isoformat().replace("+00:00", "Z"),
            "expires_at": (now + timedelta(days=30)).isoformat().replace("+00:00", "Z"),
        },
    )

    monkeypatch.setenv("LICENSE_PUBLIC_KEY_B64", pub_b64)
    monkeypatch.setenv("GATEWAY_ADMIN_SECRET", "adm-secret-xyz")
    monkeypatch.setenv("GATEWAY_SIGNING_SECRET", "gw-sign-secret-0123456789abcdef")
    monkeypatch.setenv("CLIPROXY_API_BASE", "https://upstream-cliproxy.test/v1")
    monkeypatch.setenv("CLIPROXY_API_KEY", "sk-real-cloud-cliproxy-secret")
    monkeypatch.setenv("MINIMAX_API_BASE", "https://upstream-minimax.test")
    monkeypatch.setenv("MINIMAX_API_KEY", "sk-real-cloud-minimax-secret")
    get_settings.cache_clear()

    seen_upstream_headers: list[dict[str, str]] = []

    def _mock_upstream(request: httpx.Request) -> httpx.Response:
        seen_upstream_headers.append(
            {"url": str(request.url), "auth": request.headers.get("authorization", "")}
        )
        return httpx.Response(200, json={"ok": True, "upstream_path": request.url.path})

    from app.gateway_server import create_gateway_app

    gw_app = create_gateway_app(
        state_file=tmp_path / "gw_state.json",
        upstream_transport=httpx.MockTransport(_mock_upstream),
    )

    try:
        async with AsyncClient(transport=ASGITransport(app=gw_app), base_url="http://gw.test") as client:
            # 1) 管理员登记该客户 Mac mini 配额为 2 次调用
            r_reg = await client.post(
                "/api/gateway/admin/devices",
                headers={"X-Gateway-Admin-Secret": "adm-secret-xyz"},
                json={
                    "machine_id": fp.machine_id,
                    "client_id": "client_us_alpha",
                    "client_name": "美区 Alpha 品牌",
                    "quota_limit": 2,
                },
            )
            assert r_reg.status_code == 200, r_reg.text

            # 2) 客户 Mac mini 发心跳换取短期 Token
            r_hb = await client.post(
                "/api/gateway/heartbeat",
                json={"machine_id": fp.machine_id, "hw_model": fp.hw_model, "license": lic},
            )
            assert r_hb.status_code == 200, r_hb.text
            hb_data = r_hb.json()
            assert hb_data["status"] == "active"
            short_token = hb_data["short_lived_token"]
            assert short_token.startswith("gw.")
            assert hb_data["quota_remaining"] == 2

            # 3) 代理调用 CLIProxy（/v1/chat/completions）与 MiniMax（/minimax/v1/t2a_v2），验证云端自动注入真实 Key
            r_p1 = await client.post(
                "/v1/chat/completions",
                headers={"Authorization": f"Bearer {short_token}"},
                json={"model": "gemini-3.5-flash-lite", "messages": [{"role": "user", "content": "hi"}]},
            )
            assert r_p1.status_code == 200, r_p1.text
            r_p2 = await client.post(
                "/minimax/v1/t2a_v2",
                headers={"Authorization": f"Bearer {short_token}"},
                json={"text": "hello"},
            )
            assert r_p2.status_code == 200, r_p2.text
            assert seen_upstream_headers[0]["auth"] == "Bearer sk-real-cloud-cliproxy-secret"
            assert seen_upstream_headers[1]["auth"] == "Bearer sk-real-cloud-minimax-secret"

            # 4) 第 3 次调用触发配额上限熔断 (429)
            r_p3 = await client.post(
                "/v1/chat/completions",
                headers={"Authorization": f"Bearer {short_token}"},
                json={"model": "gemini-3.5-flash-lite", "messages": []},
            )
            assert r_p3.status_code == 429

            # 5) 管理员远程一键吊销该机器 -> 再次心跳直接 403 revoked，且原有短期 Token 立刻失效 (403)
            r_rev = await client.post(
                "/api/gateway/admin/revoke",
                headers={"X-Gateway-Admin-Secret": "adm-secret-xyz"},
                json={"machine_id": fp.machine_id, "reason": "合同到期"},
            )
            assert r_rev.status_code == 200

            r_hb_rev = await client.post(
                "/api/gateway/heartbeat",
                json={"machine_id": fp.machine_id, "hw_model": fp.hw_model, "license": lic},
            )
            assert r_hb_rev.status_code == 403
            assert r_hb_rev.json()["status"] == "revoked"

            r_p_rev = await client.post(
                "/v1/chat/completions",
                headers={"Authorization": f"Bearer {short_token}"},
                json={"model": "gemini-3.5-flash-lite", "messages": []},
            )
            assert r_p_rev.status_code == 403
    finally:
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_enforced_middleware_blocks_mutations_and_keeps_readonly_history(tmp_path: Path, monkeypatch):
    priv_b64, pub_b64 = generate_ed25519_keypair()
    fp = collect_apple_hardware_fingerprint()
    now = datetime.now(UTC)

    # 先写入一个绑定了错误机器指纹的 License（模拟客户整盘克隆到另一台 Mac mini）
    bad_lic_path = tmp_path / "cloned_license.lic"
    bad_lic_path.write_text(
        json.dumps(
            sign_license_payload(
                priv_b64,
                {
                    "license_id": "lic-clone-test",
                    "client_id": "client_clone",
                    "machine_id": "mac-different-hardware-id-0000",
                    "issued_at": (now - timedelta(minutes=1)).isoformat().replace("+00:00", "Z"),
                    "expires_at": (now + timedelta(days=30)).isoformat().replace("+00:00", "Z"),
                },
            )
        ),
        encoding="utf-8",
    )

    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'lic_mw.sqlite3'}")
    monkeypatch.setenv("LOCAL_STORAGE_DIR", str(tmp_path / "storage"))
    monkeypatch.setenv("AUTO_CREATE_TABLES", "true")
    monkeypatch.setenv("AUTH_ENFORCEMENT_MODE", "optional")
    monkeypatch.setenv("LICENSE_ENFORCEMENT_MODE", "enforced")
    monkeypatch.setenv("LICENSE_FILE_PATH", str(bad_lic_path))
    monkeypatch.setenv("LICENSE_PUBLIC_KEY_B64", pub_b64)
    monkeypatch.setenv("LICENSE_HEARTBEAT_URL", "")

    from app.core.database import init_db, reset_engine
    from app.main import create_app

    get_settings.cache_clear()
    license_guard.reset_for_tests()
    reset_engine()
    await init_db()
    app = create_app(start_worker=False)

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 1) 克隆机器：新建任务与 A2A 接口均被优雅拦截 (HTTP 402)
            r_post = await client.post("/api/tasks", json={"product_id": 1, "title": "blocked"})
            assert r_post.status_code == 402
            assert r_post.json()["license_code"] == "MACHINE_MISMATCH"

            r_a2a = await client.post("/a2a", json={"jsonrpc": "2.0", "id": "1", "method": "message/send", "params": {}})
            assert r_a2a.status_code == 402

            # 2) 体面只读保留：查询健康状态、授权状态、历史任务列表依然 200 放行
            assert (await client.get("/health")).status_code == 200
            r_st = await client.get("/api/license/status")
            assert r_st.status_code == 200
            assert r_st.json()["creation_allowed"] is False
            assert (await client.get("/api/tasks")).status_code == 200

            # 3) 换上绑定本机指纹的合法 License -> 立即恢复放行！
            good_lic_path = tmp_path / "valid_license.lic"
            good_lic_path.write_text(
                json.dumps(
                    sign_license_payload(
                        priv_b64,
                        {
                            "license_id": "lic-valid-001",
                            "client_id": "client_us_ok",
                            "client_name": "合法客户",
                            "machine_id": fp.machine_id,
                            "issued_at": (now - timedelta(minutes=1)).isoformat().replace("+00:00", "Z"),
                            "expires_at": (now + timedelta(days=30)).isoformat().replace("+00:00", "Z"),
                        },
                    )
                ),
                encoding="utf-8",
            )
            monkeypatch.setenv("LICENSE_FILE_PATH", str(good_lic_path))
            get_settings.cache_clear()

            r_st_ok = await client.get("/api/license/status")
            assert r_st_ok.status_code == 200
            assert r_st_ok.json()["creation_allowed"] is True
            assert r_st_ok.json()["client_id"] == "client_us_ok"
    finally:
        license_guard.reset_for_tests()
        reset_engine()
        get_settings.cache_clear()


def test_nuitka_and_macos_hardening_scripts_and_next_config_integrity():
    root = Path(__file__).resolve().parents[2]
    build_sh = root / "deploy" / "mac_mini" / "build_nuitka_mac_mini.sh"
    harden_sh = root / "deploy" / "mac_mini" / "harden_macos_web_only.sh"
    next_cfg = (root / "frontend" / "next.config.ts").read_text(encoding="utf-8")

    assert "productionBrowserSourceMaps: false" in next_cfg
    assert subprocess.run(["bash", "-n", str(build_sh)], check=False).returncode == 0
    assert subprocess.run(["bash", "-n", str(harden_sh)], check=False).returncode == 0
    assert subprocess.run(["bash", str(build_sh), "--check"], check=False).returncode == 0
    assert subprocess.run(["bash", str(harden_sh), "--audit"], check=False).returncode == 0
