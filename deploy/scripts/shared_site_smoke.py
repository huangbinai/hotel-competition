"""Exercise a temporary /hotel/ build behind two loopback proxies in a real browser."""

import argparse
import asyncio
from contextlib import asynccontextmanager, suppress
import ipaddress
import json
from pathlib import Path
import secrets
import socket
import ssl
import sys
import tempfile

from offline_pms import create_offline_pms, loopback_only


LOCAL = "127.0.0.1"
ROOT = Path(__file__).resolve().parents[2]


def tls_context(temp):
    from datetime import datetime, timedelta, timezone
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization as ser
    from cryptography.hazmat.primitives.asymmetric import rsa
    import base64
    import hashlib

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, LOCAL)])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().issuer_name(subject).subject_name(subject)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(LOCAL))]), False)
            .sign(key, hashes.SHA256()))
    pem = temp / "loopback.pem"
    pem.write_bytes(cert.public_bytes(ser.Encoding.PEM) + key.private_bytes(
        ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption()))
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(pem)
    spki = key.public_key().public_bytes(ser.Encoding.DER, ser.PublicFormat.SubjectPublicKeyInfo)
    return ctx, base64.b64encode(hashlib.sha256(spki).digest()).decode()


@asynccontextmanager
async def proxy(sock, upstream, tls=None):
    """Emulate only the hotel part of each hop. Only the inner hop strips /hotel."""
    from aiohttp import ClientSession, DummyCookieJar, WSMsgType, web

    async def pump(source, dest):
        async for msg in source:
            if msg.type == WSMsgType.TEXT:
                await dest.send_str(msg.data)

    async def forward(request):
        if not request.path.startswith("/hotel/") or request.path.startswith("/hotel/api/hub/events/"):
            raise web.HTTPForbidden()
        path = request.raw_path if tls else request.raw_path[len("/hotel"):]
        target = f"http://{LOCAL}:{upstream}" + path
        headers = {"Host": request.host, "X-Forwarded-Proto": "https"}
        if request.headers.get("Upgrade", "").lower() == "websocket":
            if "Origin" in request.headers:
                headers["Origin"] = request.headers["Origin"]
            downstream = web.WebSocketResponse()
            async with client.ws_connect(target, headers=headers) as upstream_ws:
                await downstream.prepare(request)
                tasks = [asyncio.create_task(pump(a, b)) for a, b in
                         ((downstream, upstream_ws), (upstream_ws, downstream))]
                try:
                    await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for task in tasks:
                        task.cancel()
                    for task in tasks:
                        with suppress(asyncio.CancelledError):
                            await task
            return downstream
        for name in ("Accept", "Origin", "Cookie", "Authorization", "Content-Type", "Sec-Fetch-Site"):
            if name in request.headers:
                headers[name] = request.headers[name]
        async with client.request(request.method, target, data=await request.read(),
                                  headers=headers, allow_redirects=False) as result:
            response = web.StreamResponse(status=result.status)
            for name in ("Content-Type", "Cache-Control", "Location", "Set-Cookie", "X-Accel-Buffering"):
                for value in result.headers.getall(name, []):
                    response.headers.add(name, value)
            await response.prepare(request)
            async for chunk in result.content.iter_any():
                await response.write(chunk)
            return response

    async with ClientSession(cookie_jar=DummyCookieJar(), trust_env=False) as client:
        app = web.Application(client_max_size=16 * 1024)
        app.router.add_route("*", "/{path:.*}", forward)
        runner = web.AppRunner(app, access_log=None, handler_cancellation=True, shutdown_timeout=2)
        await runner.setup()
        try:
            await web.SockSite(runner, sock, ssl_context=tls).start()
            yield
        finally:
            await runner.cleanup()


@asynccontextmanager
async def serve_proxies(nginx, temp, port, inner, outer, tls, app, long_lived):
    if nginx is None:
        async with proxy(inner, port), proxy(outer, inner.getsockname()[1], tls):
            yield
    else:
        from isolated_nginx import isolated
        async with isolated(nginx, temp, port, inner, outer, app, long_lived=long_lived):
            yield


async def check(dist, temp, backend, inner, outer, *, nginx=None, long_lived=False):
    import httpx
    import uvicorn
    from deploy_preflight import check_hotel_build
    from hub.config import HubConfig
    from modules.module_c_dashboard.backend.hotel_content import Entry, activate, stage
    from modules.module_c_dashboard.backend.main import create_app

    check_hotel_build(dist)
    tls, pin = tls_context(temp)
    port = backend.getsockname()[1]
    origin = f"https://{LOCAL}:{outer.getsockname()[1]}"
    b = create_offline_pms(temp / "hotel.sqlite3")
    async with (
        b.router.lifespan_context(b),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=b), base_url="http://127.0.0.1:8082") as client,
    ):
        cfg = HubConfig(
            app_env="simulation", hub_db_path=temp / "hub.sqlite3", hub_cors_origins=[origin],
            hotel_content_db_path=temp / "content.sqlite3", pms_inventory_source="sandbox",
            pms_public_view_url=origin + "/hotel/pms/", public_base_url=origin + "/hotel",
            admin_password=secrets.token_urlsafe(24), jwt_secret=secrets.token_urlsafe(40),
            hub_ingest_token=secrets.token_urlsafe(32), robot_device_id="loopback-simulation",
            robot_device_token=secrets.token_urlsafe(32),
        )
        draft = stage(cfg.hotel_content_db_path, [
            Entry("a", "酒店设施", "2号演练包厢", "测试位置甲", "离线演练", 12),
            Entry("b", "酒店设施", "12号演练包厢", "测试位置乙", "离线演练", 13),
        ], {"test": "local"})
        activate(cfg.hotel_content_db_path, draft, "offline test")
        app = create_app(cfg, pms_http_client=client, start_background_tasks=False, frontend_dist_dir=dist)
        served = app
        if long_lived:
            from isolated_nginx import with_silent_route
            served = with_silent_route(app)
        server = uvicorn.Server(uvicorn.Config(served, host=LOCAL, port=port, access_log=False,
                                               proxy_headers=False, log_level="warning", timeout_graceful_shutdown=4))
        task = asyncio.create_task(server.serve(sockets=[backend]))
        try:
            async with asyncio.timeout(15):
                while not server.started:
                    if task.done():
                        await task
                        raise RuntimeError("Local Hub did not start")
                    await asyncio.wait({task}, timeout=0.05)
            if not (await app.state.pms_bridge.sync_summary_once())["online"]:
                raise RuntimeError("Temporary PMS not ready")
            async with serve_proxies(nginx, temp, port, inner, outer, tls, app, long_lived):
                params = dict(origin=origin, pin=pin, manager=cfg.admin_password, backend=port, nginx=nginx is not None,
                              token=cfg.hub_ingest_token, staff=(temp / "frontdesk-password.txt").read_text().strip())
                node = await asyncio.create_subprocess_exec(
                    "node", str(Path(__file__).with_name("shared_site_browser.cjs")), stdin=asyncio.subprocess.PIPE)
                try:
                    await asyncio.wait_for(node.communicate(json.dumps(params).encode()), timeout=100)
                finally:
                    if node.returncode is None:
                        node.kill()
                        await node.wait()
                if node.returncode:
                    raise RuntimeError("Shared-site browser assertions failed")
        finally:
            server.should_exit = True
            await task


if __name__ == "__main__":
    from competition_report import local_path

    parser = argparse.ArgumentParser(description="本机共享站浏览器专项，仅使用临时数据与回环端口。")
    parser.add_argument("dist", type=local_path)
    parser.add_argument("--nginx", type=Path, help="已独立核验的本地 Nginx 可执行文件，默认使用内置代理")
    parser.add_argument("--long-lived", action="store_true", help="额外观察超过 90 秒的 WSS 和 SSE 保活")
    args = parser.parse_args()
    if args.long_lived and not args.nginx:
        parser.error("--long-lived requires --nginx")
    if args.nginx:
        try:
            if not args.nginx.is_absolute() or not local_path(str(args.nginx)).is_file():
                parser.error("--nginx requires an absolute local file path")
        except (OSError, argparse.ArgumentTypeError):
            parser.error("--nginx requires an absolute local file path")
    sys.path[:0] = [str(ROOT), str(ROOT / "modules/module_b_pms/src")]
    sys.addaudithook(loopback_only)
    with tempfile.TemporaryDirectory(prefix="nanhu-shared-") as folder, (
        socket.socket()
    ) as backend, socket.socket() as inner, socket.socket() as outer:
        for sock in (backend, inner, outer):
            sock.bind((LOCAL, 0))
        asyncio.run(check(args.dist.resolve(), Path(folder).resolve(), backend, inner, outer,
                          nginx=args.nginx, long_lived=args.long_lived))
