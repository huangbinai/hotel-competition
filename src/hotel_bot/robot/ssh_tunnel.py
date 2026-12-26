"""Optional lightweight SSH local forward for PC dev mode.

Skipped automatically when running directly on the HDU or targeting a LAN IP.
Never swallows stderr: diagnostics are captured and secret-masked before logging.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import threading
from urllib.parse import urlsplit

from ..config import redact_text


logger = logging.getLogger(__name__)
_HOST_RE = re.compile(r"^(?:[a-zA-Z0-9_][\w.-]*@)?[a-zA-Z0-9_][\w.-]*$")


class SshTunnelManager:
    """Manage a single SSH -L tunnel forwarding local_port -> remote 127.0.0.1:remote_port."""

    def __init__(
        self,
        ssh_host: str,
        bridge_url: str,
        *,
        remote_port: int = 18739,
        secrets: list[str] | tuple[str, ...] = (),
    ) -> None:
        self.ssh_host = ssh_host.strip()
        self.bridge_url = bridge_url
        self.remote_port = remote_port
        self._secrets = tuple(secrets)
        self._proc: subprocess.Popen[str] | None = None
        self._stderr_thread: threading.Thread | None = None

    def _local_loopback_port(self) -> int | None:
        parsed = urlsplit(self.bridge_url)
        if parsed.hostname not in ("127.0.0.1", "localhost"):
            return None
        return parsed.port or 18739

    def start(self) -> bool:
        if not self.ssh_host:
            return False
        local_port = self._local_loopback_port()
        if local_port is None:
            logger.info("ssh_tunnel_skipped reason=non_loopback_bridge_url url=%s", self.bridge_url)
            return False
        if not _HOST_RE.match(self.ssh_host):
            raise ValueError(f"Invalid ROBOT_SSH_HOST: {self.ssh_host!r}")

        cmd = [
            "ssh",
            "-N",
            "-L",
            f"127.0.0.1:{local_port}:127.0.0.1:{self.remote_port}",
            "-o",
            "ExitOnForwardFailure=yes",
            "-o",
            "ServerAliveInterval=5",
            "-o",
            "ServerAliveCountMax=2",
            "-o",
            "ConnectTimeout=5",
            self.ssh_host,
        ]
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        logger.info(
            "ssh_tunnel_starting host=%s local=127.0.0.1:%d remote=127.0.0.1:%d",
            self.ssh_host,
            local_port,
            self.remote_port,
        )
        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=flags,
        )
        self._stderr_thread = threading.Thread(
            target=self._log_stderr,
            name="hotel-ssh-stderr",
            daemon=True,
        )
        self._stderr_thread.start()
        return True

    def _log_stderr(self) -> None:
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        for line in proc.stderr:
            cleaned = redact_text(line.strip(), self._secrets)
            if cleaned:
                logger.warning("ssh_tunnel_stderr: %s", cleaned)

    def stop(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=4.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2.0)
        logger.info("ssh_tunnel_stopped rc=%s", proc.returncode)
