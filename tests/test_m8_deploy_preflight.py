"""Read-only checks against temporary local deployment materials only."""

from datetime import datetime, timedelta, timezone
import ipaddress
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from deploy.scripts import deploy_preflight as pf
from deploy.scripts import linux_services as svc


SITE = "deploy/nginx/hotel-competition.conf"
PMS = "modules/module_b_pms/config/config.ini"
HOST = "lobby.test.invalid"
SECRET = "synthetic-sensitive-value"


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


def replace(path, before, after):
    source = path.read_text(encoding="utf-8")
    assert before in source
    write(path, source.replace(before, after))


@pytest.fixture
def hotel_build(tmp_path):
    dist = tmp_path / "local build"
    write(dist / "index.html", """<!doctype html><html><head>
        <link rel="icon" href="data:image/svg+xml,icon">
        <!-- <script src="https://unrelated.invalid/test.js"></script> -->
        <script type="module" crossorigin src="/hotel/assets/index-abc.js"></script>
        <link rel="modulepreload" crossorigin href="/hotel/assets/chunk-xyz.js">
        <link rel="stylesheet" crossorigin href="/hotel/assets/index-def.css">
        </head><body></body></html>""")
    for name in ("index-abc.js", "index-def.css", "chunk-xyz.js"):
        write(dist / "assets" / name, "/* synthetic local build */")
    return dist


def test_shared_site_build_validates_static_assets_only(hotel_build, monkeypatch):
    def forbid(*args, **kwargs):
        pytest.fail("A build check must not start a process or access a network")

    monkeypatch.setattr(svc.subprocess, "Popen", forbid)
    monkeypatch.setattr(svc.socket, "socket", forbid)
    monkeypatch.setattr(svc.socket, "getaddrinfo", forbid)
    assert pf.check_hotel_build(hotel_build) == 3


@pytest.mark.parametrize("change", [
    None, ("PUBLIC_WS_URL", "wss://lobby.test.invalid"), ("HUB_CORS_ORIGINS", "https://lobby.test.invalid/hotel"),
    ("PMS_PUBLIC_VIEW_URL", "https://lobby.test.invalid/pms/"), ("HUB_HOST", "0.0.0.0"),
    ("PUBLIC_BASE_URL", "https://lobby.test.invalid/hotel/"), ("PMS_BASE_URL", "http://other.invalid:8082"),
])
def test_shared_entry_is_separate_from_standalone_site_checks(tmp_path, hotel_build, capsys, change):
    host = "https://" + HOST
    data = dict(DEPLOY_MODE="cloud_nginx", HUB_HOST="127.0.0.1", HUB_PORT="8080",
                PUBLIC_BASE_URL=host + "/hotel", PUBLIC_WS_URL="wss://" + HOST + "/hotel",
                HUB_CORS_ORIGINS=host, PMS_PUBLIC_VIEW_URL=host + "/hotel/pms/",
                PMS_BASE_URL="http://127.0.0.1:8082", ADMIN_PASSWORD=SECRET)
    if change:
        data[change[0]] = change[1]
    write(tmp_path / ".env", "".join(f"{key}={value}\n" for key, value in data.items()))
    with pytest.raises(ValueError):
        pf.public(data)
    result = svc.main(["preflight", "--root", str(tmp_path), "--shared-entry", str(hotel_build), "--json"])
    assert result == int(change is not None)
    output = capsys.readouterr().out
    assert SECRET not in output and HOST not in output
    report = json.loads(output)
    assert report["scope"] == "offline_shared_entry" and report["unverified"]
    assert [item["name"] for item in report["checks"]] == ["root_env", "shared_urls", "shared_assets"]


def test_shared_entry_cannot_silently_skip_requested_site_or_voice_checks(hotel_build):
    for flags in (["--nginx", "site.conf"], ["--cert", "leaf.pem"], ["--with-d"]):
        with pytest.raises(SystemExit) as exc:
            svc.parse_cli(["preflight", "--shared-entry", str(hotel_build), *flags])
        assert exc.value.code == 2


@pytest.mark.parametrize(("before", "after"), [
    ("/hotel/assets/index-abc.js", "/assets/index-abc.js"),
    ("/hotel/assets/index-def.css", "//other.invalid/hotel/assets/index-def.css"),
    ("/hotel/assets/chunk-xyz.js", "https://other.invalid/hotel/assets/chunk-xyz.js"),
    ("/hotel/assets/index-abc.js", "/hotel/assets/../assets/index-abc.js"),
    ("/hotel/assets/index-abc.js", "/hotel/assets/%2e%2e%2fassets/index-abc.js"),
    ("/hotel/assets/index-abc.js", "/hotel/assets/..\\assets\\index-abc.js"),
    ("<head>", '<head><base href="https://other.invalid/">'),
    ("<head>", '<head><link rel="preload" as="style" href="/other.css">'),
    ("<head>", '<head><link rel="preload" as="script" href="/other.js">'),
    ("<head>", '<head><script src="/hotel/assets/a.js" src="/other.js"></script>'),
    ("index-def.css", "missing.css"),
    ("chunk-xyz.js", "missing.js"),
    ("stylesheet", "preload"),
    ('src="/hotel/assets/index-abc.js"', ""),
])
def test_shared_site_build_rejects_bad_initial_references(hotel_build, before, after):
    replace(hotel_build / "index.html", before, after)
    with pytest.raises(ValueError, match="Invalid /hotel/") as exc:
        pf.check_hotel_build(hotel_build)
    assert "other.invalid" not in str(exc.value) and str(hotel_build) not in str(exc.value)


@pytest.mark.parametrize("relative", ["index.html", "assets/index-abc.js", "assets/index-def.css", "assets/chunk-xyz.js"])
def test_shared_site_build_rejects_empty_files(hotel_build, relative):
    write(hotel_build / relative, " \n")
    with pytest.raises(ValueError, match="Invalid /hotel/"):
        pf.check_hotel_build(hotel_build)


@pytest.mark.parametrize("relative", ["index.html", "assets", "assets/index-abc.js"])
def test_shared_site_build_rejects_linked_ancestors_and_files(hotel_build, relative, monkeypatch):
    from types import SimpleNamespace
    import stat
    original = Path.lstat

    def lstat(self):
        if self == hotel_build / relative:
            return SimpleNamespace(st_mode=stat.S_IFLNK)
        return original(self)

    monkeypatch.setattr(Path, "lstat", lstat)
    with pytest.raises(ValueError, match="Invalid /hotel/"):
        pf.check_hotel_build(hotel_build)


@pytest.fixture
def snapshot(tmp_path):
    root = tmp_path / "offline copy"
    template = (svc.ROOT / ".env.example").read_text(encoding="utf-8")
    write(root / ".env", template.replace("hotel.example.com", HOST).replace("CHANGE_ME", SECRET))
    write(root / PMS, "[server]\nhost=127.0.0.1\nport=8082\n[receiver]\nenabled=false\n")
    for name in pf.UNITS:
        file = Path(f"deploy/systemd/{name}.service.example")
        (root / file.parent).mkdir(parents=True, exist_ok=True)
        shutil.copyfile(svc.ROOT / file, root / file)
    site = (svc.ROOT / (SITE + ".example")).read_text(encoding="utf-8")
    write(root / SITE, site.replace("hotel.example.com", HOST).replace(
        "deny all;", "allow 192.168.71.0/24;\n    deny all;", 1))
    return root


def run(root, capsys, *args, expected=1):
    assert svc.main(["preflight", "--root", str(root), "--json", *map(str, args)]) == expected
    result = capsys.readouterr()
    assert not result.err and SECRET not in result.out and HOST not in result.out and str(root) not in result.out
    report = json.loads(result.out)
    assert report["scope"] == "offline" and report["status"] == ("blocked" if expected else "passed")
    assert any("Linux" in item for item in report["unverified"])
    return {item["name"]: item["status"] for item in report["checks"]}


def test_staged_cli_and_missing_materials_are_read_only(snapshot, tmp_path, capsys, monkeypatch):
    missing = tmp_path / "does-not-exist"
    report = run(missing, capsys)
    assert not missing.exists() and report["root_env"] == report["nginx"] == report["pms"] == "missing"
    # A copy is data only. Importing its code would fail this test.
    write(snapshot / "hub/__init__.py", "raise AssertionError\n")
    write(snapshot / pf.D_DIR / ".env", "DO NOT OPEN\n")
    result = subprocess.run([sys.executable, "-B", str(svc.ROOT / "deploy/scripts/linux_services.py"),
                             "preflight", "--root", str(snapshot), "--json"],
                            capture_output=True, text=True, check=True, timeout=20)
    assert not result.stderr and json.loads(result.stdout)["status"] == "passed"
    assert SECRET not in result.stdout and HOST not in result.stdout

    def forbid(*args, **kwargs):
        pytest.fail("Unexpected runtime operation during static checks")

    for obj, names in ((svc, ("start", "health", "management_lock", "processes", "unit_active")),
                       (svc.os, ("umask",)), (svc.socket, ("socket", "getaddrinfo")),
                       (svc.subprocess, ("run", "Popen"))):
        for name in names:
            monkeypatch.setattr(obj, name, forbid)
    monkeypatch.setenv("HUB_HOST", "0.0.0.0")
    monkeypatch.setenv("MOCK_ROBOT_ENABLED", "true")
    before = {p: p.read_bytes() for p in snapshot.rglob("*") if p.is_file()}
    original = pf.local_file

    def check_path(path):
        assert path.is_relative_to(snapshot) and path != snapshot / pf.D_DIR / ".env"
        return original(path)

    monkeypatch.setattr(pf, "local_file", check_path)
    result = run(snapshot, capsys, expected=0)
    assert result["d_env"] == result["certificate"] == "skipped"
    assert not (snapshot / "runtime").exists()
    assert before == {p: p.read_bytes() for p in snapshot.rglob("*") if p.is_file()}


@pytest.mark.parametrize(("before", "after", "name"), [
    ("HUB_HOST=127.0.0.1", "HUB_HOST=0.0.0.0", "hub"),
    ("MOCK_ROBOT_ENABLED=false", "MOCK_ROBOT_ENABLED=true", "hub"),
    ("DANCE_REQUIRE_CLEARANCE_2M=true", "DANCE_REQUIRE_CLEARANCE_2M=false", "hub"),
    ("127.0.0.1:8080/api/hub/events/nav-request", "127.0.0.1:8081/api/hub/events/nav-request", "hub"),
    ("127.0.0.1:8765", "127.0.0.1:8082", "hub"),
    ("PUBLIC_WS_URL=wss://", "PUBLIC_WS_URL=ws://", "public"),
    (HOST, "hotel.example.com", "public"),
    ("HUB_CORS_ORIGINS=https://", "HUB_CORS_ORIGINS=https://*.", "public"),
    ("/pms/", "/pms/other", "public"),
    (SECRET, "CHANGE_ME", "credentials"),
    ("JWT_SECRET=" + SECRET + "_64HEX_RANDOM_SECRET", "JWT_SECRET=", "credentials"),
    ("JWT_SECRET=", "JWT_SECRET=${ENVIRONMENT}", "root_env"),
    ("ADMIN_USERNAME=", f"HUB_HOST={SECRET}\nADMIN_USERNAME=", "root_env"),
    ("ADMIN_USERNAME=", f"bad '{SECRET}\nADMIN_USERNAME=", "root_env"),
])
def test_staged_hub_configuration(snapshot, before, after, name, capsys):
    replace(snapshot / ".env", before, after)
    assert run(snapshot, capsys)[name] == "failed"


@pytest.mark.parametrize(("file", "before", "after", "name"), [
    (PMS, "127.0.0.1", "0.0.0.0", "pms"),
    (PMS, "enabled=false", "enabled=true", "pms"),
    ("hotel-pms-server", "-m hotel_b", "-m hotel_b.receiver", "hotel-pms-server"),
    ("hotel-pms-server", "Restart=always", "ExecStartPost=/bin/other\nRestart=always", "hotel-pms-server"),
    ("hotel-hub-c", "${HUB_HOST}", "0.0.0.0", "hotel-hub-c"),
    ("hotel-hub-c", "Wants=", "Wants=hotel-dialogue-d.service ", "hotel-hub-c"),
    ("hotel-hub-c", "Environment=", "Environment=HUB_HOST=0.0.0.0\nEnvironment=", "hotel-hub-c"),
    ("hotel-hub-c", "User=hotel", "User=hotel\nUser=root", "hotel-hub-c"),
    ("hotel-dialogue-d", "Restart=on-failure", "ExecStart=main.py\nRestart=on-failure", "hotel-dialogue-d"),
    ("hotel-dialogue-d", "After=", "After=hotel-hub-c.service ", "hotel-dialogue-d"),
    ("hotel-dialogue-d", "Wants=", "Conflicts=a3u-linksoul.service\nWants=", "hotel-dialogue-d"),
    ("hotel-dialogue-d", "EnvironmentFile=/", "EnvironmentFile=-/", "hotel-dialogue-d"),
    ("hotel-dialogue-d", "/.venv/bin/python", "/bin/python", "hotel-dialogue-d"),
    ("hotel-dialogue-d", "Environment=", "Environment=PYTHONPATH=/external\nEnvironment=", "hotel-dialogue-d"),
    (SITE, "listen 443", "listen 444", "nginx"),
    (SITE, "allow 192.168.71.0/24;", "", "nginx"),
    (SITE, "allow 192.168.71.0/24;", "allow 0.0.0.0/0;", "nginx"),
    (SITE, "deny all;", "allow all;", "nginx"),
    (SITE, "return 403;", "return 200;", "nginx"),
    (SITE, "location ^~", "location", "nginx"),
    (SITE, "proxy_pass http://127.0.0.1:8080;", "proxy_pass http://127.0.0.1:8082;", "nginx"),
    (SITE, "access_log off;", "access_log /tmp/log;", "nginx"),
    (SITE, "Upgrade $http_upgrade", "Upgrade invalid", "nginx"),
    (SITE, "proxy_buffering off;", "proxy_buffering on;", "nginx"),
    (SITE, "proxy_cache off;", "proxy_cache on;", "nginx"),
    (SITE, "privkey.pem", "fullchain.pem", "nginx"),
    (SITE, "Upgrade $http_upgrade;", "Upgrade $http_upgrade; proxy_set_header upgrade bad;", "nginx"),
    (SITE, "ssl_protocols", "include other.conf;\nssl_protocols", "nginx"),
    (SITE, "location / {", "location / { allow all;", "nginx"),
])
def test_rejects_unsafe_site_and_service_files(snapshot, file, before, after, name, capsys):
    if file in pf.UNITS:
        file = f"deploy/systemd/{file}.service"
        shutil.copyfile(snapshot / (file + ".example"), snapshot / file)
    replace(snapshot / file, before, after)
    assert run(snapshot, capsys)[name] == "failed"


def test_d_is_opt_in_attested_and_checks_token_and_local_bindings(snapshot, capsys):
    flags = ("--with-d", "--confirm-d-unique")
    assert run(snapshot, capsys, *flags)["d_env"] == "missing"
    data = pf.env(snapshot / ".env")
    keys = ("AGIBOT_APP_ID", "AGIBOT_APP_KEY", "AGIBOT_APP_SECRET", "AGIBOT_AGENT_CODE",
            "SCOPE_ROUTER_LLM_API_KEY", "GENERAL_CHAT_LLM_API_KEY", "BUSINESS_LLM_API_KEY")
    path = snapshot / pf.D_DIR / ".env"
    config = ("OTA_SCREEN_HOST=127.0.0.1\nOTA_SCREEN_PORT=8765\nOTA_SCREEN_ENABLED=true\n"
              + "".join(f"{key}={SECRET}\n" for key in keys)
              + "".join(f"{key}={data[key]}\n" for key in pf.HOOKS))
    write(path, config)
    assert run(snapshot, capsys, "--with-d")["d_attestation"] == "missing"
    assert run(snapshot, capsys, *flags, expected=0)["d_env"] == "passed"
    for bad in (config.replace(SECRET, "REPLACE_WITH_APP_SECRET"), config.replace(SECRET, "CHANGE_THIS_LLM_API_KEY"),
                config.replace("127.0.0.1", "0.0.0.0"),
                config + f"HUB_INGEST_TOKEN={SECRET}\n", config.replace("/events/", "/other/")):
        write(path, bad)
        assert run(snapshot, capsys, *flags)["d_env"] == "failed"
    with pytest.raises(SystemExit) as exc:
        svc.parse_cli(["preflight", "--confirm-d-unique"])
    assert exc.value.code == 2


def test_lan_custom_tls_port_requires_consistent_redirect_and_explicit_site(snapshot, tmp_path, capsys):
    path = tmp_path / "prepared-site.conf"
    path.write_bytes((snapshot / SITE).read_bytes())
    replace(snapshot / ".env", HOST, HOST + ":8443")
    replace(path, "listen 443", "listen 8443")
    assert run(snapshot, capsys, "--nginx", path)["nginx"] == "failed"
    replace(path, "https://$host$request_uri", "https://$host:8443$request_uri")
    assert run(snapshot, capsys, "--nginx", path, expected=0)["nginx"] == "passed"


def test_linked_evidence_rejected_before_read(snapshot, tmp_path, capsys, monkeypatch):
    path = tmp_path / "linked-site.conf"
    # Avoid requiring Windows developer mode to create real symbolic links.
    original = Path.lstat

    def lstat(self):
        if self == path:
            from types import SimpleNamespace
            import stat
            return SimpleNamespace(st_mode=stat.S_IFLNK)
        return original(self)

    monkeypatch.setattr(Path, "lstat", lstat)
    assert run(snapshot, capsys, "--nginx", path)["nginx"] == "failed"


def test_optional_public_certificate_san_and_dates(snapshot, tmp_path, capsys):
    pytest.importorskip("cryptography", minversion="42")
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ed25519

    key = ed25519.Ed25519PrivateKey.generate()
    cert = tmp_path / "leaf.pem"
    now = datetime.now(timezone.utc)
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, HOST)])

    def issue(san, start=-2, end=2):
        builder = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                   .serial_number(1).not_valid_before(now + timedelta(days=start))
                   .not_valid_after(now + timedelta(days=end)))
        if san:
            builder = builder.add_extension(x509.SubjectAlternativeName([san]), critical=False)
        cert.write_bytes(builder.sign(key, algorithm=None).public_bytes(serialization.Encoding.PEM))

    assert run(snapshot, capsys, "--cert", cert)["certificate"] == "missing"
    for san in (x509.DNSName(HOST), x509.DNSName("*.test.invalid")):
        issue(san)
        assert run(snapshot, capsys, "--cert", cert, expected=0)["certificate"] == "passed"
    for san, start, end in ((None, -2, 2), (x509.DNSName("other.test.invalid"), -2, 2),
                            (x509.DNSName(HOST), -2, -1), (x509.DNSName(HOST), 1, 2)):
        issue(san, start, end)
        assert run(snapshot, capsys, "--cert", cert)["certificate"] == "failed"
    ip = "192.168.71.10"
    replace(snapshot / ".env", HOST, ip)
    replace(snapshot / ".env", "DEPLOY_MODE=cloud_nginx", "DEPLOY_MODE=lan_fallback")
    replace(snapshot / SITE, HOST, ip)
    issue(x509.DNSName(ip))
    assert run(snapshot, capsys, "--cert", cert)["certificate"] == "failed"
    issue(x509.IPAddress(ipaddress.ip_address(ip)))
    assert run(snapshot, capsys, "--cert", cert, expected=0)["certificate"] == "passed"
