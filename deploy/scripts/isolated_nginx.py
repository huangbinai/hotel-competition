"""Run only the two reviewed hotel fragments under a private, single-process Nginx."""

import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
import ssl
import subprocess
import sys
from uuid import uuid4

if __package__:
    from . import shared_route_check as routes
else:
    import shared_route_check as routes


LOCAL = "127.0.0.1"
LIMIT = 16 * 1024


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def render(backend, inner, outer, *, permit_loopback=False):
    ports = (backend, inner, outer)
    if not all(type(p) is int and 1024 <= p <= 65535 for p in ports) or len(set(ports)) != 3:
        raise ValueError("Three distinct local ports required")
    edge, project = (routes._read(name) for name in (routes.EDGE, routes.PROJECT))
    routes.review(edge, project)

    def locations(text, old_port, port):
        # Re-emit only parsed, approved rules. Never expand production includes or comments.
        lines = []
        for path, rules in routes._parse(text).items():
            lines.append(f"location {routes.REVIEW[path]} {path} {{")
            for rule in rules:
                if permit_loopback and rule == "deny all":
                    lines.append(f"allow {LOCAL};")
                lines.append(rule.replace(f":{old_port}/", f":{port}/") + ";")
            lines.append("}")
        return "\n".join(lines)

    return f"""daemon off;
master_process off;
error_log logs/error.log crit;
pid logs/nginx.pid;
lock_file logs/nginx.lock;
events {{ worker_connections 256; }}
http {{
    access_log off;
    client_body_temp_path temp/client;
    proxy_temp_path temp/proxy;
    fastcgi_temp_path temp/fastcgi;
    uwsgi_temp_path temp/uwsgi;
    scgi_temp_path temp/scgi;
    server {{
        listen {LOCAL}:{outer} ssl;
        ssl_certificate loopback.pem;
        ssl_certificate_key loopback.pem;
        add_header X-Test-Edge-Upstream $upstream_status always;
        location / {{ return 200 "edge-neighbor"; }}
        {locations(edge, 18767, inner)}
    }}
    server {{
        listen {LOCAL}:{inner};
        add_header X-Test-Project-Upstream $upstream_status always;
        location / {{ return 200 "project-neighbor"; }}
        {locations(project, 8080, backend)}
    }}
}}
"""


@asynccontextmanager
async def instance(exe, root, config, client, origins):
    import httpx

    (root / "nginx.conf").write_bytes(config.encode("ascii"))
    pid = root / "logs/nginx.pid"
    # Linux packages can compile in absolute paths independently of the prefix.
    command = [str(exe), "-e", "stderr", "-p", "./", "-c", "nginx.conf"]
    options = dict(cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.PIPE, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    check = subprocess.run([*command, "-t"], **options, timeout=10)
    if check.returncode:
        raise RuntimeError("Private nginx -t failed: " + check.stderr.decode(errors="replace")[:600])
    require(all((root / "temp" / name).is_dir() for name in ("client", "proxy", "fastcgi", "uwsgi", "scgi")),
            "Private nginx temporary paths missing")
    proc = subprocess.Popen(command, **options)
    try:
        async with asyncio.timeout(10):
            while True:
                require(proc.poll() is None, "Private nginx stopped unexpectedly")
                try:
                    if pid.is_file() and pid.read_text().strip() == str(proc.pid):
                        for origin, name in origins:
                            for path in ("/", "/healthz", "/hotel-other/", "/ws/talk"):
                                response = await client.get(origin + path)
                                require(response.status_code == 200 and response.text == name + "-neighbor",
                                        "Synthetic neighbor changed")
                        break
                except httpx.ConnectError:
                    pass
                await asyncio.sleep(0.05)
        yield
        require(proc.poll() is None, "Private nginx exited during the test")
    finally:
        # No service name, nginx -s, or PID read from disk is ever used for shutdown.
        if proc.poll() is None:
            proc.terminate()
        try:
            proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate(timeout=5)


def program_body(identifier, size):
    body = {"program_id": identifier, "name": "回环边界验证", "theme": "custom", "description": "",
            "schedule": {"mode": "manual", "enabled": False},
            "items": [{"item_id": "welcome", "order": 0, "offset_sec": 0, "duration_sec": 1,
                       "type": "speech", "params": {"text": "欢迎光临", "lang": "zh"}}]}

    def encode():
        return json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()

    padding = size - len(encode())
    if padding < 0:
        raise ValueError("Body smaller than the program")
    body["description"] = "x" * padding
    return encode()


async def boundaries(client, origins, cfg, runner):
    from modules.module_c_dashboard.backend.auth import create_access_token

    auth = {"Authorization": "Bearer " + create_access_token(cfg.admin_username, cfg)[0],
            "Content-Type": "application/json"}
    for origin, name in origins:
        for uri in ("/hotel", "/hotel/pms"):
            reply = await client.get(origin + uri + "?embed=1&r=3")
            require(reply.status_code == 301 and reply.headers.get("location") == uri + "/?embed=1&r=3",
                    "Prefix redirect or query changed")
        for size, expected in ((LIMIT, 200), (LIMIT + 1, 413)):
            key = f"local-{name}-{size}"
            response = await client.post(origin + "/hotel/api/programs", headers=auth, content=program_body(key, size))
            require(response.status_code == expected, f"{name} size {size} returned {response.status_code}")
            row = runner.get_program(key)
            header = f"x-test-{name}-upstream"
            if expected == 200:
                require(response.headers.get(header) == "200" and response.json().get("ok") is True
                        and row and row["program_id"] == key and not runner.list_runs(program_id=key),
                        "Boundary payload was not saved safely")
            else:
                require(header not in response.headers and row is None, "Oversized payload reached upstream")
    print("[PASS] Both hops redirect with queries, save 16384 bytes, reject 16385 before upstream", flush=True)


async def robot_reconnect(origin, tls, cfg, whitelist):
    import aiohttp
    from hub.config import now_iso

    url = origin.replace("https://", "wss://") + "/hotel/ws/robot?device_id=" + cfg.robot_device_id
    auth = {"Authorization": "Bearer " + cfg.robot_device_token}

    def frame(kind, **payload):
        return dict(type=kind, device_id=cfg.robot_device_id, msg_id=uuid4().hex, timestamp=now_iso(), payload=payload)

    async with asyncio.timeout(12), aiohttp.ClientSession(trust_env=False) as session:
        try:
            async with session.ws_connect(url, ssl=tls):
                raise RuntimeError("Robot socket accepted an anonymous connection")
        except aiohttp.WSServerHandshakeError as exc:
            require(exc.status == 403, "Unexpected robot handshake status")
        first = None
        for attempt in (1, 2):
            async with session.ws_connect(url, headers=auth, ssl=tls) as ws:
                await ws.send_json(frame("robot.heartbeat", active_mode="IDLE", battery_pct=80, charging=False,
                                         estop=False, localization_ok=False, current_task_id=None, alerts=[]))
                pong, policy = await ws.receive_json(), await ws.receive_json()
                require(pong["type"] == "hub.pong" and policy["type"] == "cmd.sync_floor_whitelist",
                        "Expected heartbeat and pending policy only")
                payload = policy["payload"]
                current = whitelist.get_whitelist()
                require(not current["synced_to_robot"] and all(payload[k] == current[k]
                        for k in ("guest_floors", "staff_floors", "updated_at")), "Unexpected policy")
                if attempt == 1:
                    first = payload
                    continue  # lose the first ACK, reconnect with the same pending version
                require(first["cmd_id"] != payload["cmd_id"] and first["updated_at"] == payload["updated_at"],
                        "Reconnect reused the command or changed the version")
                await ws.send_json(frame("cmd.ack", cmd_id=payload["cmd_id"], accepted=True, reject_reason=None))
                while not whitelist.get_whitelist()["synced_to_robot"]:
                    await asyncio.sleep(0.02)
                require(whitelist.get_whitelist()["last_sync_cmd_id"] == payload["cmd_id"], "Wrong ACK committed")
    print("[PASS] Simulated robot WSS rejects anonymous access, reconnects, confirms only the new command", flush=True)


def with_silent_route(app):
    """Only the private ASGI fixture waits for disconnect without sending a response."""
    async def serve(scope, receive, send):
        if scope["type"] == "http" and scope["path"] == "/api/offline-silent":
            while (await receive())["type"] != "http.disconnect":
                pass
            return
        await app(scope, receive, send)

    return serve


async def keepalives(origins, tls, client, cfg):
    """Observe real application heartbeats beyond one Nginx read timeout."""
    import aiohttp
    from modules.module_c_dashboard.backend.auth import create_access_token

    origin = origins[0][0]
    async with asyncio.timeout(130), aiohttp.ClientSession(trust_env=False) as session, (
        session.ws_connect(origin.replace("https://", "wss://") + "/hotel/ws/dashboard", origin=origin, ssl=tls)
    ) as ws, session.get(origin + "/hotel/api/screen/stream", ssl=tls) as stream:
        await ws.send_json({"type": "dashboard.auth", "token": create_access_token(cfg.admin_username, cfg)[0]})
        require((await ws.receive_json())["type"] == "dashboard.snapshot"
                and stream.status == 200 and (await stream.content.readline()).startswith(b"data: "), "No initial state")
        clock = asyncio.get_running_loop().time
        start = clock()

        async def sse():
            count = 0
            while count < 6 or clock() - start <= 90:
                line = await asyncio.wait_for(stream.content.readline(), 21)
                require(line, "SSE closed early")
                count += line.strip() == b": keepalive"
            return count

        async def dashboard():
            count = 0
            while count < 3 or clock() - start <= 90:
                message = await asyncio.wait_for(ws.receive_json(), 36)
                count += message["type"] == "hub.ping"
            return count

        async def silent(base):
            since = clock()
            response = await client.get(base + "/hotel/api/offline-silent", timeout=110)
            elapsed = clock() - since
            require(response.status_code == 504 and 89 <= elapsed <= 108, "Unexpected silent upstream timeout")
            health = await client.get(base + "/hotel/api/health", headers={"Connection": "close"})
            require(health.status_code == 200 and health.json()["status"] == "ok", "No health response after timeout")
            return elapsed

        async with asyncio.TaskGroup() as group:
            events, pings = group.create_task(sse()), group.create_task(dashboard())
            timeouts = [group.create_task(silent(base)) for base, _ in origins]
        print(f"[PASS] {clock() - start:.1f}s with {events.result()} SSE keepalives and "
              f"{pings.result()} dashboard pings", flush=True)
        print("[PASS] Silent upstream 504 on chain and inner, health recovered in follow-up requests, "
              f"timeouts {', '.join(f'{t.result():.1f}s' for t in timeouts)}", flush=True)


@asynccontextmanager
async def isolated(exe: Path, root, backend, inner, outer, app, *, long_lived=False):
    import httpx

    ports = (backend, inner.getsockname()[1], outer.getsockname()[1])
    locked, opened = render(*ports), render(*ports, permit_loopback=True)
    origins = [(f"https://{LOCAL}:{ports[2]}", "edge"), (f"http://{LOCAL}:{ports[1]}", "project")]
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    tls.load_verify_locations(cafile=str(root / "loopback.pem"))
    (root / "logs").mkdir()
    (root / "temp").mkdir()
    print(f"[INFO] Isolated Nginx platform={sys.platform}, loopback and synthetic data only", flush=True)
    inner.close()
    outer.close()
    async with httpx.AsyncClient(verify=tls, trust_env=False, follow_redirects=False, timeout=5) as client:
        for phase, config in (("locked", locked), ("loopback", opened), ("relocked", locked)):
            async with instance(exe, root, config, client, origins):
                for origin, name in origins:
                    paths = ["/hotel/api/hub/events", "/hotel/api/hub/events/dialogue",
                             "/hotel/api/hub/events/nav-request", "/hotel/api/hub/events/ota-screen"]
                    if phase != "loopback":
                        paths.extend(("/hotel/", "/hotel/pms/", "/hotel/ws/robot", "/hotel/ws/dashboard",
                                      "/hotel/api/screen/stream"))
                    for path in paths:
                        if path.startswith("/hotel/api/hub/events"):
                            response = await client.post(origin + path, json={},
                                                         headers={"X-Hub-Token": app.state.config.hub_ingest_token})
                        else:
                            response = await client.get(origin + path)
                        require(response.status_code == 403 and f"x-test-{name}-upstream" not in response.headers,
                                f"{name} should deny {path} locally")
                print(f"[PASS] Private nginx -t, {phase} rules on both layers and synthetic neighbors", flush=True)
                if phase == "loopback":
                    await boundaries(client, origins, app.state.config, app.state.program_runner)
                    await robot_reconnect(origins[0][0], tls, app.state.config, app.state.whitelist_sync)
                    yield
                    if long_lived:
                        await keepalives(origins, tls, client, app.state.config)
