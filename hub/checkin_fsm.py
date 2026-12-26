"""Challenge 2. Versioned guidance only. Identity, payment and keys stay with staff/kiosk."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import sqlite3
import time
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

from fastapi import WebSocketDisconnect

from .a_ws_gateway import RobotWSGateway
from .config import HubConfig, checkin_contract, now_iso, now_shanghai
from .d_dialogue_client import DDialogueClient
from .db import HubDatabase, StaleWrite
from .event_bus import EventBus, make_event
from .mutex_lock import LockLease, RobotMutexLock, TaskPriority

logger = logging.getLogger(__name__)
VALID_LANGS = ("zh", "en", "ja", "ko")
CHECKIN_GESTURE_TIMEOUT_SEC = 25.0
SPEC = checkin_contract()
Session = dict[str, Any]


class CheckinFsmError(ValueError):
    """Invalid input. Never include a submitted value in errors."""


class CheckinConflictError(RuntimeError):
    def __init__(self, code: str, session: Session | None = None):
        super().__init__(code)
        self.session = session


def load_checkin_fsm_spec() -> dict[str, Any]:
    return SPEC["states"]


def _key(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,80}", value):
        raise CheckinFsmError("invalid_request_id")
    return hashlib.sha256(value.encode("ascii")).hexdigest()


def _validate(version: int, reason: str | None, lang: str | None = None) -> None:
    if (type(version) is not int or version < 1 or lang is not None and lang not in VALID_LANGS
            or reason is not None and reason not in SPEC["reason_codes"]):
        raise CheckinFsmError("invalid_operation")


class CheckinFsmManager:
    def __init__(self, config: HubConfig, db: HubDatabase, event_bus: EventBus,
                 mutex_lock: RobotMutexLock, robot_gateway: RobotWSGateway,
                 dialogue_client: DDialogueClient | None = None) -> None:
        self.config, self.db, self.event_bus = config, db, event_bus
        self.mutex_lock, self.robot_gateway = mutex_lock, robot_gateway
        self.dialogue_client = dialogue_client
        self.states_spec = load_checkin_fsm_spec()
        self._clocks: dict[str, tuple[float, float]] = {}
        self._inflight: dict[tuple[str, str], asyncio.Event] = {}
        self._pending_assists: dict[tuple[str, int], tuple[str, Session]] = {}

    def get_session(self, session_id: str) -> Session | None:
        return self.db.get_checkin_session(session_id)

    def list_sessions(self, limit: int = 50) -> list[Session]:
        return self.db.list_checkin_sessions(limit=limit)

    def _operation(self, sid: str, key: str):
        with self.db.transaction() as conn:
            return conn.execute("SELECT * FROM checkin_operations WHERE session_id=? AND request_id=?",
                                (sid, key)).fetchone()

    async def _replay(self, sid: str, key: str, semantics: tuple) -> Session | None:
        op = self._operation(sid, key)
        if not op:
            return None
        if tuple(op[k] for k in ("op_kind", "from_version", "target_state", "reason_code",
                                 "proof_source", "request_lang")) != semantics:
            raise CheckinConflictError("request_conflict", self.get_session(sid))
        done = self._inflight.get((sid, key))
        if done and not op["result_json"]:
            await done.wait()
            op = self._operation(sid, key)
        if not op["result_json"]:
            raise CheckinConflictError("operation_pending", self.get_session(sid))
        return json.loads(op["result_json"])

    def _reserve(self, conn, sid: str, key: str, semantics: tuple) -> None:
        if semantics[0] == "transition" and conn.execute(
                "SELECT 1 FROM checkin_operations WHERE session_id=? AND result_version IS NULL", (sid,)).fetchone():
            raise CheckinConflictError("operation_pending", self.get_session(sid))
        conn.execute("""INSERT INTO checkin_operations(session_id,request_id,op_kind,from_version,
            target_state,reason_code,proof_source,request_lang,created_at) VALUES(?,?,?,?,?,?,?,?,?)""",
            (sid, key, *semantics, now_iso()))

    def _active(self, sid: str, version: int) -> Session:
        session = self.get_session(sid)
        if not session:
            raise KeyError("unknown_session")
        if session["lifecycle"] != "active" or session["version"] != version:
            raise CheckinConflictError("stale_session", session)
        return session

    def _expired(self, session: Session) -> bool:
        try:
            if now_shanghai() >= datetime.fromisoformat(session["deadline_at"]):
                return True
        except (TypeError, ValueError):
            return True
        clock = self._clocks.get(session["session_id"])
        return not clock or time.monotonic() >= min(clock)

    def _refresh(self, session: Session) -> None:
        sid = session["session_id"]
        now, mono = now_shanghai(), time.monotonic()
        hard, _ = self._clocks.get(sid, (mono + self.config.checkin_session_max_duration_sec, mono))
        idle = mono + self.config.checkin_session_idle_timeout_sec
        self._clocks[sid] = hard, idle
        session["deadline_at"] = (now + timedelta(seconds=min(hard, idle) - mono)).isoformat()

    async def _guard(self, session: Session) -> None:
        current = self._active(session["session_id"], session["version"])
        if self._expired(current):
            await self._close(current, "expired", "timeout")
        elif (not self.mutex_lock.owns_lease(current["task_id"], current["lease_generation"])
              or not self.robot_gateway.business_ready(current["task_id"])):
            await self._close(current, "suspended", "interrupted",
                              gesture="skipped_protected" if self.robot_gateway.is_online else "degraded_offline")
        else:
            return
        raise CheckinConflictError("guidance_interrupted", self.get_session(current["session_id"]))

    async def start_session(self, *, start_request_id: str, lang: str, arrival_source: str,
                            guest_salutation: str | None = None, pms_task_id: str | None = None) -> Session:
        key = _key(start_request_id)
        if (lang not in VALID_LANGS or arrival_source not in SPEC["arrival_sources"]
                or arrival_source == "simulated_arrival" and self.config.pms_inventory_source != "sandbox"):
            raise CheckinFsmError("invalid_start")
        salutation = guest_salutation if guest_salutation in ("客人", "贵宾") else None
        semantics = ("start", 0, "ARRIVED", None, None, lang)
        with self.db.transaction() as conn:
            old = conn.execute("SELECT session_id FROM checkin_sessions WHERE start_request_id=?", (key,)).fetchone()
            busy = conn.execute("SELECT session_id FROM checkin_sessions WHERE lifecycle='active'").fetchone()
        if old:
            prior = self.get_session(old[0])
            if (prior["arrival_source"], prior["pms_task_id"], prior["guest_salutation"]) != (
                    arrival_source, pms_task_id, salutation):
                raise CheckinConflictError("start_conflict", prior)
            return await self._replay(old[0], key, semantics)
        if busy:
            raise CheckinConflictError("guidance_busy", self.get_session(busy[0]))
        if pms_task_id is not None or arrival_source == "reception_arrived":
            run = self.db.get_reception_run(pms_task_id) if pms_task_id else None
            if (not run or run["phase"] != "completed" or run["destination"] != "self_checkin"
                    or run["ack_state"] != "confirmed" or run["nav_status"] != "confirmed"
                    or arrival_source != "reception_arrived"):
                raise CheckinFsmError("invalid_arrival_reference")
            with self.db.transaction() as conn:
                linked = conn.execute("SELECT session_id FROM checkin_sessions WHERE pms_task_id=?", (pms_task_id,)).fetchone()
            if linked:
                raise CheckinConflictError("arrival_already_used", self.get_session(linked[0]))
        if not self.robot_gateway.business_ready() or not self.mutex_lock.is_idle:
            raise CheckinConflictError("robot_protected_or_busy")
        sid = f"chk_{uuid4().hex}"
        tid = f"task_{sid}"
        result = await self.mutex_lock.acquire(tid, TaskPriority.CHECKIN_OR_ELEVATOR, "hub", "checkin_fsm",
                                               atomic=True, metadata={"session_id": sid})
        if not result.acquired:
            raise CheckinConflictError("robot_busy")
        generation = result.lease.generation
        session = dict(session_id=sid, task_id=tid, current_state="ARRIVED", lang=lang,
                       start_request_id=key, guest_salutation=salutation, arrival_source=arrival_source,
                       pms_task_id=pms_task_id, lease_generation=generation)
        self._refresh(session)
        try:
            with self.db.transaction(write=True) as conn:
                session = self.db.upsert_checkin_session(session)
                self._reserve(conn, sid, key, semantics)
        except BaseException as exc:
            self._clocks.pop(sid, None)
            await self.mutex_lock.release(tid, generation=generation)
            if isinstance(exc, sqlite3.IntegrityError):
                raise CheckinConflictError("start_conflict") from None
            raise
        return await self._drive(session, key, "ARRIVED", None, start=True)

    async def transition(self, session_id: str, target_state: str, *, request_id: str, expected_version: int,
                         proof_source: str, reason_code: str | None = None, lang: str | None = None) -> Session:
        _validate(expected_version, reason_code, lang)
        key = _key(request_id)
        if target_state not in self.states_spec or proof_source not in SPEC["proof_sources"]:
            raise CheckinFsmError("invalid_transition")
        semantics = ("transition", expected_version, target_state, reason_code, proof_source, lang)
        cached = await self._replay(session_id, key, semantics)
        if cached:
            return cached
        session = self._active(session_id, expected_version)
        await self._guard(session)
        current = session["current_state"]
        if (target_state not in self.states_spec[current]["next_states"] or
                current == "ERR_RETRY" and target_state not in (session["retry_from"], "ERR_ESCALATE_HUMAN")):
            raise CheckinConflictError("invalid_step", session)
        if proof_source == "simulated_kiosk" and (self.config.pms_inventory_source != "sandbox"
                                                   or session["arrival_source"] != "simulated_arrival"):
            raise CheckinFsmError("invalid_simulation_source")
        if reason_code and target_state not in ("ERR_ESCALATE_HUMAN", "ERR_CARD_EMPTY", "ERR_POLICY_BLOCK", "ERR_RETRY"):
            raise CheckinConflictError("assistance_required", session)
        if current == "ERR_POLICY_BLOCK" and target_state == "ERR_ESCALATE_HUMAN" and not reason_code:
            reason_code = "policy_block"
        # Keep the requested step in the operation ledger. Once escalation is decided,
        # send only the handoff cue, never a second apology or a request to retry.
        cue = target_state
        session.update(proof_source=proof_source, lang=lang or session["lang"])
        if target_state == "ERR_RETRY":
            session["retry_from"] = current
            session["retry_count"] += 1
            session["step_retry_count"] += 1
            if session["step_retry_count"] >= max(1, self.config.checkin_max_retry):
                cue = "ERR_ESCALATE_HUMAN"
                reason_code = "checkin_retry_exceeded"
        elif target_state == "ERR_CARD_EMPTY":
            cue = "ERR_ESCALATE_HUMAN"
            reason_code = "card_empty"
        elif current != "ERR_RETRY":
            session.update(retry_from=None, step_retry_count=0)
        with self.db.transaction(write=True) as conn:
            self._active(session_id, expected_version)
            self._reserve(conn, session_id, key, semantics)
        return await self._drive(session, key, cue, reason_code)

    def _mark(self, session: Session, key: str, **statuses: str | None) -> None:
        with self.db.transaction(write=True) as conn:
            self._active(session["session_id"], session["version"])
            assignments = ",".join(f"{k}=?" for k in statuses)
            changed = conn.execute(f"UPDATE checkin_operations SET {assignments} WHERE session_id=? "
                                   "AND request_id=? AND result_version IS NULL",
                                   (*statuses.values(), session["session_id"], key))
            if not changed.rowcount:
                raise StaleWrite("operation_closed")

    def owns_ota(self, reference: str) -> bool:
        with self.db.transaction() as conn:
            return bool(conn.execute("SELECT 1 FROM checkin_operations WHERE ota_ref=?", (reference,)).fetchone())

    async def _drive(self, session: Session, key: str, state: str, reason: str | None,
                     *, start: bool = False) -> Session:
        sid = session["session_id"]
        done = self._inflight[sid, key] = asyncio.Event()
        if state == "ERR_ESCALATE_HUMAN":
            reason = reason or "other_assistance"
        failure_reason = reason or ("policy_block" if state == "ERR_POLICY_BLOCK" else "action_unconfirmed")
        if reason or state == "ERR_POLICY_BLOCK":
            # The gateway or deadline scanner can win the close while a receipt is pending.
            self._pending_assists[sid, session["version"]] = failure_reason, session
        try:
            await self._guard(session)
            self._mark(session, key, send_state="sent", gesture_status=None, prompt_status="pending")
            try:
                gesture_timeout = float(getattr(self.config, "checkin_gesture_timeout_sec", CHECKIN_GESTURE_TIMEOUT_SEC))
                receipt = await self.robot_gateway.send_checkin_gesture(
                    sid, state, self.states_spec[state]["a_gesture"],
                    result_timeout_sec=max(5.0, gesture_timeout),
                )
            except (OSError, RuntimeError, ValueError, WebSocketDisconnect):
                receipt = {}
            await self._guard(session)
            if not isinstance(receipt, dict):
                receipt = {}
            gesture_outcome = "completed"
            if receipt.get("accepted") is not True or receipt.get("status") != "COMPLETED" or receipt.get("error"):
                gesture_err = str(receipt.get("reject_reason") or receipt.get("error") or "").upper()
                if gesture_err == "CLEARANCE_BLOCKED":
                    logger.warning("Check-in gesture skipped due to proximity clearance block (%s)", state)
                    gesture_outcome = "skipped_protected"
                else:
                    rejected = receipt.get("accepted") is False or receipt.get("status") in ("FAILED", "ABORTED")
                    return await self._close(session, "suspended", failure_reason, gesture="failed",
                                             send="failed" if rejected else "unknown")
            session.update(gesture_status=gesture_outcome, prompt_status="sent")
            ota = state == "DONE"
            # Mirror the existing D webhook's opaque_id("d_session", sid) for delayed replies.
            ota_ref = "d_session_" + hashlib.sha256(json.dumps([sid]).encode()).hexdigest()[:24]
            self._mark(session, key, send_state="confirmed", gesture_status=gesture_outcome, prompt_status="sent",
                       **({"ota_status": "sent", "ota_ref": ota_ref} if ota else {}))
            await self._guard(session)
            try:
                # D's DONE hook already triggers its screen. Do not call service_completed a second time.
                reply = await self.dialogue_client.trigger_checkin_fsm(
                    sid, state, retry_count=session["retry_count"], lang=session["lang"], detail=None
                ) if self.dialogue_client else None
            except (OSError, RuntimeError, ValueError, WebSocketDisconnect):
                reply = None
            await self._guard(session)
            if not isinstance(reply, dict) or reply.get("ok") is not True:
                return await self._close(session, "suspended", failure_reason, gesture=gesture_outcome,
                                         send="confirmed", prompt="unknown")
            spoken = reply.get("speech_text")
            if isinstance(spoken, str) and spoken.strip():
                try:
                    # Wait only for cmd.ack so HTTP transitions return immediately;
                    # Module A cleanly preempts prior checkin_tts:* when the next step arrives.
                    await self.robot_gateway.play_tts(
                        spoken.strip(), lang=session["lang"],
                        program_id=f"checkin_tts:{sid}", item_index=0,
                        wait_ack=True, result_timeout_sec=None,
                    )
                except Exception as exc:  # noqa: BLE001 - best-effort vocalization
                    logger.warning("Check-in TTS playback failed (%s): %s", state, type(exc).__name__)
            session.update(current_state=state, prompt_status="confirmed")
            if state == "ERR_ESCALATE_HUMAN":
                session.update(lifecycle="handed_over", guidance_outcome="handed_over", escalated=True,
                               ended_at=now_iso(), close_reason=reason)
            elif state == "DONE":
                session.update(lifecycle="completed", guidance_outcome="completed_verified", ended_at=now_iso(),
                               ota_triggered=True)
            await self._guard(session)
            return await self._commit(session, key, reason, start=start)
        except asyncio.CancelledError:
            current = self.get_session(sid)
            if current and current["lifecycle"] == "active" and current["version"] == session["version"]:
                await self._close_in_background(current, "suspended", "interrupted")
            raise
        finally:
            self._pending_assists.pop((sid, session["version"]), None)
            self._inflight.pop((sid, key), None)
            done.set()

    def _stage_session(self, session: Session, reason: str | None, events: list) -> None:
        sid, tid = session["session_id"], session["task_id"]
        payload = {k: session[k] for k in ("retry_count", "lang", "lifecycle", "version", "proof_source",
                   "gesture_status", "prompt_status", "guidance_outcome") if session.get(k) is not None}
        payload["state"] = session["current_state"]
        if reason or session["close_reason"]:
            payload["reason_code"] = reason or session["close_reason"]
        status = {"completed": "succeeded", "handed_over": "escalated", "suspended": "failed",
                  "cancelled": "cancelled", "expired": "failed"}.get(session["lifecycle"], "in_progress")
        self.event_bus.stage(make_event("checkin_fsm_event", "hub", payload, session_id=sid, task_id=tid,
                                       status=status, event_id=f"{sid}:v{session['version']}"), events)
        if session["lifecycle"] in ("suspended", "handed_over", "expired"):
            self.event_bus.stage_assist(events, session_id=sid, task_id=tid, reason=session["close_reason"])
        if session["ota_triggered"] and session["guidance_outcome"] == "completed_verified":
            self.event_bus.stage(make_event("ui_screen_action", "hub", {
                "action": "SHOW_OTA_QR", "lang": session["lang"], "duration_sec": self.config.ota_display_duration_sec,
                "title": "欢迎对本次入住引导提出宝贵建议", "subtitle": "感谢您的支持，如需协助请联系前台",
                "countdown_sec": None, "trigger_source": "checkin_done",
            }, event_id=f"{sid}:ota", session_id=sid, task_id=tid, status="in_progress"), events)

    async def _commit(self, session: Session, key: str, reason: str | None, *, start: bool = False,
                      close_op: tuple | None = None, send: str = "confirmed") -> Session:
        events = []
        sid, version = session["session_id"], session["version"]
        if session["lifecycle"] == "active":
            self._refresh(session)
        with self.db.transaction(write=True) as conn:
            if start:
                changed = conn.execute("""UPDATE checkin_sessions SET gesture_status=?, prompt_status=?,
                    deadline_at=?,last_activity_at=?,updated_at=? WHERE session_id=? AND version=? AND lifecycle='active'""",
                    (session["gesture_status"], session["prompt_status"], session["deadline_at"], now_iso(), now_iso(), sid, version))
                if not changed.rowcount:
                    raise StaleWrite("start_interrupted")
                updated = self.get_session(sid)
            else:
                updated = self.db.upsert_checkin_session(session, expected_version=version)
            # Only the version winner may reserve the deterministic internal close key.
            if close_op:
                self._reserve(conn, sid, key, close_op)
            snapshot = json.dumps(updated, ensure_ascii=False)
            completed = conn.execute("""UPDATE checkin_operations SET result_version=?,outcome=?,gesture_status=?,prompt_status=?,
                send_state=?,ota_status=CASE WHEN ota_status='sent' THEN 'confirmed' ELSE ota_status END,result_json=?
                WHERE session_id=? AND request_id=? AND result_version IS NULL""",
                (updated["version"], updated["guidance_outcome"] or updated["lifecycle"], updated["gesture_status"],
                 updated["prompt_status"], "confirmed" if close_op else send, snapshot, sid, key))
            if not completed.rowcount:
                raise StaleWrite("operation_closed")
            if close_op:
                conn.execute("""UPDATE checkin_operations SET result_version=?,outcome='interrupted',result_json=?,
                    send_state=CASE WHEN send_state='sent' THEN ? WHEN send_state='pending' THEN 'failed' ELSE send_state END,
                    gesture_status=coalesce(gesture_status,?),prompt_status=CASE WHEN prompt_status='sent'
                    THEN 'unknown' WHEN prompt_status='pending' THEN 'failed' ELSE prompt_status END,
                    ota_status=CASE WHEN ota_status='sent' THEN 'unknown' ELSE ota_status END
                    WHERE session_id=? AND result_version IS NULL""",
                    (updated["version"], snapshot, send, updated["gesture_status"], sid))
            self._stage_session(updated, reason, events)
        if updated["lifecycle"] != "active":
            self._clocks.pop(sid, None)
            self.robot_gateway.abandon_checkin(sid)
            await self.mutex_lock.release(updated["task_id"], generation=updated["lease_generation"])
        await self.event_bus.broadcast_committed(events)
        return updated

    async def _close(self, session: Session, lifecycle: str, reason: str, *, key: str | None = None,
                     gesture: str = "skipped_protected", send: str = "unknown", prompt: str | None = None) -> Session:
        pending = self._pending_assists.get((session["session_id"], session["version"]))
        if pending and lifecycle in ("suspended", "expired"):
            reason, session = pending
            if session.get("prompt_status") == "sent":
                gesture, prompt = "completed", "unknown"
        op = (lifecycle, session["version"], lifecycle, reason, None, None)
        updated = dict(session, lifecycle=lifecycle, close_reason=reason, ended_at=now_iso(),
                       escalated=lifecycle != "cancelled", gesture_status=gesture, prompt_status=prompt,
                       degraded=lifecycle == "suspended" or (lifecycle == "expired" and pending is not None),
                       guidance_outcome=None if lifecycle == "suspended" else lifecycle)
        if lifecycle == "handed_over":
            updated["current_state"] = "ERR_ESCALATE_HUMAN"
        return await self._commit(updated, key or f"internal:{lifecycle}:{session['version']}", reason,
                                  close_op=op, send=send)

    async def _stop(self, sid: str, lifecycle: str, request_id: str, version: int, reason: str) -> Session:
        _validate(version, reason)
        if not reason:
            raise CheckinFsmError("missing_reason")
        key = _key(request_id)
        cached = await self._replay(sid, key, (lifecycle, version, lifecycle, reason, None, None))
        return cached or await self._close(self._active(sid, version), lifecycle, reason, key=key)

    async def cancel_session(self, session_id: str, *, request_id: str, expected_version: int, reason_code: str) -> Session:
        return await self._stop(session_id, "cancelled", request_id, expected_version, reason_code)

    async def handoff_session(self, session_id: str, *, request_id: str, expected_version: int, reason_code: str) -> Session:
        return await self._stop(session_id, "handed_over", request_id, expected_version, reason_code)

    async def _close_in_background(self, session: Session, lifecycle: str, reason: str,
                                   *, gesture: str = "skipped_protected") -> bool:
        try:
            await self._close(session, lifecycle, reason, gesture=gesture)
            return True
        except StaleWrite:
            # HTTP writers still report conflicts. Only a completed competing close is benign here.
            current = self.get_session(session["session_id"])
            if not current or current["lifecycle"] == "active":
                raise
            return False

    async def interrupt(self, lease: LockLease) -> None:
        session = self.get_session(lease.metadata["session_id"])
        if session and session["lifecycle"] == "active" and session["lease_generation"] == lease.generation:
            gesture = "skipped_protected" if self.robot_gateway.is_online else "degraded_offline"
            await self._close_in_background(session, "suspended", "interrupted", gesture=gesture)

    async def recover(self) -> None:
        with self.db.transaction() as conn:
            rows = conn.execute("""SELECT session_id FROM checkin_sessions WHERE lifecycle='active'
                OR (lifecycle='suspended' AND close_reason='restart_review' AND NOT EXISTS
                (SELECT 1 FROM alerts WHERE dedupe_key=checkin_sessions.session_id || ':assist'))""").fetchall()
        for row in rows:
            session = self.get_session(row[0])
            if session["lifecycle"] == "active":
                await self._close(session, "suspended", "restart_review")
            else:
                events = []
                with self.db.transaction(write=True):
                    self.event_bus.stage_assist(events, session_id=row[0], task_id=session["task_id"], reason="restart_review")
                await self.event_bus.broadcast_committed(events)

    async def expire_stale_sessions(self) -> int:
        with self.db.transaction() as conn:
            row = conn.execute("SELECT session_id FROM checkin_sessions WHERE lifecycle='active'").fetchone()
        if row:
            session = self.get_session(row[0])
            if session and session["lifecycle"] == "active" and self._expired(session):
                return int(await self._close_in_background(session, "expired", "timeout"))
        return 0

    async def scan_loop(self) -> None:
        while True:
            await asyncio.sleep(min(1.0, self.config.checkin_session_idle_timeout_sec / 2,
                                    self.config.checkin_session_max_duration_sec / 2))
            try:
                await self.expire_stale_sessions()
            except Exception:
                logger.error("Check-in deadline scan failed, retrying")
