"""Offline shared-site regression. Never start a B receiver or use a persistent DB."""

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
import re

import httpx
import pytest

from deploy.scripts.offline_pms import create_offline_pms
from hub.config import HubConfig
from modules.module_c_dashboard.backend.main import create_app


ORIGIN = "https://hotel.example.test"


class HotelMount:
    """Model the shared proxy's one prefix removal, including the ASGI raw path."""

    def __init__(self, app, mount):
        self.app = app
        self.mount = mount

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            assert scope["path"].startswith(self.mount + "/")
            scope = {**scope, "path": scope["path"][len(self.mount):],
                     "raw_path": scope["raw_path"][len(self.mount):]}
        await self.app(scope, receive, send)


@asynccontextmanager
async def hosted(tmp_path, transport, mount="/hotel", public_path=None):
    cfg = HubConfig(
        hub_db_path=tmp_path / "hub.sqlite3", public_base_url=ORIGIN + mount,
        pms_public_view_url=ORIGIN + (public_path or mount + "/pms/"), hub_cors_origins=[ORIGIN],
    )
    async with httpx.AsyncClient(transport=transport, base_url=cfg.pms_base_url) as b:
        app = create_app(cfg, pms_http_client=b, start_background_tasks=False,
                         frontend_dist_dir=tmp_path / "no-ui")
        routed = httpx.ASGITransport(app=HotelMount(app, mount))
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=routed, base_url=ORIGIN) as first,
            httpx.AsyncClient(transport=routed, base_url=ORIGIN) as second,
        ):
            yield app, first, second, b


@pytest.mark.asyncio
@pytest.mark.parametrize("mount", ["", "/hotel"])
async def test_frontdesk_login_is_per_browser_and_never_shared_with_hub(tmp_path, monkeypatch, mount):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "modules/module_b_pms/src"))
    b = create_offline_pms(tmp_path / "hotel.sqlite3")
    prefix = mount + "/pms"
    async with b.router.lifespan_context(b), hosted(
        tmp_path, httpx.ASGITransport(app=b), mount
    ) as (app, first, other, pooled):
        landing = await first.get(prefix + "?embed=1&r=2")
        assert landing.status_code == 307 and landing.headers["location"] == prefix + "/?embed=1&r=2"
        page = (await first.get(landing.headers["location"])).raise_for_status().text
        paths = re.findall(r'(?:href|src)="([^"]+/static/[^"]+)"', page)
        assert len(paths) == 9 and all(path.startswith(prefix + "/static/") for path in paths)
        for path in paths + [prefix + "/static/i18n/zh.json"]:
            assert (await first.get(path)).status_code == 200
        assert f'var prefix = "{prefix}"' in page and 'ev.source !== window.parent' in page
        assert '}, "*")' not in page and "text: text" not in page
        login = prefix + "/api/staff/login"
        session = prefix + "/api/staff/session"
        logout = prefix + "/api/staff/logout"
        password = (tmp_path / "frontdesk-password.txt").read_text("utf-8").strip()
        result = await first.post(login, json={"password": password}, headers={"Origin": ORIGIN})
        assert result.status_code == 200
        cookie = result.headers["set-cookie"]
        for attr in ("HttpOnly", "Secure", "SameSite=Strict", "Path=" + prefix + "/api"):
            assert attr in cookie
        assert not pooled.cookies
        assert (await first.get(session)).json()["authenticated"] is True
        assert (await other.get(session)).json()["authenticated"] is False
        assert (await other.get(prefix + "/api/staff/activities")).status_code == 401
        assert (await other.post(login, json={"password": password})).status_code == 200
        assert not pooled.cookies
        results = await asyncio.gather(first.post(logout), other.get(session),
                                       app.state.pms_bridge.sync_summary_once())
        assert results[0].json()["authenticated"] is False
        assert "Max-Age=0" in results[0].headers["set-cookie"]
        assert "Path=" + prefix + "/api" in results[0].headers["set-cookie"]
        assert results[1].json()["authenticated"] and results[2]["online"]
        assert not first.cookies and not pooled.cookies
        assert not (await first.get(session)).json()["authenticated"]
        assert (await other.get(session)).json()["authenticated"]


@pytest.mark.asyncio
async def test_only_frontdesk_session_and_upstream_origin_reach_b(tmp_path):
    requests = []

    def record(request):
        requests.append(request)
        return httpx.Response(200, json={}, headers={"Set-Cookie": "unrelated=x; Path=/api"})

    async with hosted(tmp_path, httpx.MockTransport(record)) as (_, client, _, _):
        assert [r.url.path for r in requests] == ["/api/tasks"]
        requests.clear()
        path = "/hotel/pms/api/staff/session"
        for headers in ({"Origin": "https://another.example.test"}, {"Origin": "null"},
                        {"Sec-Fetch-Site": "cross-site"}):
            assert (await client.post(path, headers=headers)).status_code == 403
        for endpoint in ("claim", "example/ack"):
            assert (await client.post("/hotel/pms/api/tasks/" + endpoint)).status_code == 403
        assert requests == []
        result = await client.get(path + "?lang=zh&tag=a%2Fb", headers={
            "Origin": ORIGIN, "Cookie": "other_app=unrelated; hotel_b_staff=sample",
            "Authorization": "Bearer mock", "X-Forwarded-Prefix": "/wrong",
        })
        assert "set-cookie" not in result.headers
        assert len(requests) == 1
        sent = requests[0]
        assert sent.url.raw_path == b"/api/staff/session?lang=zh&tag=a%2Fb"
        assert sent.headers["cookie"] == "hotel_b_staff=sample"
        assert sent.headers["origin"] == "http://127.0.0.1:8082"
        assert not {"authorization", "x-forwarded-prefix"}.intersection(sent.headers)


@pytest.mark.asyncio
async def test_unknown_public_prefix_stops_before_contacting_b(tmp_path):
    async with hosted(tmp_path, httpx.MockTransport(lambda r: httpx.Response(200, json=[]) if r.url.path == "/api/tasks" else pytest.fail("unexpected request")),
                      public_path="/wrong/pms/") as (_, client, _, _):
        for path in ("/hotel/pms", "/hotel/pms/", "/hotel/pms/api/staff/session"):
            assert (await client.get(path)).status_code == 503
