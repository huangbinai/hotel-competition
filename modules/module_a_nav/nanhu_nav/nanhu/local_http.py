"""Shared loopback and strict JSON boundaries for both local consoles."""

import re
from io import BytesIO

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from . import mapcheck


def local_origin(headers, *, navigation=False) -> bool:
    host = headers.get("host", "")
    site = headers.get("sec-fetch-site")
    return bool(headers.getlist("host") == [host]
                and re.fullmatch(r"(?:127\.0\.0\.1|localhost)(?::[0-9]{1,5})?", host)
                and headers.getlist("origin") in ([], [f"http://{host}"])
                and (site in (None, "none", "same-origin") or navigation and site == "same-site"))


def protect(app, *, live_updates=False):
    @app.middleware("http")
    async def local_only(request: Request, call_next):
        navigation = (request.method == "GET" and request.url.path == "/"
                      and request.headers.get("sec-fetch-mode") == "navigate")
        if not local_origin(request.headers, navigation=navigation):
            return JSONResponse({"detail": "仅允许本机同源访问。"}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        policy = "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
        if live_updates:
            policy += f"; connect-src 'self' ws://{request.headers['host']}; style-src 'self' 'unsafe-inline'"
        response.headers["Content-Security-Policy"] = policy
        return response


async def body(request: Request, *fields: str, limit: int = 16384) -> dict:
    media = request.headers.getlist("content-type")
    if len(media) != 1 or media[0].partition(";")[0].strip().lower() != "application/json":
        raise HTTPException(415, "请求须使用 application/json。")
    length = request.headers.get("content-length", "0")
    if not re.fullmatch(r"[0-9]{1,9}", length) or int(length) > limit:
        raise HTTPException(413, "请求体大小无效或超过限制。")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > limit:
            raise HTTPException(413, "请求体超过限制。")
        raw.extend(chunk)
    try:
        data = mapcheck._read(BytesIO(raw))
    except (ValueError, RecursionError):
        raise HTTPException(400, "JSON 无效，请检查编码、重复键、数字和嵌套层数。") from None
    if not isinstance(data, dict) or fields and data.keys() != set(fields):
        raise HTTPException(422, "请求必须是字段完整且无多余字段的 JSON 对象。")
    return data
