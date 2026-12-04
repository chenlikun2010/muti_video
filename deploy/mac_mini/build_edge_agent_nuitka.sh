#!/usr/bin/env bash
# ==============================================================================
# 客户 Mac mini 极轻量边端执行器 Nuitka 单文件二进制打包脚本
#
# 特点：
# - 仅打包 deploy/mac_mini/edge_agent.py，绝不包含任何平台源码、Prompt、前端或数据库；
# - 输出单个 arm64 原生可执行文件 dist/edge_agent/aiv_edge_agent（体积极小，5 分钟即可接入一台客户 Mac mini）。
#
# 用法：
#   bash deploy/mac_mini/build_edge_agent_nuitka.sh --check
#   bash deploy/mac_mini/build_edge_agent_nuitka.sh
# ==============================================================================
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PYTHON_BIN="${PYTHON_BIN:-$ROOT_DIR/backend/.venv/bin/python}"
ENTRY_PY="$ROOT_DIR/deploy/mac_mini/edge_agent.py"
OUT_DIR="${OUT_DIR:-$ROOT_DIR/dist/edge_agent}"
CHECK_ONLY=0

for arg in "$@"; do
  case "$arg" in
    --check|--dry-run) CHECK_ONLY=1 ;;
    *) echo "未知参数: $arg" >&2; exit 2 ;;
  esac
done

if [[ ! -f "$ENTRY_PY" ]]; then
  echo "错误：未找到边端入口脚本: $ENTRY_PY" >&2
  exit 1
fi

if [[ "$CHECK_ONLY" -eq 1 ]]; then
  echo "[CHECK-OK] 客户 Mac mini 轻量边端执行器入口就绪: $ENTRY_PY"
  echo "  - 目标产物: $OUT_DIR/aiv_edge_agent（零平台源码 / 零前端 / 零数据库）"
  exit 0
fi

rm -rf "$OUT_DIR"
mkdir -p "$OUT_DIR"

"$PYTHON_BIN" -m nuitka \
  --onefile \
  --assume-yes-for-downloads \
  --include-package=websockets \
  --output-dir="$OUT_DIR" \
  --output-filename="aiv_edge_agent" \
  "$ENTRY_PY"

shasum -a 256 "$OUT_DIR/aiv_edge_agent" > "$OUT_DIR/SHA256SUMS.txt"
echo "[DONE] 客户 Mac mini 轻量边端二进制构建完成：$OUT_DIR/aiv_edge_agent"
