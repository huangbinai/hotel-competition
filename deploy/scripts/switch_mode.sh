#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
ENV_FILE="$REPO_ROOT/.env"
EXAMPLE_FILE="$REPO_ROOT/.env.example"

usage() {
  cat <<'EOF'
Usage:
  ./deploy/scripts/switch_mode.sh cloud_nginx --domain hotel.example.com
  ./deploy/scripts/switch_mode.sh lan_fallback --ip 192.168.10.25 [--port 8080] [--bind-all]
EOF
}

if [[ $# -lt 1 ]]; then
  usage
  exit 1
fi

MODE="$1"
shift

DOMAIN=""
LAN_IP=""
PORT="8080"
BIND_ALL=false

while [[ $# -gt 0 ]]; do
  case "$1" in
    --domain)
      DOMAIN="${2:-}"
      shift 2
      ;;
    --ip)
      LAN_IP="${2:-}"
      shift 2
      ;;
    --port)
      PORT="${2:-8080}"
      shift 2
      ;;
    --bind-all)
      BIND_ALL=true
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "[ERROR] Unknown argument: $1" >&2
      usage
      exit 1
      ;;
  esac
done

if [[ ! -f "$ENV_FILE" ]]; then
  cp "$EXAMPLE_FILE" "$ENV_FILE"
  chmod 600 "$ENV_FILE" 2>/dev/null || true
  echo "[INFO] Created $ENV_FILE from .env.example"
else
  BACKUP="$REPO_ROOT/.env.bak.$(date +%Y%m%d_%H%M%S)"
  cp "$ENV_FILE" "$BACKUP"
  chmod 600 "$BACKUP" 2>/dev/null || true
  echo "[INFO] Backed up existing .env to $BACKUP"
fi

if [[ -x "$REPO_ROOT/.venv/bin/python" ]]; then
  PY_BIN="$REPO_ROOT/.venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
  PY_BIN="$(command -v python3)"
else
  PY_BIN="$(command -v python)"
fi

if [[ "$MODE" == "cloud_nginx" ]]; then
  if [[ -z "$DOMAIN" ]]; then
    echo "[ERROR] --domain is required for cloud_nginx mode" >&2
    exit 1
  fi
  PUBLIC_BASE="https://${DOMAIN}"
  PUBLIC_WS="wss://${DOMAIN}"
  HUB_HOST_NEW="127.0.0.1"
  HUB_PORT_NEW="8080"
  CORS_NEW="https://${DOMAIN}"
  PMS_VIEW_NEW="https://${DOMAIN}/pms/"
  ROBOT_URL="wss://${DOMAIN}/ws/robot?device_id=a3u-nanhu-01"
elif [[ "$MODE" == "lan_fallback" ]]; then
  if [[ -z "$LAN_IP" ]]; then
    echo "[ERROR] --ip is required for lan_fallback mode" >&2
    exit 1
  fi
  PUBLIC_BASE="http://${LAN_IP}:${PORT}"
  PUBLIC_WS="ws://${LAN_IP}:${PORT}"
  HUB_HOST_NEW="$([[ "$BIND_ALL" == "true" ]] && echo "0.0.0.0" || echo "0.0.0.0")"
  HUB_PORT_NEW="$PORT"
  CORS_NEW="http://${LAN_IP}:${PORT},http://127.0.0.1:${PORT}"
  PMS_VIEW_NEW="http://${LAN_IP}:8082/"
  ROBOT_URL="ws://${LAN_IP}:${PORT}/ws/robot?device_id=a3u-nanhu-01"
else
  echo "[ERROR] Unsupported mode: $MODE (expected cloud_nginx or lan_fallback)" >&2
  exit 1
fi

"$PY_BIN" - "$ENV_FILE" "$MODE" "$PUBLIC_BASE" "$PUBLIC_WS" "$HUB_HOST_NEW" "$HUB_PORT_NEW" "$CORS_NEW" "$PMS_VIEW_NEW" <<'PY'
import sys
from pathlib import Path

env_path = Path(sys.argv[1])
updates = {
    "DEPLOY_MODE": sys.argv[2],
    "PUBLIC_BASE_URL": sys.argv[3],
    "PUBLIC_WS_URL": sys.argv[4],
    "HUB_HOST": sys.argv[5],
    "HUB_PORT": sys.argv[6],
    "HUB_CORS_ORIGINS": sys.argv[7],
    "PMS_PUBLIC_VIEW_URL": sys.argv[8],
}

lines = env_path.read_text(encoding="utf-8").splitlines()
seen = set()
new_lines = []
for line in lines:
    stripped = line.strip()
    if stripped and not stripped.startswith("#") and "=" in line:
        key = line.split("=", 1)[0].strip()
        if key in updates:
            new_lines.append(f"{key}={updates[key]}")
            seen.add(key)
            continue
    new_lines.append(line)

for key, val in updates.items():
    if key not in seen:
        new_lines.append(f"{key}={val}")

env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
PY

# Validate parsed HubConfig
(
  cd "$REPO_ROOT"
  "$PY_BIN" -c "from hub.config import HubConfig; c = HubConfig.from_env(); print('[OK] Verified HubConfig:', c.deploy_mode, c.hub_host, c.hub_port, c.public_ws_url)"
)

echo ""
echo "[NEXT] Restart Hub+C for the new .env to take effect:"
echo "       ./deploy/scripts/stop_all.sh && ./deploy/scripts/start_all.sh"
echo "[INFO] Robot A outbound URL should point to:"
echo "       $ROBOT_URL"
