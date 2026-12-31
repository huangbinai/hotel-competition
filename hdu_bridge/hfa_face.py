"""Stdlib-only AimRT MQTT protobuf client for A3-Ultra curved head-screen playback.

Wire protocol verified on `mozai-telepresence/app/adapters/a3_emoji.py`:
- Broker: `10.42.10.12:1883`
- Play topic: `/channel/%2Faimmaster%2Fface%2Fplay/pb%3Aaimdk.protocol.HFAEmoction`
- Heartbeat topic: `/channel/%2Faimmaster%2Fface%2Fheartbeat/pb%3Aaimdk.protocol.HFAHeartbeat`
- Payload prefix: `\\x02pb\\x00` followed by serialized protobuf fields.
"""

from __future__ import annotations

import logging
import os
import posixpath
import re
import socket
import struct
import threading
import time
import zlib
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

PLAY_TOPIC = "/channel/%2Faimmaster%2Fface%2Fplay/pb%3Aaimdk.protocol.HFAEmoction"
HEARTBEAT_TOPIC = "/channel/%2Faimmaster%2Fface%2Fheartbeat/pb%3Aaimdk.protocol.HFAHeartbeat"
_AIMRT_PB_PREFIX = b"\x02pb\x00"
DEFAULT_MQTT_HOST = "10.42.10.12"
DEFAULT_MQTT_PORT = 1883
DEFAULT_ASSET_DIRS = (
    "/home/agi/Desktop/hotel-head-screen",
    "/agibot/data/resources/custom/emoticon",
)
_ASSET_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}$")


class AssetNotFoundError(LookupError):
    """Raised when the requested head-screen asset directory or emoticon.mp4 is missing."""


class HeadScreenUnavailableError(RuntimeError):
    """Raised when the AimRT MQTT broker is disconnected or publishing fails."""


def _encode_varint(value: int) -> bytes:
    if value < 0:
        value &= 0xFFFFFFFFFFFFFFFF
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _decode_varint(buf: bytes, idx: int) -> tuple[int, int]:
    val = shift = 0
    while idx < len(buf):
        byte = buf[idx]
        idx += 1
        val |= (byte & 0x7F) << shift
        if not (byte & 0x80):
            return val, idx
        shift += 7
    raise ValueError("truncated varint")


def _to_int32(val: int) -> int:
    low = val & 0xFFFFFFFF
    return low - 0x100000000 if low >= 0x80000000 else low


def _mqtt_str(value: str) -> bytes:
    raw = value.encode("utf-8")
    return struct.pack("!H", len(raw)) + raw


def _mqtt_packet(header: int, body: bytes) -> bytes:
    rem = len(body)
    encoded = bytearray([header])
    while True:
        digit = rem % 128
        rem //= 128
        if rem > 0:
            digit |= 0x80
        encoded.append(digit)
        if rem == 0:
            break
    return bytes(encoded) + body


def encode_hfa_emoticon(
    e_path: str,
    e_id: int,
    repeat: int,
    priority: int,
    *,
    is_stop: bool = False,
) -> bytes:
    """Encode `aimdk.protocol.HFAEmoction` with AimRT MQTT pb header."""
    parts: list[bytes] = []
    if e_path:
        raw = e_path.encode("utf-8")
        parts.append(b"\x12" + _encode_varint(len(raw)) + raw)
    if e_id:
        parts.append(b"\x18" + _encode_varint(int(e_id)))
    if repeat != 0:
        parts.append(b"\x20" + _encode_varint(int(repeat)))
    if priority:
        parts.append(b"\x28" + _encode_varint(int(priority)))
    if is_stop:
        parts.append(b"\x30\x01")
    return _AIMRT_PB_PREFIX + b"".join(parts)


def decode_hfa_heartbeat(payload: bytes) -> dict[str, Any] | None:
    """Decode an AimRT MQTT `HFAHeartbeat` frame into normalized fields."""
    if not isinstance(payload, (bytes, bytearray)) or len(payload) < 4:
        return None
    slen = payload[0]
    if 1 + slen >= len(payload) or payload[1:1 + slen] != b"pb":
        return None
    idx = 1 + slen
    nctx = payload[idx]
    idx += 1
    try:
        for _ in range(nctx):
            klen, idx = _decode_varint(payload, idx)
            idx += klen
            vlen, idx = _decode_varint(payload, idx)
            idx += vlen
            if idx > len(payload):
                return None
    except ValueError:
        return None
    pb = payload[idx:]
    e_path = ""
    e_id = current = total = priority = status = 0
    time_to_end_ms = 0.0
    pos = 0
    try:
        while pos < len(pb):
            tag, pos = _decode_varint(pb, pos)
            fn, wt = tag >> 3, tag & 7
            if wt == 0:
                val, pos = _decode_varint(pb, pos)
                if fn == 3:
                    e_id = _to_int32(val)
                elif fn == 4:
                    current = _to_int32(val)
                elif fn == 5:
                    total = _to_int32(val)
                elif fn == 6:
                    priority = _to_int32(val)
                elif fn == 7:
                    status = _to_int32(val)
            elif wt == 2:
                length, pos = _decode_varint(pb, pos)
                if pos + length > len(pb):
                    return None
                chunk = pb[pos:pos + length]
                pos += length
                if fn == 2:
                    e_path = chunk.decode("utf-8", errors="replace")
            elif wt == 5:
                if pos + 4 > len(pb):
                    return None
                raw_f = pb[pos:pos + 4]
                pos += 4
                if fn == 8:
                    time_to_end_ms = float(struct.unpack("<f", raw_f)[0])
            elif wt == 1:
                if pos + 8 > len(pb):
                    return None
                pos += 8
            else:
                return None
    except ValueError:
        return None
    return {
        "e_path": e_path,
        "e_id": e_id,
        "current": current,
        "total": total,
        "priority": priority,
        "status": status,
        "time_to_end_ms": time_to_end_ms,
    }


def _stable_asset_id(asset_id: str) -> int:
    """Return a deterministic positive int32 ID outside reserved factory ranges."""
    return 10000 + (zlib.crc32(asset_id.encode("utf-8")) % 89999)


def scan_head_screen_assets(asset_dirs: tuple[str, ...] | list[str]) -> dict[str, str]:
    """Scan directories for `<asset_id>/emoticon.mp4`, preferring earlier directories."""
    found: dict[str, str] = {}
    for raw_dir in asset_dirs:
        if not raw_dir:
            continue
        base = Path(raw_dir)
        try:
            if not base.is_dir():
                continue
            entries = sorted(base.iterdir(), key=lambda p: p.name)
        except OSError:
            continue
        for entry in entries:
            name = entry.name
            if name in found or not _ASSET_ID_RE.fullmatch(name):
                continue
            mp4 = entry / "emoticon.mp4"
            try:
                if entry.is_dir() and mp4.is_file():
                    posix_path = str(mp4.resolve()).replace("\\", "/")
                    found[name] = posixpath.normpath(posix_path)
            except OSError:
                continue
    return found


class HfaFaceClient:
    """Pure-stdlib reconnecting MQTT 3.1.1 client for A3-Ultra head-screen playback."""

    def __init__(
        self,
        *,
        mqtt_host: str = DEFAULT_MQTT_HOST,
        mqtt_port: int = DEFAULT_MQTT_PORT,
        asset_dirs: tuple[str, ...] | list[str] = DEFAULT_ASSET_DIRS,
        wire_priority: int = 100,
        connect_timeout: float = 2.0,
        reconnect_delay: float = 1.5,
    ) -> None:
        self.mqtt_host = str(mqtt_host)
        self.mqtt_port = int(mqtt_port)
        self.asset_dirs = tuple(str(d) for d in asset_dirs if d)
        self.wire_priority = int(wire_priority)
        self.connect_timeout = float(connect_timeout)
        self.reconnect_delay = float(reconnect_delay)

        self._stopping = threading.Event()
        self._connected_event = threading.Event()
        self._lifecycle_lock = threading.Lock()
        self._send_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._sock: socket.socket | None = None
        self._connected = False
        self._thread: threading.Thread | None = None
        self._current: dict[str, Any] | None = None
        self._assets: dict[str, str] = {}
        self.scan_assets()

    def scan_assets(self) -> dict[str, str]:
        assets = scan_head_screen_assets(self.asset_dirs)
        with self._state_lock:
            self._assets = assets
            return dict(assets)

    @property
    def connected(self) -> bool:
        with self._send_lock:
            return self._connected and self._sock is not None

    def status(self) -> dict[str, Any]:
        with self._state_lock:
            assets = sorted(self._assets.keys())
            current = None if self._current is None else dict(self._current)
        return {
            "connected": self.connected,
            "mqtt_host": self.mqtt_host,
            "mqtt_port": self.mqtt_port,
            "asset_dirs": list(self.asset_dirs),
            "available_assets": assets,
            "current": current,
        }

    def start(self, wait_timeout: float = 0.0) -> bool:
        with self._lifecycle_lock:
            if self._thread is not None and self._thread.is_alive():
                return self.connected
            self._stopping.clear()
            self._connected_event.clear()
            thread = threading.Thread(
                target=self._connect_and_loop,
                name="a3u-head-screen-mqtt",
                daemon=True,
            )
            thread.start()
            self._thread = thread
        if wait_timeout > 0 and self._connected_event.wait(wait_timeout):
            with self._lifecycle_lock:
                return self._thread is thread and self.connected
        return False

    def _on_heartbeat(self, payload: bytes) -> None:
        decoded = decode_hfa_heartbeat(payload)
        if decoded is None:
            return
        decoded["updated_at"] = time.time()
        with self._state_lock:
            self._current = decoded

    def _connect_and_loop(self) -> None:
        while not self._stopping.is_set():
            sock: socket.socket | None = None
            try:
                sock = socket.create_connection(
                    (self.mqtt_host, self.mqtt_port),
                    timeout=self.connect_timeout,
                )
                sock.settimeout(self.connect_timeout)
                cid = f"hotel_a3u_face_{os.getpid()}_{id(self) & 0xFFFF}"
                connect_body = b"\x00\x04MQTT\x04\x02\x00\x1e" + _mqtt_str(cid)
                with self._send_lock:
                    if self._stopping.is_set():
                        return
                    # Make the handshake interruptible by close() too.
                    self._sock = sock
                    sock.sendall(_mqtt_packet(0x10, connect_body))
                ack = bytearray()
                connack_deadline = time.monotonic() + self.connect_timeout
                while len(ack) < 4:
                    remaining = connack_deadline - time.monotonic()
                    if remaining <= 0:
                        raise socket.timeout("MQTT CONNACK timed out")
                    sock.settimeout(remaining)
                    part = sock.recv(4 - len(ack))
                    if not part:
                        raise OSError("MQTT connection closed before CONNACK")
                    ack.extend(part)
                if ack[:2] != b"\x20\x02" or ack[3] != 0:
                    raise OSError("MQTT CONNACK rejected")
                sock.settimeout(0.5)
                sub_body = b"\x00\x01" + _mqtt_str(HEARTBEAT_TOPIC) + b"\x00"
                with self._send_lock:
                    if self._stopping.is_set() or self._sock is not sock:
                        return
                    sock.sendall(_mqtt_packet(0x82, sub_body))
                    self._connected = True
                    self._connected_event.set()

                buf = bytearray()
                last_ping = time.monotonic()
                last_rx = last_ping
                ping_sent_at: float | None = None
                while not self._stopping.is_set():
                    now = time.monotonic()
                    if ping_sent_at is not None and now - ping_sent_at >= 10.0:
                        logger.warning("head_screen_mqtt_ping_timeout elapsed=%.1fs", now - ping_sent_at)
                        break
                    if now - last_rx >= 30.0:
                        logger.warning("head_screen_mqtt_rx_timeout elapsed=%.1fs", now - last_rx)
                        break
                    if now - last_ping >= 15.0:
                        with self._send_lock:
                            if self._sock is sock:
                                sock.sendall(b"\xC0\x00")
                        last_ping = now
                        if ping_sent_at is None:
                            ping_sent_at = now
                    try:
                        chunk = sock.recv(4096)
                        if not chunk or self._stopping.is_set():
                            break
                        buf.extend(chunk)
                    except socket.timeout:
                        continue
                    while len(buf) >= 2:
                        ptype = buf[0] >> 4
                        mult = 1
                        val = 0
                        idx = 1
                        ok = False
                        while idx < len(buf):
                            byte = buf[idx]
                            idx += 1
                            val += (byte & 0x7F) * mult
                            if not (byte & 0x80):
                                ok = True
                                break
                            mult *= 128
                            if mult > 128 * 128 * 128:
                                break
                        if not ok or len(buf) < idx + val:
                            if mult > 128 * 128 * 128:
                                buf.clear()
                            break
                        body = bytes(buf[idx:idx + val])
                        del buf[:idx + val]
                        last_rx = time.monotonic()
                        if ptype == 13:
                            ping_sent_at = None
                        elif ptype == 3 and len(body) >= 2:
                            ping_sent_at = None
                            tlen = struct.unpack("!H", body[:2])[0]
                            if 2 + tlen <= len(body):
                                topic = body[2:2 + tlen].decode("utf-8", errors="replace")
                                if topic == HEARTBEAT_TOPIC:
                                    self._on_heartbeat(body[2 + tlen:])
            except OSError:
                logger.debug("head_screen_mqtt_disconnected", exc_info=True)
            finally:
                with self._send_lock:
                    if self._sock is sock:
                        self._connected = False
                        self._connected_event.clear()
                        self._sock = None
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        logger.debug("head_screen_mqtt_socket_close_failed", exc_info=True)
            if not self._stopping.is_set():
                self._stopping.wait(self.reconnect_delay)

    def play(
        self,
        asset_id: str,
        *,
        repeat: int = -1,
        priority: int | None = None,
    ) -> dict[str, Any]:
        if not isinstance(asset_id, str) or not _ASSET_ID_RE.fullmatch(asset_id):
            raise ValueError("INVALID_ASSET_ID")
        if type(repeat) is not int or repeat not in (-1, 1):
            raise ValueError("INVALID_REPEAT")
        if priority is not None and type(priority) is not int:
            raise ValueError("INVALID_PRIORITY")
        prio = self.wire_priority if priority is None else priority
        if type(prio) is not int or not 1 <= prio <= 1000:
            raise ValueError("INVALID_PRIORITY")

        with self._state_lock:
            e_path = self._assets.get(asset_id)
        if not e_path:
            # Hot-rescan once so newly uploaded assets work without restarting the bridge.
            assets = self.scan_assets()
            e_path = assets.get(asset_id)
        if not e_path:
            raise AssetNotFoundError(asset_id)

        e_id = _stable_asset_id(asset_id)
        payload = encode_hfa_emoticon(e_path, e_id, repeat, prio)
        packet = _mqtt_packet(0x30, _mqtt_str(PLAY_TOPIC) + payload)
        with self._send_lock:
            sock = self._sock
            if self._stopping.is_set() or not self._connected or sock is None:
                raise HeadScreenUnavailableError("HEAD_SCREEN_UNAVAILABLE")
            failed_sock: socket.socket | None = None
            try:
                sock.sendall(packet)
            except OSError as exc:
                self._connected = False
                self._connected_event.clear()
                if self._sock is sock:
                    self._sock = None
                failed_sock = sock
                send_exc = exc
            else:
                send_exc = None
        if failed_sock is not None:
            self._disconnect(failed_sock)
            raise HeadScreenUnavailableError("HEAD_SCREEN_UNAVAILABLE") from send_exc
        return {
            "asset_id": asset_id,
            "e_id": e_id,
            "e_path": e_path,
            "repeat": repeat,
            "priority": prio,
        }

    @staticmethod
    def _disconnect(sock: socket.socket) -> None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            logger.debug("head_screen_mqtt_socket_shutdown_failed", exc_info=True)
        try:
            sock.close()
        except OSError:
            logger.debug("head_screen_mqtt_socket_close_failed", exc_info=True)

    def close(self) -> None:
        with self._lifecycle_lock:
            self._stopping.set()
            with self._send_lock:
                sock = self._sock
                self._connected = False
                self._connected_event.clear()
                self._sock = None
            if sock is not None:
                self._disconnect(sock)
            thread = self._thread
            if thread is not None and thread is not threading.current_thread() and thread.is_alive():
                thread.join(timeout=2.0)
            # A blocked DNS/connect can outlive the join budget. Keep its
            # identity so start() cannot rearm the shared stop event under it.
            if thread is not None and not thread.is_alive():
                self._thread = None

    stop = close
