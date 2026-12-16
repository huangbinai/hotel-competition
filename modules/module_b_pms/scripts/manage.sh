#!/usr/bin/env bash
set -euo pipefail

root=$(dirname -- "$(dirname -- "$(readlink -f -- "$0")")")
cd -- "$root/src"
python="$root/.venv/bin/python"
action=${1:-}
scope=${2:-demo}
ctl=(systemctl --user)
fail() { echo "$*" >&2; exit 1; }

case "$scope" in
    server|receiver) roles=("$scope") ;;
    demo) roles=(server receiver) ;;
    *) fail "Use server, receiver or demo." ;;
esac
case "$action" in
    start|stop|restart|enable|disable|status) ;;
    *) fail "Usage: manage.sh start|stop|restart|enable|disable|status [server|receiver|demo]" ;;
esac

check_owner() {
    local dir
    dir=$("${ctl[@]}" show -p WorkingDirectory --value "$1")
    [[ -z "$dir" || "$dir" == "$PWD" ]] || fail "$1 belongs to $dir"
}

for role in "${roles[@]}"; do
    check_owner "hotel-b-$role.service"
done

if [[ $action == start || $action == restart || $action == enable ]]; then
    [[ -x "$python" ]] || fail "Set up .venv first. See README.md."
    pid=$("${ctl[@]}" show -p MainPID --value hotel-b-server.service)
    mode=$("$python" -B - "$scope" "$pid" "$action" <<'PY'
import socket
import subprocess
import sys
from contextlib import ExitStack
from hotel_b.config import bind_server, endpoint, server_addresses, team_mode

scope, pid, action = sys.argv[1:]
try:
    team = team_mode()
    if scope == "receiver" and team:
        raise ValueError("Team mode: the built-in receiver is disabled.")
    if scope != "server" and not team:
        endpoint("receiver")
    if scope != "receiver":
        hosts, port, _ = server_addresses()
        # During a restart only the current instance may already hold these sockets.
        pending = hosts
        if pid and pid != "0":
            lines = subprocess.check_output(["ss", "-H", "-ltnp", f"sport = :{port}"], text=True)
            owned = {line.split()[3].rsplit(":", 1)[0].strip("[]")
                     for line in lines.splitlines() if f"pid={pid}," in line}
            addresses = [socket.getaddrinfo(h, port, type=socket.SOCK_STREAM)[0][4][0] for h in hosts]
            pending = [ip for ip in addresses if ip not in owned]
            if action == "start" and (pending or len(owned) != len(hosts)) and "*" not in owned:
                raise ValueError("Server already running. Use ./scripts/manage.sh restart to reload config.")
            if "*" in owned or "0.0.0.0" in owned:
                pending = []
        with ExitStack() as stack:
            bind_server(stack, pending, port)
    print("team" if team else "demo")
except (ValueError, OSError) as exc:
    raise SystemExit(str(exc)) from None
PY
)
    if [[ $mode == team ]]; then
        roles=(server)
        check_owner hotel-b-receiver.service
        if "${ctl[@]}" is-active --quiet hotel-b-receiver.service; then
            "${ctl[@]}" stop hotel-b-receiver.service
        fi
        echo "Team mode: built-in receiver off."
    elif [[ $scope == demo ]]; then
        echo "Local demo: built-in receiver on."
    fi
fi

wait_for_server() {
    "$python" -B - "$("${ctl[@]}" show -p MainPID --value hotel-b-server.service)" "${1:-}" <<'PY'
import json
import subprocess
import sys
import time
import webbrowser
from http.client import HTTPConnection, HTTPException
from urllib.parse import urlsplit
from hotel_b.config import server_addresses, server_urls, show_addresses

try:
    hosts, port, _ = server_addresses()
except ValueError as exc:
    raise SystemExit(str(exc)) from None
urls = server_urls(hosts, port)
for _ in range(30):
    try:
        lines = subprocess.check_output(["ss", "-H", "-ltnp", f"sport = :{port}"], text=True)
        if lines.count(f"pid={sys.argv[1]},") == len(hosts):
            for url in urls:
                conn = HTTPConnection(urlsplit(url).hostname, port, timeout=1)
                try:
                    conn.request("GET", "/health")
                    response = conn.getresponse()
                    if response.status != 200 or json.load(response).get("status") != "ok":
                        break
                finally:
                    conn.close()
            else:
                show_addresses(urls)
                if sys.argv[2] == "desktop":
                    webbrowser.open(urls[0])
                break
    except (OSError, HTTPException, ValueError):
        pass
    time.sleep(0.2)
else:
    raise SystemExit("Check config/config.ini and journalctl --user -u hotel-b-server.service")
PY
}

# A transient user service runs only for this session. Install a permanent
# user unit only when enabling automatic startup on a deployment machine.
install_unit() {
    local file="$root/runtime/$unit"
    local dir=${PWD//%/%%} exe=${python//%/%%}
    [[ $root != *$'\n'* && $root != *'"'* && $root != *'\'* ]] || fail "Unsupported project path."
    mkdir -p -- "$root/runtime"
    cat > "$file" <<EOF
[Unit]
Description=Hotel B $role

[Service]
WorkingDirectory=$dir
ExecStart=":$exe" -B -m $module
Restart=on-failure
RestartSec=3
UMask=0077

[Install]
WantedBy=default.target
EOF
    systemd-analyze --user verify "$file"
    "${ctl[@]}" enable "$file"
    "${ctl[@]}" daemon-reload
}

for role in "${roles[@]}"; do
    unit="hotel-b-$role.service"
    module=hotel_b
    if [[ $role == receiver ]]; then module=hotel_b.receiver; fi
    current=$("${ctl[@]}" show -p WorkingDirectory --value "$unit")
    case "$action" in
        status)
            "${ctl[@]}" show "$unit" -p Id -p ActiveState -p UnitFileState -p MainPID
            if [[ $role == server ]] && "${ctl[@]}" is-active --quiet "$unit"; then
                wait_for_server
            fi
            continue ;;
        disable)
            if "${ctl[@]}" is-enabled --quiet "$unit" 2>/dev/null; then
                "${ctl[@]}" disable --now "$unit"
            fi
            continue ;;
        stop|restart|enable)
            if [[ -n "$current" ]]; then "${ctl[@]}" stop "$unit"; fi
            if [[ $action == stop ]]; then continue; fi ;;
    esac
    if [[ $action == enable ]]; then install_unit; fi
    if "${ctl[@]}" is-active --quiet "$unit"; then
        echo "$unit is running."
    elif "${ctl[@]}" is-enabled --quiet "$unit" 2>/dev/null; then
        "${ctl[@]}" start "$unit"
    else
        systemd-run --user --collect --unit="$unit" --working-directory="$PWD" \
            --property=Restart=on-failure --property=RestartSec=3 --property=UMask=0077 \
            "$python" -B -m "$module"
    fi
    if [[ $role == server ]]; then wait_for_server "${3:-}"; fi
done

if [[ $action == enable ]]; then
    loginctl enable-linger "$(id -un)"
fi
