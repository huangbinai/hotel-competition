"""Unified in-process dialogue engine coordinating Fast Channel, Slow Channel, and RobotService."""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable

from ..db import Database
from ..robot.service import RobotService
from ..state import AppState
from .asr_corrector import AsrCorrector
from .fast_channel import FastChannel
from .models import DialogueReply, ToolCall, detect_language
from .slow_channel import SlowChannel


logger = logging.getLogger(__name__)

_SAFETY_FALLBACK = {
    "zh": "当前安全保护已拦截动作（{reason}），我先为您提供语音服务。",
    "en": "Motion is currently blocked by safety interlock ({reason}), so I can assist by voice only.",
    "ja": "安全インターロック（{reason}）により動作は停止しています。音声でご案内いたします。",
    "ko": "안전 인터록({reason})으로 동작이 제한되어 음성으로만 안내해 드리겠습니다.",
}


class DialogueEngine:
    """Single entrypoint replacing ScopeRouter, guide_confirmation, SkillHandler, and HubBridge."""

    def __init__(
        self,
        *,
        fast_channel: FastChannel,
        slow_channel: SlowChannel,
        asr_corrector: AsrCorrector,
        robot_service: RobotService,
        state: AppState,
        db: Database,
        max_history_turns: int = 8,
        history_idle_sec: float = 90.0,
    ) -> None:
        self.fast_channel = fast_channel
        self.slow_channel = slow_channel
        self.asr_corrector = asr_corrector
        self.robot_service = robot_service
        self.state = state
        self.db = db
        self._max_turns = max_history_turns
        self._idle_sec = history_idle_sec
        self._histories: dict[str, tuple[float, list[dict[str, str]]]] = {}
        self._lock = threading.Lock()

    def _get_history(self, session_id: str) -> list[dict[str, str]]:
        now = time.monotonic()
        with self._lock:
            entry = self._histories.get(session_id)
            if not entry:
                return []
            ts, turns = entry
            if now - ts > self._idle_sec:
                self._histories.pop(session_id, None)
                return []
            return list(turns)

    def _append_history(self, session_id: str, user_text: str, assistant_text: str) -> None:
        if not user_text.strip() or not assistant_text.strip():
            return
        now = time.monotonic()
        with self._lock:
            _, turns = self._histories.get(session_id, (now, []))
            turns = list(turns)
            turns.append({"role": "user", "content": user_text})
            turns.append({"role": "assistant", "content": assistant_text})
            max_items = self._max_turns * 2
            if len(turns) > max_items:
                turns = turns[-max_items:]
            self._histories[session_id] = (now, turns)

    def _execute_tool(self, call: ToolCall, *, lang: str, session_id: str) -> dict[str, Any]:
        args = call.arguments
        if call.name == "guide_to":
            poi_id = str(args.get("poi_id") or "")
            return self.robot_service.goto_poi(poi_id, lang=lang)
        if call.name == "cancel_guide":
            mode = str(args.get("mode") or "return_origin")
            return self.robot_service.cancel_nav(return_origin=(mode == "return_origin"), lang=lang)
        if call.name == "perform_gesture":
            gid = str(args.get("gesture_id") or "")
            return self.robot_service.perform_gesture(gid, lang=lang)
        if call.name == "trigger_ota":
            reason = str(args.get("reason") or "guest_positive_feedback")
            self.state.trigger_ota(reason, lang=lang, session_id=session_id)
            return {"ok": True, "ota_triggered": True, "reason": reason}
        if call.name == "escalate_staff":
            reason = str(args.get("reason") or "guest_requested_staff")
            alert_id = self.db.record_alert("WARN", "STAFF_ESCALATION", reason)
            self.state.publish_event("alert", "staff_escalation", {"alert_id": alert_id, "reason": reason})
            return {"ok": True, "alert_id": alert_id, "reason": reason}
        logger.warning("unknown_dialogue_tool name=%s", call.name)
        return {"ok": False, "error": "UNKNOWN_TOOL", "name": call.name}

    def _safety_note(self, lang: str, detail: str) -> str:
        tpl = _SAFETY_FALLBACK.get(lang) or _SAFETY_FALLBACK["zh"]
        return tpl.format(reason=detail)

    def handle_text(
        self,
        session_id: str,
        raw_text: str,
        *,
        on_delta: Callable[[str], None] | None = None,
    ) -> DialogueReply:
        started = time.perf_counter()
        normalized = self.asr_corrector.normalize(raw_text)
        lang = detect_language(normalized)

        tool_calls_out: list[dict[str, Any]] = []
        tool_results_out: list[dict[str, Any]] = []
        cached_tokens: int | None = None

        fast = self.fast_channel.match(normalized, session_id=session_id)
        if fast is not None:
            if fast.intent == "noise":
                elapsed_ms = (time.perf_counter() - started) * 1000
                return DialogueReply(
                    channel="noise",
                    intent="noise",
                    lang=lang,
                    user_text=raw_text,
                    normalized_text=normalized,
                    reply="",
                    elapsed_ms=elapsed_ms,
                )
            channel = "fast"
            intent = fast.intent
            reply = fast.reply

            if fast.intent == "guide" and fast.poi_id:
                call = ToolCall("guide_to", {"poi_id": fast.poi_id})
                res = self._execute_tool(call, lang=lang, session_id=session_id)
                tool_calls_out.append({"name": call.name, "arguments": call.arguments})
                tool_results_out.append(res)
                if not res.get("ok"):
                    reply = self._safety_note(lang, str(res.get("detail") or res.get("error") or ""))
            elif fast.intent == "gesture" and fast.gesture_id:
                call = ToolCall("perform_gesture", {"gesture_id": fast.gesture_id})
                res = self._execute_tool(call, lang=lang, session_id=session_id)
                tool_calls_out.append({"name": call.name, "arguments": call.arguments})
                tool_results_out.append(res)
                if not res.get("ok"):
                    reply = self._safety_note(lang, str(res.get("detail") or res.get("error") or ""))
            elif fast.intent in ("cancel_return", "stop_hold"):
                mode = "return_origin" if fast.intent == "cancel_return" else "stop_hold"
                call = ToolCall("cancel_guide", {"mode": mode})
                res = self._execute_tool(call, lang=lang, session_id=session_id)
                tool_calls_out.append({"name": call.name, "arguments": call.arguments})
                tool_results_out.append(res)

            if on_delta and reply:
                on_delta(reply)
        else:
            channel = "slow"
            intent = "llm"
            history = self._get_history(session_id)
            reply, calls, cached_tokens = self.slow_channel.respond(
                normalized,
                lang=lang,
                history=history,
                on_delta=on_delta,
            )
            for call in calls:
                res = self._execute_tool(call, lang=lang, session_id=session_id)
                tool_calls_out.append({"name": call.name, "arguments": call.arguments})
                tool_results_out.append(res)
                if call.name in ("guide_to", "perform_gesture") and not res.get("ok"):
                    note = self._safety_note(lang, str(res.get("detail") or res.get("error") or ""))
                    reply = f"{reply} {note}".strip()
            if calls:
                intent = calls[0].name

        elapsed_ms = (time.perf_counter() - started) * 1000
        self._append_history(session_id, normalized, reply)
        self.db.record_dialogue_turn(
            session_id=session_id,
            lang=lang,
            channel=channel,
            user_text=raw_text,
            normalized_text=normalized,
            intent=intent,
            tool_calls=tool_calls_out,
            reply_text=reply,
            elapsed_ms=elapsed_ms,
            cached_tokens=cached_tokens,
        )
        self.state.publish_event(
            "dialogue",
            "turn_completed",
            {
                "channel": channel,
                "intent": intent,
                "lang": lang,
                "elapsed_ms": round(elapsed_ms, 2),
                "cached_tokens": cached_tokens,
                "tool_calls": tool_calls_out,
            },
        )
        return DialogueReply(
            channel=channel,
            intent=intent,
            lang=lang,
            user_text=raw_text,
            normalized_text=normalized,
            reply=reply,
            tool_calls=tool_calls_out,
            tool_results=tool_results_out,
            elapsed_ms=elapsed_ms,
            cached_tokens=cached_tokens,
        )
