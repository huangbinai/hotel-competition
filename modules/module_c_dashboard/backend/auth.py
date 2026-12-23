"""Manager authentication and HS256 JWT helpers for Module C."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any
from urllib.parse import urlsplit

from fastapi import HTTPException, Request

from hub.config import HubConfig


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(encoded: str) -> bytes:
    padding = "=" * (-len(encoded) % 4)
    return base64.urlsafe_b64decode(encoded + padding)


def verify_manager_credentials(username: str, password: str, config: HubConfig) -> bool:
    """Verify manager username/password in constant time against HubConfig."""
    user_ok = hmac.compare_digest(username.encode("utf-8"), config.admin_username.encode("utf-8"))
    pass_ok = hmac.compare_digest(password.encode("utf-8"), config.admin_password.encode("utf-8"))
    return user_ok and pass_ok


def create_access_token(username: str, config: HubConfig) -> tuple[str, int]:
    """Issue a signed HS256 JWT and return (token, expires_in_seconds)."""
    expires_in = max(60, int(config.jwt_expire_minutes) * 60)
    now_ts = int(time.time())
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {
        "sub": username,
        "role": "manager",
        "iat": now_ts,
        "exp": now_ts + expires_in,
    }
    signing_input = (
        f"{_b64url_encode(json.dumps(header, separators=(',', ':')).encode('utf-8'))}."
        f"{_b64url_encode(json.dumps(payload, separators=(',', ':')).encode('utf-8'))}"
    )
    signature = hmac.new(
        config.jwt_secret.encode("utf-8"),
        signing_input.encode("ascii"),
        hashlib.sha256,
    ).digest()
    return f"{signing_input}.{_b64url_encode(signature)}", expires_in


def decode_access_token(token: str, config: HubConfig) -> dict[str, Any]:
    """Verify HS256 JWT signature and expiration."""
    parts = token.strip().split(".")
    if len(parts) != 3:
        raise ValueError("Invalid token format")
    header_b64, payload_b64, sig_b64 = parts
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    expected_sig = hmac.new(
        config.jwt_secret.encode("utf-8"),
        signing_input,
        hashlib.sha256,
    ).digest()
    actual_sig = _b64url_decode(sig_b64)
    if not hmac.compare_digest(actual_sig, expected_sig):
        raise ValueError("Invalid token signature")

    payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
    if not isinstance(payload, dict) or not payload.get("sub"):
        raise ValueError("Invalid token payload")
    exp = int(payload.get("exp", 0))
    if exp <= int(time.time()):
        raise ValueError("Token expired")
    return payload


def shared_hotel(config: HubConfig) -> bool:
    return urlsplit(config.public_base_url).path.rstrip("/") == "/hotel"


def manager_claims(token: str, config: HubConfig) -> dict[str, Any]:
    claims = decode_access_token(token, config)
    if claims.get("role") != "manager" or claims["sub"] != config.admin_username:
        raise ValueError("Invalid manager identity")
    return claims


def extract_bearer_token(request: Request) -> str | None:
    auth_header = request.headers.get("authorization")
    if auth_header:
        parts = auth_header.strip().split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            return parts[1].strip()
    if shared_hotel(request.app.state.config):
        return None
    query_token = request.query_params.get("token")
    if query_token:
        return query_token.strip()
    return None


async def require_manager(request: Request) -> str:
    """FastAPI dependency protecting manager write endpoints."""
    token = extract_bearer_token(request)
    if not token:
        raise HTTPException(status_code=401, detail="missing_auth_token")
    config: HubConfig = request.app.state.config
    try:
        claims = manager_claims(token, config)
    except Exception:
        raise HTTPException(status_code=401, detail="invalid_or_expired_token") from None
    return str(claims["sub"])


async def require_shared_manager(request: Request) -> None:
    if shared_hotel(request.app.state.config):
        await require_manager(request)


async def require_hub_ingest_token(request: Request) -> None:
    """Protect /api/hub/events/* with shared HUB_INGEST_TOKEN when configured."""
    config: HubConfig = request.app.state.config
    expected = config.hub_ingest_token.strip()
    if not expected:
        return
    provided = (request.headers.get("x-hub-token") or "").strip()
    if not provided:
        auth_header = request.headers.get("authorization") or ""
        parts = auth_header.strip().split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            provided = parts[1].strip()
    if not provided or not hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8")):
        raise HTTPException(status_code=401, detail="invalid_hub_ingest_token")
