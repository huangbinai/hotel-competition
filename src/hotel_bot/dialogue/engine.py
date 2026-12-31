"""Unified in-process dialogue engine coordinating Fast Channel, Slow Channel, and RobotService."""

from __future__ import annotations

from dataclasses import dataclass
import logging
import re
import threading
import time
from typing import TYPE_CHECKING, Any, Callable

from ..checkin import PROMPTS as CHECKIN_PROMPTS
from ..db import Database
from ..robot.prompts import STOP_FAILED_PROMPTS
from ..robot.service import RobotService
from ..state import AppState
from .asr_corrector import AsrCorrector
from .fast_channel import FastChannel
from .models import DialogueReply, FastMatchResult, ToolCall, detect_language
from .privacy import private_text
from .routing import (
    GUIDE_BLOCKED, evidence_gaps, general_checkout, guard_checkout_reply, guard_unverified_reply,
    has_stay_context, venue_context,
)
from .slow_channel import SlowChannel

if TYPE_CHECKING:
    from ..workflows import WorkflowManager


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
        "zh": "抱歉，我正在为客人带路，请稍后再试。",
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
    "zh": "好的，我就在这里，有需要随时叫我。",
    "en": "Okay, I am standing by right here. Let me know anytime if you need help.",
    "ja": "承知いたしました。現在こちらで待機しております。ご用がございましたらいつでもお声がけください。",
    "ko": "알겠습니다. 현재 이 자리에서 대기 중입니다. 도움이 필요하시면 언제든 불러 주세요.",
}

_GUIDE_ENDED = {
    "zh": "好的，我就停在这里，有需要再叫我。",
    "en": "Of course. I’ll stay here. Let me know if you need anything.",
    "ja": "かしこまりました。こちらで止まります。ご用の際はお声がけください。",
    "ko": "네, 여기서 멈출게요. 필요하시면 다시 불러 주세요.",
}
_NO_WAIT = {
    "zh": "我这边没有可以继续的路线。您想去哪儿？",
    "en": "There’s no route to resume in this conversation. Please tell me where you’d like to go.",
    "ja": "この会話で再開できる案内はありません。ご希望の行き先をお知らせください。",
    "ko": "이 대화에서 이어갈 안내가 없습니다. 원하시는 목적지를 말씀해 주세요.",
}
_ROUTE_HELD = {
    "zh": "原路线已保留。您可以接着走原路线，也可以直接告诉我想让我带您去哪儿。",
    "en": "Your route is saved. You can carry on or ask me to take you to a new destination.",
    "ja": "元のルートを保存しています。ご案内の再開や行き先の変更をご希望でしたら、お知らせください。",
    "ko": "원래 경로를 저장했습니다. 기존 안내를 이어 가시거나 새로 안내받을 목적지를 말씀해 주세요.",
}
_RETURN_HELD = {
    "zh": "您是想让我自己回迎宾处，还是需要我为您带路？",
    "en": "Shall I head back to the welcome area on my own, or would you like me to guide you somewhere?",
    "ja": "私だけロビーに戻りましょうか。それとも、どちらかへご案内しましょうか。",
    "ko": "저만 로비로 돌아갈까요, 아니면 어디로 안내해 드릴까요?",
}
_STAFF_HOLD = {
    "zh": "我会留在这里。需要继续的话，请联系现场工作人员。",
    "en": "I’ll wait here. Only staff can resume this route from the dashboard.",
    "ja": "ここでお待ちします。再開には係員による操作が必要です。",
    "ko": "여기서 기다리겠습니다. 직원이 관리 화면에서만 이 경로를 다시 시작할 수 있습니다.",
}
_EXPIRED_HOLD = {
    "zh": "等待时间已过，原路线已结束。如需带路，请重新告诉我目的地。",
    "en": "The wait timed out and the route ended. Please tell me your destination again.",
    "ja": "待ち時間が過ぎたため、ご案内を終了しました。もう一度行き先をお知らせください。",
    "ko": "대기 시간이 지나 안내를 종료했습니다. 목적지를 다시 말씀해 주세요.",
}
_RESUME_REJECTED = {
    "zh": "这次未能出发，原路线已保留。请工作人员核实后再继续。",
    "en": "I couldn’t set off. The route is saved. Please ask staff to check before resuming.",
    "ja": "出発できませんでした。ルートは保存されています。再開前に係員にご確認ください。",
    "ko": "출발하지 못했습니다. 경로는 저장되어 있습니다. 재개 전 직원에게 확인해 주세요.",
}
_RESUME_PREFLIGHT = {
    "zh": "安全检查未通过，我还没有出发，原路线已保留。请联系工作人员核实。",
    "en": "I haven’t set off. The route is saved. Please ask staff to check the safety conditions.",
    "ja": "安全を確認できず出発していません。ルートは保存されています。係員にご確認ください。",
    "ko": "안전 확인이 되지 않아 출발하지 않았습니다. 경로는 저장되어 있습니다. 직원에게 확인해 주세요.",
}
_DEPARTURE_VETOED = {
    "zh": "已阻止这次出发，不会自动带路。",
    "en": "I’ve cancelled this departure. I won’t start automatically.",
    "ja": "出発を取りやめました。自動では出発しません。",
    "ko": "이번 출발을 취소했습니다. 자동으로 출발하지 않습니다.",
}
_ROUTE_GONE = {
    "zh": "原路线已结束。如需带路，请重新告诉我目的地。",
    "en": "The original route has ended. Please tell me your destination to start a new route.",
    "ja": "元の案内は終了しました。新しくご希望の行き先をお知らせください。",
    "ko": "기존 안내가 종료되었습니다. 새로 안내받으실 목적지를 말씀해 주세요.",
}
_ROUTE_CHANGED = {
    "zh": "路线有变化，我还没有重新出发，请联系工作人员核实。",
    "en": "The route has changed. I haven’t started another trip. Please check with staff.",
    "ja": "案内の状況が変わりました。再出発はしていません。係員にご確認ください。",
    "ko": "안내 상태가 변경되어 다시 출발하지 않았습니다. 직원에게 확인해 주세요.",
}
_STOP_PENDING = {
    "zh": "正在确认停车，请先保持距离。", "en": "Checking that I’ve stopped. Please stand clear.",
    "ja": "停止を確認中です。離れてお待ちください。", "ko": "정지 상태를 확인 중입니다. 거리를 두세요.",
}
_RETURN_RESUMED = {
    "zh": "好的，那我先回去啦。", "en": "Of course. I’ll head back now.",
    "ja": "それでは、ロビーに戻ります。", "ko": "네, 그럼 저는 돌아갈게요.",
}
_RETURN_CHECK = {
    "zh": "好的，确认安全后，我就回迎宾处。",
    "en": "I’ll head back to the welcome area as soon as it’s safe.",
    "ja": "安全を確認してから、ロビーに戻ります。",
    "ko": "안전을 확인한 뒤 로비 안내 공간으로 돌아갈게요.",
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


@dataclass
class _RouteChange:
    session: str
    owner: str
    hold: str
    source_revision: str
    map_revision: str
    target: FastMatchResult | None
    expires_at: float
    delivery: object
    delivered_at: float | None = None
    revision: str | None = None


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
        self.checkin: WorkflowManager | None = None
        self._max_turns = max_history_turns
        self._idle_sec = history_idle_sec
        self._ota_cooldown_sec = max(0.0, float(ota_cooldown_sec))
        self._clock = clock
        self._histories: dict[str, tuple[float, list[dict[str, str]]]] = {}
        self._voice_hold: tuple[str, str] | None = None
        self._route_change: _RouteChange | None = None
        self._dialogue_turn = 0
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
        return kind == "nav" and phase in ("", "STARTING", "NAVIGATING", "RETURNING_ORIGIN")

    def _has_active_nav_task(self) -> bool:
        if self._is_robot_navigating():
            return True
        active = self.state.get_active_task()
        return bool(
            isinstance(active, dict)
            and str(active.get("kind") or "") == "nav"
        )

    def _live_history_locked(self, session_id: str, now: float) -> list[dict[str, str]]:
        ts, turns = self._histories.get(session_id, (now, []))
        if now - ts > self._idle_sec:
            self._histories.pop(session_id, None)
            if self._voice_hold and self._voice_hold[0] == session_id:
                self.robot_service.notify_voice_activity(session_id, self._voice_hold[1], expired=True)
                self._voice_hold = None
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
        if intent in ("guide", "guide_offer", "guide_to"):
            return False
        if any(tc.get("name") == "guide_to" for tc in tool_calls_out):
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

    def _execute_tool(self, call: ToolCall, *, lang: str, session_id: str,
                      async_stop: bool = False, revision: str | None = None,
                      confirmed_voice_return: bool = False, return_origin: bool = False) -> dict[str, Any]:
        args = call.arguments
        if call.name == "guide_to":
            poi_id = str(args.get("poi_id") or "")
            if poi_id == "welcome_origin":
                # Only a local command or its delivered confirmation may request an empty return.
                return self.robot_service.goto_poi(poi_id, lang=lang, expected_revision=revision,
                                                   escort_to_origin=not return_origin)
            if poi_id == "self_checkin" and self.checkin:
                return self.robot_service.goto_poi(poi_id, lang=lang, voice_session=session_id,
                                                   expected_revision=revision)
            if "dining_id" in args:
                # Only local matching supplies this key. The slow tool allowlist strips extra arguments.
                return self.robot_service.goto_poi(poi_id, lang=lang, dining_id=args["dining_id"],
                                                   expected_revision=revision)
            return self.robot_service.goto_poi(poi_id, lang=lang, expected_revision=revision)
        if call.name == "cancel_guide":
            mode = str(args.get("mode") or "return_origin")
            with self._lock:
                hold = self._voice_hold
            token = hold[1] if hold and hold[0] == session_id else None
            return self.robot_service.cancel_nav(return_origin=mode == "return_origin", lang=lang,
                                                 session_id=session_id, hold_id=token,
                                                 emergency=mode == "stop_hold", asynchronous=async_stop,
                                                 confirmed_voice_return=confirmed_voice_return,
                                                 expected_revision=revision if mode in ("return_origin", "end_here") else None)
        if call.name == "pause_guide":
            res = self.robot_service.pause_nav(session_id=session_id, reason=args["reason"], asynchronous=async_stop)
            if res.get("hold_id") and not res.get("already_waiting") and not res.get("duplicate"):
                with self._lock:
                    if self.robot_service.owns_voice_hold(session_id, res["hold_id"]):
                        self._voice_hold = (session_id, res["hold_id"])
                    elif self._voice_hold and self.robot_service.owns_voice_hold(self._voice_hold[0], res["hold_id"]):
                        self._voice_hold = (self._voice_hold[0], res["hold_id"])
            return res
        if call.name == "resume_guide":
            if args.get("return_chat"):
                return self.robot_service.continue_return(expected_revision=revision)
            with self._lock:
                hold = self._voice_hold
            token = hold[1] if hold and hold[0] == session_id else ""
            return self.robot_service.resume_nav(token, session_id=session_id, expected_revision=revision)
        if call.name == "perform_gesture":
            gid = str(args.get("gesture_id") or "")
            return self.robot_service.perform_gesture(gid, lang=lang, expected_revision=revision)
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
        """Keep individual calls so the executor can reject multi-destination plans."""
        allowed = {
            "guide_to": "poi_id",
            "perform_gesture": "gesture_id", "trigger_ota": "reason", "escalate_staff": "reason",
        }
        calls = [
            ToolCall(c.name, {allowed[c.name]: c.arguments.get(allowed[c.name])})
            for c in calls if c.name in allowed and isinstance(c.arguments, dict)
        ]
        has_nav = any(c.name == "guide_to" for c in calls)
        if has_nav and any(c.name == "perform_gesture" for c in calls):
            nav_first = [c for c in calls if c.name == "guide_to"]
            others = [c for c in calls if c.name != "guide_to"]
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
            tc.get("name") in ("guide_to", "perform_gesture") and bool(res.get("ok"))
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

    def _change_revision(self, change: _RouteChange) -> str | None:
        active = self.state.get_active_task() or {}
        if (self.state.proactive_muted or self._clock() >= change.expires_at
                or active.get("kind") != "nav" or active.get("owner_id") != change.owner
                or active.get("hold_id") != change.hold or active.get("resume_authority") != "voice"):
            return None
        return self.robot_service.verified_redirect_revision(change.session, change.hold, change.source_revision)

    def mark_change_delivered(self, delivery: object, message: str) -> None:
        """A late SDK callback cannot recreate a consumed or superseded question."""
        with self._lock:
            change = self._route_change
            if (change and change.target and change.delivery is delivery and change.delivered_at is None
                    and message == self.fast_channel.redirect_question(change.target)):
                if revision := self._change_revision(change):
                    change.revision = revision
                    change.delivered_at = self._clock()

    def discard_change(self) -> None:
        with self._lock:
            self._dialogue_turn += 1
            self._route_change = None

    def stop_reply(self, intent: str, lang: str, result: dict[str, Any], *, offer_change: bool = False) -> str:
        """One wording for synchronous and delayed stop outcomes."""
        if not result.get("ok"):
            if lang == "zh" and result.get("stopped") and result.get("return_error"):
                return "我已经停稳了，暂时回不了迎宾处。" + self._failure_note(lang, result)
            return self._failure_note(lang, result)
        if result.get("departure_vetoed"):
            return _DEPARTURE_VETOED[lang]
        if result.get("was_idle"):
            return self._idle_cancel_reply(lang)
        if result.get("returning_origin"):
            return self.fast_channel.nav_cancel_reply("cancel_return", lang)
        if not result.get("paused"):
            return _GUIDE_ENDED[lang]
        if result.get("resume_authority") in ("dashboard", "staff_takeover"):
            return _STAFF_HOLD[lang]
        if result.get("resume_authority") == "expired":
            return _EXPIRED_HOLD[lang]
        if offer_change and intent == "stop_hold" and result.get("phase") == "WAITING_GUEST":
            with self._lock:
                change = self._route_change
                if change and change.hold == result.get("stop_id") and self._change_revision(change):
                    if change.target is None:
                        return "已停稳，原路线已保留。您想改去哪里？请说一个具体地点。"
                    return self.fast_channel.redirect_question(change.target)
        return self.fast_channel.nav_cancel_reply("wake_hold" if intent == "wake_hold" else "stop_hold", lang)

    def return_stop_warning(self, text: str, result: dict[str, Any]) -> DialogueReply:
        lang = detect_language(text)
        return DialogueReply("fast", "stop_hold", lang, text, text, self._failure_note(lang, result),
                             tool_results=[result])

    def _failure_note(self, lang: str, res: dict[str, Any]) -> str:
        norm_lang = lang if lang in ("zh", "en", "ja", "ko") else "zh"
        error_code = str(res.get("error") or "").upper()
        if res.get("resume_stage") == "ended":
            return _ROUTE_GONE[norm_lang]
        if res.get("resume_stage") == "preflight":
            return _RESUME_PREFLIGHT[norm_lang]
        if error_code == "NO_GUEST_WAIT":
            return _NO_WAIT[norm_lang]
        if error_code == "GUEST_STOPPING":
            return _STOP_PENDING[norm_lang]
        if res.get("stop_unconfirmed") or error_code == "STOP_UNCONFIRMED":
            prefix = "控制响应超时。" if error_code == "BRIDGE_TIMEOUT" and norm_lang == "zh" else ""
            return prefix + STOP_FAILED_PROMPTS[norm_lang]
        if error_code == "VOICE_EXPIRED":
            return _EXPIRED_HOLD[norm_lang]
        if error_code == "WAIT_RESTRICTED" or res.get("resume_stage") == "taken_over":
            if res.get("resume_authority") == "voice":
                return _NO_WAIT[norm_lang]
            return _STAFF_HOLD[norm_lang]
        if res.get("resume_stage") == "rejected":
            return _RESUME_REJECTED[norm_lang]
        if error_code == "NAV_CHANGED" or res.get("resume_stage") == "changed":
            return _ROUTE_CHANGED[norm_lang]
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
            elif call.name == "cancel_guide":
                if not res.get("ok"):
                    parts.append(self._failure_note(lang, res))
                elif res.get("was_idle") is True:
                    parts.append(self._idle_cancel_reply(lang))
                else:
                    text = self.fast_channel.nav_cancel_reply("cancel_return", lang) if res.get("returning_origin") else _GUIDE_ENDED[lang]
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
        is_current: Callable[[], bool] | None = None,
        brake_only: bool = False,
        async_stop: bool = False,
        captured_revision: str | None = None,
        offer_delivery: object | None = None,
        captured_at: float | None = None,
        checkin_capture: bool = False,
        change_brake: bool = False,
    ) -> DialogueReply:
        started = time.perf_counter()
        if (self.state.get_active_task() or {}).get("phase") == "WAITING_GUEST":
            self.robot_service.refresh_wait_status()
        revision = self.state.motion_revision if captured_revision is None else captured_revision
        raw_text = private_text(raw_text)
        normalized = self.asr_corrector.normalize(raw_text)
        lang = detect_language(normalized)
        active = self.state.get_active_task() or {}
        waiting = active.get("phase") == "WAITING_GUEST"
        with self._lock:
            self._dialogue_turn += 1
            turn = self._dialogue_turn
            proposed, self._route_change = self._route_change, None
        change = None
        if active.get("kind") == "nav" and active.get("phase") in ("NAVIGATING", "RETURNING_ORIGIN", "RETURN_PAUSED"):
            change = self.fast_channel.change_command(normalized, outbound=active["phase"] == "NAVIGATING")
        if (change or change_brake) and not self.fast_channel.is_emergency(normalized):
            # Brake first. Resolve the proposed destination only after requesting the stop.
            command = "停一下"
        else:
            command = self.fast_channel.escort_command(normalized, waiting=waiting)
        empty_return = active.get("phase") in ("RETURNING_ORIGIN", "RETURN_PAUSED")

        companion = self.checkin and active.get("kind") == "checkin" and "checkin_version" in active
        idle_turn = None
        if self.checkin and not active and not self.state.privacy_session_id and not brake_only:
            idle_turn = self.checkin.idle_kiosk_turn(session_id, normalized, revision)
            companion = idle_turn is not None
        private_emergency = (checkin_capture or companion or self.state.privacy_session_id) and self.fast_channel.is_emergency(normalized)
        if private_emergency:
            # Revoke every outstanding departure before replying. A delayed
            # stationary check may still hold the workflow transition mutex.
            self.state.invalidate_motion_requests()
        elif checkin_capture and not (companion or self.state.privacy_session_id):
            # The dashboard may have ended the conversation between the SDK's
            # final route check and this call. Keep that audio private.
            return DialogueReply("noise", "superseded", lang, "", "", "")
        elif self.checkin and (companion or self.state.privacy_session_id):
            # Incomplete speech and superseded turns cannot accept an offer, lift
            # privacy or create a ticket. No guest transcript goes to the model.
            if (brake_only or self.fast_channel.is_noise_text(normalized)
                    or is_current is not None and not is_current()):
                return DialogueReply("noise", "incomplete_asr", lang, "", "", "")
            self.fast_channel.pop_pending_guide(session_id, now=self._clock())
            if idle_turn == "protect_details":
                if self.state.motion_revision != revision:
                    return DialogueReply("noise", "superseded", lang, "", "", "")
                reply = CHECKIN_PROMPTS["protect_details"][lang]
                if on_delta:
                    on_delta(reply)
                return DialogueReply("fast", "checkin_protect_details", lang, "", "", reply)
            if not companion:
                # An unresolved privacy hold outlives the conversation. Do not send
                # dictated personal details into history or the normal model channel.
                prompt = self.checkin.held_voice_prompt(normalized, lang, revision=revision, is_current=is_current)
                if prompt is None or is_current is not None and not is_current():
                    return DialogueReply("noise", "superseded", lang, "", "", "")
                key, reply = prompt
                if on_delta:
                    on_delta(reply)
                return DialogueReply("fast", f"checkin_{key}", lang, "", "", reply)
            result = self.checkin.checkin_voice(
                active or None, session_id, normalized, lang, revision=revision, delivery=offer_delivery,
                captured_at=captured_at, is_current=is_current,
            )
            if result.get("error") == "OTHER_SESSION":
                return DialogueReply("fast", "checkin_busy", lang, "", "", _BUSY_BY_KIND["checkin"][lang])
            if not result.get("prompt"):
                return DialogueReply("noise", "superseded", lang, "", "", "")
            lang = result["session"]["lang"]
            intent = "checkin_" + result.get("prompt_key", "blocked")
            reply = result["prompt"]
            calls, results = [], []
            if "navigation" in result:
                calls = [{"name": "guide_to", "arguments": {"poi_id": "elevator"}}]
                results = [result["navigation"]]
                intent = "guide" if result["ok"] else "checkin_blocked"
            if is_current and not is_current():
                return DialogueReply("noise", "superseded", lang, "", "", "")
            if on_delta:
                on_delta(reply)
            # Retain the kind of interaction for the dashboard, never a document
            # number, dictated name, verification result or free-text fault report.
            elapsed = (time.perf_counter() - started) * 1000
            summary = "自助入住陪护"
            self.db.record_dialogue_turn(
                session_id=result["session"]["session_id"], lang=lang, channel="fast", user_text=summary,
                normalized_text=summary, intent=intent, tool_calls=calls, reply_text=reply, elapsed_ms=elapsed,
            )
            self.state.publish_event("dialogue", "turn_completed", {
                "channel": "fast", "intent": intent, "lang": lang, "elapsed_ms": round(elapsed, 2), "tool_calls": calls,
            })
            return DialogueReply("fast", intent, lang, summary, summary, reply, calls, results, elapsed)

        if self.checkin and not active and not private_emergency and not brake_only:
            self.checkin.discard_checkin_notice(revision)
        tool_calls_out: list[dict[str, Any]] = []
        tool_results_out: list[dict[str, Any]] = []
        cached_tokens: int | None = None

        history = self._get_history(session_id)
        last_user = history[-2]["content"] if len(history) >= 2 else ""
        previous = venue_context(history)
        # A partial transcript, discarded turn or failed output must not turn a
        # later “yes” into permission to move. Voice completes this at SDK delivery.
        delivery = offer_delivery if offer_delivery is not None else object()
        fast = self.fast_channel.match(
            command,
            session_id=session_id,
            now=self._clock(),
            is_navigating=self._is_robot_navigating(),
            has_active_nav=self._has_active_nav_task(),
            previous=previous,
            revision=revision,
            offer_delivery=delivery,
            captured_at=captured_at,
        )
        if brake_only:
            # A truncated cancellation may have ended in “不要返航”. Never start a new leg.
            if not fast or fast.intent not in ("emergency", "stop_hold", "wake_hold", "cancel_return", "end_here"):
                return DialogueReply("noise", "incomplete_asr", lang, raw_text, normalized, "")
            if fast.intent in ("cancel_return", "end_here"):
                fast = FastMatchResult("stop_hold", self.fast_channel.nav_cancel_reply("stop_hold", lang), lang)
        # A short follow-up about check-out may refer to an explicitly stated arrival or booking.
        if fast and fast.faq_id == "checkout_unspecified" and has_stay_context(last_user):
            fast = None
        if fast is None or fast.intent in ("guide", "guide_offer"):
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

        with self._lock:
            held = self._voice_hold
        confirmed_change = False
        answer = self.fast_channel.redirect_answer(normalized)
        if waiting and proposed and proposed.hold == active.get("hold_id"):
            same_wait = (proposed.session == session_id and held == (session_id, proposed.hold)
                         and revision == self._change_revision(proposed))
            if answer or fast and fast.intent == "resume_guide":
                if (answer == "yes" and same_wait and proposed.target and proposed.revision == revision
                        and proposed.delivered_at is not None and proposed.delivered_at <= self._clock()
                        and (captured_at is None or proposed.delivered_at <= captured_at)):
                    fast = proposed.target
                    confirmed_change = True
                else:
                    fast = FastMatchResult("information_only", _ROUTE_HELD[lang], lang)
            elif fast and self.fast_channel.is_named_redirect(command, fast):
                # Restating or correcting a proposal is not a yes. The replacement
                # must get its own complete SDK delivery, even for the same POI.
                if same_wait:
                    with self._lock:
                        if self._dialogue_turn == turn:
                            self._route_change = _RouteChange(
                                session_id, proposed.owner, proposed.hold, proposed.source_revision, proposed.map_revision, fast,
                                self._clock() + self.fast_channel.confirmation_ttl, delivery,
                            )
                    fast = FastMatchResult("redirect_offer", self.fast_channel.redirect_question(fast), lang)
                else:
                    fast = FastMatchResult("information_only", _ROUTE_HELD[lang], lang)
        if (empty_return and fast and fast.intent == "guide" and fast.poi_id
                and not self.fast_channel.return_request_matches(command, fast.poi_id, fast.dining_id)):
            fast = FastMatchResult("clarify", self.fast_channel.destination_question(lang), lang)
        if held and held[0] == session_id and revision == self.state.motion_revision and (not fast or fast.intent not in (
                "stop_hold", "wake_hold", "cancel_return", "end_here", "emergency")):
            self.robot_service.notify_voice_activity(session_id, held[1])

        # Direct dialogue parity with voice: if robot is empty-returning during a non-guide/non-cancel chat,
        # brake cleanly into RETURN_PAUSED before answering (e.g. HTTP /api/dialogue/test).
        nav_mode_fn = getattr(self.robot_service, "navigation_mode", None)
        pause_return_fn = getattr(self.robot_service, "pause_return_for_chat", None)
        paused_revision = None
        if (
            callable(nav_mode_fn)
            and callable(pause_return_fn)
            and (fast is None or fast.intent not in (
                "emergency", "cancel_return", "end_here", "stop_hold", "wake_hold", "resume_guide", "resume_return",
                "stop_speech", "guide",
            ))
        ):
            try:
                if nav_mode_fn() == "returning":
                    if not self.fast_channel.is_valid_return_interception(normalized):
                        return DialogueReply("noise", "unaddressed", lang, raw_text, normalized, "")
                    braked = pause_return_fn("dialogue_intercept")
                    if braked and braked.get("stop_unconfirmed"):
                        return self.return_stop_warning(normalized, braked)
                    if (braked and braked.get("paused") and captured_revision is None
                            and braked.get("task_id") == active.get("task_id")):
                        # The voice adapter already brakes before matching. Direct text
                        # may only bind this offer to the chat stop it just initiated.
                        after_revision = self.state.motion_revision
                        after = self.state.get_active_task() or {}
                        if after.get("owner_id") == active.get("owner_id") and after.get("phase") == "RETURN_PAUSED":
                            paused_revision = after_revision
            except Exception:
                logger.exception("dialogue_return_pause_failed")

        if fast is not None:
            channel = "fast"
            intent = fast.intent
            reply = fast.reply
            if is_current and not is_current():
                return DialogueReply("noise", "superseded", lang, raw_text, normalized, "")

            active = self.state.get_active_task() or {}
            if fast.intent in ("resume_guide", "resume_return") and active.get("phase") in (
                "NAVIGATING", "STARTING", "RETURNING_ORIGIN", "DWELLING", "ARRIVED", "SPEAKING_ARRIVAL", "WAITING_CONVERSATION",
            ):
                return DialogueReply("noise", "already_guiding", lang, raw_text, normalized, "")
            if fast.intent == "resume_guide" and active.get("phase") == "RETURN_PAUSED":
                return DialogueReply("noise", "return_conversation", lang, raw_text, normalized, "")
            redirect = bool(
                active.get("phase") == "WAITING_GUEST" and active.get("kind") == "nav"
                and active.get("resume_authority") == "voice" and held == (session_id, active.get("hold_id"))
                and not brake_only and (confirmed_change or self.fast_channel.is_named_redirect(command, fast))
            )
            if confirmed_change and not redirect:
                return DialogueReply("noise", "superseded", lang, raw_text, normalized, "")
            if (waiting and fast.intent == "guide_offer" and lang == "zh"
                    and self.fast_channel.is_escort_back_command(command)
                    and active.get("resume_authority") == "voice" and held == (session_id, active.get("hold_id"))):
                # A held route must use the same one-shot change authority as any other redirect.
                self.fast_channel.pop_pending_guide(session_id, now=self._clock())
                target = FastMatchResult("guide", self.fast_channel.guide_reply("welcome_origin", lang), lang,
                                         poi_id="welcome_origin")
                with self._lock:
                    if self._dialogue_turn == turn:
                        self._route_change = _RouteChange(
                            session_id, active["owner_id"], active["hold_id"], revision,
                            str(active.get("map_revision") or ""), target,
                            self._clock() + self.fast_channel.confirmation_ttl, delivery,
                        )
                intent, reply = "redirect_offer", self.fast_channel.redirect_question(target)
            elif (fast.intent == "resume_guide" and active.get("paused_returning")
                    and active.get("phase") == "WAITING_GUEST" and active.get("resume_authority") == "voice"
                    and held == (session_id, active.get("hold_id"))
                    and self.fast_channel.requests_escort_resume(normalized)):
                intent, reply = "information_only", _RETURN_HELD[lang]
            elif (waiting or active.get("phase") == "WAITING_GUEST") and not redirect and (
                fast.intent in ("guide", "guide_offer")
                or (fast.intent == "resume_return" and not active.get("paused_returning"))
            ):
                # Do not offer a second route whose confirmation could be mistaken for "resume".
                self.fast_channel.pop_pending_guide(session_id, now=self._clock())
                location = ""
                if fast.intent == "guide_offer" and fast.poi_id not in ("welcome_origin", "luggage"):
                    fact = re.match(r"^([^?？。]+?)(?:。|\.\s|，需要我)", reply)
                    if fact:
                        location = fact[1] + ("。" if lang in ("zh", "ja") else ". ")
                authority = active.get("resume_authority")
                reply = location + (_STAFF_HOLD if authority in ("dashboard", "staff_takeover")
                                    else _EXPIRED_HOLD if authority == "expired"
                                    else _NO_WAIT if held != (session_id, active.get("hold_id"))
                                    else _ROUTE_HELD)[lang]
                intent = "information_only"
            elif fast.intent == "emergency" and self._has_active_nav_task():
                # No automatic return or resumable route during a rescue.
                call = ToolCall("cancel_guide", {"mode": "stop_hold"})
                res = self._execute_tool(call, lang=lang, session_id=session_id, async_stop=async_stop)
                tool_calls_out.append({"name": call.name, "arguments": call.arguments})
                tool_results_out.append(res)
                if not res.get("ok"):
                    reply += " " + self._failure_note(lang, res)
            elif fast.intent == "guide_offer" and fast.poi_id in ("elevator", "restaurant", "restroom", "niandai", "hecheng"):
                # A question while stopped needs directions, not a fresh offer to walk.
                active = self.state.get_active_task() or {}
                target = self.fast_channel.guide_stop(fast.poi_id)
                if (
                    active.get("kind") == "nav"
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
                if redirect and held:
                    # Only this locally matched turn may supply a wait token. It is
                    # never included in model arguments or persisted tool calls.
                    res = self.robot_service.redirect_nav(
                        fast.poi_id, lang=lang, dining_id=fast.dining_id, session_id=session_id,
                        hold_id=held[1], expected_revision=revision,
                        expected_map_revision=proposed.map_revision if confirmed_change else "",
                    )
                else:
                    res = self._execute_tool(call, lang=lang, session_id=session_id, revision=revision,
                                             return_origin=fast.return_origin)
                tool_calls_out.append({"name": call.name, "arguments": call.arguments})
                tool_results_out.append(res)
                if not res.get("ok"):
                    reply = self._failure_note(lang, res)
                elif res.get("already_here") is True:
                    reply = self.fast_channel.already_here_reply(fast.poi_id, lang, fast.dining_id)
            elif fast.intent == "gesture" and fast.gesture_id:
                call = ToolCall("perform_gesture", {"gesture_id": fast.gesture_id})
                res = self._execute_tool(call, lang=lang, session_id=session_id, revision=revision)
                tool_calls_out.append({"name": call.name, "arguments": call.arguments})
                tool_results_out.append(res)
                if not res.get("ok"):
                    reply = self._failure_note(lang, res)
            elif fast.intent in ("cancel_return", "end_here", "stop_hold", "wake_hold", "resume_guide", "resume_return"):
                if fast.intent in ("cancel_return", "end_here"):
                    call = ToolCall("cancel_guide", {"mode": "return_origin" if fast.intent == "cancel_return" else "end_here"})
                elif fast.intent in ("resume_guide", "resume_return"):
                    call = ToolCall("resume_guide", {"return_chat": True} if active.get("phase") == "RETURN_PAUSED" else {})
                else:
                    reason = "wake_word" if fast.intent == "wake_hold" else "guest_request"
                    call = ToolCall("pause_guide", {"reason": reason})
                res = self._execute_tool(
                    call, lang=lang, session_id=session_id, async_stop=async_stop, revision=revision,
                    confirmed_voice_return=waiting and fast.intent == "cancel_return"
                    and self.fast_channel.can_return_from_voice_wait(normalized),
                )
                tool_calls_out.append({"name": call.name, "arguments": call.arguments})
                tool_results_out.append(res)
                if call.name == "resume_guide":
                    if not res.get("ok"):
                        reply = self._failure_note(lang, res)
                    elif res.get("checking_return"):
                        reply = _RETURN_CHECK[lang]
                    elif res.get("phase") == "RETURNING_ORIGIN":
                        reply = _RETURN_RESUMED[lang]
                else:
                    if (change and fast.intent == "stop_hold" and not brake_only and not self.state.proactive_muted
                            and res.get("phase") in ("GUEST_STOPPING", "WAITING_GUEST")
                            and not res.get("duplicate") and not res.get("already_waiting") and res.get("hold_id")):
                        target = self.fast_channel.literal_guide(change)
                        owner_id = (res.get("owner_id")
                                    or (self.state.get_active_task() or {}).get("owner_id")
                                    or active.get("owner_id"))
                        if owner_id:
                            with self._lock:
                                if self._dialogue_turn == turn and self._voice_hold == (session_id, res["hold_id"]):
                                    self._route_change = _RouteChange(
                                        session_id, owner_id, res["hold_id"], revision,
                                        str(active.get("map_revision") or ""), target,
                                        self._clock() + self.fast_channel.confirmation_ttl, delivery,
                                    )
                    reply = self.stop_reply(fast.intent, lang, res, offer_change=bool(change))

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
                if is_current and not is_current():
                    return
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
            if is_current and not is_current():
                return DialogueReply("noise", "superseded", lang, raw_text, normalized, "")

            reply = private_text(reply)
            if gaps and reply != self.slow_channel.timeout_reply(lang):
                reply = guard_unverified_reply(reply, gaps, lang)
            if checkout:
                reply = guard_checkout_reply(reply, self.fast_channel.checkout_reply(lang))
            prepared_calls = self._prepare_slow_tool_calls(calls)
            plans = [call for call in prepared_calls if call.name == "guide_to"]
            validation_rejected = False
            if len(plans) > 1 or any(call.name == "guide_tour" for call in calls):
                prepared_calls = []
                intent = "clarify"
                reply = self.fast_channel.destination_question(lang)
                validation_rejected = True
            elif ((not plans and _DEPARTURE.search(reply))
                    or any(not self.fast_channel.allows_navigation(normalized, c) for c in plans)
                    or (empty_return and any(not self.fast_channel.return_request_matches(
                        command, c.arguments["poi_id"],
                    ) for c in plans))
                    or any(c.name in ("cancel_guide", "pause_guide", "resume_guide") for c in calls)
                    or any(not self.fast_channel.allows_other_motion(normalized, c) for c in prepared_calls)):
                logger.warning("dialogue_navigation_rejected plan_count=%d", len(plans))
                # Reject the entire plan, including any simultaneous gesture. Never auto-substitute a POI.
                prepared_calls = []
                intent = "clarify"
                reply = GUIDE_BLOCKED[lang]
                validation_rejected = True
            executed: list[tuple[ToolCall, dict[str, Any]]] = []
            nav_started_moving = False
            for call in prepared_calls:
                if is_current and not is_current():
                    return DialogueReply("noise", "superseded", lang, raw_text, normalized, "")
                if call.name in ("trigger_ota", "escalate_staff"):
                    reason = private_text(str(call.arguments.get("reason") or ""))
                    call = ToolCall(call.name, {"reason": reason})
                if call.name == "perform_gesture" and nav_started_moving:
                    logger.info("skip_gesture_while_nav_moving gesture_id=%s", call.arguments.get("gesture_id"))
                    continue
                res = self._execute_tool(call, lang=lang, session_id=session_id, revision=revision)
                if call.name == "guide_to" and res.get("ok") and res.get("already_here") is not True:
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
                    if call.name in ("guide_to", "perform_gesture") and not res.get("ok"):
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
            if on_delta and reply:
                if not emitted_any:
                    on_delta(reply)
                elif validation_rejected:
                    on_delta(f" {reply}")

        # Deterministic post-reply OTA trigger for clear praise/thanks/farewell.
        any_tool_failed = any(not bool(res.get("ok")) for res in tool_results_out)
        if (
            intent not in ("emergency", "clarify", "information_only", "cancel_return", "end_here", "stop_hold", "wake_hold", "resume_guide", "resume_return",
                           "stop_speech", "guide", "guide_offer", "guide_to")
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

        if intent not in ("emergency", "stop_hold", "wake_hold", "cancel_return", "end_here"):
            self._update_dialogue_head_screen(
                lang=lang,
                reply=reply,
                tool_calls_out=tool_calls_out,
                tool_results_out=tool_results_out,
            )

        # Refresh chat activity / farewell hint on RobotService unless this turn started a new guide leg.
        started_moving_guide = any(
            tc.get("name") == "guide_to" and bool(res.get("ok")) and res.get("already_here") is not True
            for tc, res in zip(tool_calls_out, tool_results_out)
        )
        note_activity_fn = getattr(self.robot_service, "note_chat_activity", None)
        if not started_moving_guide and callable(note_activity_fn):
            try:
                is_farewell = (
                    self.fast_channel.is_farewell_only(normalized)
                    and intent not in ("guide", "guide_offer")
                )
                note_activity_fn(is_farewell=is_farewell)
            except Exception:
                logger.debug("dialogue_note_chat_activity_failed")

        elapsed_ms = (time.perf_counter() - started) * 1000
        if private_emergency:
            raw_text = normalized = "自助入住陪护 · 紧急求助"
        self._append_history(session_id, normalized, reply)
        def persist_turn() -> None:
            self.db.record_dialogue_turn(
                session_id=session_id, lang=lang, channel=channel, user_text=raw_text,
                normalized_text=normalized, intent=intent, tool_calls=tool_calls_out,
                reply_text=reply, elapsed_ms=elapsed_ms, cached_tokens=cached_tokens,
            )
            self.state.publish_event("dialogue", "turn_completed", {
                "channel": channel, "intent": intent, "lang": lang, "elapsed_ms": round(elapsed_ms, 2),
                "cached_tokens": cached_tokens, "tool_calls": tool_calls_out,
            })

        if intent in ("emergency", "stop_hold", "wake_hold", "cancel_return", "end_here"):
            # A busy SQLite writer must not delay a safety reply or the next audio callback.
            if async_stop:
                self.robot_service.defer_stop_notification(persist_turn)
            else:
                try:
                    persist_turn()
                except Exception:
                    logger.exception("dialogue_stop_persistence_failed")
        else:
            persist_turn()
        if (intent == "guide_offer" and offer_delivery is None and (is_current is None or is_current())
                and (paused_revision or revision) == self.state.motion_revision):
            self.fast_channel.mark_offer_delivered(session_id, delivery, now=self._clock(), paused_revision=paused_revision)
        if (offer_delivery is None and not async_stop and (is_current is None or is_current())
                and (intent == "redirect_offer" or change and intent == "stop_hold")):
            self.mark_change_delivered(delivery, reply)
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
