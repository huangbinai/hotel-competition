"""Ephemeral, authenticated viewer. Deliberately independent of the business app."""

import asyncio
import json
import secrets

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

from hub.observation import Observation


def render_page(assets, *, token=None, history=None):
    if (token is None) == (history is None):
        raise ValueError("select one data source")
    if history is not None and history["phase"] not in ("ended", "failed"):
        raise ValueError("cannot export live data")
    js, css = assets
    initial = json.dumps({"token": token, "history": history}, allow_nan=False).replace("<", "\\u003c")
    policy = ("default-src 'none'; img-src data:; font-src data:; style-src 'unsafe-inline'; "
              "script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; connect-src "
              + ("'self'" if token else "'none'"))
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="{policy}">
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="icon" href="data:,"><title>A3U 真机只读观测 · 南湖雷迪森</title>
<style>{css}</style></head><body><div id="app"></div>
<script type="application/json" id="initial">{initial}</script><script>{js}</script></body></html>"""


def create_viewer(window: Observation, port: int, assets, ticket: str):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)
    app.state.delivered = asyncio.Event()
    host = f"127.0.0.1:{port}"
    token = secrets.token_urlsafe(32)
    headers = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
               "X-Frame-Options": "DENY", "X-Content-Type-Options": "nosniff"}

    def local(request):
        return (request.client and request.client.host == "127.0.0.1"
                and request.headers.get("host") == host and not request.url.query)

    @app.post("/view")
    async def view(request: Request):
        # Only exchange a one-use launcher ticket for the in-memory viewer token.
        # There is no path from a browser request to the SSH process.
        nonlocal ticket
        if not local(request) or not ticket or request.headers.get("content-length") != str(7 + len(ticket)):
            raise HTTPException(403)
        body = await request.body()
        if not ticket or not secrets.compare_digest(body, b"ticket=" + ticket.encode()):
            raise HTTPException(403)
        ticket = None
        return HTMLResponse(render_page(assets, token=token), headers=headers)

    @app.get("/api/observation")
    async def read(request: Request):
        auth = request.headers.get("authorization", "").encode()
        if not local(request) or not secrets.compare_digest(auth, f"Bearer {token}".encode()):
            raise HTTPException(403)
        snapshot = window.snapshot()
        if snapshot["phase"] in ("ended", "failed"):
            app.state.delivered.set()
        return JSONResponse(snapshot, headers=headers)

    return app
