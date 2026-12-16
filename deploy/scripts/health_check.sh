#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
ENV_FILE="$REPO_ROOT/.env"
if [[ -f "$ENV_FILE" ]]; then
  set -a
  # shellcheck disable=SC1090
  source "$ENV_FILE"
  set +a
fi

if [[ -x "$REPO_ROOT/.venv/bin/python" ]]; then
  PY_BIN="$REPO_ROOT/.venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
  PY_BIN="$(command -v python3)"
else
  PY_BIN="$(command -v python)"
fi

HUB_PORT_VAL="${HUB_PORT:-8080}"
D_PORT_VAL="${OTA_SCREEN_PORT:-8765}"
DB_PATH_VAL="${HUB_DB_PATH:-./runtime/hub_c.sqlite3}"
if [[ "$DB_PATH_VAL" != /* ]]; then
  DB_PATH_VAL="$REPO_ROOT/${DB_PATH_VAL#./}"
fi

FAILURES=0

echo "=== Hotel Competition Service & Hub Health Check ==="
echo "DEPLOY_MODE=${DEPLOY_MODE:-cloud_nginx} | HUB_PORT=$HUB_PORT_VAL | DB=$DB_PATH_VAL"

if pgrep -f "hotel_b\.receiver" >/dev/null 2>&1; then
  echo "[FAIL] Prohibited hotel_b.receiver process is running!"
  FAILURES=$((FAILURES + 1))
else
  echo "[OK]   Module B receiver is NOT running"
fi

if "$PY_BIN" -c "
import json, urllib.request
data = json.loads(urllib.request.urlopen('http://127.0.0.1:8082/health', timeout=2).read())
assert data.get('status') == 'ok', data
print('[OK]   Module B (127.0.0.1:8082/health):', data)
"; then
  :
else
  echo "[FAIL] Module B health check failed on 127.0.0.1:8082/health"
  FAILURES=$((FAILURES + 1))
fi

if "$PY_BIN" -c "
import json, urllib.request
data = json.loads(urllib.request.urlopen('http://127.0.0.1:${HUB_PORT_VAL}/api/health', timeout=2).read())
print('[OK]   Hub+C (127.0.0.1:${HUB_PORT_VAL}/api/health):', json.dumps({
    'status': data.get('status'),
    'deploy_mode': data.get('deploy_mode'),
    'db_ok': data.get('db_ok'),
    'robot_online': data.get('robot', {}).get('online'),
    'robot_mode': data.get('robot', {}).get('active_mode'),
    'battery_pct': data.get('robot', {}).get('battery_pct'),
    'pms_online': data.get('pms', {}).get('online'),
    'mutex_idle': data.get('mutex', {}).get('idle'),
}, ensure_ascii=False))
assert data.get('status') == 'ok' and data.get('db_ok') is True
"; then
  :
else
  echo "[FAIL] Hub+C health check failed on 127.0.0.1:${HUB_PORT_VAL}/api/health"
  FAILURES=$((FAILURES + 1))
fi

if "$PY_BIN" -c "
import json, urllib.request
data = json.loads(urllib.request.urlopen('http://127.0.0.1:${D_PORT_VAL}/api/health', timeout=2).read())
print('[OK]   Module D (127.0.0.1:${D_PORT_VAL}/api/health):', data)
"; then
  :
else
  echo "[WARN] Module D not responding on 127.0.0.1:${D_PORT_VAL}/api/health (if running without OTA server or still booting, verify logs)"
fi

if "$PY_BIN" -c "
import sqlite3, pathlib
p = pathlib.Path(r'$DB_PATH_VAL')
assert p.exists(), f'SQLite file missing: {p}'
conn = sqlite3.connect(str(p), timeout=3)
res = conn.execute('PRAGMA quick_check').fetchone()[0]
cnt = conn.execute('SELECT COUNT(*) FROM events').fetchone()[0]
conn.close()
assert res == 'ok', res
print(f'[OK]   SQLite quick_check={res}, events_count={cnt} ({p})')
"; then
  :
else
  echo "[FAIL] SQLite read/integrity check failed for $DB_PATH_VAL"
  FAILURES=$((FAILURES + 1))
fi

if "$PY_BIN" -c "
import json, urllib.request
data = json.loads(urllib.request.urlopen('http://127.0.0.1:${HUB_PORT_VAL}/api/dashboard/summary', timeout=2).read())
print('[OK]   Dashboard KPIs:', json.dumps(data.get('kpis', {}), ensure_ascii=False))
"; then
  :
else
  echo "[FAIL] Dashboard summary check failed"
  FAILURES=$((FAILURES + 1))
fi

if [[ "$FAILURES" -gt 0 ]]; then
  echo "[RESULT] Health check FAILED ($FAILURES issue(s))"
  exit 1
fi
echo "[RESULT] All core checks PASSED."
