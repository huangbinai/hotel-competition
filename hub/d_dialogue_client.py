"""Async HTTP client from Hub to Module D control and speech hooks."""

from __future__ import annotations

import logging
from typing import Any

import httpx

from .config import HubConfig

logger = logging.getLogger(__name__)


class DDialogueClient:
    """Non-blocking Hub-side client calling Module D's HTTP control hooks."""

    def __init__(
        self,
        config: HubConfig,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.config = config
        self._external_client = http_client is not None
        self._client = http_client or httpx.AsyncClient(
            base_url=config.dialogue_base_url,
            timeout=httpx.Timeout(2.5),
        )
        self.online: bool = False
        self.last_error: str | None = None

    async def close(self) -> None:
        if not self._external_client:
            await self._client.aclose()

    async def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        try:
            resp = await self._client.post(path, json=body)
            if 200 <= resp.status_code < 300:
                self.online = True
                self.last_error = None
                return resp.json()
            self.last_error = f"http_{resp.status_code}"
            logger.warning("Module D hook %s returned HTTP %s", path, resp.status_code)
            return {"ok": False, "status_code": resp.status_code, "error": self.last_error}
        except (httpx.HTTPError, ValueError) as exc:
            self.online = False
            self.last_error = str(exc)
            logger.debug("Module D hook %s unavailable: %s", path, exc)
            return {"ok": False, "error": self.last_error}

    async def set_proactive_mute(
        self,
        muted: bool,
        *,
        reason: str = "",
        program_id: str | None = None,
    ) -> dict[str, Any]:
        """Pause or resume proactive greeting on Module D during P2 performances."""
        return await self._post(
            "/api/control/proactive-mute",
            {
                "muted": bool(muted),
                "reason": reason,
                "program_id": program_id,
            },
        )

    async def trigger_checkin_fsm(
        self,
        session_id: str,
        state: str,
        *,
        retry_count: int = 0,
        lang: str = "zh",
        detail: str | None = None,
    ) -> dict[str, Any]:
        """Trigger Challenge 2 step-by-step speech / soothing prompt on Module D."""
        return await self._post(
            "/api/event/checkin_fsm",
            {
                "session_id": session_id,
                "state": state,
                "retry_count": retry_count,
                "lang": lang,
                "detail": detail,
            },
        )

    async def notify_service_completed(
        self,
        event: str,
        *,
        lang: str = "zh",
        session_id: str = "external",
        duration_sec: int | None = None,
        spoken_text: str = "",
    ) -> dict[str, Any]:
        """Notify Module D of service completion (checkin_done / nav_arrived) for OTA."""
        payload: dict[str, Any] = {
            "event": event,
            "lang": lang,
            "session_id": session_id,
            "spoken_text": spoken_text,
        }
        if duration_sec is not None:
            payload["duration_sec"] = int(duration_sec)
        return await self._post("/api/event/service_completed", payload)
