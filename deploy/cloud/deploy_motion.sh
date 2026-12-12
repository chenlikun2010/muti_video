#!/usr/bin/env bash
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/muti_video}"
STAGE_DIR="${STAGE_DIR:-$APP_DIR/releases/motion-validation}"
MOTION_CHROME="${MOTION_CHROME:?Set MOTION_CHROME to the tested browser executable}"
BACKUP_DIR="$APP_DIR/releases/motion-backup-$(date +%Y%m%d-%H%M%S)"
FILES=(backend/app/services/skill_loader.py backend/app/services/short_drama_skill_engine.py backend/app/services/skill_agent.py frontend/src/app/agent/page.tsx)

test -x "$MOTION_CHROME"
test -f "$STAGE_DIR/frontend/.next/BUILD_ID"
test -f "$STAGE_DIR/tools/huashu-motion/node_modules/huashu-motion/cli/om.js"
test ! -e "$APP_DIR/tools/huashu-motion"
test ! -e "$APP_DIR/.agents/skills/huashu-motion"
mkdir -p "$BACKUP_DIR"
cd "$APP_DIR"
tar -czf "$BACKUP_DIR/source.tar.gz" "${FILES[@]}"
mkdir -p /etc/systemd/system/aivf-backend.service.d
OVERRIDE=/etc/systemd/system/aivf-backend.service.d/motion.conf
test ! -e "$OVERRIDE"
cp -a "$STAGE_DIR/frontend/.next" "$APP_DIR/frontend/.next-motion"

rollback() {
  trap - ERR
  tar -xzf "$BACKUP_DIR/source.tar.gz" -C "$APP_DIR"
  rm -f "$APP_DIR/backend/app/services/motion_service.py" "$OVERRIDE"
  rm -rf "$APP_DIR/.agents/skills/huashu-motion" "$APP_DIR/tools/huashu-motion"
  if test -d "$BACKUP_DIR/next"; then
    rm -rf "$APP_DIR/frontend/.next"
    mv "$BACKUP_DIR/next" "$APP_DIR/frontend/.next"
  fi
  systemctl daemon-reload
  systemctl restart aivf-backend aivf-frontend
  echo "Deployment failed; previous sources and frontend restored: $BACKUP_DIR" >&2
}
trap rollback ERR
for file in "${FILES[@]}"; do cp "$STAGE_DIR/$file" "$APP_DIR/$file"; done
cp "$STAGE_DIR/backend/app/services/motion_service.py" "$APP_DIR/backend/app/services/"
cp -a "$STAGE_DIR/.agents/skills/huashu-motion" "$APP_DIR/.agents/skills/"
cp -a "$STAGE_DIR/tools/huashu-motion" "$APP_DIR/tools/"
printf '[Service]\nEnvironment="OM_CHROME=%s"\n' "$MOTION_CHROME" > "$OVERRIDE"
systemctl stop aivf-frontend
mv "$APP_DIR/frontend/.next" "$BACKUP_DIR/next"
mv "$APP_DIR/frontend/.next-motion" "$APP_DIR/frontend/.next"
systemctl daemon-reload
systemctl restart aivf-backend aivf-frontend
for attempt in $(seq 1 30); do
  if curl -fsS http://127.0.0.1:8100/health >/dev/null && curl -fsS http://127.0.0.1:3100/agent >/dev/null; then
    systemctl is-active --quiet aivf-backend aivf-frontend
    trap - ERR
    echo "Motion deployed. Backup: $BACKUP_DIR"
    exit 0
  fi
  sleep 1
done
false
