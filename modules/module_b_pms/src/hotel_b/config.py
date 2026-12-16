"""Endpoints for the HTTP server and the simulated task receiver."""

import configparser
import json
import re
import socket
import subprocess
from contextlib import ExitStack
from ipaddress import IPv4Interface, IPv4Network, ip_address
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = PROJECT_ROOT / "config" / "config.ini"


def endpoint(section: str) -> tuple[str, int]:
    config = configparser.ConfigParser(interpolation=None)
    try:
        with CONFIG_PATH.open(encoding="utf-8-sig") as stream:
            config.read_file(stream)
        host = config.get(section, "host")
        port = config.getint(section, "port")
    except (OSError, UnicodeError, configparser.Error, ValueError) as exc:
        raise ValueError(f"Check {CONFIG_PATH} [{section}] host and port ({type(exc).__name__}).") from None

    if not 1 <= port <= 65535:
        raise ValueError(f"[{section}] port must be between 1 and 65535.")
    if "%" in host:
        raise ValueError(f"[{section}] host must not include a zone identifier.")
    try:
        host = str(ip_address(host))
    except ValueError:
        labels = host.removesuffix(".").split(".")
        if len(host) > 254 or re.fullmatch(r"[0-9.]+", host) or not all(
            re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
            for label in labels
        ):
            raise ValueError(f"[{section}] host must be a bare IP address or hostname.") from None
    if section == "receiver" and host in ("0.0.0.0", "::", "auto"):
        raise ValueError("[receiver] host must be a specific server address.")
    return host, port


def lan_interface() -> IPv4Interface:
    """Select a private address on the preferred default route, ignoring tunnels."""
    private = [IPv4Network(cidr) for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]
    try:
        routes = json.loads(subprocess.check_output(
            ["ip", "-j", "-4", "route", "show", "default"], timeout=3))
        links = json.loads(subprocess.check_output(
            ["ip", "-j", "-4", "addr", "show", "up", "scope", "global"], timeout=3))
    except (OSError, subprocess.SubprocessError, ValueError):
        raise ValueError("Cannot detect LAN. Set [server] host to this machine's LAN IP.") from None
    for route in sorted(routes, key=lambda item: item.get("metric", 0)):
        for link in links:
            if link["ifname"] != route.get("dev") or "BROADCAST" not in link["flags"]:
                continue
            for info in link.get("addr_info", []):
                address = IPv4Interface((info["local"], info["prefixlen"]))
                if any(address.network.subnet_of(block) for block in private):
                    return address
    raise ValueError("No private LAN found. Connect to the LAN or set [server] host manually.")


def team_mode() -> bool:
    host, _ = endpoint("server")
    try:
        return not ip_address(host).is_loopback
    except ValueError:
        return host.lower().rstrip(".") != "localhost"


def server_addresses() -> tuple[list[str], int, IPv4Interface | None]:
    host, port = endpoint("server")
    if host == "auto":
        lan = lan_interface()
        return ["127.0.0.1", str(lan.ip)], port, lan
    return [host], port, None


def server_urls(hosts: list[str], port: int) -> list[str]:
    urls = []
    for host in hosts:
        host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(host, host)
        if ":" in host:
            host = f"[{host}]"
        urls.append(f"http://{host}:{port}")
    return urls


def bind_server(stack: ExitStack, hosts: list[str], port: int) -> list[socket.socket]:
    sockets = []
    for host in hosts:
        try:
            family, _, _, _, addr = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)[0]
            sock = stack.enter_context(socket.socket(family, socket.SOCK_STREAM))
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            else:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(addr)
            sockets.append(sock)
        except OSError as exc:
            raise ValueError(f"Cannot bind {host}:{port} ({exc}). Check config/config.ini and port usage.") from None
    return sockets


def show_addresses(urls: list[str]) -> None:
    print(f"PMS:   {urls[0]}/")
    if len(urls) > 1:
        print(f"LAN:   {urls[-1]}/")
    print(f"Docs:  {urls[-1]}/docs")
    print(f"Check: {urls[-1]}/health", flush=True)
