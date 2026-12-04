"""Mac mini Nuitka 二进制独立入口（编译为 Mach-O arm64 可执行文件后运行）。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import uvicorn


def _prepare_runtime_env() -> None:
    if getattr(sys, "frozen", False) or "__compiled__" in globals():
        base_dir = Path(sys.executable).resolve().parent
        os.environ.setdefault("LICENSE_ENFORCEMENT_MODE", "enforced")
        os.environ.setdefault("LICENSE_FILE_PATH", str(base_dir / "license.lic"))


def main() -> None:
    _prepare_runtime_env()
    # 生产托管强制仅监听本机回环 127.0.0.1，严禁直接暴露局域网端口，统一经 HTTPS 反向代理/隧道开放 Web 访问
    host = os.environ.get("API_HOST", "127.0.0.1")
    port = int(os.environ.get("API_PORT", "8000"))
    from app.main import app  # noqa: E402

    uvicorn.run(app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
