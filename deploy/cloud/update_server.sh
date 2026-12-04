#!/usr/bin/env bash
# 云端中心服务器一键从 GitHub 拉取最新代码并无缓存重建部署
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/muti_video}"
PUBLIC_API_BASE="${NEXT_PUBLIC_API_BASE_URL:-https://video.fckvip.cn}"

cd "$APP_DIR"
echo "=== [1/4] 从 GitHub 拉取最新代码 ==="
git pull --ff-only origin main

echo "=== [2/4] 更新后端依赖 ==="
cd "$APP_DIR/backend"
.venv/bin/pip install -e . -q

echo "=== [3/4] 清理 .next 缓存并重新构建前端生产包 ==="
cd "$APP_DIR/frontend"
rm -rf .next
npm ci --no-audit --no-fund
NEXT_PUBLIC_API_BASE_URL="$PUBLIC_API_BASE" npm run build

echo "=== [4/4] 重启云端前后端服务 ==="
systemctl restart aivf-backend.service aivf-frontend.service
sleep 3
systemctl is-active aivf-backend.service
systemctl is-active aivf-frontend.service
echo "=== CLOUD UPDATE COMPLETE ==="
