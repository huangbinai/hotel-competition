"""Offline checks of a locked review proposal. No serving or live proxy calls."""

import json
import socket
import subprocess

import pytest

from deploy.scripts import shared_route_check as check
from deploy.scripts import isolated_nginx as isolated


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("route review must not start processes or use the network")

    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)


@pytest.fixture
def fragments():
    return [check._read(name) for name in (check.EDGE, check.PROJECT)]


def test_isolated_configs_allow_only_loopback_in_the_temporary_variant(fragments):
    locked = isolated.render(31001, 31002, 31003)
    opened = isolated.render(31001, 31002, 31003, permit_loopback=True)
    assert locked.count("listen 127.0.0.1:") == 2 and "0.0.0.0" not in opened
    assert opened.count("return 403;") == 4 and "allow " not in locked
    assert opened.count("allow 127.0.0.1;") == locked.count("deny all;") == 12
    assert opened.replace("allow 127.0.0.1;\n", "") == locked
    assert locked.count("proxy_pass http://127.0.0.1:31002/hotel") == 7
    assert locked.count("proxy_pass http://127.0.0.1:31001/") == 5
    assert "daemon off;" in locked and "master_process off;" in locked and "include " not in opened
    assert "lock_file logs/nginx.lock;" in locked and "pid logs/nginx.pid;" in locked
    for name in ("client_body", "proxy", "fastcgi", "uwsgi", "scgi"):
        assert f"{name}_temp_path temp/{name.split('_')[0]};" in locked
    assert fragments == [check._read(check.EDGE), check._read(check.PROJECT)]


@pytest.mark.parametrize("ports", [(80, 41001, 41002), (41001, 41001, 41002), (41000, 41001, 65536),
                                   (41001, "41002; include other", 41003)])
def test_isolated_renderer_rejects_invalid_ports(ports):
    with pytest.raises(ValueError):
        isolated.render(*ports)


def test_isolated_renderer_rechecks_actual_fragments(monkeypatch, fragments):
    monkeypatch.setattr(check, "_read", lambda name: fragments[int(name == check.PROJECT)].replace(
        "deny all;", "allow all;", 1))
    with pytest.raises(ValueError):
        isolated.render(38001, 38002, 38003, permit_loopback=True)


@pytest.mark.parametrize("size", [16384, 16385])
def test_boundary_uses_encoded_bytes_and_never_schedules(size):
    body = isolated.program_body("boundary", size)
    assert len(body) == size and len(body.decode()) < size
    assert json.loads(body)["schedule"] == {"mode": "manual", "enabled": False}


def test_offline_review_does_not_claim_deployment_or_modify_inputs(fragments, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert check.main(["--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "scope": "offline_shared_route_review", "static_ok": True, "nginx_tested": False,
        "effective_acl_verified": False, "rollback_verified": False, "production_ready": False,
        "locations_per_layer": 9, "synthetic_cases": 22,
    }
    assert not list(tmp_path.iterdir())
    assert fragments == [check._read(check.EDGE), check._read(check.PROJECT)]


@pytest.mark.parametrize(("path", "destination"), [
    ("/hotel", "301 /hotel/"),
    ("/hotel/pms?embed=1&v=2", "301 /hotel/pms/?embed=1&v=2"),
    ("/hotel/pms/?embed=1", "/pms/?embed=1"),
    ("/hotel/pms/api/staff/login", "/pms/api/staff/login"),
    ("/hotel/pms/static/i18n/ja.json", "/pms/static/i18n/ja.json"),
    ("/hotel/lobby?display=compact", "/lobby?display=compact"),
    ("/hotel/ws/robot", "/ws/robot"),
    ("/hotel/ws/dashboard", "/ws/dashboard"),
    ("/hotel/api/screen/stream", "/api/screen/stream"),
    ("/hotel/api/events?limit=5", "/api/events?limit=5"),
])
def test_only_project_layer_strips_one_prefix_and_preserves_queries(fragments, path, destination):
    edge, project = map(check._parse, fragments)
    assert check._target(edge, path) == "http://127.0.0.1:18767" + path
    if destination.startswith("/"):
        destination = "http://127.0.0.1:8080" + destination
    assert check._target(project, path) == destination


@pytest.mark.parametrize("uri", [
    "/hotel/api/hub/events", "/hotel/api/hub/events/", "/hotel/api/hub/events/dialogue",
    "/hotel/api/hub/events/nav-request", "/hotel/api/hub/events/ota-screen?test=1",
    "/hotel/api/hub/events/future",
])
def test_ingest_is_denied_independently_in_both_layers(fragments, uri):
    for text in fragments:
        assert check._target(check._parse(text), uri) == "403"


@pytest.mark.parametrize("uri", ["/", "/healthz", "/hotels/", "/hotel-test", "/ws/talk", "/pms/"])
def test_neighbor_paths_have_no_match_in_either_fragment(fragments, uri):
    for text in fragments:
        assert check._target(check._parse(text), uri) is None


def test_every_business_route_is_locked_including_front_desk_and_long_connections(fragments):
    for text in fragments:
        blocks = check._parse(text)
        assert "/hotel/pms/" in blocks and "/hotel/pms" in blocks
        for path, rules in blocks.items():
            if any(rule.startswith("return ") for rule in rules):
                assert not any(rule.startswith("proxy_pass ") for rule in rules)
                continue
            assert {"satisfy all", "deny all", "proxy_read_timeout 90s", "client_max_body_size 16k",
                    "proxy_buffering off", "proxy_cache off", "access_log off"} <= set(rules)
            assert not any(rule.startswith("allow ") for rule in rules)
            if path.startswith("/hotel/pms"):
                assert {"proxy_set_header Cookie hotel_b_staff=$cookie_hotel_b_staff",
                        "proxy_cookie_path off", 'proxy_set_header Authorization ""',
                        "proxy_set_header Origin $http_origin", "proxy_set_header Sec-Fetch-Site $http_sec_fetch_site"} <= set(rules)
            if path in {"/hotel/ws/robot", "/hotel/ws/dashboard"}:
                assert {"proxy_http_version 1.1", "proxy_set_header Upgrade $http_upgrade",
                        "proxy_set_header Connection upgrade"} <= set(rules)
            else:
                assert 'proxy_set_header Upgrade ""' in rules
        assert {"gzip off", 'proxy_set_header Accept-Encoding ""', 'proxy_set_header Connection ""'} <= set(
            blocks["/hotel/api/screen/stream"]
        )


@pytest.mark.parametrize("layer", [0, 1])
@pytest.mark.parametrize(("original", "changed"), [
    ("deny all;", "allow 127.0.0.1;\n    deny all;"),
    ("deny all;", "allow all;"),
    ("satisfy all;", "satisfy any;"),
    ("location ^~ /hotel/pms/ {", "location ^~ /hotel/pms/ {\n    allow 127.0.0.1;"),
    ("location ^~ /hotel/pms/ {", "location ^~ /hotel/pms/ {\n    sub_filter /api /hotel/pms/api;"),
    ("location ^~ /hotel/pms/ {", "location ^~ /hotel/pms/ {\n    proxy_cookie_path /api /hotel/pms/api;"),
    ("location ^~ /hotel/ {", "location / {"),
    ("location ^~ /hotel/api/hub/events/ {", "location = /hotel/api/hub/events/ {"),
    ("return 403;", "return 200;"),
    ("proxy_set_header Origin $http_origin;", "proxy_set_header Origin https://example.invalid;"),
    ("proxy_set_header X-Forwarded-Proto https;", "proxy_set_header X-Forwarded-Proto $scheme;"),
    ("proxy_set_header Host $http_host;", "proxy_set_header Host $proxy_host;"),
    ("proxy_set_header Connection upgrade;", 'proxy_set_header Connection "";'),
    ("proxy_set_header Upgrade $http_upgrade;", ""),
    ("proxy_read_timeout 90s;", "proxy_read_timeout 10s;"),
    ("client_max_body_size 16k;", "client_max_body_size 16m;"),
    ("gzip off;", "gzip on;"),
    ("proxy_buffering off;", "proxy_buffering on;"),
    ("proxy_cache off;", "proxy_cache public;"),
    ("proxy_set_header Cookie hotel_b_staff=$cookie_hotel_b_staff;", "proxy_set_header Cookie $http_cookie;"),
])
def test_reject_unapproved_changes_to_either_layer(fragments, layer, original, changed):
    assert original in fragments[layer]
    fragments[layer] = fragments[layer].replace(original, changed, 1)
    with pytest.raises(ValueError):
        check.review(*fragments)


@pytest.mark.parametrize(("layer", "original", "changed"), [
    (0, "18767/hotel/pms/", "18767/pms/"),
    (0, "18767/hotel/", "8080/"),
    (1, "8080/pms/", "8082/"),
    (1, "8080/pms/", "8080/hotel/pms/"),
    (1, "8080/pms/", "8080/"),
    (1, "/hotel/pms/$is_args$args", "/hotel/pms/"),
])
def test_reject_double_stripping_direct_to_b_or_dropped_redirect_query(fragments, layer, original, changed):
    assert original in fragments[layer]
    fragments[layer] = fragments[layer].replace(original, changed, 1)
    with pytest.raises(ValueError):
        check.review(*fragments)


@pytest.mark.parametrize("unexpected", [
    'include other-site.conf;', 'server { listen 443; }', 'location = /hotel {\n    return 200;\n}',
    'location = /healthz {\n    return 200;\n}', 'location ^~ / {\n    deny all;\n}',
])
def test_narrow_grammar_never_expands_includes_or_accepts_site_overrides(fragments, unexpected):
    with pytest.raises(ValueError):
        check.review(fragments[0], fragments[1] + unexpected)


def test_a_missing_or_unreviewed_fragment_never_prints_its_contents(tmp_path, monkeypatch, capsys, fragments):
    monkeypatch.setattr(check, "NGINX", tmp_path)
    for invalid in (None, b"private-token-never-print", b"\xff", b" " * 65537):
        if invalid is not None:
            (tmp_path / check.EDGE).write_text(fragments[0], encoding="utf-8")
            (tmp_path / check.PROJECT).write_bytes(invalid)
        assert check.main(["--json"]) == 1
        output = capsys.readouterr()
        assert not output.err and "private-token" not in output.out
        assert not json.loads(output.out)["static_ok"]
