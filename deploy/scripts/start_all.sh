#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PID_DIR="$REPO_ROOT/runtime/pids"
LOG_DIR="$REPO_ROOT/runtime/logs"
mkdir -p "$PID_DIR" "$LOG_DIR"

WITH_MOCK_A=false
SKIP_B=false
SKIP_D=false
BUILD_FRONTEND=false

while [[ $# -gt 0 ]]; do
  case "$1" in
    --with-mock-a)
      WITH_MOCK_A=true
      shift
      ;;
    --skip-b)
      SKIP_B=true
      shift
      ;;
    --skip-d)
      SKIP_D=true
      shift
      ;;
    --build-frontend)
      BUILD_FRONTEND=true
      shift
      ;;
    -h|--help)
      cat <<'EOF'
Usage: ./deploy/scripts/start_all.sh [options]
  --with-mock-a     Launch Mock A simulator after Hub+C is healthy
  --skip-b          Do not start Module B (Hotel-PMS server)
  --skip-d          Do not start Module D (LinkSoul SDK)
  --build-frontend  Run npm run build in modules/module_c_dashboard/frontend before starting Hub+C
EOF
      exit 0
      ;;
    *)
      echo "[ERROR] Unknown argument: $1" >&2
      exit 1
      ;;
  esac
done

ENV_FILE="$REPO_ROOT/.env"
if [[ -f "$ENV_FILE" ]]; then
  set -a
  # shellcheck disable=SC1090
  source "$ENV_FILE"
  set +a
else
  echo "[WARN] $ENV_FILE not found; falling back to .env.example defaults (please copy .env.example to .env)."
  set -a
  # shellcheck disable=SC1091
  source "$REPO_ROOT/.env.example"
  set +a
fi

pick_python() {
  local venv_py="$1"
  if [[ -x "$venv_py" ]]; then
    echo "$venv_py"
    return 0
  fi
  if [[ -x "$REPO_ROOT/.venv/bin/python" ]]; then
    echo "$REPO_ROOT/.venv/bin/python"
    return 0
  fi
  if command -v python3 >/dev/null 2>&1; then
    command -v python3
    return 0
  fi
  command -v python
}

is_pid_running() {
  local pid_file="$1"
  if [[ -f "$pid_file" ]]; then
    local pid
    pid="$(cat "$pid_file" 2>/dev/null || true)"
    if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
      return 0
    fi
    rm -f "$pid_file"
  fi
  return 1
}

wait_http() {
  local url="$1"
  local label="$2"
  local max_sec="${3:-20}"
  local py_bin
  py_bin="$(pick_python "$REPO_ROOT/.venv/bin/python")"
  for _ in $(seq 1 "$max_sec"); do
    if "$py_bin" -c "import urllib.request; urllib.request.urlopen('$url', timeout=1.5).read()" >/dev/null 2>&1; then
      echo "[OK] $label ready ($url)"
      return 0
    fi
    sleep 1
  done
  echo "[ERROR] Timed out waiting for $label at $url" >&2
  return 1
}

port_listening() {
  local port="$1"
  local py_bin
  py_bin="$(pick_python "$REPO_ROOT/.venv/bin/python")"
  "$py_bin" -c "
import socket, sys
s = socket.socket()
s.settimeout(0.5)
rc = s.connect_ex(('127.0.0.1', int('$port')))
s.close()
sys.exit(0 if rc == 0 else 1)
" >/dev/null 2>&1
}

# --- 1. Module B (Hotel-PMS Server ONLY, NEVER receiver) ---
if [[ "$SKIP_B" == "false" ]]; then
  if pgrep -f "hotel_b\.receiver" >/dev/null 2>&1; then
    echo "[ERROR] Detected running hotel_b.receiver! Stop it immediately to prevent task claim conflicts with Hub." >&2
    exit 1
  fi
  B_PID_FILE="$PID_DIR/module_b.pid"
  if is_pid_running "$B_PID_FILE" || port_listening 8082; then
    echo "[SKIP] Module B already listening on 127.0.0.1:8082"
  else
    B_PY="$(pick_python "$REPO_ROOT/modules/module_b_pms/.venv/bin/python")"
    echo "[START] Launching Module B (server only, receiver disabled)..."
    (
      cd "$REPO_ROOT/modules/module_b_pms/src"
      PYTHONPATH="$REPO_ROOT/modules/module_b_pms/src" \
        nohup "$B_PY" -u -m hotel_b >"$LOG_DIR/module_b.log" 2>&1 &
      echo $! >"$B_PID_FILE"
    )
    wait_http "http://127.0.0.1:8082/health" "Module B (Hotel-PMS)" 15
  fi
fi

# --- 2. Module C Frontend Check + Hub+C Unified Server ---
DIST_INDEX="$REPO_ROOT/modules/module_c_dashboard/frontend/dist/index.html"
if [[ "$BUILD_FRONTEND" == "true" ]]; then
  echo "[BUILD] Building Module C frontend dist..."
  (
    cd "$REPO_ROOT/modules/module_c_dashboard/frontend"
    npm run build
  )
elif [[ ! -f "$DIST_INDEX" ]]; then
  echo "[WARN] $DIST_INDEX not found; API/WS will work, but UI static pages require 'npm run build' or --build-frontend."
fi

HUB_HOST_VAL="${HUB_HOST:-127.0.0.1}"
HUB_PORT_VAL="${HUB_PORT:-8080}"
HUB_PID_FILE="$PID_DIR/hub_c.pid"
if is_pid_running "$HUB_PID_FILE" || port_listening "$HUB_PORT_VAL"; then
  echo "[SKIP] Hub + Module C already listening on port $HUB_PORT_VAL"
else
  HUB_PY="$(pick_python "$REPO_ROOT/.venv/bin/python")"
  UVICORN_HOST="$HUB_HOST_VAL"
  echo "[START] Launching Hub + Module C on ${UVICORN_HOST}:${HUB_PORT_VAL} (DEPLOY_MODE=${DEPLOY_MODE:-cloud_nginx})..."
  (
    cd "$REPO_ROOT"
    nohup "$HUB_PY" -m uvicorn modules.module_c_dashboard.backend.main:app \
      --host "$UVICORN_HOST" --port "$HUB_PORT_VAL" --proxy-headers \
      >"$LOG_DIR/hub_c.log" 2>&1 &
    echo $! >"$HUB_PID_FILE"
  )
  wait_http "http://127.0.0.1:${HUB_PORT_VAL}/api/health" "Hub + Module C" 20
fi

# --- 3. Module D (Single-Instance Guard for AGIBOT_APP_ID) ---
if [[ "$SKIP_D" == "false" ]]; then
  D_PORT_VAL="${OTA_SCREEN_PORT:-8765}"
  D_PID_FILE="$PID_DIR/module_d.pid"
  if is_pid_running "$D_PID_FILE" || port_listening "$D_PORT_VAL" || pgrep -f "03_hotel_agent_sdk/main\.py" >/dev/null 2>&1; then
    echo "[SKIP] Module D already running (enforcing single AGIBOT_APP_ID instance rule)"
  else
    D_DIR="$REPO_ROOT/modules/module_d_dialogue/03_hotel_agent_sdk"
    D_PY="$(pick_python "$D_DIR/.venv/bin/python")"
    echo "[START] Launching Module D (single LinkSoul SDK instance)..."
    (
      cd "$D_DIR"
      nohup "$D_PY" -u main.py >"$LOG_DIR/module_d.log" 2>&1 &
      echo $! >"$D_PID_FILE"
    )
    wait_http "http://127.0.0.1:${D_PORT_VAL}/api/health" "Module D" 15 || \
      echo "[WARN] Module D HTTP health not yet responding; check $LOG_DIR/module_d.log (may still be loading models or missing .env secrets)."
  fi
fi

# --- 4. Optional Mock A Simulator ---
if [[ "$WITH_MOCK_A" == "true" ]]; then
  MOCK_PID_FILE="$PID_DIR/mock_a.pid"
  if is_pid_running "$MOCK_PID_FILE"; then
    echo "[SKIP] Mock A already running"
  else
    HUB_PY="$(pick_python "$REPO_ROOT/.venv/bin/python")"
    echo "[START] Launching Mock A simulator -> ws://127.0.0.1:${HUB_PORT_VAL}/ws/robot"
    (
      cd "$REPO_ROOT"
      nohup "$HUB_PY" -u -m modules.module_a_nav.mock_robot \
        --url "ws://127.0.0.1:${HUB_PORT_VAL}/ws/robot" \
        --device-id "${ROBOT_DEVICE_ID:-a3u-nanhu-01}" \
        --token "${ROBOT_DEVICE_TOKEN:-CHANGE_ME_ROBOT_BEARER_TOKEN}" \
        >"$LOG_DIR/mock_a.log" 2>&1 &
      echo $! >"$MOCK_PID_FILE"
    )
  fi
fi

echo "[DONE] Logs: $LOG_DIR | PIDs: $PID_DIR"
