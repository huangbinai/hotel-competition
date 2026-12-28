"""Unified in-process dialogue engine coordinating Fast Channel, Slow Channel, and RobotService."""

from __future__ import annotations

import logging
import re
import threading
import time
from typing import Any, Callable

from ..db import Database
from ..robot.service import RobotService
from ..state import AppState
from .asr_corrector import AsrCorrector
from .fast_channel import FastChannel
from .models import DialogueReply, ToolCall, detect_language
from .privacy import private_text
from .routing import (
    GUIDE_BLOCKED, evidence_gaps, general_checkout, guard_checkout_reply, guard_unverified_reply,
    has_stay_context, venue_context,
)
from .slow_channel import SlowChannel


logger = logging.getLogger(__name__)


def _dialogue_screen_layer() -> int:
    try:
        from ..robot.head_screen import HeadScreenPriority
        return int(HeadScreenPriority.DIALOGUE)
    except ImportError:
        return 4

_SAFETY_REASONS: dict[str, dict[str, str]] = {
    "MOTION_PAUSED": {
        "zh": "已开启暂停运动",
        "en": "motion is currently paused",
        "ja": "動作が一時停止中です",
        "ko": "현재 동작이 일시 정지 상태입니다",
    },
    "ESTOP_ACTIVE": {
        "zh": "硬件急停已触发",
        "en": "emergency stop is active",
        "ja": "非常停止が作動しています",
        "ko": "비상 정지가 작동 중입니다",
    },
    "ESTOP_UNCONFIRMED": {
        "zh": "急停状态未确认",
        "en": "emergency stop state is unconfirmed",
        "ja": "非常停止の状態を確認できません",
        "ko": "비상 정지 상태를 확인할 수 없습니다",
    },
    "ROBOT_CHARGING": {
        "zh": "机器人正在充电",
        "en": "I am currently charging",
        "ja": "現在充電中です",
        "ko": "현재 충전 중입니다",
    },
    "CHARGING_UNCONFIRMED": {
        "zh": "充电状态未确认",
        "en": "charging status is unconfirmed",
        "ja": "充電状態を確認できません",
        "ko": "충전 상태를 확인할 수 없습니다",
    },
    "CLEARANCE_BLOCKED": {
        "zh": "周围安全净空不足",
        "en": "there is not enough safety clearance around me",
        "ja": "周囲の安全距離が不足しています",
        "ko": "주변 안전 공간이 충분하지 않습니다",
    },
    "NON_1F_FLOOR": {
        "zh": "当前不在一楼导览区域",
        "en": "I can only move on the first floor",
        "ja": "1階以外では移動できません",
        "ko": "1층 이외 구역에서는 이동할 수 없습니다",
    },
    "LOW_BATTERY": {
        "zh": "机器人电量偏低",
        "en": "my battery is currently low",
        "ja": "バッテリー残量が少なくなっています",
        "ko": "배터리 잔량이 부족합니다",
    },
    "LOCALIZATION_UNAVAILABLE": {
        "zh": "定位暂未就绪",
        "en": "localization is not ready yet",
        "ja": "位置推定の準備ができていません",
        "ko": "위치 인식이 아직 준비되지 않았습니다",
    },
    "TELEMETRY_UNAVAILABLE": {
        "zh": "机器人状态暂未就绪",
        "en": "robot telemetry is temporarily unavailable",
        "ja": "ロボットの状態を取得できません",
        "ko": "로봇 상태 정보를 확인할 수 없습니다",
    },
    "CHANNEL_BUSY": {
        "zh": "机器人当前动作通道正忙，请稍候再试",
        "en": "the robot action channel is currently busy, please try again shortly",
        "ja": "ただいま動作チャネルが混み合っております。少ししてからもう一度お試しください",
        "ko": "현재 로봇 동작 채널이 사용 중입니다. 잠시 후 다시 시도해 주세요",
    },
    "STOP_FAILED": {
        "zh": "上一项动作尚未完全停止，请稍候再试",
        "en": "the previous motion has not fully stopped yet, please try again shortly",
        "ja": "前の動作がまだ完全に停止していません。少ししてからもう一度お試しください",
        "ko": "이전 동작이 아직 완전히 멈추지 않았습니다. 잠시 후 다시 시도해 주세요",
    },
    "BRIDGE_TIMEOUT": {
        "zh": "机器人控制响应超时，请稍后再试",
        "en": "the robot control connection timed out, please try again shortly",
        "ja": "ロボット制御の応答がタイムアウトしました。少ししてからもう一度お試しください",
        "ko": "로봇 제어 응답 시간이 초과되었습니다. 잠시 후 다시 시도해 주세요",
    },
    "BRIDGE_UNAVAILABLE": {
        "zh": "机器人控制通道暂未就绪，请稍后再试",
        "en": "the robot control service is temporarily unavailable",
        "ja": "ロボット制御サービスが一時的に利用できません",
        "ko": "로봇 제어 서비스가 일시적으로 연결되지 않았습니다",
    },
}

_SAFETY_FALLBACK = {
    "zh": "当前安全保护已拦截动作（{reason}），我先为您提供语音服务。",
    "en": "Motion is currently restricted because {reason}, so I can assist you by voice for now.",
    "ja": "安全保護により動作を制限しています（{reason}）。まずは音声でご案内いたします。",
    "ko": "안전 보호로 인해 동작이 제한되어 있습니다({reason}). 먼저 음성으로 안내해 드리겠습니다.",
}

_SAFETY_DEFAULT_REASON = {
    "zh": "安全保护已触发",
    "en": "safety interlock is active",
    "ja": "安全インターロックが作動中です",
    "ko": "안전 인터록이 작동 중입니다",
}

_BUSY_BY_KIND: dict[str, dict[str, str]] = {
    "program": {
        "zh": "当前正在进行节目演出，暂无法切换，请稍后再试。",
        "en": "I am currently performing a scheduled program. Please try again in a moment.",
        "ja": "ただいまイベント演出中のため、恐れ入りますが少しお待ちください。",
        "ko": "현재 공연 프로그램을 진행 중입니다. 잠시 후 다시 말씀해 주세요.",
    },
    "checkin": {
        "zh": "当前正在协助自助入住，暂无法离开，请稍后再试。",
        "en": "I am currently assisting with self check-in. Please try again in a moment.",
        "ja": "ただいまセルフチェックインをご案内中です。恐れ入りますが少しお待ちください。",
        "ko": "현재 셀프 체크인을 안내 중입니다. 잠시 후 다시 말씀해 주세요.",
    },
    "nav": {
        "zh": "当前正在执行导览带路，请稍后再试。",
        "en": "I am currently guiding another guest. Please try again in a moment.",
        "ja": "ただいま別のご案内を行っております。恐れ入りますが少しお待ちください。",
        "ko": "현재 다른 안내를 진행 중입니다. 잠시 후 다시 말씀해 주세요.",
    },
    "default": {
        "zh": "当前正在执行其他优先服务，请稍后再试。",
        "en": "I am currently busy with a priority task. Please try again in a moment.",
        "ja": "ただいま他の優先業務を行っております。恐れ入りますが少しお待ちください。",
        "ko": "현재 다른 우선 업무를 수행 중입니다. 잠시 후 다시 말씀해 주세요.",
    },
}

_IDLE_CANCEL_REPLIES = {
    "zh": "好的，我目前在原地待命，有需要随时叫我。",
    "en": "Okay, I am standing by right here. Let me know anytime if you need help.",
    "ja": "承知いたしました。現在こちらで待機しております。ご用がございましたらいつでもお声がけください。",
    "ko": "알겠습니다. 현재 이 자리에서 대기 중입니다. 도움이 필요하시면 언제든 불러 주세요.",
}

_OTA_TOOL_REPLIES = {
    "zh": "非常感谢您的认可！欢迎离店后在原预订平台分享您的真实入住体验，祝您旅途愉快。",
    "en": "Thank you so much for your kind words! You are welcome to share your authentic stay experience on your booking platform after check-out.",
    "ja": "温かいお言葉をありがとうございます。チェックアウト後にご予約サイトで率直なご感想をお寄せいただけますと幸いです。",
    "ko": "따뜻한 칭찬 감사드립니다. 체크아웃 후 예약하신 플랫폼에 솔직한 투숙 후기를 남겨 주시면 감사하겠습니다.",
}

_ESCALATE_TOOL_REPLIES = {
    "zh": "已在服务看板记录您的求助。若需立即协助，请直接联系前台。",
    "en": "Your request is on the service dashboard. Please contact reception directly for immediate help.",
    "ja": "ご依頼を記録しました。お急ぎの場合はフロントに直接ご連絡ください。",
    "ko": "요청을 기록했습니다. 즉시 도움이 필요하면 프런트에 직접 연락해 주세요.",
}
_DEPARTURE = re.compile(
    r"请(?:跟|随)我来|我(?:现在|这就|马上)?带[您你](?:去|到|前往)|"
    r"\b(?:follow me|i['’]ll (?:take|guide) you|i will (?:take|guide) you)\b|"
    r"ついてきてください|ご案内いたします|따라오세요|안내해 드리겠습니다", re.I,
)

_OTA_PRAISE_RE = re.compile(
    r"(?:谢谢|多谢|非常感谢|感谢|服务真好|服务很好|服务很棒|服务周到|很满意|非常满意|体验很棒|体验很好|太贴心|辛苦了|再见|拜拜|"
    r"\b(?:thank\s+you|thanks|wonderful\s+service|great\s+service|amazing\s+service|goodbye|bye)\b|"
    r"ありがとう|感謝|素晴らしい|とても親切|"
    r"감사합니다|고맙습니다|친절한\s*서비스|만족합니다)",
    re.IGNORECASE,
)
_OTA_NEGATIVE_RE = re.compile(
    r"(?:不满意|不好|投诉|太差|失望|抱歉|问题|故障|\b(?:bad|terrible|complaint|disappointed|not\s+happy)\b|不満|最悪|불만|최악)",
    re.IGNORECASE,
)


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
        ota_cooldown_sec: float = 120.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.fast_channel = fast_channel
        self.slow_channel = slow_channel
        self.asr_corrector = asr_corrector
        self.robot_service = robot_service
        self.state = state
        self.db = db
        self._max_turns = max_history_turns
        self._idle_sec = history_idle_sec
        self._ota_cooldown_sec = max(0.0, float(ota_cooldown_sec))
        self._clock = clock
        self._histories: dict[str, tuple[float, list[dict[str, str]]]] = {}
        self._ota_last_triggered: dict[str, float] = {}
        self._lock = threading.Lock()
        if getattr(state, "_ota_observer", None) is None and callable(getattr(robot_service, "show_ota_qr", None)):
            state.set_ota_observer(lambda _reason, lang, _sid: robot_service.show_ota_qr(lang, ttl_sec=15.0))

    def _is_robot_navigating(self) -> bool:
        fn = getattr(self.robot_service, "is_navigating", None)
        if callable(fn):
            try:
                return bool(fn())
            except Exception:
                pass
        active = self.state.get_active_task()
        if not active:
            return False
        kind = str(active.get("kind") or "")
        phase = str(active.get("phase") or "")
        return kind in ("nav", "vip_welcome") and phase in ("", "STARTING", "NAVIGATING", "RETURNING_ORIGIN")

    def _has_active_nav_task(self) -> bool:
        if self._is_robot_navigating():
            return True
        active = self.state.get_active_task()
        return bool(
            isinstance(active, dict)
            and str(active.get("kind") or "") in ("nav", "vip_welcome")
        )

    def _live_history_locked(self, session_id: str, now: float) -> list[dict[str, str]]:
        ts, turns = self._histories.get(session_id, (now, []))
        if now - ts > self._idle_sec:
            self._histories.pop(session_id, None)
            return []
        return list(turns)

    def _get_history(self, session_id: str) -> list[dict[str, str]]:
        with self._lock:
            return self._live_history_locked(session_id, self._clock())

    def _append_history(self, session_id: str, user_text: str, assistant_text: str) -> None:
        if not user_text.strip() or not assistant_text.strip():
            return
        with self._lock:
            now = self._clock()
            turns = self._live_history_locked(session_id, now)
            turns.append({"role": "user", "content": user_text})
            turns.append({"role": "assistant", "content": assistant_text})
            max_items = self._max_turns * 2
            if len(turns) > max_items:
                turns = turns[-max_items:]
            self._histories[session_id] = (now, turns)

    def _maybe_trigger_post_reply_ota(
        self,
        *,
        session_id: str,
        normalized_text: str,
        reply: str,
        lang: str,
        tool_calls_out: list[dict[str, Any]],
        intent: str = "",
        tool_results_out: list[dict[str, Any]] | None = None,
    ) -> bool:
        """Deterministically trigger OTA on clear guest praise/thanks/farewell with per-session cooldown."""
        if not reply.strip():
            return False
        if intent in ("guide", "guide_offer", "guide_tour", "guide_to"):
            return False
        if any(tc.get("name") in ("guide_to", "guide_tour") for tc in tool_calls_out):
            return False
        if any(not bool(res.get("ok")) for res in (tool_results_out or [])):
            return False
        if any(tc.get("name") == "trigger_ota" for tc in tool_calls_out):
            with self._lock:
                self._ota_last_triggered[session_id] = self._clock()
            return False
        # Do not trigger on timeout fallback or negative/complaint turns.
        if reply.strip() == self.slow_channel.timeout_reply(lang).strip():
            return False
        if _OTA_NEGATIVE_RE.search(normalized_text):
            return False
        if not _OTA_PRAISE_RE.search(normalized_text):
            return False

        now = self._clock()
        with self._lock:
            last = self._ota_last_triggered.get(session_id)
            if last is not None and (now - last) < self._ota_cooldown_sec:
                return False
            self._ota_last_triggered[session_id] = now

        self.state.trigger_ota("guest_thanks_farewell", lang=lang, session_id=session_id)
        return True

    def _execute_tool(self, call: ToolCall, *, lang: str, session_id: str) -> dict[str, Any]:
        args = call.arguments
        if call.name == "guide_to":
            poi_id = str(args.get("poi_id") or "")
            if "dining_id" in args:
                # Only local matching supplies this key. The slow tool allowlist strips extra arguments.
                return self.robot_service.goto_poi(poi_id, lang=lang, dining_id=args["dining_id"])
            return self.robot_service.goto_poi(poi_id, lang=lang)
        if call.name == "guide_tour":
            raw_pois = args.get("poi_ids")
            poi_ids = (
                [str(p).strip() for p in raw_pois if isinstance(p, str) and p.strip()]
                if isinstance(raw_pois, list)
                else []
            )
            return self.robot_service.start_lobby_tour(poi_ids, lang=lang)
        if call.name == "cancel_guide":
            mode = str(args.get("mode") or "return_origin")
            return self.robot_service.cancel_nav(return_origin=(mode == "return_origin"), lang=lang)
        if call.name == "perform_gesture":
            gid = str(args.get("gesture_id") or "")
            return self.robot_service.perform_gesture(gid, lang=lang)
        if call.name == "trigger_ota":
            reason = str(args.get("reason") or "guest_positive_feedback")
            self.state.trigger_ota(reason, lang=lang, session_id=session_id)
            with self._lock:
                self._ota_last_triggered[session_id] = self._clock()
            return {"ok": True, "ota_triggered": True, "reason": reason}
        if call.name == "escalate_staff":
            reason = str(args.get("reason") or "guest_requested_staff")
            alert_id = self.db.record_alert("WARN", "STAFF_ESCALATION", reason)
            self.state.publish_event("alert", "staff_escalation", {"alert_id": alert_id, "reason": reason})
            return {"ok": True, "alert_id": alert_id, "reason": reason}
        logger.warning("unknown_dialogue_tool name=%s", call.name)
        return {"ok": False, "error": "UNKNOWN_TOOL", "name": call.name}

    @staticmethod
    def _prepare_slow_tool_calls(calls: list[ToolCall]) -> list[ToolCall]:
        """Coalesce multiple guide_to calls into guide_tour and run navigation before gestures."""
        allowed = {
            "guide_to": "poi_id", "guide_tour": "poi_ids", "cancel_guide": "mode",
            "perform_gesture": "gesture_id", "trigger_ota": "reason", "escalate_staff": "reason",
        }
        calls = [
            ToolCall(c.name, {allowed[c.name]: c.arguments.get(allowed[c.name])})
            for c in calls if c.name in allowed and isinstance(c.arguments, dict)
        ]
        guide_tos = [c for c in calls if c.name == "guide_to"]
        if len(guide_tos) >= 2:
            tour_pois = [str(c.arguments.get("poi_id") or "").strip() for c in guide_tos]
            coalesced: list[ToolCall] = []
            emitted_tour = False
            for call in calls:
                if call.name == "guide_to":
                    if not emitted_tour:
                        coalesced.append(ToolCall("guide_tour", {"poi_ids": tour_pois}))
                        emitted_tour = True
                else:
                    coalesced.append(call)
            calls = coalesced

        has_nav = any(c.name in ("guide_to", "guide_tour") for c in calls)
        if has_nav and any(c.name == "perform_gesture" for c in calls):
            nav_first = [c for c in calls if c.name in ("guide_to", "guide_tour")]
            others = [c for c in calls if c.name not in ("guide_to", "guide_tour")]
            return nav_first + others
        return list(calls)

    def _update_dialogue_head_screen(
        self,
        *,
        lang: str,
        reply: str,
        tool_calls_out: list[dict[str, Any]],
        tool_results_out: list[dict[str, Any]],
    ) -> None:
        """Update lowest-priority DIALOGUE head-screen slot after non-noise turn without preempting higher layers."""
        workflow_succeeded = any(
            tc.get("name") in ("guide_to", "guide_tour", "perform_gesture") and bool(res.get("ok"))
            for tc, res in zip(tool_calls_out, tool_results_out)
        )
        if workflow_succeeded:
            return
        any_tool_failed = any(not bool(res.get("ok")) for res in tool_results_out)
        timeout_text = self.slow_channel.timeout_reply(lang).strip()
        is_timeout = bool(timeout_text and reply.strip() == timeout_text)
        try:
            if any_tool_failed or is_timeout:
                self.robot_service.play_head_screen(
                    "hotel_expr_apology",
                    layer=_dialogue_screen_layer(),
                    source="dialogue",
                    ttl_sec=5.0,
                )
            elif reply.strip():
                self.robot_service.play_head_screen(
                    "hotel_expr_smile",
                    layer=_dialogue_screen_layer(),
                    source="dialogue",
                    ttl_sec=6.0,
                )
        except Exception:
            logger.debug("dialogue_head_screen_update_failed")

    def _idle_cancel_reply(self, lang: str) -> str:
        norm_lang = lang if lang in ("zh", "en", "ja", "ko") else "zh"
        return _IDLE_CANCEL_REPLIES[norm_lang]

    def _failure_note(self, lang: str, res: dict[str, Any]) -> str:
        norm_lang = lang if lang in ("zh", "en", "ja", "ko") else "zh"
        error_code = str(res.get("error") or "").upper()
        if error_code == "TASK_BUSY":
            blocking = res.get("blocking_task") if isinstance(res.get("blocking_task"), dict) else {}
            kind = str(blocking.get("kind") or "")
            by_lang = _BUSY_BY_KIND.get(kind) or _BUSY_BY_KIND["default"]
            return by_lang[norm_lang]

        reason_map = _SAFETY_REASONS.get(error_code)
        if norm_lang == "zh":
            raw_detail = str(res.get("detail") or "").strip()
            if error_code == "MOTION_PAUSED" and raw_detail:
                reason = raw_detail
            elif reason_map:
                reason = reason_map["zh"]
            else:
                reason = raw_detail or _SAFETY_DEFAULT_REASON["zh"]
        else:
            # Never leak internal Chinese detail strings into EN/JA/KO guest speech.
            reason = reason_map[norm_lang] if reason_map else _SAFETY_DEFAULT_REASON[norm_lang]
        return _SAFETY_FALLBACK[norm_lang].format(reason=reason)

    def _synthesize_tool_reply(
        self,
        executed: list[tuple[ToolCall, dict[str, Any]]],
        lang: str,
    ) -> str:
        """Guarantee natural 4-language speech when LLM emits tool_calls with empty content."""
        parts: list[str] = []
        for call, res in executed:
            if call.name == "guide_to":
                if res.get("ok"):
                    poi_id = str(call.arguments.get("poi_id") or "")
                    if res.get("already_here") is True:
                        parts.append(self.fast_channel.already_here_reply(poi_id, lang))
                    else:
                        parts.append(self.fast_channel.guide_reply(poi_id, lang))
                else:
                    parts.append(self._failure_note(lang, res))
            elif call.name == "guide_tour":
                if res.get("ok"):
                    # A tour consisting of one physical stop is dispatched as a single goto.
                    raw_pois = res.get("poi_ids") or call.arguments.get("poi_ids") or []
                    if res.get("mode") is None and res.get("poi_id"):
                        raw_pois = [res["poi_id"]]
                    poi_ids = [str(p).strip() for p in raw_pois if isinstance(p, str) and p.strip()]
                    if res.get("already_here") is True:
                        pid = str(res.get("poi_id") or (poi_ids[0] if poi_ids else ""))
                        parts.append(self.fast_channel.already_here_reply(pid, lang))
                    elif len(poi_ids) == 1:
                        parts.append(self.fast_channel.guide_reply(poi_ids[0], lang))
                    elif poi_ids:
                        parts.append(self.fast_channel.guide_tour_reply(poi_ids, lang))
                else:
                    parts.append(self._failure_note(lang, res))
            elif call.name == "cancel_guide":
                if not res.get("ok"):
                    parts.append(self._failure_note(lang, res))
                elif res.get("was_idle") is True:
                    parts.append(self._idle_cancel_reply(lang))
                else:
                    mode = str(call.arguments.get("mode") or "return_origin")
                    action = "cancel_return" if mode == "return_origin" else "stop_hold"
                    text = self.fast_channel.nav_cancel_reply(action, lang)
                    if text:
                        parts.append(text)
            elif call.name == "perform_gesture":
                if res.get("ok"):
                    gid = str(call.arguments.get("gesture_id") or "")
                    parts.append(self.fast_channel.gesture_reply(gid, lang))
                else:
                    parts.append(self._failure_note(lang, res))
            elif call.name == "trigger_ota":
                parts.append(_OTA_TOOL_REPLIES.get(lang) or _OTA_TOOL_REPLIES["zh"])
            elif call.name == "escalate_staff":
                parts.append(_ESCALATE_TOOL_REPLIES.get(lang) or _ESCALATE_TOOL_REPLIES["zh"])
        # Deduplicate while preserving order.
        deduped = list(dict.fromkeys(p.strip() for p in parts if p and p.strip()))
        if deduped:
            return " ".join(deduped)
        return self.slow_channel.timeout_reply(lang)

    def handle_text(
        self,
        session_id: str,
        raw_text: str,
        *,
        on_delta: Callable[[str], None] | None = None,
    ) -> DialogueReply:
        started = time.perf_counter()
        raw_text = private_text(raw_text)
        normalized = self.asr_corrector.normalize(raw_text)
        lang = detect_language(normalized)

        tool_calls_out: list[dict[str, Any]] = []
        tool_results_out: list[dict[str, Any]] = []
        cached_tokens: int | None = None

        history = self._get_history(session_id)
        last_user = history[-2]["content"] if len(history) >= 2 else ""
        previous = venue_context(history)
        fast = self.fast_channel.match(
            normalized,
            session_id=session_id,
            now=self._clock(),
            is_navigating=self._is_robot_navigating(),
            has_active_nav=self._has_active_nav_task(),
            previous=previous,
        )
        # A short follow-up about check-out may refer to an explicitly stated arrival or booking.
        if fast and fast.faq_id == "checkout_unspecified" and has_stay_context(last_user):
            fast = None
        if fast is None or fast.intent in ("guide", "guide_offer", "guide_tour"):
            conflict = self.fast_channel.conflicting_followup(previous, normalized, lang)
            if conflict:
                self.fast_channel.pop_pending_guide(session_id, now=self._clock())
                fast = conflict
        if fast is not None and fast.intent == "noise":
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

        # Direct dialogue parity with voice: if robot is empty-returning during a non-guide/non-cancel chat,
        # brake cleanly into RETURN_PAUSED before answering (e.g. HTTP /api/dialogue/test).
        nav_mode_fn = getattr(self.robot_service, "navigation_mode", None)
        pause_return_fn = getattr(self.robot_service, "pause_return_for_chat", None)
        if (
            callable(nav_mode_fn)
            and callable(pause_return_fn)
            and (fast is None or fast.intent not in ("cancel_return", "stop_hold", "stop_speech", "guide", "guide_tour"))
        ):
            try:
                if nav_mode_fn() == "returning":
                    pause_return_fn("dialogue_intercept")
            except Exception:
                logger.debug("dialogue_return_pause_failed")

        if fast is not None:
            channel = "fast"
            intent = fast.intent
            reply = fast.reply

            if fast.intent == "emergency" and self.fast_channel.is_interrupt_command(normalized) and self._has_active_nav_task():
                # A simultaneous explicit stop must still brake. Do not start a return leg during a rescue.
                call = ToolCall("cancel_guide", {"mode": "stop_hold"})
                res = self._execute_tool(call, lang=lang, session_id=session_id)
                tool_calls_out.append({"name": call.name, "arguments": call.arguments})
                tool_results_out.append(res)
                if not res.get("ok"):
                    reply += " " + self._failure_note(lang, res)
            elif fast.intent == "guide_offer" and fast.poi_id in ("elevator", "restaurant", "restroom"):
                # A question while stopped needs directions, not a fresh offer to walk.
                active = self.state.get_active_task() or {}
                target = "elevator" if fast.poi_id == "restaurant" else fast.poi_id
                if (
                    active.get("kind") in ("nav", "vip_welcome")
                    and active.get("phase") in ("DWELLING", "WAITING_CONVERSATION")
                    and active.get("target_poi") == target
                ):
                    self.fast_channel.pop_pending_guide(session_id, now=self._clock())
                    reply = self.fast_channel.already_here_reply(fast.poi_id, lang, fast.dining_id)
            elif fast.intent == "guide" and fast.poi_id:
                args = {"poi_id": fast.poi_id}
                if fast.dining_id:
                    args["dining_id"] = fast.dining_id
                call = ToolCall("guide_to", args)
                res = self._execute_tool(call, lang=lang, session_id=session_id)
                tool_calls_out.append({"name": call.name, "arguments": call.arguments})
                tool_results_out.append(res)
                if not res.get("ok"):
                    reply = self._failure_note(lang, res)
                elif res.get("already_here") is True:
                    reply = self.fast_channel.already_here_reply(fast.poi_id, lang, fast.dining_id)
            elif fast.intent == "guide_tour" and fast.poi_ids:
                tour_pois = list(fast.poi_ids)
                call = ToolCall("guide_tour", {"poi_ids": tour_pois})
                res = self._execute_tool(call, lang=lang, session_id=session_id)
                tool_calls_out.append({"name": call.name, "arguments": call.arguments})
                tool_results_out.append(res)
                if not res.get("ok"):
                    reply = self._failure_note(lang, res)
                elif res.get("already_here") is True:
                    pid = str(res.get("poi_id") or tour_pois[0])
                    reply = self.fast_channel.already_here_reply(pid, lang)
                elif res.get("mode") is None and res.get("poi_id"):
                    reply = self.fast_channel.guide_reply(str(res["poi_id"]), lang)
            elif fast.intent == "gesture" and fast.gesture_id:
                call = ToolCall("perform_gesture", {"gesture_id": fast.gesture_id})
                res = self._execute_tool(call, lang=lang, session_id=session_id)
                tool_calls_out.append({"name": call.name, "arguments": call.arguments})
                tool_results_out.append(res)
                if not res.get("ok"):
                    reply = self._failure_note(lang, res)
            elif fast.intent in ("cancel_return", "stop_hold"):
                mode = "return_origin" if fast.intent == "cancel_return" else "stop_hold"
                call = ToolCall("cancel_guide", {"mode": mode})
                res = self._execute_tool(call, lang=lang, session_id=session_id)
                tool_calls_out.append({"name": call.name, "arguments": call.arguments})
                tool_results_out.append(res)
                if not res.get("ok"):
                    reply = self._failure_note(lang, res)
                elif res.get("was_idle") is True:
                    reply = self._idle_cancel_reply(lang)

            if on_delta and reply:
                on_delta(reply)
        else:
            channel = "slow"
            intent = "llm"
            emitted_any = False
            checkout = general_checkout(normalized, last_user)
            gaps = evidence_gaps(normalized, missing_private_room=self.fast_channel.knowledge.missing_private_room(normalized))
            review = bool(checkout or gaps or self.fast_channel.needs_navigation_review(normalized))

            def _wrapped_delta(chunk: str) -> None:
                nonlocal emitted_any
                if chunk and not review and not _DEPARTURE.search(chunk):
                    emitted_any = True
                    if on_delta is not None:
                        on_delta(private_text(chunk))

            reply, calls, cached_tokens = self.slow_channel.respond(
                normalized,
                lang=lang,
                history=history,
                on_delta=_wrapped_delta if on_delta is not None else None,
            )

            reply = private_text(reply)
            if gaps and reply != self.slow_channel.timeout_reply(lang):
                reply = guard_unverified_reply(reply, gaps, lang)
            if checkout:
                reply = guard_checkout_reply(reply, self.fast_channel.checkout_reply(lang))
            prepared_calls = self._prepare_slow_tool_calls(calls)
            plans = [call for call in prepared_calls if call.name in ("guide_to", "guide_tour")]
            if ((not plans and _DEPARTURE.search(reply)) or len(plans) > 1
                    or any(not self.fast_channel.allows_navigation(normalized, c) for c in plans)
                    or any(not self.fast_channel.allows_other_motion(normalized, c) for c in prepared_calls)
                    or (plans and any(c.name == "cancel_guide" for c in prepared_calls))):
                logger.warning("dialogue_navigation_rejected plan_count=%d", len(plans))
                # Reject the entire plan, including any simultaneous gesture. Never auto-substitute a POI.
                prepared_calls = []
                intent = "clarify"
                reply = GUIDE_BLOCKED[lang]
            executed: list[tuple[ToolCall, dict[str, Any]]] = []
            nav_started_moving = False
            for call in prepared_calls:
                if call.name in ("trigger_ota", "escalate_staff"):
                    reason = private_text(str(call.arguments.get("reason") or ""))
                    call = ToolCall(call.name, {"reason": reason})
                if call.name == "perform_gesture" and nav_started_moving:
                    logger.info("skip_gesture_while_nav_moving gesture_id=%s", call.arguments.get("gesture_id"))
                    continue
                res = self._execute_tool(call, lang=lang, session_id=session_id)
                if call.name in ("guide_to", "guide_tour") and res.get("ok") and res.get("already_here") is not True:
                    nav_started_moving = True
                executed.append((call, res))
                tool_calls_out.append({"name": call.name, "arguments": call.arguments})
                tool_results_out.append(res)

            if review and plans and executed:
                # Never speak a proposed departure before the safety interlocks have run.
                reply = ""
            if not reply.strip():
                if executed:
                    reply = self._synthesize_tool_reply(executed, lang)
                else:
                    reply = self.slow_channel.timeout_reply(lang)
                if on_delta is not None and reply and not emitted_any:
                    on_delta(reply)
                    emitted_any = True
            else:
                notes: list[str] = []
                for call, res in executed:
                    if call.name in ("guide_to", "guide_tour", "perform_gesture") and not res.get("ok"):
                        notes.append(self._failure_note(lang, res))
                    elif call.name == "cancel_guide":
                        if not res.get("ok"):
                            notes.append(self._failure_note(lang, res))
                        elif res.get("was_idle") is True:
                            notes.append(self._idle_cancel_reply(lang))
                if notes:
                    extra = " ".join(dict.fromkeys(notes))
                    reply = f"{reply} {extra}".strip()
                    if on_delta is not None and emitted_any:
                        on_delta(f" {extra}")

            if executed:
                intent = executed[0][0].name
            if on_delta and not emitted_any and reply:
                on_delta(reply)

        # Deterministic post-reply OTA trigger for clear praise/thanks/farewell.
        any_tool_failed = any(not bool(res.get("ok")) for res in tool_results_out)
        if (
            intent not in ("emergency", "clarify", "information_only", "cancel_return", "stop_hold",
                           "stop_speech", "guide", "guide_offer", "guide_tour", "guide_to")
            and not any_tool_failed
        ):
            self._maybe_trigger_post_reply_ota(
                session_id=session_id,
                normalized_text=normalized,
                reply=reply,
                lang=lang,
                tool_calls_out=tool_calls_out,
                intent=intent,
                tool_results_out=tool_results_out,
            )

        self._update_dialogue_head_screen(
            lang=lang,
            reply=reply,
            tool_calls_out=tool_calls_out,
            tool_results_out=tool_results_out,
        )

        # Refresh chat activity / farewell hint on RobotService unless this turn started a new guide leg.
        started_moving_guide = any(
            tc.get("name") in ("guide_to", "guide_tour") and bool(res.get("ok")) and res.get("already_here") is not True
            for tc, res in zip(tool_calls_out, tool_results_out)
        )
        note_activity_fn = getattr(self.robot_service, "note_chat_activity", None)
        if not started_moving_guide and callable(note_activity_fn):
            try:
                is_farewell = (
                    self.fast_channel.is_farewell_only(normalized)
                    and intent not in ("guide", "guide_offer", "guide_tour")
                )
                note_activity_fn(is_farewell=is_farewell)
            except Exception:
                logger.debug("dialogue_note_chat_activity_failed")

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
            faq_id=fast.faq_id if fast else None,
        )
