#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PID_DIR="$REPO_ROOT/runtime/pids"

stop_pid_file() {
  local name="$1"
  local pid_file="$PID_DIR/${name}.pid"
  if [[ ! -f "$pid_file" ]]; then
    echo "[SKIP] $name (no pid file)"
    return 0
  fi

  local pid
  pid="$(cat "$pid_file" 2>/dev/null || true)"
  if [[ -z "$pid" ]] || ! kill -0 "$pid" 2>/dev/null; then
    rm -f "$pid_file"
    echo "[CLEAN] $name stale pid file removed"
    return 0
  fi

  echo "[STOP] Sending SIGTERM to $name (pid=$pid)..."
  kill -TERM "$pid" 2>/dev/null || true
  for _ in $(seq 1 10); do
    if ! kill -0 "$pid" 2>/dev/null; then
      rm -f "$pid_file"
      echo "[OK] $name stopped"
      return 0
    fi
    sleep 0.5
  done

  echo "[WARN] $name did not exit within 5s; sending SIGKILL (pid=$pid)"
  kill -KILL "$pid" 2>/dev/null || true
  rm -f "$pid_file"
}

for svc in mock_a module_d hub_c module_b; do
  stop_pid_file "$svc"
done

if pgrep -f "hotel_b\.receiver" >/dev/null 2>&1; then
  echo "[WARN] Stray hotel_b.receiver process detected; terminating..."
  pkill -f "hotel_b\.receiver" || true
fi

echo "[DONE] All managed services stopped."
