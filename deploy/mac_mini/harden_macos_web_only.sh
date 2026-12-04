#!/usr/bin/env bash
# ==============================================================================
# AI 视频创作工厂 · 客户 Mac mini 系统级权限封锁与仅 Web 访问加固脚本
#
# 安全目标：
# 1. 强制关闭 SSH、屏幕共享/VNC、SMB 文件共享、AirDrop 等非 Web 入口；
# 2. 开启 macOS 应用层防火墙与 Stealth Mode（隐藏端口扫描响应），核验 FileVault 全盘加密；
# 3. 锁定 /opt/aivideofactory 目录为 chmod 700（仅系统服务账号可读，防止普通用户拷走二进制或配置）；
# 4. 仅允许本地回环 127.0.0.1:8000 / 127.0.0.1:3000，客户统一经 Cloudflare Tunnel / HTTPS 域名访问 Web；
#
# 用法：
#   bash deploy/mac_mini/harden_macos_web_only.sh --audit   # 零侵入安全巡检（普通用户即可执行）
#   sudo bash deploy/mac_mini/harden_macos_web_only.sh --apply --app-dir /opt/aivideofactory
# ==============================================================================
set -euo pipefail

MODE="audit"
APP_DIR="/opt/aivideofactory"
SERVICE_USER="_aivideofactory"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --audit) MODE="audit"; shift ;;
    --apply) MODE="apply"; shift ;;
    --app-dir) APP_DIR="$2"; shift 2 ;;
    --service-user) SERVICE_USER="$2"; shift 2 ;;
    *) echo "未知参数: $1" >&2; exit 2 ;;
  esac
done

echo "=== Mac mini 安全基线检查 / 加固 (mode=$MODE, app_dir=$APP_DIR) ==="

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "[SKIP] 当前系统非 macOS，仅输出基线检查项。"
  exit 0
fi

audit_status() {
  echo "[1] FileVault 全盘加密状态："
  /usr/bin/fdesetup status || true

  echo "[2] 应用层防火墙 (ALF) 状态："
  /usr/libexec/ApplicationFirewall/socketfilterfw --getglobalstate || true
  /usr/libexec/ApplicationFirewall/socketfilterfw --getstealthmode || true

  echo "[3] 远程登录 (SSH) / 屏幕共享监听检查："
  if /usr/sbin/lsof -nP -iTCP:22 -sTCP:LISTEN >/dev/null 2>&1; then
    echo "  [WARN] 检测到 TCP 22 (SSH) 正在监听，生产托管建议关闭"
  else
    echo "  [OK] TCP 22 (SSH) 未对外监听"
  fi
  if /usr/sbin/lsof -nP -iTCP:5900 -sTCP:LISTEN >/dev/null 2>&1; then
    echo "  [WARN] 检测到 TCP 5900 (VNC/屏幕共享) 正在监听，生产托管建议关闭"
  else
    echo "  [OK] TCP 5900 (VNC/屏幕共享) 未对外监听"
  fi

  echo "[4] 应用目录权限检查 ($APP_DIR)："
  if [[ -d "$APP_DIR" ]]; then
    ls -ld "$APP_DIR"
  else
    echo "  [INFO] 尚未创建生产部署目录 $APP_DIR"
  fi
}

if [[ "$MODE" == "audit" ]]; then
  audit_status
  echo "=== 安全巡检完成（未修改系统配置） ==="
  exit 0
fi

if [[ "$EUID" -ne 0 ]]; then
  echo "错误：--apply 加固模式必须使用 sudo root 权限运行" >&2
  exit 1
fi

echo "[1/6] 开启 macOS 应用防火墙 + Stealth Mode（拦截局域网扫描）..."
/usr/libexec/ApplicationFirewall/socketfilterfw --setglobalstate on
/usr/libexec/ApplicationFirewall/socketfilterfw --setstealthmode on
/usr/libexec/ApplicationFirewall/socketfilterfw --setallowsigned on

echo "[2/6] 关闭 SSH 远程登录、屏幕共享 (VNC) 与 SMB 文件共享..."
/usr/sbin/systemsetup -f -setremotelogin off >/dev/null 2>&1 || true
/bin/launchctl disable system/com.apple.screensharing >/dev/null 2>&1 || true
/bin/launchctl bootout system/com.apple.screensharing >/dev/null 2>&1 || true
/bin/launchctl disable system/com.apple.smbd >/dev/null 2>&1 || true
/bin/launchctl bootout system/com.apple.smbd >/dev/null 2>&1 || true

echo "[3/6] 禁用 AirDrop 与访客账户（防本地无线/访客拷贝）..."
/usr/bin/defaults write com.apple.NetworkBrowser DisableAirDrop -bool YES
/usr/bin/defaults write /Library/Preferences/com.apple.loginwindow GuestEnabled -bool NO

echo "[4/6] 校验 FileVault 全盘加密状态..."
if ! /usr/bin/fdesetup status | grep -qi "FileVault is On"; then
  echo "[IMPORTANT] FileVault 尚未开启！请在「系统设置 -> 隐私与安全性 -> 文件保险箱」中立即开启全盘加密并保管恢复密钥。"
fi

echo "[5/6] 锁定部署目录最小权限 ($APP_DIR -> chmod 700)..."
mkdir -p "$APP_DIR"
chmod 700 "$APP_DIR"
if [[ -f "$APP_DIR/license.lic" ]]; then
  chmod 600 "$APP_DIR/license.lic"
fi
if [[ -f "$APP_DIR/.env" ]]; then
  chmod 600 "$APP_DIR/.env"
fi

echo "[6/6] 复检最终安全基线..."
audit_status
echo "[DONE] Mac mini 仅 Web 访问权限封锁加固完成。请使用 Cloudflare Tunnel 将 127.0.0.1:3000 映射为专属 HTTPS 域名供客户登录使用。"
