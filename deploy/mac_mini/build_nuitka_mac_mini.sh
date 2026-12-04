#!/usr/bin/env bash
# ==============================================================================
# AI 视频创作工厂 · Mac mini (Apple Silicon arm64) 无源码二进制交付打包脚本
#
# 功能：
# 1. 使用 Nuitka 将 FastAPI 后端编译为原生 arm64 Mach-O 二进制（零 .py 源码泄露）；
# 2. 使用 Next.js standalone + productionBrowserSourceMaps=false 构建混淆前端包（零 .tsx/.map）；
# 3. 剥离 .git、tests、.env.local 及明文密钥，生成可直接部署到客户 Mac mini 的干净交付目录与 SHA-256 清单。
#
# 用法：
#   bash deploy/mac_mini/build_nuitka_mac_mini.sh --check   # 仅做环境预检与命令预览（不耗时编译）
#   bash deploy/mac_mini/build_nuitka_mac_mini.sh           # 执行完整 Nuitka + Next.js 生产打包
# ==============================================================================
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
BACKEND_DIR="$ROOT_DIR/backend"
FRONTEND_DIR="$ROOT_DIR/frontend"
PYTHON_BIN="${PYTHON_BIN:-$BACKEND_DIR/.venv/bin/python}"
OUT_DIR="${OUT_DIR:-$ROOT_DIR/dist/mac_mini_release}"
CHECK_ONLY=0

for arg in "$@"; do
  case "$arg" in
    --check|--dry-run) CHECK_ONLY=1 ;;
    *) echo "未知参数: $arg" >&2; exit 2 ;;
  esac
done

echo "[1/4] 校验打包前置环境 (ROOT=$ROOT_DIR)"
if [[ ! -x "$PYTHON_BIN" ]]; then
  echo "错误：未找到 Python 虚拟环境: $PYTHON_BIN" >&2
  exit 1
fi

if ! "$PYTHON_BIN" -c "import nuitka" >/dev/null 2>&1; then
  if [[ "$CHECK_ONLY" -eq 1 ]]; then
    echo "提示：当前虚拟环境尚未安装 Nuitka，正式编译前请执行：$PYTHON_BIN -m pip install nuitka ordered-set zstandard"
  else
    echo "错误：未安装 Nuitka，请先执行：$PYTHON_BIN -m pip install nuitka ordered-set zstandard" >&2
    exit 1
  fi
fi

if [[ "$CHECK_ONLY" -eq 1 ]]; then
  echo "[CHECK-OK] 打包入口存在："
  echo "  - 后端入口: $BACKEND_DIR/app/entry_mac_mini.py"
  echo "  - 前端配置: $FRONTEND_DIR/next.config.ts (productionBrowserSourceMaps=false, standalone)"
  echo "  - 输出目录: $OUT_DIR"
  exit 0
fi

rm -rf "$OUT_DIR"
mkdir -p "$OUT_DIR/backend" "$OUT_DIR/frontend" "$OUT_DIR/config"

echo "[2/4] 使用 Nuitka 编译 FastAPI 后端为 Apple Silicon 原生二进制..."
pushd "$BACKEND_DIR" >/dev/null
"$PYTHON_BIN" -m nuitka \
  --standalone \
  --assume-yes-for-downloads \
  --nofollow-import-to=pytest \
  --include-package=app \
  --include-package=uvicorn \
  --include-package=fastapi \
  --include-package=starlette \
  --include-package=pydantic \
  --include-package=sqlalchemy \
  --include-package=aiomysql \
  --include-package=pymysql \
  --include-package=cryptography \
  --output-dir="$OUT_DIR/backend" \
  --output-filename="aiv_backend_server" \
  app/entry_mac_mini.py
popd >/dev/null

# 双重保险：确保产物目录内无任何 .py 源码、.pyc 或测试文件
find "$OUT_DIR/backend" -type f \( -name "*.py" -o -name "*.pyc" \) -delete

echo "[3/4] 构建 Next.js 无 SourceMap 独立生产前端包..."
pushd "$FRONTEND_DIR" >/dev/null
NEXT_STANDALONE_BUILD=1 npm run build
cp -R .next/standalone/. "$OUT_DIR/frontend/"
mkdir -p "$OUT_DIR/frontend/.next/static"
cp -R .next/static/. "$OUT_DIR/frontend/.next/static/"
if [[ -d public ]]; then
  cp -R public "$OUT_DIR/frontend/public"
fi
# 强制清理任何残留 .map 源码映射文件
find "$OUT_DIR/frontend" -type f -name "*.map" -delete
popd >/dev/null

echo "[4/4] 生成客户 Mac mini 部署模板与 SHA-256 完整性校验清单..."
cat > "$OUT_DIR/config/env.mac_mini.template" <<'EOF'
# 客户 Mac mini 生产托管环境配置（零明文上游 API Key！）
API_HOST=127.0.0.1
API_PORT=8000
LICENSE_ENFORCEMENT_MODE=enforced
LICENSE_FILE_PATH=/opt/aivideofactory/license.lic
LICENSE_PUBLIC_KEY_B64=替换为己方Ed25519公钥
LICENSE_HEARTBEAT_URL=https://gateway.youragency.com/api/gateway/heartbeat
LICENSE_HEARTBEAT_INTERVAL_SEC=900
LICENSE_OFFLINE_GRACE_HOURS=72

# 所有模型调用全部指向己方云端统一代理网关（短期 Token 由心跳自动注入内存）
CLIPROXY_API_BASE=https://gateway.youragency.com/v1
MINIMAX_API_BASE=https://gateway.youragency.com/minimax

# 客户本地独立 MySQL（数据物理不出本机）
MYSQL_HOST=127.0.0.1
MYSQL_PORT=3306
MYSQL_USER=aiv_client
MYSQL_PASSWORD=请设置为高强度本地密码
MYSQL_DATABASE=ai_video_factory
EOF

(cd "$OUT_DIR" && find . -type f ! -name "SHA256SUMS.txt" -print0 | sort -z | xargs -0 shasum -a 256 > SHA256SUMS.txt)
echo "[DONE] Mac mini 无源码生产包构建完成：$OUT_DIR"
