"""Private worker for hotelctl. All business data lives in a per-run temporary directory."""

from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime
from pathlib import Path
import re
import secrets
import shutil
import socket
import sys
import tempfile

from hotelctl import LOOPBACK, ROOT, exclusive
from offline_pms import create_offline_pms, loopback_only


def log(home, event):
    with (home / "simulation.log").open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(f"{datetime.now().astimezone().isoformat(timespec='seconds')}  {event}\n")


def fake_dialogue(request):
    import httpx
    if request.method == "POST":
        if request.url.path == "/api/control/proactive-mute":
            body = json.loads(request.content)
            muted, program_id = body.get("muted"), body.get("program_id")
            if type(muted) is bool and isinstance(program_id, str) and program_id:
                return httpx.Response(200, json={"ok": True, "proactive_muted": muted, "program_id": program_id})
            return httpx.Response(400, json={"ok": False})
        if request.url.path in {"/api/event/checkin_fsm", "/api/event/service_completed"}:
            return httpx.Response(200, json={"ok": True})
    return httpx.Response(404, json={"ok": False})


async def serve(home, run, sock, temp, ui):
    sys.path[:0] = [str(ROOT), str(ROOT / "modules/module_b_pms/src")]
    import httpx
    import uvicorn
    from hub.config import HubConfig
    from modules.module_c_dashboard.backend.main import create_app

    port = sock.getsockname()[1]
    local = f"http://{LOOPBACK}:{port}"
    pms = create_offline_pms(temp / "hotel.sqlite3")
    stop = home / f"stop-{run}"
    loop = asyncio.get_running_loop()
    def background_error(_loop, context):
        log(home, "后台任务异常 " + type(context.get("exception")).__name__)
    loop.set_exception_handler(background_error)
    login_file = temp / "frontdesk-password.txt"
    # B's ASGI lifespan creates a new, private simulation password for each run.
    async with pms.router.lifespan_context(pms), (
        httpx.AsyncClient(transport=httpx.ASGITransport(app=pms), base_url="http://127.0.0.1:8082")
    ) as b_client, (
        httpx.AsyncClient(transport=httpx.MockTransport(fake_dialogue), base_url="http://127.0.0.1:8765")
    ) as d_client:
        cfg = HubConfig(
            deploy_mode="lan_fallback", app_env="simulation", pms_inventory_source="sandbox", hub_host=LOOPBACK, hub_port=port,
            public_base_url=local, public_ws_url=f"ws://{LOOPBACK}:{port}", hub_cors_origins=[local],
            pms_public_view_url=local + "/pms/", hub_db_path=temp / "hub.sqlite3",
            admin_password=login_file.read_text(encoding="utf-8").strip(),
            robot_device_id="nanhu-simulation", robot_device_token=secrets.token_urlsafe(32),
            jwt_secret=secrets.token_urlsafe(40), hub_ingest_token=secrets.token_urlsafe(32),
            mock_robot_enabled=True,
        )
        app = create_app(cfg, pms_http_client=b_client, dialogue_http_client=d_client,
                         frontend_dist_dir=home / "ui" / run if ui else temp / "no-ui")
        server = uvicorn.Server(uvicorn.Config(app, host=LOOPBACK, port=port, log_level="warning",
                                               proxy_headers=False, access_log=False, timeout_graceful_shutdown=5))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            while not task.done() and not stop.exists():
                if server.started:
                    record = {"run": run, "port": port, "ui": ui, "login_file": str(login_file)}
                    pending = home / f"{run}.tmp"
                    pending.write_text(json.dumps(record), encoding="utf-8")
                    os.replace(pending, home / "instance.json")
                    log(home, f"Hub+C 回环端口 {port} 已启动，隔离 PMS、模拟 A 和 D")
                    break
                await asyncio.sleep(.05)
            while not task.done() and not stop.exists():
                await asyncio.wait({task}, timeout=.25)
        finally:
            # Close the private outbound client while its server can still complete
            # the WebSocket handshake. Otherwise a reconnect can race shutdown.
            if stop.exists() and server.started and not task.done():
                log(home, "已收到本轮停止请求，正在关闭模拟连接")
                await app.state.mock_robot.stop()
            server.should_exit = True
            await task
            log(home, "Hub+C 已退出")
            stop.unlink(missing_ok=True)


def main():
    home = Path(sys.argv[1])
    run, port = sys.argv[2], int(sys.argv[3])
    if not re.fullmatch("[a-f0-9]{32}", run):
        raise ValueError("invalid run")
    with exclusive(home / "simulation.lock"):
        try:
            with socket.socket() as sock, tempfile.TemporaryDirectory(prefix="nanhu-sim-") as tmp:
                if os.name == "nt":
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                sock.bind((LOOPBACK, port))
                asyncio.run(serve(home, run, sock, Path(tmp), "--ui" in sys.argv[4:]))
            log(home, "仿真已停止，临时数据库已释放")
        except BaseException as exc:
            log(home, "仿真异常退出 " + type(exc).__name__)
            raise
        finally:
            (home / "instance.json").unlink(missing_ok=True)
            ui = home / "ui" / run
            # Only the unique output created for this run, never a user-selected dist.
            if (ui.is_dir() and not ui.is_symlink()
                    and ui.resolve() == ROOT / "runtime" / "hotelctl" / "ui" / run):
                shutil.rmtree(ui)


if __name__ == "__main__":
    sys.addaudithook(loopback_only)
    main()
