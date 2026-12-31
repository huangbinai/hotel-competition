"""Exercise partial startup, failed cleanup and duplicate starts entirely offline."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
import io
import shutil
import threading

import pytest

from hdu_bridge import hfa_face
from hotel_bot.config import ROOT, Settings
from hotel_bot.robot import ssh_tunnel
from hotel_bot.web import app as web


@pytest.mark.parametrize("failure", ["startup", "shutdown"])
def test_lifespan_unwinds_all_started_services_after_failure(tmp_path, monkeypatch, failure):
    shutil.copytree(ROOT / "config", tmp_path / "config")
    monkeypatch.setattr(web, "setup_logging", lambda cfg: None)
    app = web.create_app(Settings(root=tmp_path, mock=True, voice_enabled=False))
    calls = []
    original_stop = web.LinkSoulAdapter.stop

    def stop(voice):
        calls.append("voice")
        original_stop(voice)
        if failure == "shutdown":
            raise RuntimeError("shutdown")

    monkeypatch.setattr(web.LinkSoulAdapter, "stop", stop)
    if failure == "startup":
        def fail_composer(*args):
            assert app.state.workflows.scheduler_status()["running"]
            raise RuntimeError("startup")

        monkeypatch.setattr(web, "ProgramComposer", fail_composer)

    async def run():
        async with app.router.lifespan_context(app):
            assert failure == "shutdown"
            assert app.state.robot.goto_poi("front_desk")["ok"]

    try:
        with pytest.raises(RuntimeError, match=failure):
            asyncio.run(run())
        assert calls == ["voice"]
        assert not app.state.workflows.scheduler_status()["running"]
        assert app.state.robot._closing
        assert all(status == "CANCELLED" for status in app.state.backend.nav_states.values())
        assert app.state.pms._demo.db._conn is None
        assert app.state.db._conn is None
    finally:
        # Keep intentional regressions from leaking a scheduler into later tests.
        if getattr(app.state, "db", None) and app.state.db._conn is not None:
            app.state.workflows.shutdown()
            app.state.robot.shutdown()
            app.state.pms.close()
            app.state.db.close()


class FakeProcess:
    def __init__(self):
        self.returncode = None
        self.stderr = io.StringIO("diagnostic line\n")

    def poll(self):
        return self.returncode

    def terminate(self):
        self.returncode = 0

    def wait(self, timeout):
        assert self.returncode is not None
        return self.returncode


def test_parallel_tunnel_start_owns_exactly_one_process(monkeypatch):
    tunnel = ssh_tunnel.SshTunnelManager("fake", "http://127.0.0.1:18739")
    started, release = threading.Event(), threading.Event()
    processes = []

    def launch(*args, **kwargs):
        proc = FakeProcess()
        processes.append(proc)
        started.set()
        assert release.wait(3)
        return proc

    monkeypatch.setattr(ssh_tunnel.subprocess, "Popen", launch)
    try:
        with ThreadPoolExecutor() as pool:
            first = pool.submit(tunnel.start)
            try:
                assert started.wait(1)
                other = pool.submit(tunnel.start)
            finally:
                release.set()
            assert first.result(timeout=2) and other.result(timeout=2)
        assert len(processes) == 1
    finally:
        tunnel.stop()
    assert all(proc.returncode == 0 for proc in processes)


def test_tunnel_thread_start_failure_still_drains_and_reaps_process(monkeypatch, caplog):
    tunnel = ssh_tunnel.SshTunnelManager("fake", "http://localhost:18739", secrets=["diagnostic"])
    proc = FakeProcess()
    monkeypatch.setattr(ssh_tunnel.subprocess, "Popen", lambda *a, **kw: proc)

    def fail_start(thread):
        raise RuntimeError("thread unavailable")

    monkeypatch.setattr(threading.Thread, "start", fail_start)
    with pytest.raises(RuntimeError, match="thread unavailable"):
        tunnel.start()
    assert proc.returncode == 0 and tunnel._proc is None
    assert "line" in caplog.text and "diagnostic" not in caplog.text


class FakeMqttSocket:
    def __init__(self):
        self.sent = []
        self.ack = bytearray(b"\x20\x02\x00\x00")
        self.waiting = threading.Event()
        self.eof = threading.Event()
        self.closed = threading.Event()

    def settimeout(self, timeout):
        pass

    def sendall(self, packet):
        self.sent.append(packet[0])

    def recv(self, size):
        if self.ack:
            return bytes([self.ack.pop(0)])  # TCP can split even a four-byte CONNACK
        self.waiting.set()
        assert self.eof.wait(3)
        return b""

    def shutdown(self, how):
        self.eof.set()

    def close(self):
        self.closed.set()


def test_head_screen_disconnect_clears_readiness_even_after_fragmented_ack(monkeypatch):
    sock = FakeMqttSocket()
    monkeypatch.setattr(hfa_face.socket, "create_connection", lambda *a, **kw: sock)
    client = hfa_face.HfaFaceClient(asset_dirs=[], reconnect_delay=10)
    try:
        assert client.start(wait_timeout=1)
        assert sock.waiting.wait(1) and sock.sent == [0x10, 0x82]
        sock.eof.set()
        assert sock.closed.wait(1)
        assert not client.connected and not client._connected_event.is_set()
        assert not client.start(wait_timeout=0.01)
    finally:
        client.close()
    assert client._thread is None


@pytest.mark.parametrize("stage", ["connect", "ack"])
def test_head_screen_close_fences_stale_handshakes_and_prevents_duplicate_workers(monkeypatch, stage):
    entered, release = threading.Event(), threading.Event()
    old, new = FakeMqttSocket(), FakeMqttSocket()
    recv = old.recv
    connections = []

    def delay():
        entered.set()
        assert release.wait(3)

    def delayed_ack(size):
        if old.ack:
            delay()
        return recv(size)

    def connect(*args, **kwargs):
        connections.append(True)
        if len(connections) > 1:
            return new
        if stage == "connect":
            delay()
        return old

    if stage == "ack":
        monkeypatch.setattr(old, "recv", delayed_ack)
    monkeypatch.setattr(hfa_face.socket, "create_connection", connect)
    client = hfa_face.HfaFaceClient(asset_dirs=[], reconnect_delay=10)
    try:
        client.start()
        assert entered.wait(1)
        worker = client._thread
        with monkeypatch.context() as patch:
            # Model a connect/receive which outlives the bounded join.
            patch.setattr(worker, "join", lambda timeout: None)
            client.close()
            assert not client.start() and client._thread is worker
            assert not client.connected and not client._connected_event.is_set()
        release.set()
        worker.join(timeout=1)
        assert not worker.is_alive() and old.closed.is_set()
        assert old.sent == ([] if stage == "connect" else [0x10])
        assert client.start(wait_timeout=1)
        assert client._thread is not worker and len(connections) == 2
        assert new.sent == [0x10, 0x82]
    finally:
        release.set()
        client.close()
    assert not client.connected and not client._connected_event.is_set()


def test_head_screen_malformed_context_does_not_kill_heartbeat_worker():
    assert hfa_face.decode_hfa_heartbeat(b"\x02pb\x01\x80") is None
    assert hfa_face.decode_hfa_heartbeat(b"\x02pb\x01\x00\x0a") is None
