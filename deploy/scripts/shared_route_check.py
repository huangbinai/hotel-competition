"""Static review of the two locked /hotel/ fragments. No Nginx or network access."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import stat


NGINX = Path(__file__).resolve().parents[1] / "nginx"
EDGE = "hotel-shared-edge.locations.review"
PROJECT = "hotel-shared-project.locations.review"
REVIEW = {
    "/hotel": "=",
    "/hotel/pms": "=",
    "/hotel/api/hub/events": "=",
    "/hotel/api/hub/events/": "^~",
    "/hotel/pms/": "^~",
    "/hotel/ws/robot": "=",
    "/hotel/ws/dashboard": "=",
    "/hotel/api/screen/stream": "=",
    "/hotel/": "^~",
}
EVENTS = {"/hotel/api/hub/events", "/hotel/api/hub/events/"}
SLASH = {"/hotel", "/hotel/pms"}
WS = {"/hotel/ws/dashboard", "/hotel/ws/robot"}
SSE = "/hotel/api/screen/stream"


def _read(name: str) -> str:
    path = NGINX / name
    for part in (NGINX, path):
        info = part.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError
    if not stat.S_ISREG(info.st_mode) or info.st_size > 65536 or info.st_nlink != 1:
        raise ValueError
    return path.read_text(encoding="utf-8")


def _parse(text: str) -> dict[str, list[str]]:
    """Accept only the reviewed flat locations and literal, single-line directives."""
    blocks = {}
    current = None
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if current is None:
            match = re.fullmatch(r"location (=|\^~) (/\S+) \{", line)
            if not match or REVIEW.get(match[2]) != match[1] or match[2] in blocks:
                raise ValueError
            current = match[2]
            blocks[current] = []
        elif line == "}":
            current = None
        elif re.fullmatch(r'[^;{}#\\]+;', line):
            blocks[current].append(line[:-1])
        else:
            raise ValueError
    if current is not None or blocks.keys() != REVIEW.keys():
        raise ValueError
    return blocks


def _directives(path: str, *, edge: bool) -> list[str]:
    if path in EVENTS:
        return ["return 403"]
    if path in SLASH and not edge:
        return ["absolute_redirect off", f"return 301 {path}/$is_args$args"]
    ws = path in WS
    ip = "$remote_addr" if edge else "$http_x_real_ip"
    target = f"18767{path}" if edge else f"8080{path.removeprefix('/hotel')}"
    rules = [
        "satisfy all", "deny all", "access_log off", "client_max_body_size 16k",
        f"proxy_pass http://127.0.0.1:{target}", "proxy_http_version 1.1",
        "proxy_set_header Host $http_host", "proxy_set_header X-Forwarded-Proto https",
        f"proxy_set_header X-Real-IP {ip}", f"proxy_set_header X-Forwarded-For {ip}",
        'proxy_set_header X-Hub-Token ""', "proxy_set_header Origin $http_origin",
        "proxy_set_header Sec-Fetch-Site $http_sec_fetch_site",
        "proxy_set_header Upgrade $http_upgrade" if ws else 'proxy_set_header Upgrade ""',
        "proxy_set_header Connection upgrade" if ws else 'proxy_set_header Connection ""',
        "proxy_buffering off", "proxy_cache off", "proxy_redirect off",
        "proxy_cookie_path off", "proxy_read_timeout 90s", "proxy_send_timeout 90s",
    ]
    if path in {"/hotel/pms", "/hotel/pms/"}:
        rules.extend(['proxy_set_header Authorization ""', "proxy_set_header Cookie hotel_b_staff=$cookie_hotel_b_staff"])
    else:
        rules.extend(["proxy_set_header Authorization $http_authorization", 'proxy_set_header Cookie ""'])
    if path == SSE:
        rules.extend(["gzip off", 'proxy_set_header Accept-Encoding ""'])
    return rules


def _target(blocks: dict, uri: str) -> str | None:
    """Model the narrow, canonical paths below. Do not interpret arbitrary request URIs."""
    path, sep, query = uri.partition("?")
    prefixes = [key for key, kind in REVIEW.items() if kind == "^~" and path.startswith(key)]
    key = path if REVIEW.get(path) == "=" else max(prefixes, key=len, default=None)
    if key is None:
        return None
    for rule in blocks[key]:
        if rule == "return 403":
            return "403"
        if rule.startswith("return 301 "):
            return rule.removeprefix("return ").replace("$is_args$args", sep + query)
        if rule.startswith("proxy_pass "):
            return rule.removeprefix("proxy_pass ") + path[len(key):] + sep + query
    raise ValueError


def review(edge_text: str, project_text: str) -> dict:
    edge, project = _parse(edge_text), _parse(project_text)
    for blocks, outer in ((edge, True), (project, False)):
        for path, rules in blocks.items():
            if sorted(rules) != sorted(_directives(path, edge=outer)):
                raise ValueError
    # Check planned URI replacement separately from authorization. All business
    # locations remain locked and this check never grants a caller access.
    fixtures = (
        "/hotel", "/hotel/pms?embed=1", "/hotel/", "/hotel/lobby", "/hotel/assets/app.js",
        "/hotel/pms/?embed=1&r=3", "/hotel/pms/static/site.css", "/hotel/pms/api/staff/session",
        "/hotel/api/health", "/hotel/ws/dashboard", "/hotel/ws/robot", "/hotel/api/screen/stream",
        "/hotel/api/hub/events", "/hotel/api/hub/events/", "/hotel/api/hub/events/nav-request",
        "/hotel/api/hub/events/dialogue", "/hotel/api/hub/events/ota-screen",
        "/", "/healthz", "/hotel-other/", "/pms/", "/ws/talk",
    )
    for uri in fixtures:
        path, sep, query = uri.partition("?")
        outer, inner = _target(edge, uri), _target(project, uri)
        if path in EVENTS or path.startswith("/hotel/api/hub/events/"):
            ok = outer == inner == "403"
        elif path == "/hotel" or path.startswith("/hotel/"):
            target = (f"301 {path}/{sep}{query}" if path in SLASH
                      else "http://127.0.0.1:8080" + uri.removeprefix("/hotel"))
            ok = outer == "http://127.0.0.1:18767" + uri and inner == target
        else:
            ok = outer is None and inner is None
        if not ok:
            raise ValueError
    return {"locations_per_layer": len(REVIEW), "synthetic_cases": len(fixtures)}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="仅静态核对两份酒店路径评审片段，不连接服务。")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    report = {
        "scope": "offline_shared_route_review", "static_ok": False, "nginx_tested": False,
        "effective_acl_verified": False, "rollback_verified": False, "production_ready": False,
    }
    try:
        report.update(review(_read(EDGE), _read(PROJECT)))
        report["static_ok"] = True
    except (OSError, ValueError):
        pass
    if args.json:
        print(json.dumps(report))
    elif report["static_ok"]:
        print(f"两份默认拒绝的酒店片段符合评审约束，核对 {report['synthetic_cases']} 条合成路径。")
        print("尚未验证 Nginx、生效权限与回退，不具备发布结论。")
    else:
        print("无法读取评审片段或静态规则不符，停止评审。")
    return int(not report["static_ok"])


if __name__ == "__main__":
    raise SystemExit(main())
