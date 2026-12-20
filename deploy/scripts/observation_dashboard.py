"""Run the isolated C viewer around exactly one explicit, bounded HDU window."""

import asyncio
from datetime import datetime
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import tempfile
import webbrowser

import uvicorn

from deploy.scripts.hotelctl import FRONTEND, LOOPBACK, ROOT, isolated_env
from hub.observation import Observation
from modules.module_c_dashboard.backend.observation import create_viewer, render_page


def build_assets(temp):
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    if not npm:
        raise OSError("npm")
    dist = temp / "dist"
    subprocess.run([npm, "run", "build", "--", "--config", "vite.observation.config.ts",
                    "--outDir", str(dist)], cwd=FRONTEND, env=isolated_env(),
                   stdout=subprocess.DEVNULL, check=True, timeout=120)
    return tuple((dist / name).read_text(encoding="utf-8") for name in ("observation.js", "observation.css"))


async def receive(proc, source, window):
    proc.stdin.write(source)
    await proc.stdin.drain()
    proc.stdin.close()
    final = None
    total = 0
    while line := await proc.stdout.readline():
        total += len(line)
        if total > 131072:
            raise ValueError("output limit")
        prefix, _, payload = line.partition(b" ")
        if prefix not in (b"NANHU_SAMPLE", b"NANHU_WINDOW"):
            continue
        if final is not None or len(payload) > 4096:
            raise ValueError("unexpected record")
        if prefix == b"NANHU_SAMPLE":
            window.accept(json.loads(payload))
        else:
            final = json.loads(payload)
            if not isinstance(final, dict):
                raise ValueError("final record")
    if await proc.wait() or final is None:
        window.fail("transport")
    else:
        window.accept(final, final=True)


async def capture_stream(request, window):
    command, source = request
    proc = None
    try:
        async with asyncio.timeout(45):
            proc = await asyncio.create_subprocess_exec(
                *command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL, limit=65536,
            )
            await receive(proc, source, window)
    except (OSError, TimeoutError):
        window.fail("transport")
    except (ValueError, TypeError, RecursionError):
        window.fail("invalid")
    finally:
        if proc is not None and proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()


async def present(temp, assets, request, *, launch=webbrowser.open):
    window = Observation()
    with socket.socket() as sock:
        if os.name == "nt":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        sock.bind((LOOPBACK, 0))
        port = sock.getsockname()[1]
        ticket = secrets.token_urlsafe(32)
        app = create_viewer(window, port, assets, ticket)
        server = uvicorn.Server(uvicorn.Config(app, host=LOOPBACK, port=port, access_log=False,
                                               proxy_headers=False, ws="none", log_level="warning",
                                               timeout_graceful_shutdown=2))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    if task.done():
                        raise OSError("local server unavailable")
                    await asyncio.wait({task}, timeout=.025)
            # The one-use credential never appears in a URL, cookie or command line.
            launcher = temp / "open.html"
            launcher.write_text(
                f'<!doctype html><meta charset="utf-8"><form method="post" action="http://{LOOPBACK}:{port}/view">'
                f'<input type="hidden" name="ticket" value="{ticket}"></form><script>document.forms[0].submit()</script>',
                encoding="utf-8")
            if not await asyncio.to_thread(launch, launcher.as_uri()):
                raise OSError("browser unavailable")
            await capture_stream(request, window)
            try:
                await asyncio.wait_for(app.state.delivered.wait(), 3)
            except TimeoutError:
                pass  # The offline report is available even if the page was closed.
            return window.snapshot()
        finally:
            server.should_exit = True
            await task


def run(request, reserve):
    with tempfile.TemporaryDirectory(prefix="nanhu-view-") as folder:
        temp = Path(folder)
        assets = build_assets(temp)
        reserve()
        snapshot = asyncio.run(present(temp, assets, request))
        reports = ROOT / "runtime" / "reports" / "observation"
        reports.mkdir(parents=True, exist_ok=True)
        path = reports / (datetime.now().strftime("%Y%m%d-%H%M%S-%f") + ".html")
        with path.open("x", encoding="utf-8", newline="\n") as output:
            output.write(render_page(assets, history=snapshot))
        return {**snapshot["report"], "dashboard": str(path)}
