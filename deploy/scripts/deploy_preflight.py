"""Read deployment snapshots as data. Never run commands or follow paths found in a snapshot."""

from __future__ import annotations

import configparser
import ipaddress
import json
import re
import shlex
import stat
from datetime import datetime, timezone
from html.parser import HTMLParser
from io import StringIO
from pathlib import Path
from urllib.parse import urlsplit

from dotenv.parser import parse_stream


LOOPBACK = "127.0.0.1"
HOOKS = {"DIALOGUE_METRICS_PUSH_URL": "dialogue", "HUB_NAV_REQUEST_URL": "nav-request",
         "OTA_SCREEN_WEBHOOK_URL": "ota-screen"}
D_DIR = "modules/module_d_dialogue/03_hotel_agent_sdk"
UNITS = ("hotel-pms-server", "hotel-hub-c", "hotel-dialogue-d")
UNVERIFIED = [
    "Linux pidfd, systemd overrides, file permissions, port ownership and live processes",
    "B receiver absence, D global uniqueness, LinkSoul and hardware",
    "nginx -t, installed certificate, private key pairing, client trust and effective access policy",
    "HTTPS/WSS, SSE, PMS login, service health and timed LAN failover",
]


def require(condition):
    if not condition:
        raise ValueError


def regular_file(path):
    # Check parents before the leaf so a copied directory cannot redirect us via a link.
    path = path.absolute()
    require(not path.anchor.startswith(("\\\\", "//")) and ".." not in path.parts)
    for part in (*reversed(path.parents), path):
        info = part.lstat()
        require(not stat.S_ISLNK(info.st_mode)
                and not getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))
    require(stat.S_ISREG(info.st_mode))
    return info


def local_file(path):
    require(regular_file(path).st_size <= 2_000_000)
    return path.read_bytes()


class _BuildAssets(HTMLParser):
    """Collect initial Vite assets, including preload hints. Ignore inline icons and comments."""

    def __init__(self):
        super().__init__()
        self.assets = []
        self.entries = set()

    def handle_starttag(self, tag, attrs):
        if tag not in ("base", "link", "script"):
            return
        fields = dict(attrs)
        require(len(fields) == len(attrs))
        if tag == "base":
            require("href" not in fields or fields["href"] == "/hotel/")
            return
        if tag == "script":
            if "src" not in fields:
                return
            url, kind = fields["src"], "js"
            self.entries.add("js")
        else:
            rel = set((fields.get("rel") or "").lower().split())
            target = (fields.get("as") or "").lower()
            url = fields.get("href") or ""
            if "stylesheet" in rel:
                kind = "css"
                self.entries.add("css")
            elif "modulepreload" in rel or ("preload" in rel and target == "script"):
                kind = "js"
            elif "preload" in rel and target == "style":
                kind = "css"
            elif re.search(r"(?i)\.(?:m?js|css)(?:[?#]|$)", url):
                kind = "css" if re.search(r"(?i)\.css(?:[?#]|$)", url) else "js"
            else:
                return
        suffix = "m?js" if kind == "js" else "css"
        require(url and re.fullmatch(r"/hotel/assets/(?:[\w-][\w.-]*/)*[\w-][\w.-]*\." + suffix, url))
        self.assets.append(url.removeprefix("/hotel/"))


def check_hotel_build(dist: Path) -> int:
    """Return the number of initial /hotel/ JS and CSS references verified on local disk."""
    try:
        index = dist / "index.html"
        require(regular_file(index).st_nlink == 1)
        parser = _BuildAssets()
        parser.feed(local_file(index).decode("utf-8-sig"))
        parser.close()
        require(parser.entries == {"js", "css"})
        for relative in set(parser.assets):
            asset = dist / relative
            require(regular_file(asset).st_nlink == 1)
            with asset.open("rb") as stream:
                require(any(chunk.strip() for chunk in iter(lambda: stream.read(65536), b"")))
        return len(parser.assets)
    except (OSError, ValueError, TypeError, AssertionError):
        raise ValueError("Invalid /hotel/ build. Check index.html, initial JS/CSS paths and local files") from None


def env(path):
    data = {}
    for entry in parse_stream(StringIO(local_file(path).decode("utf-8"))):
        require(not entry.error)
        if entry.key is not None:
            require(re.fullmatch("[A-Z][A-Z0-9_]*", entry.key) and entry.key not in data
                    and entry.value is not None and "${" not in entry.value)
            data[entry.key] = entry.value
    return data


def credentials(data, keys):
    for key in keys:
        value = data[key].strip()
        require(value and not re.match(r"(?i)(?:change[_-]|changeme|replace|your_|please_|insert_|fill_|"
                                       r"placeholder|<|请填写|请替换|[a-z]+_[a-z]+_(app_secret|llm_api_key)$)", value))


def hub(data):
    port = int(data["HUB_PORT"])
    d_port = int(data.get("OTA_SCREEN_PORT", "8765"))
    require(data["DEPLOY_MODE"] in ("cloud_nginx", "lan_fallback"))
    require(data["HUB_HOST"] == data.get("OTA_SCREEN_HOST", LOOPBACK) == LOOPBACK)
    require(0 < port <= 65535 and 0 < d_port <= 65535 and len({port, 8082, d_port}) == 3)
    require(data["PMS_BASE_URL"] == "http://127.0.0.1:8082"
            and data["DIALOGUE_BASE_URL"] == f"http://127.0.0.1:{d_port}")
    require(data["MOCK_ROBOT_ENABLED"].lower() in ("false", "no", "off", "0"))
    require(data["DANCE_REQUIRE_CLEARANCE_2M"].lower() in ("true", "yes", "on", "1"))
    callbacks(data, port)


def callbacks(data, port):
    for name, route in HOOKS.items():
        require(data[name] == f"http://127.0.0.1:{port}/api/hub/events/{route}")


def origin(value):
    parsed = urlsplit(value)
    host = parsed.hostname
    require(host and host not in ("hotel.example.com", "localhost") and "." in host and len(host) <= 253
            and all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part) for part in host.split(".")))
    if re.fullmatch("[0-9.]+", host):
        addr = ipaddress.IPv4Address(host)
        require(not (addr.is_loopback or addr.is_unspecified or addr.is_multicast))
    suffix = "" if parsed.port is None else f":{parsed.port}"
    require(parsed.port != 0 and value == f"https://{host}{suffix}")
    return host, parsed.port or 443


def public(data):
    base = data["PUBLIC_BASE_URL"]
    host, port = origin(base)
    require(port not in (int(data["HUB_PORT"]), 8082, int(data.get("OTA_SCREEN_PORT", "8765"))))
    require(data["PUBLIC_WS_URL"] == "wss://" + base[8:] and data["PMS_PUBLIC_VIEW_URL"] == base + "/pms/")
    origins = [item.strip() for item in data["HUB_CORS_ORIGINS"].split(",")]
    require(base in origins)
    for item in origins:
        origin(item)
    return host, port


def shared_entry(data):
    """Check the shared public contract separately from the standalone site's grammar."""
    base = data["PUBLIC_BASE_URL"]
    require(base.endswith("/hotel") and data["DEPLOY_MODE"] == "cloud_nginx")
    site = base.removesuffix("/hotel")
    _, port = origin(site)
    require(data["HUB_HOST"] == LOOPBACK and data["PMS_BASE_URL"] == "http://127.0.0.1:8082")
    require(0 < int(data["HUB_PORT"]) <= 65535 and port not in (int(data["HUB_PORT"]), 8082)
            and int(data["HUB_PORT"]) != 8082)
    require(data["HUB_CORS_ORIGINS"] == site and data["PUBLIC_WS_URL"] == "wss://" + base[8:]
            and data["PMS_PUBLIC_VIEW_URL"] == base + "/pms/")


def pms(root):
    config = configparser.ConfigParser(interpolation=None)
    config.read_string(local_file(root / "modules/module_b_pms/config/config.ini").decode("utf-8-sig"))
    require(config.get("server", "host") == LOOPBACK and config.getint("server", "port") == 8082
            and not config.getboolean("receiver", "enabled", fallback=False))


def dialogue(root, data):
    d = env(root / D_DIR / ".env")
    credentials(d, ("AGIBOT_APP_ID", "AGIBOT_APP_KEY", "AGIBOT_APP_SECRET", "AGIBOT_AGENT_CODE",
                    "SCOPE_ROUTER_LLM_API_KEY", "GENERAL_CHAT_LLM_API_KEY", "BUSINESS_LLM_API_KEY"))
    require(d["OTA_SCREEN_HOST"] == LOOPBACK and int(d["OTA_SCREEN_PORT"]) == int(data.get("OTA_SCREEN_PORT", "8765"))
            and d["OTA_SCREEN_ENABLED"].lower() in ("true", "yes", "on", "1")
            and d.get("HUB_INGEST_TOKEN", "") == data.get("HUB_INGEST_TOKEN", ""))
    callbacks(d, int(data["HUB_PORT"]))


def unit(root, name, data):
    path = root / "deploy/systemd" / (name + ".service")
    try:
        text = local_file(path)
        source = "prepared unit"
    except FileNotFoundError:
        text = local_file(path.with_suffix(".service.example"))
        source = "unit template only"
    # Accept the repository's simple service layout. Do not evaluate any shell or systemd expansions.
    section = ""
    entries = {}
    for line in text.decode("utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("["):
            section = line
            continue
        key, eq, value = line.partition("=")
        key, value = key.strip(), value.strip()
        require(eq and not value.endswith("\\") and "receiver" not in value.lower())
        if key in ("Wants", "Requires", "BindsTo", "Upholds"):
            require("hotel-dialogue-d" not in value)
        if name == UNITS[2] and section == "[Unit]":
            require(key in ("Description", "StartLimitIntervalSec", "StartLimitBurst")
                    or (key in ("After", "Wants") and value == "network-online.target"))
        if section == "[Service]":
            require(not key.startswith("Exec") or key == "ExecStart")
            if key == "Environment":
                require(all(item.partition("=")[0] in ("PYTHONPATH", "PYTHONUNBUFFERED")
                            for item in shlex.split(value)))
            entries.setdefault(key, []).append(value)
    command, = entries["ExecStart"]
    cwd, = entries["WorkingDirectory"]
    user, = entries["User"]
    require(cwd.startswith("/") and user and user not in ("root", "0"))
    exe, *args = shlex.split(command)
    if name == UNITS[0]:
        require(cwd.endswith("/modules/module_b_pms/src") and exe.endswith("/bin/python")
                and args == ["-u", "-m", "hotel_b"] and not entries.get("EnvironmentFile"))
    else:
        file, = entries["EnvironmentFile"]
        require(file.removeprefix("-") == cwd + "/.env")
        if name == UNITS[1]:
            require(exe.endswith("/bin/uvicorn") and args[:2] == ["modules.module_c_dashboard.backend.main:app", "--host"]
                    and args[2] in (LOOPBACK, "${HUB_HOST}") and args[3] == "--port"
                    and args[4] in ("${HUB_PORT}", data.get("HUB_PORT")) and args[5:] in (
                        ["--proxy-headers"], ["--proxy-headers", "--no-access-log"]))
        else:
            require(cwd.endswith("/" + D_DIR) and exe == cwd + "/.venv/bin/python" and args == ["-u", "main.py"]
                    and file == cwd + "/.env" and "PYTHONPATH" not in "".join(entries.get("Environment", [])))
    return source


def nginx_blocks(text):
    """Parse the small bundled site grammar only. Reject ambiguous sections and external includes."""
    lexer = shlex.shlex(text, posix=True, punctuation_chars="{};")
    lexer.whitespace_split = True
    stack, words = [[]], []
    for token in lexer:
        if not re.fullmatch("[{};]+", token):
            words.append(token)
            continue
        for char in token:
            if char == "}":
                require(not words and len(stack) > 1)
                stack.pop()
                continue
            require(words and words[0] not in ("include", "satisfy", "rewrite", "error_page"))
            body = [] if char == "{" else None
            stack[-1].append((words, body))
            words = []
            if body is not None:
                stack.append(body)
    require(len(stack) == 1 and not words)
    return stack[0]


def directives(block, name):
    return [words[1:] for words, child in block if child is None and words[0] == name]


def acl(block, external):
    rules = [words for words, _ in block if words[0] in ("allow", "deny")]
    require(rules and rules[-1] == ["deny", "all"])
    trusted = False
    for verb, value in rules[:-1]:
        net = ipaddress.ip_network(value)
        require(verb == "allow" and net.prefixlen > 0)
        trusted |= not net.is_loopback
    require(trusted or not external)


def nginx(path, data):
    blocks = nginx_blocks(local_file(path).decode("utf-8"))
    host, port = public(data)
    upstream = f"http://127.0.0.1:{int(data['HUB_PORT'])}"
    mapping, redirect, site = blocks
    require(mapping[0] == ["map", "$http_upgrade", "$connection_upgrade"]
            and directives(mapping[1], "default") == [["upgrade"]])
    require(redirect[0] == site[0] == ["server"])
    http, tls = redirect[1], site[1]
    require(directives(http, "listen") == [["80"]] and directives(http, "server_name") == [[host]]
            and directives(http, "return") == [["301", "https://$host" + (f":{port}" if port != 443 else "") + "$request_uri"]]
            and len(http) == 3)
    require(directives(tls, "server_name") == [[host]]
            and directives(tls, "listen") in ([[str(port), "ssl"]], [[str(port), "ssl", "http2"]]))
    protocols, = directives(tls, "ssl_protocols")
    require(protocols and set(protocols) <= {"TLSv1.2", "TLSv1.3"})
    for name in ("ssl_certificate", "ssl_certificate_key"):
        (value,), = directives(tls, name)
        require(value.startswith("/") and "hotel.example.com" not in value and "$" not in value)
    require(directives(tls, "ssl_certificate") != directives(tls, "ssl_certificate_key"))
    acl(tls, external=True)
    locations = {}
    for words, body in tls:
        if body is None:
            require(words[0] not in ("proxy_pass", "return"))
            continue
        require(words[0] == "location" and words[-1] not in locations
                and all(child is None for _, child in body))
        route = words[-1]
        modifier = {"/api/hub/events/": ["^~"], "/pms": ["="]}.get(route, [])
        require(words[1:-1] == modifier)
        locations[route] = body
        if route == "/pms/":
            acl(body, external=False)
        else:
            require(not directives(body, "allow") and not directives(body, "deny"))
        if route in ("/api/hub/events/", "/pms"):
            expected = ["403"] if route == "/api/hub/events/" else ["301", "/pms/"]
            require(directives(body, "return") == [expected] and len(body) == 1)
        else:
            require(route in ("/", "/pms/", "/ws/robot", "/ws/dashboard", "/api/screen/stream", "/assets/"))
            suffix = "" if route in ("/", "/pms/") else route
            require(directives(body, "proxy_pass") == [[upstream + suffix]] and not directives(body, "return"))
    require({"/api/hub/events/", "/pms/", "/"} <= locations.keys())
    for route in ("/ws/robot", "/ws/dashboard"):
        ws = locations[route]
        headers = directives(ws, "proxy_set_header")
        require(directives(ws, "proxy_http_version") == [["1.1"]]
                and [h[1:] for h in headers if h[0].lower() == "upgrade"] == [["$http_upgrade"]]
                and [h[1:] for h in headers if h[0].lower() == "connection"] == [["$connection_upgrade"]])
    require(directives(locations["/ws/robot"], "access_log") == [["off"]])
    sse = locations["/api/screen/stream"]
    require(directives(sse, "proxy_buffering") == [["off"]] and directives(sse, "proxy_cache") == [["off"]])


def certificate(path, data):
    from cryptography import x509
    if not hasattr(x509.Certificate, "not_valid_before_utc"):
        raise ImportError
    pem = local_file(path)
    require(b"PRIVATE KEY" not in pem)
    cert = x509.load_pem_x509_certificate(pem)
    now = datetime.now(timezone.utc)
    require(cert.not_valid_before_utc <= now < cert.not_valid_after_utc)
    host, _ = public(data)
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        names = {name.lower() for name in san.get_values_for_type(x509.DNSName)}
        require(host in names or (host.count(".") >= 2 and "*." + host.split(".", 1)[1] in names))
    else:
        require(address in san.get_values_for_type(x509.IPAddress))


def preflight(args):
    root = args.root
    checks = []

    def record(name, status, detail):
        checks.append({"name": name, "status": status, "detail": detail})

    def check(name, detail, operation):
        try:
            result = operation()
        except FileNotFoundError:
            record(name, "missing", "Required local file is missing")
        except ImportError:
            record(name, "missing", "Certificate check requires cryptography >= 42")
        except Exception:
            # Parser diagnostics can include literal settings, certificate names and filenames.
            record(name, "failed", detail)
        else:
            record(name, "passed", result if isinstance(result, str) else "Static check passed")
            return result

    data = check("root_env", "Check .env syntax, duplicate keys, interpolation and file type", lambda: env(root / ".env"))
    if args.shared_entry:
        check("shared_urls", "Check /hotel base URLs, origin, loopback bindings and front desk path",
              lambda: shared_entry(data or {}))
        check("shared_assets", "Check /hotel/ initial JS and CSS in the local build",
              lambda: check_hotel_build(args.shared_entry))
        return print_report(args, checks, ["Entry only. Shared proxies, authentication, systemd, B and D not checked",
                                           *UNVERIFIED], scope="offline_shared_entry")
    if data is not None:
        check("credentials", "Replace blank or placeholder admin, JWT, robot and configured ingest credentials",
              lambda: credentials(data, ["ADMIN_PASSWORD", "JWT_SECRET", "ROBOT_DEVICE_TOKEN"]
                                  + (["HUB_INGEST_TOKEN"] if data.get("HUB_INGEST_TOKEN") else [])))
        check("hub", "Check local bindings, ports, D hooks, Mock A and clearance protection", lambda: hub(data))
        check("public", "Check HTTPS/WSS origins, CORS, PMS route and TLS port", lambda: public(data))
    check("pms", "Check B loopback server and receiver settings", lambda: pms(root))
    for name in UNITS:
        check(name, "Check unit, command, user, dependencies and environment", lambda: unit(root, name, data or {}))
    if args.with_d:
        record("d_attestation", "passed" if args.confirm_d_unique else "missing",
               "Operator confirmation only" if args.confirm_d_unique else "Confirm global D uniqueness separately")
        check("d_env", "Check D credentials, loopback, hooks and ingest token", lambda: dialogue(root, data or {}))
    else:
        record("d_env", "skipped", "D disabled. Its private configuration was not opened")
    site = args.nginx or root / "deploy/nginx/hotel-competition.conf"
    check("nginx", "Check prepared site, origins, TLS, allowlists, event isolation, PMS, WSS and SSE",
          lambda: nginx(site, data or {}))
    if args.cert:
        check("certificate", "Check public PEM, validity period and SAN", lambda: certificate(args.cert, data or {}))
    else:
        record("certificate", "skipped", "No public certificate supplied. SAN and dates unverified")
    return print_report(args, checks, UNVERIFIED)


def print_report(args, checks, unverified, scope="offline"):
    blocked = any(item["status"] in ("failed", "missing") for item in checks)
    report = {"scope": scope, "status": "blocked" if blocked else "passed",
              "checks": checks, "unverified": unverified}
    if args.json:
        print(json.dumps(report))
    else:
        print(f"[{scope.upper()}]", report["status"])
        for item in checks:
            print(f"[{item['status']}] {item['name']}  {item['detail']}")
        for item in unverified:
            print("[UNVERIFIED]", item)
    return int(blocked)
