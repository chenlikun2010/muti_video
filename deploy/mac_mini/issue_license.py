#!/usr/bin/env python3
"""己方运维专用：Ed25519 密钥对生成与客户 Mac mini 硬件指纹 License 签发工具。

用法示例：
  1) 首次生成己方私钥与公钥（私钥仅留在己方云端，严禁下发到客户 Mac mini）：
     python3 deploy/mac_mini/issue_license.py --gen-keys

  2) 为指定客户 Mac mini 签发 90 天授权文件 license.lic：
     python3 deploy/mac_mini/issue_license.py \
       --private-key "<PRIV_KEY_B64>" \
       --machine-id "mac-xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx" \
       --client-id "client_us_001" \
       --client-name "美区个护旗舰店" \
       --max-stores 10 \
       --days 90 \
       --out ./license.lic
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT_DIR / "backend"))

from app.services.license_guard import (  # noqa: E402
    collect_apple_hardware_fingerprint,
    generate_ed25519_keypair,
    sign_license_payload,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="AI 视频工厂 Mac mini 硬件指纹 License 签发工具")
    parser.add_argument("--gen-keys", action="store_true", help="生成新的 Ed25519 私钥与公钥")
    parser.add_argument("--show-local-fp", action="store_true", help="打印本机 Apple 硬件指纹")
    parser.add_argument("--private-key", default="", help="己方 Ed25519 私钥 (Base64)")
    parser.add_argument("--machine-id", default="", help="客户 Mac mini 硬件指纹 machine_id")
    parser.add_argument("--client-id", default="client_001", help="客户唯一编码")
    parser.add_argument("--client-name", default="出海客户", help="客户显示名称")
    parser.add_argument("--max-stores", type=int, default=10, help="允许绑定的最大海外店铺数量")
    parser.add_argument("--days", type=int, default=90, help="授权有效天数")
    parser.add_argument(
        "--modules",
        default="create,slideshow,drama,smart_edit,agent,a2a",
        help="开通的功能模块（逗号分隔）",
    )
    parser.add_argument("--out", default="license.lic", help="输出 license.lic 文件路径")
    args = parser.parse_args()

    if args.show_local_fp:
        print(json.dumps(collect_apple_hardware_fingerprint().to_dict(), ensure_ascii=False, indent=2))
        return 0

    if args.gen_keys:
        priv_b64, pub_b64 = generate_ed25519_keypair()
        print("=== Ed25519 密钥对已生成（私钥严禁泄露给客户，公钥编译进客户 Mac mini） ===")
        print(f"PRIVATE_KEY_B64={priv_b64}")
        print(f"LICENSE_PUBLIC_KEY_B64={pub_b64}")
        return 0

    if not args.private_key or not args.machine_id:
        parser.error("签发 License 必须提供 --private-key 与 --machine-id")

    now = datetime.now(UTC)
    payload = {
        "license_id": f"lic-{uuid.uuid4().hex[:12]}",
        "client_id": args.client_id.strip(),
        "client_name": args.client_name.strip(),
        "machine_id": args.machine_id.strip(),
        "max_stores": max(1, int(args.max_stores)),
        "enabled_modules": [m.strip() for m in args.modules.split(",") if m.strip()],
        "issued_at": now.isoformat().replace("+00:00", "Z"),
        "expires_at": (now + timedelta(days=max(1, int(args.days)))).isoformat().replace("+00:00", "Z"),
    }
    signed = sign_license_payload(args.private_key, payload)
    out_path = Path(args.out).resolve()
    out_path.write_text(json.dumps(signed, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已签发硬件绑定授权文件: {out_path}")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
