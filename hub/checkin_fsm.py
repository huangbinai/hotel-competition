"""Challenge 2: Self Check-in FSM orchestrator driving Module A, D, and /screen."""

from __future__ import annotations

import json
import logging
from functools import lru_cache
from typing import Any
from uuid import uuid4

from fastapi import WebSocketDisconnect

from .a_ws_gateway import RobotOfflineError, RobotWSGateway
from .config import CONTRACTS_DIR, HubConfig, now_iso
from .d_dialogue_client import DDialogueClient
from .db import HubDatabase
from .event_bus import EventBus, make_event
from .mutex_lock import RobotMutexLock, TaskPriority

logger = logging.getLogger(__name__)

VALID_LANGS = frozenset({"zh", "en", "ja", "ko"})
VALID_ASSIST_REASONS = frozenset(
    {
        "checkin_retry_exceeded",
        "card_empty",
        "foreign_passport_assist",
        "elevator_failed",
        "robot_fault",
        "policy_block",
    }
)


class CheckinFsmError(ValueError):
    """Raised on invalid state transitions or unsupported parameters."""


class CheckinConflictError(RuntimeError):
    """Raised when the robot mutex lock prevents starting check-in guidance."""


@lru_cache(maxsize=1)
def load_checkin_fsm_spec() -> dict[str, Any]:
    """Load Challenge 2 state definitions from contracts/checkin_fsm.schema.json."""
    path = CONTRACTS_DIR / "checkin_fsm.schema.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    states = data.get("states")
    if not isinstance(states, dict) or not states:
        raise ValueError("Invalid contracts/checkin_fsm.schema.json")
    return states


class CheckinFsmManager:
    """Hub-hosted state machine coordinating A gestures, D speech, alerts, and OTA."""

    def __init__(
        self,
        config: HubConfig,
        db: HubDatabase,
        event_bus: EventBus,
        mutex_lock: RobotMutexLock,
        robot_gateway: RobotWSGateway,
        dialogue_client: DDialogueClient | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self.event_bus = event_bus
        self.mutex_lock = mutex_lock
        self.robot_gateway = robot_gateway
        self.dialogue_client = dialogue_client
        self.states_spec = load_checkin_fsm_spec()

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        return self.db.get_checkin_session(session_id)

    def list_sessions(self, limit: int = 50) -> list[dict[str, Any]]:
        return self.db.list_checkin_sessions(limit=limit)

    async def start_session(
        self,
        *,
        session_id: str | None = None,
        task_id: str | None = None,
        lang: str = "zh",
        guest_salutation: str | None = None,
        detail: str | None = None,
    ) -> dict[str, Any]:
        """Start a Challenge 2 self-check-in session at ARRIVED under P3 atomic lock."""
        sid = str(session_id or f"chk_{uuid4().hex[:10]}")
        tid = str(task_id or f"task_{sid}")
        norm_lang = lang if lang in VALID_LANGS else "zh"

        acq = await self.mutex_lock.acquire(
            tid,
            TaskPriority.CHECKIN_OR_ELEVATOR,
            "hub",
            "checkin_fsm",
            atomic=True,
            metadata={"session_id": sid},
        )
        if not acq.acquired:
            raise CheckinConflictError(f"Cannot start check-in session: {acq.reason}")

        session = self.db.upsert_checkin_session(
            {
                "session_id": sid,
                "task_id": tid,
                "lang": norm_lang,
                "current_state": "ARRIVED",
                "retry_count": 0,
                "guest_salutation": guest_salutation,
                "escalated": False,
                "ota_triggered": False,
                "detail": detail or self.states_spec["ARRIVED"]["description"],
            }
        )
        await self._drive_state_side_effects(session, status="started")
        return session

    async def transition(
        self,
        session_id: str,
        target_state: str,
        *,
        detail: str | None = None,
        reason: str | None = None,
        lang: str | None = None,
    ) -> dict[str, Any]:
        """Advance an active check-in session according to contracts/checkin_fsm.schema.json."""
        session = self.db.get_checkin_session(session_id)
        if session is None:
            raise KeyError(f"Unknown check-in session: {session_id}")
        if target_state not in self.states_spec:
            raise CheckinFsmError(f"Unknown check-in state: {target_state!r}")

        current_state = session["current_state"]
        allowed_next = self.states_spec[current_state].get("next_states", [])
        if target_state not in allowed_next:
            raise CheckinFsmError(
                f"Invalid transition {current_state} -> {target_state}; allowed={allowed_next}"
            )

        norm_lang = lang if lang in VALID_LANGS else session["lang"]
        retry_count = int(session["retry_count"])
        escalated = bool(session["escalated"])
        ota_triggered = bool(session["ota_triggered"])
        task_id = session.get("task_id")

        if target_state == "ERR_RETRY":
            retry_count += 1
            session = self.db.upsert_checkin_session(
                {
                    **session,
                    "lang": norm_lang,
                    "current_state": "ERR_RETRY",
                    "retry_count": retry_count,
                    "detail": detail or self.states_spec["ERR_RETRY"]["description"],
                }
            )
            await self._drive_state_side_effects(session, status="in_progress")

            max_retry = max(1, int(self.config.checkin_max_retry))
            if retry_count >= max_retry:
                return await self._escalate_session(
                    session,
                    reason=reason or "checkin_retry_exceeded",
                    detail=detail or f"自助入住连续失败 {retry_count} 次，已自动升级前台人工协助",
                )
            return session

        if target_state == "ERR_CARD_EMPTY":
            session = self.db.upsert_checkin_session(
                {
                    **session,
                    "lang": norm_lang,
                    "current_state": "ERR_CARD_EMPTY",
                    "detail": detail or self.states_spec["ERR_CARD_EMPTY"]["description"],
                }
            )
            await self._drive_state_side_effects(session, status="failed")
            return await self._escalate_session(
                session,
                reason=reason or "card_empty",
                detail=detail or "自助房卡机缺卡异常，请前台工作人员立即前往处理",
            )

        if target_state == "ERR_ESCALATE_HUMAN":
            return await self._escalate_session(
                session,
                reason=reason or "foreign_passport_assist",
                detail=detail or "需要前台人工核验或协助办理",
                lang=norm_lang,
            )

        if target_state == "DONE":
            ota_triggered = True
            session = self.db.upsert_checkin_session(
                {
                    **session,
                    "lang": norm_lang,
                    "current_state": "DONE",
                    "ota_triggered": True,
                    "detail": detail or self.states_spec["DONE"]["description"],
                }
            )
            await self._drive_state_side_effects(session, status="succeeded")
            if self.dialogue_client is not None:
                await self.dialogue_client.notify_service_completed(
                    "checkin_done",
                    lang=norm_lang,
                    session_id=session_id,
                )
            await self.event_bus.publish(
                make_event(
                    "ui_screen_action",
                    "hub",
                    {
                        "action": "SHOW_OTA_QR",
                        "lang": norm_lang,
                        "duration_sec": self.config.ota_display_duration_sec,
                        "title": "欢迎留下五星好评",
                        "subtitle": "凭截图至前台领取专属小礼遇",
                        "countdown_sec": None,
                        "trigger_source": "checkin_done",
                    },
                    session_id=session_id,
                    task_id=task_id,
                    status="in_progress",
                )
            )
            if task_id:
                await self.mutex_lock.release(str(task_id), reason="checkin_done")
            return session

        session = self.db.upsert_checkin_session(
            {
                **session,
                "lang": norm_lang,
                "current_state": target_state,
                "retry_count": retry_count,
                "escalated": escalated,
                "ota_triggered": ota_triggered,
                "detail": detail or self.states_spec[target_state]["description"],
            }
        )
        await self._drive_state_side_effects(session, status="in_progress")
        return session

    async def _escalate_session(
        self,
        session: dict[str, Any],
        *,
        reason: str,
        detail: str,
        lang: str | None = None,
    ) -> dict[str, Any]:
        sid = session["session_id"]
        norm_lang = lang if lang in VALID_LANGS else session["lang"]
        alert_reason = reason if reason in VALID_ASSIST_REASONS else "checkin_retry_exceeded"
        alert_id = f"alt_{uuid4().hex[:12]}"

        updated = self.db.upsert_checkin_session(
            {
                **session,
                "lang": norm_lang,
                "current_state": "ERR_ESCALATE_HUMAN",
                "escalated": True,
                "detail": detail,
            }
        )
        await self._drive_state_side_effects(updated, status="escalated")

        self.db.insert_alert(
            {
                "alert_id": alert_id,
                "source_module": "hub",
                "category": "front_desk_assist",
                "code": alert_reason,
                "severity": "urgent",
                "location_poi": "self_checkin",
                "message": detail,
                "created_at": now_iso(),
            }
        )
        await self.event_bus.publish(
            make_event(
                "front_desk_assist",
                "hub",
                {
                    "alert_id": alert_id,
                    "reason": alert_reason,
                    "severity": "urgent",
                    "location_poi": "self_checkin",
                    "message": detail,
                    "acknowledged": False,
                },
                session_id=sid,
                task_id=updated.get("task_id"),
                status="escalated",
            )
        )
        if updated.get("task_id"):
            await self.mutex_lock.release(str(updated["task_id"]), reason=alert_reason)
        return updated

    async def _drive_state_side_effects(
        self,
        session: dict[str, Any],
        *,
        status: str,
    ) -> None:
        state = session["current_state"]
        spec = self.states_spec[state]
        sid = session["session_id"]
        lang = session["lang"]
        retry_count = int(session["retry_count"])

        if self.robot_gateway.is_online:
            try:
                receipt = await self.robot_gateway.send_checkin_gesture(
                    sid,
                    state,
                    str(spec["a_gesture"]),
                    result_timeout_sec=5.0,
                )
                if receipt.get("accepted") is not True or receipt.get("status") != "COMPLETED":
                    status = "failed"
                    logger.warning("Check-in gesture %s not completed: %s", state,
                                   receipt.get("reject_reason") or receipt.get("status"))
            except (RobotOfflineError, WebSocketDisconnect, OSError, ValueError) as exc:
                # A lost gesture must not prevent D or the front desk from helping.
                status = "failed"
                logger.warning("Check-in gesture %s not confirmed: %s", state, type(exc).__name__)

        if self.dialogue_client is not None:
            await self.dialogue_client.trigger_checkin_fsm(
                sid,
                state,
                retry_count=retry_count,
                lang=lang,
                detail=session.get("detail"),
            )

        await self.event_bus.publish(
            make_event(
                "checkin_fsm_event",
                "hub",
                {
                    "state": state,
                    "retry_count": retry_count,
                    "lang": lang,
                    "detail": session.get("detail"),
                },
                session_id=sid,
                task_id=session.get("task_id"),
                status=status,
            )
        )
