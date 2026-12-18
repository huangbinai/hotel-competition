"""Outbound WSS only. No listener, redirects, proxy discovery or URL tokens."""

import asyncio
import logging
import re
from urllib.parse import urlsplit

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, WebSocketException

from ..agent import encode
from ..hdu.wire import parse
from ..model import require
from .protocol import identifier


class DirectConnection(connect):
    def process_redirect(self, exc):
        return exc


def endpoint(base, device, simulation):
    address = urlsplit(base)
    require(identifier(device) and address.hostname and address.username is None
            and address.path in ("", "/") and not address.query and not address.fragment
            and (address.port is None or address.port > 0)
            and re.fullmatch(r"[a-zA-Z0-9.-]+(?::[0-9]+)?", address.netloc)
            and base == address.geturl(), "请提供 Hub 根地址与有效的设备编号。")
    local = address.hostname == "127.0.0.1" and address.scheme == "ws"
    require(local or (not simulation and address.scheme == "wss"), "模拟仅允许本机 ws，外部只读接入须使用 wss。")
    return f"{address.scheme}://{address.netloc}/ws/robot?device_id={device}"


def backoff(attempt):
    return min(10, 2 ** min(4, attempt))


async def session(hub, base, token, *, on_open=lambda: None):
    uri = endpoint(base, hub.device, hub.backend.simulation)
    require(re.fullmatch(r"[!-~]{1,2048}", token), "设备令牌格式无效。")
    headers = {"Authorization": "Bearer " + token}
    logger = logging.Logger("robot.hub", level=logging.WARNING)
    logger.addHandler(logging.NullHandler())
    async with DirectConnection(uri, additional_headers=headers, proxy=None, open_timeout=5,
                                ping_interval=None, close_timeout=.5, max_size=65536,
                                compression=None, logger=logger) as socket:
        hub.connected()
        loop = asyncio.get_running_loop()
        due = loop.time()

        async def send(event):
            await asyncio.wait_for(socket.send(encode(event)), .5)

        try:
            on_open()
            while hub.watchdog():
                if loop.time() >= due:
                    due += 1
                    heartbeat = hub.heartbeat() if hub.backend.simulation else await asyncio.to_thread(hub.heartbeat)
                    await send(heartbeat)
                    # The tick worker may have queued a disconnect while send was suspended.
                    if not hub.watchdog():
                        break
                event = hub.pending()
                if event:
                    await send(event)
                    hub.sent(event)
                try:
                    raw = await asyncio.wait_for(socket.recv(), .005 if event else .05)
                except asyncio.TimeoutError:
                    continue
                if not isinstance(raw, str):
                    continue
                try:
                    frame = parse(raw.encode())
                except (ValueError, RecursionError, OverflowError):
                    continue
                ack = hub.receive(frame)
                if ack:
                    await send(ack)
        except ConnectionClosed:
            return
        finally:
            hub.disconnected()


async def run(hub, base, token):
    async def reconnect():
        attempt = 0

        def opened():
            nonlocal attempt
            attempt = 0
            print("Hub 已连接，发送全量心跳。", flush=True)

        while True:
            try:
                await session(hub, base, token, on_open=opened)
            except (OSError, WebSocketException, asyncio.TimeoutError):
                pass
            delay = backoff(attempt)
            print(f"Hub 未连接，{delay} 秒后重试。", flush=True)
            await asyncio.sleep(delay)
            attempt += 1

    async def tick():
        while True:
            hub.tick()
            await asyncio.sleep(.05)

    workers = [asyncio.create_task(task()) for task in (reconnect, tick)]
    try:
        await asyncio.gather(*workers)
    finally:
        for worker in workers:
            worker.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
