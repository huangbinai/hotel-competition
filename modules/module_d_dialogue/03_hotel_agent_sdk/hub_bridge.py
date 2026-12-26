"""Lightweight standard-library bridge between Module D and Hub + Module C."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import queue
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Callable
from uuid import uuid4

logger = logging.getLogger(__name__)
CN_TZ = timezone(timedelta(hours=8))

DEFAULT_DIALOGUE_PUSH_URL = "http://127.0.0.1:8080/api/hub/events/dialogue"
DEFAULT_OTA_WEBHOOK_URL = ""
DEFAULT_NAV_REQUEST_URL = "http://127.0.0.1:8080/api/hub/events/nav-request"
DEFAULT_NAV_CANCEL_URL = "http://127.0.0.1:8080/api/hub/events/nav-cancel"

OTA_SPOKEN_SUFFIX = {
    "zh": "离店后，欢迎在原预订平台分享真实入住体验。酒店礼遇详情请咨询前台。",
    "en": "After checkout, you can share an honest review on your original booking platform. Ask the front desk about guest benefits.",
    "ja": "チェックアウト後は、ご予約のサイトにて率直なご感想をお聞かせください。特典についてはフロントまでお問い合わせください。",
    "ko": "체크아웃 후 예약하신 플랫폼에서 솔직한 투숙 후기를 남겨 주세요. 혜택은 프런트 데스크에 문의해 주세요.",
}
CHECKIN_COMPLETE_SPEECH = {
    "zh": "房卡已顺利办好，祝您入住愉快！" + OTA_SPOKEN_SUFFIX["zh"],
    "en": "Your room card is ready. Enjoy your stay! " + OTA_SPOKEN_SUFFIX["en"],
    "ja": "ルームキーのお受け取りが完了いたしました。" + OTA_SPOKEN_SUFFIX["ja"],
    "ko": "객실 카드 발급이 완료되었습니다! " + OTA_SPOKEN_SUFFIX["ko"],
}

VALID_TRIGGER_TYPES = frozenset(
    {"proactive_vision", "wake_word", "multi_turn", "audio2llm", "asr2llm"}
)
VALID_LANGS = frozenset({"zh", "en", "ja", "ko"})

# Aligned with contracts/checkin_fsm.schema.json (10 states) and 04_特殊场景话术库_入住引导_梯控_OTA.md.
# Robots only guide and soothe; never handle payments, ID verification, or card issuance.
CHECKIN_FSM_SPEECH_MAP: dict[str, dict[str, Any]] = {
    "ARRIVED": {
        "d_speech_key": "STEP_0_ARRIVED",
        "a_gesture": "kiosk_screen",
        "trigger_ota": False,
        "create_front_desk_alert": False,
        "speech": {
            "zh": "忆客智能自助入住机就在这里！请您先在屏幕点击“有预订入住”或“团队入住”，接下来按提示依次放身份证、人脸核验和取房卡。",
            "en": "Here is the Yike self-check-in kiosk. Please tap 'Reservation Check-in' or 'Group Check-in' on the screen first, then follow the steps for ID scan, face verification, and key card pickup.",
            "ja": "こちらがセルフチェックイン機です。まず画面の「予約ありチェックイン」または「団体チェックイン」をタップし、身分証の読み取り、顔認証、カード受け取りの順にお進みください。",
            "ko": "여기가 셀프 체크인 기기입니다. 먼저 화면에서 '예약 체크인' 또는 '단체 체크인'을 누르신 뒤 신분증 인식, 얼굴 인증, 카드 수령 순서로 진행해 주세요.",
        },
    },
    "WAIT_ID": {
        "d_speech_key": "STEP_1_ID_CARD",
        "a_gesture": "id_reader",
        "trigger_ota": False,
        "create_front_desk_alert": False,
        "speech": {
            "zh": "第一步，请将您的二代身份证平放在下方蓝色读卡感应区，保持两秒左右，听到提示音就可以拿开。",
            "en": "Step 1: Please place your ID card flat on the blue reader area below for about two seconds until you hear a beep.",
            "ja": "ステップ1です。下の青い読み取りエリアに身分証を約2秒間平らに置き、合図音が鳴ったらお取りください。",
            "ko": "1단계입니다. 아래 파란색 리더기 위에 신분증을 약 2초간 올려 두셨다가 안내음이 나면 떼어 주세요.",
        },
    },
    "WAIT_FACE": {
        "d_speech_key": "STEP_2_FACE_VERIFY",
        "a_gesture": "camera",
        "trigger_ota": False,
        "create_front_desk_alert": False,
        "speech": {
            "zh": "身份证读取成功！第二步，请您正对上方摄像头摘下口罩和墨镜，保持微笑完成实名核验。",
            "en": "ID read successfully! Step 2: Please face the camera above without a mask or sunglasses to complete identity verification.",
            "ja": "読み取りが完了しました。ステップ2は、マスクやサングラスを外して上のカメラに正面をお向けください。",
            "ko": "신분증 인식이 완료되었습니다. 2단계로 마스크와 선글라스를 벗고 위쪽 카메라를 정면으로 바라봐 주세요.",
        },
    },
    "PAY_NOTICE": {
        "d_speech_key": "STEP_3_PAY_NOTICE",
        "a_gesture": "step_back_privacy",
        "trigger_ota": False,
        "create_front_desk_alert": False,
        "speech": {
            "zh": "接下来如需支付房费或押金，请您直接在自助机屏幕扫码完成，资金结算全程由酒店设备安全处理。",
            "en": "If room payment or a deposit is needed, please scan directly on the kiosk screen. All payments are handled securely by the kiosk.",
            "ja": "お支払いやデポジットが必要な場合は、キオスク画面のQRコードから直接お支払いください。",
            "ko": "객실 요금이나 보증금 결제가 필요한 경우 키오스크 화면에서 직접 스캔해 결제해 주세요.",
        },
    },
    "ISSUE_CARD": {
        "d_speech_key": "STEP_4_ISSUE_CARD",
        "a_gesture": "card_slot",
        "trigger_ota": False,
        "create_front_desk_alert": False,
        "speech": {
            "zh": "核验完成！第三步，房卡正在制作中，请稍候片刻，看到出卡口亮灯后即可取走您的房卡，祝您入住愉快！",
            "en": "Verification complete! Step 3: Your key card is being issued—please wait a moment and take it when the card slot lights up.",
            "ja": "認証が完了しました。ステップ3としてカードキーを発行しております。ランプが点灯しましたらお受け取りください。",
            "ko": "인증이 완료되었습니다. 3단계로 객실 카드가 발급 중이니 잠시 후 배출구에 불이 들어오면 카드를 챙겨 주세요.",
        },
    },
    "DONE": {
        "d_speech_key": "checkin_done",
        "a_gesture": "wave_hands",
        "trigger_ota": True,
        "create_front_desk_alert": False,
        "speech": CHECKIN_COMPLETE_SPEECH,
    },
    "ERR_RETRY": {
        "d_speech_key": "ERR_RETRY",
        "a_gesture": "apology",
        "trigger_ota": False,
        "create_front_desk_alert": False,
        "speech": {
            "zh": "没关系，刚刚可能光线或角度有点偏，麻烦您稍微调整一下位置再试一次，我在这里陪着您。",
            "en": "No worries—the angle or lighting may have been slightly off. Please adjust your position and try once more; I am right here with you.",
            "ja": "ご心配いりません。角度や光の加減かもしれませんので、少し位置を調整してもう一度お試しください。",
            "ko": "괜찮습니다. 빛이나 각도가 조금 어긋났을 수 있으니 위치를 살짝 조정해 다시 한 번 시도해 주세요.",
        },
    },
    "ERR_CARD_EMPTY": {
        "d_speech_key": "ERR_ESCALATE_HUMAN",
        "a_gesture": "apology",
        "trigger_ota": False,
        "create_front_desk_alert": True,
        "speech": {
            "zh": "非常抱歉让您久等了！当前房卡机可能暂时缺卡，我已经立刻通知前台工作人员过来为您优先办理，请您稍候片刻。",
            "en": "Sorry for the wait! The kiosk appears out of key cards—I have notified our front desk staff to assist you right away.",
            "ja": "お待たせして申し訳ございません。カードキーの在庫が切れているため、すぐにフロントスタッフを呼びましたので少々お待ちください。",
            "ko": "기다리게 해 드려 죄송합니다! 기기에 객실 카드가 부족해 즉시 프런트 직원을 호출했으니 잠시만 기다려 주세요.",
        },
    },
    "ERR_POLICY_BLOCK": {
        "d_speech_key": "ERR_POLICY_BLOCK",
        "a_gesture": "point_front_desk",
        "trigger_ota": False,
        "create_front_desk_alert": False,
        "speech": {
            "zh": "非常理解您的需求，不过按照住宿实名和财务规范，实名核验、一人一证登记和收银必须由您本人在自助设备或前台完成，机器人不能代办，我可以带您去前台快速处理。",
            "en": "I understand, but by hotel policy and regulations, ID verification, per-guest registration, and payments must be completed by you at the kiosk or front desk. I can guide you to the front desk right away.",
            "ja": "恐れ入りますが、規定によりご本人確認やご精算はキオスクまたはフロントでお客様ご自身にお手続きいただく必要がございます。フロントまでご案内いたします。",
            "ko": "규정상 실명 확인, 1인 1신분증 등록 및 결제는 기기나 프런트에서 직접 진행하셔야 하며 로봇이 대행할 수 없습니다. 프런트로 안내해 드릴까요?",
        },
    },
    "ERR_ESCALATE_HUMAN": {
        "d_speech_key": "ERR_ESCALATE_HUMAN",
        "a_gesture": "apology",
        "trigger_ota": False,
        "create_front_desk_alert": True,
        "speech": {
            "zh": "非常抱歉让您久等了！当前设备读取遇到一点小状况，我已经立刻通知前台工作人员过来为您优先办理，请您稍坐片刻，马上就好！",
            "en": "Sorry for the inconvenience! Our kiosk needs staff assistance—I have alerted the front desk team to help you immediately.",
            "ja": "ご不便をおかけして申し訳ございません。フロントスタッフへ優先対応を連絡いたしましたので、そのまま少々お待ちください。",
            "ko": "불편을 드려 죄송합니다! 현재 기기 확인을 위해 프런트 직원에게 즉시 우선 지원을 요청했으니 잠시만 기다려 주세요.",
        },
    },
}


def now_iso() -> str:
    """Return current ISO-8601 timestamp with +08:00 offset."""
    return datetime.now(CN_TZ).isoformat(timespec="seconds")


def opaque_id(prefix: str, *parts: str) -> str:
    """Keep identifiers stable for retries without exposing SDK identifiers."""
    encoded = json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return f"{prefix}_{hashlib.sha256(encoded).hexdigest()[:24]}"


def measured_first_audio(value: float | None) -> float | None:
    """Missing or invalid measurements must not appear as zero-latency samples."""
    if value is None or isinstance(value, bool):
        return None
    ms = float(value)
    return round(ms, 1) if math.isfinite(ms) and ms >= 0 else None


def build_dialogue_metrics_event(
    *,
    event_id: str,
    session_id: str,
    lang: str,
    route: str,
    demand_category: str,
    resolved: bool,
    wakeup_to_first_audio_ms: float | None = None,
    total_elapsed_ms: float,
    trigger_type: str = "asr2llm",
    nav_poi_hint: str | None = None,
    ota_triggered: bool = False,
    escalated_to_human: bool = False,
    timestamp: str | None = None,
) -> dict[str, Any]:
    """Build a contracts/events.schema.json-compliant dialogue_turn_metrics envelope."""
    norm_lang = lang if lang in VALID_LANGS else "zh"
    norm_trigger = trigger_type if trigger_type in VALID_TRIGGER_TYPES else "asr2llm"
    first_audio_ms = measured_first_audio(wakeup_to_first_audio_ms)
    total_ms = max(0.0, round(float(total_elapsed_ms), 1))
    status = "escalated" if escalated_to_human else ("succeeded" if resolved else "failed")

    return {
        "event_id": event_id,
        "event_type": "dialogue_turn_metrics",
        "source_module": "module_d",
        "timestamp": timestamp or now_iso(),
        "session_id": session_id,
        "task_id": None,
        "status": status,
        "elapsed_ms": total_ms,
        "payload": {
            "trigger_type": norm_trigger,
            "lang": norm_lang,
            "wakeup_to_first_audio_ms": first_audio_ms,
            "total_elapsed_ms": total_ms,
            "route": str(route),
            "demand_category": str(demand_category),
            "nav_poi_hint": nav_poi_hint,
            "ota_triggered": bool(ota_triggered),
            "resolved": bool(resolved),
            "escalated_to_human": bool(escalated_to_human),
        },
    }


def build_ota_screen_event(
    *,
    action: str = "SHOW_OTA_QR",
    lang: str = "zh",
    duration_sec: int = 30,
    trigger_source: str = "manual_demo",
    session_id: str | None = None,
    title: str | None = None,
    subtitle: str | None = None,
    countdown_sec: int | None = None,
    spoken_text: str = "",
    timestamp: str | None = None,
    event_id: str | None = None,
) -> dict[str, Any]:
    """Build a contracts/events.schema.json-compliant ui_screen_action envelope."""
    norm_lang = lang if lang in VALID_LANGS else "zh"
    norm_action = action if action in {"SHOW_OTA_QR", "SHOW_EVENT_BANNER", "SHOW_COUNTDOWN", "IDLE"} else "SHOW_OTA_QR"
    return {
        "event_id": event_id or f"ota_{uuid4().hex[:16]}",
        "event_type": "ui_screen_action",
        "source_module": "module_d",
        "timestamp": timestamp or now_iso(),
        "session_id": session_id,
        "task_id": None,
        "status": "in_progress" if norm_action != "IDLE" else "succeeded",
        "elapsed_ms": None,
        "payload": {
            "action": norm_action,
            "lang": norm_lang,
            "duration_sec": max(1, int(duration_sec)),
            "title": title,
            "subtitle": subtitle,
            "countdown_sec": countdown_sec,
            "trigger_source": trigger_source,
            "spoken_text": spoken_text,
        },
    }


def build_nav_request_event(
    *,
    poi_id: str,
    poi_name: str,
    session_id: str,
    lang: str = "zh",
    dispatch_requested: bool = False,
    origin_return_confirmed: bool = False,
    event_id: str | None = None,
    timestamp: str | None = None,
) -> dict[str, Any]:
    """Only an explicit request with a stable turn identifier may request motion."""
    norm_lang = lang if lang in VALID_LANGS else "zh"
    payload: dict[str, Any] = {
        "poi_id": poi_id,
        "poi_name": poi_name,
        "nav_status": "STARTED",
        "dispatch_requested": dispatch_requested is True and bool(event_id),
        "lang": norm_lang,
        "reason": f"dialogue_nav_intent:{norm_lang}",
    }
    if origin_return_confirmed is True and poi_id == "welcome_origin":
        payload["origin_return_confirmed"] = True
    return {
        "event_id": event_id or f"navreq_{uuid4().hex[:16]}",
        "event_type": "nav_task_event",
        "source_module": "module_d",
        "timestamp": timestamp or now_iso(),
        "session_id": session_id,
        "task_id": None,
        "status": "started",
        "elapsed_ms": None,
        "payload": payload,
    }


def build_nav_cancel_event(
    *,
    action: str,
    session_id: str,
    lang: str = "zh",
    event_id: str | None = None,
    timestamp: str | None = None,
) -> dict[str, Any]:
    """Build a Hub nav-cancel event for dual-semantic voice cancel/hold."""
    norm_lang = lang if lang in VALID_LANGS else "zh"
    norm_action = action if action in {"cancel_and_return", "stop_hold"} else "stop_hold"
    return {
        "event_id": event_id or f"navcan_{uuid4().hex[:16]}",
        "event_type": "nav_task_event",
        "source_module": "module_d",
        "timestamp": timestamp or now_iso(),
        "session_id": session_id,
        "task_id": None,
        "status": "cancelled",
        "elapsed_ms": None,
        "payload": {
            "action": norm_action,
            "lang": norm_lang,
            "reason": f"dialogue_{norm_action}:{norm_lang}",
        },
    }


class DialogueControlState:
    """Thread-safe runtime state for Hub->D proactive mute and Challenge 2 FSM hooks."""

    def __init__(
        self,
        *,
        on_checkin_fsm: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._proactive_muted: bool = False
        self._mute_epoch = 0
        self._mute_reason: str = ""
        self._program_id: str | None = None
        self._updated_at: str = now_iso()
        self._last_checkin_event: dict[str, Any] | None = None
        self._on_checkin_fsm = on_checkin_fsm

    @property
    def guide_mute_state(self) -> tuple[bool, int]:
        """Local generation also catches a mute/unmute cycle between two turns."""
        with self._lock:
            return self._proactive_muted, self._mute_epoch

    @property
    def proactive_muted(self) -> bool:
        with self._lock:
            return self._proactive_muted

    def set_proactive_mute(
        self,
        muted: bool,
        *,
        reason: str = "",
        program_id: str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            if self._proactive_muted != bool(muted):
                self._mute_epoch += 1
            self._proactive_muted = bool(muted)
            self._mute_reason = str(reason or "")
            self._program_id = program_id
            self._updated_at = now_iso()
            return self._snapshot_locked()

    def get_proactive_mute(self) -> dict[str, Any]:
        with self._lock:
            return self._snapshot_locked()

    def get_last_checkin_event(self) -> dict[str, Any] | None:
        with self._lock:
            return dict(self._last_checkin_event) if self._last_checkin_event else None

    def _snapshot_locked(self) -> dict[str, Any]:
        return {
            "proactive_muted": self._proactive_muted,
            "reason": self._mute_reason,
            "program_id": self._program_id,
            "updated_at": self._updated_at,
        }

    def handle_checkin_fsm(
        self,
        state: str,
        *,
        session_id: str = "external",
        lang: str = "zh",
        retry_count: int = 0,
        detail: str | None = None,
    ) -> dict[str, Any]:
        """Resolve Challenge 2 FSM speech & gesture cues for the given state."""
        spec = CHECKIN_FSM_SPEECH_MAP.get(state)
        if spec is None:
            raise ValueError(f"Unsupported checkin_fsm state: {state!r}")
        norm_lang = lang if lang in VALID_LANGS else "zh"
        speech = spec["speech"].get(norm_lang) or spec["speech"]["zh"]
        record = {
            "event": "checkin_fsm_state",
            "session_id": str(session_id or "external"),
            "state": state,
            "retry_count": max(0, int(retry_count)),
            "lang": norm_lang,
            "d_speech_key": spec["d_speech_key"],
            "a_gesture": spec["a_gesture"],
            "speech_text": speech,
            "ota_triggered": bool(spec["trigger_ota"]),
            "escalated_to_human": bool(spec["create_front_desk_alert"]),
            "detail": detail,
            "timestamp": now_iso(),
        }
        with self._lock:
            self._last_checkin_event = dict(record)
        if self._on_checkin_fsm is not None:
            try:
                self._on_checkin_fsm(record)
            except Exception:  # noqa: BLE001
                logger.exception("on_checkin_fsm_callback_failed state=%s", state)
        return record


def _derive_nav_cancel_url(nav_request_url: str) -> str:
    url = nav_request_url.strip()
    if not url:
        return ""
    if url.endswith("/nav-request"):
        return url[: -len("/nav-request")] + "/nav-cancel"
    return ""


class HubBridge:
    """Non-blocking background HTTP dispatcher from Module D to Hub."""

    def __init__(
        self,
        *,
        dialogue_push_url: str = DEFAULT_DIALOGUE_PUSH_URL,
        ota_webhook_url: str = DEFAULT_OTA_WEBHOOK_URL,
        nav_request_url: str = DEFAULT_NAV_REQUEST_URL,
        nav_cancel_url: str | None = None,
        ingest_token: str = "",
        timeout_sec: float = 2.0,
        max_queue_size: int = 256,
    ) -> None:
        self.dialogue_push_url = dialogue_push_url.strip()
        self.ota_webhook_url = ota_webhook_url.strip()
        self.nav_request_url = nav_request_url.strip()
        self.nav_cancel_url = (
            nav_cancel_url.strip()
            if nav_cancel_url is not None
            else _derive_nav_cancel_url(self.nav_request_url)
        )
        self.ingest_token = ingest_token.strip()
        self.timeout_sec = max(0.1, float(timeout_sec))

        self._queue: queue.Queue[tuple[str, dict[str, Any]] | None] = queue.Queue(
            maxsize=max(8, int(max_queue_size))
        )
        self._stop_event = threading.Event()
        self._worker: threading.Thread | None = None
        self._lock = threading.Lock()
        self.sent_count: int = 0
        self.failed_count: int = 0
        self.dropped_count: int = 0

    @classmethod
    def from_env(cls) -> "HubBridge":
        dialogue_url = os.getenv("DIALOGUE_METRICS_PUSH_URL", DEFAULT_DIALOGUE_PUSH_URL).strip()
        ota_url = os.getenv("OTA_SCREEN_WEBHOOK_URL", DEFAULT_OTA_WEBHOOK_URL).strip()
        nav_url = os.getenv("HUB_NAV_REQUEST_URL", DEFAULT_NAV_REQUEST_URL).strip()
        raw_cancel = os.getenv("HUB_NAV_CANCEL_URL")
        nav_cancel_url = (raw_cancel.strip() or None) if raw_cancel is not None else None
        ingest_token = os.getenv("HUB_INGEST_TOKEN", "").strip()
        try:
            timeout = float(os.getenv("HUB_PUSH_TIMEOUT_SEC", "2.0"))
        except ValueError:
            timeout = 2.0
        return cls(
            dialogue_push_url=dialogue_url,
            ota_webhook_url=ota_url,
            nav_request_url=nav_url,
            nav_cancel_url=nav_cancel_url,
            ingest_token=ingest_token,
            timeout_sec=timeout,
        )

    def _ensure_worker(self) -> None:
        with self._lock:
            if self._stop_event.is_set():
                return
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(
                    target=self._run_worker,
                    name="module-d-hub-bridge",
                    daemon=True,
                )
                self._worker.start()

    def _enqueue(self, url: str, payload: dict[str, Any]) -> bool:
        if not url or self._stop_event.is_set():
            return False
        self._ensure_worker()
        item = (url, payload)
        try:
            self._queue.put_nowait(item)
        except queue.Full:
            try:
                self._queue.get_nowait()
                self._queue.task_done()
                with self._lock:
                    self.dropped_count += 1
            except queue.Empty:
                pass
            try:
                self._queue.put_nowait(item)
            except queue.Full:
                with self._lock:
                    self.dropped_count += 1
                return False
        return True

    def push_dialogue_metrics(self, event: dict[str, Any]) -> bool:
        return self._enqueue(self.dialogue_push_url, event)

    def push_ota_screen(self, event: dict[str, Any]) -> bool:
        return self._enqueue(self.ota_webhook_url, event)

    def push_nav_request(self, event: dict[str, Any]) -> bool:
        return self._enqueue(self.nav_request_url, event)

    def push_nav_cancel(self, event: dict[str, Any]) -> bool:
        return self._enqueue(self.nav_cancel_url, event)

    def dispatch_nav_request_sync(
        self,
        event: dict[str, Any],
        *,
        timeout_sec: float | None = None,
    ) -> dict[str, Any]:
        """Synchronously dispatch a confirmed nav request to Hub and return its ACK."""
        if not self.nav_request_url:
            return {"ok": False, "dispatched": False, "reason": "hub_disabled", "task_id": None}
        timeout = max(0.2, float(timeout_sec if timeout_sec is not None else self.timeout_sec))
        data = json.dumps(event, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.ingest_token:
            headers["X-Hub-Token"] = self.ingest_token
        req = urllib.request.Request(
            self.nav_request_url,
            data=data,
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status = int(getattr(resp, "status", 200))
                raw = resp.read()
            if not (200 <= status < 300):
                with self._lock:
                    self.failed_count += 1
                logger.warning("hub_nav_sync_non_2xx status=%s", status)
                return {"ok": False, "dispatched": False, "reason": "hub_unreachable", "task_id": None}
            body = json.loads(raw.decode("utf-8")) if raw else {}
            if not isinstance(body, dict):
                raise ValueError("hub response is not a JSON object")
            with self._lock:
                self.sent_count += 1
            return {
                "ok": bool(body.get("ok", True)),
                "dispatched": body.get("dispatched") is True,
                "reason": body.get("reason"),
                "task_id": body.get("task_id"),
            }
        except TimeoutError:
            with self._lock:
                self.failed_count += 1
            logger.warning("hub_nav_sync_timeout timeout_sec=%.2f", timeout)
            return {"ok": False, "dispatched": False, "reason": "hub_timeout", "task_id": None}
        except (urllib.error.URLError, urllib.error.HTTPError, OSError, ValueError) as exc:
            with self._lock:
                self.failed_count += 1
            if isinstance(getattr(exc, "reason", None), TimeoutError):
                logger.warning("hub_nav_sync_timeout timeout_sec=%.2f", timeout)
                return {"ok": False, "dispatched": False, "reason": "hub_timeout", "task_id": None}
            logger.warning("hub_nav_sync_failed error_type=%s", type(exc).__name__)
            return {"ok": False, "dispatched": False, "reason": "hub_unreachable", "task_id": None}

    def dispatch_nav_cancel_sync(
        self,
        event: dict[str, Any],
        *,
        timeout_sec: float | None = None,
    ) -> dict[str, Any]:
        """Synchronously dispatch a nav-cancel event to Hub and return its confirmation."""
        if not self.nav_cancel_url:
            return {"ok": False, "cancelled": False, "return_origin": False, "reason": "hub_disabled"}
        timeout = max(0.2, float(timeout_sec if timeout_sec is not None else self.timeout_sec))
        data = json.dumps(event, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.ingest_token:
            headers["X-Hub-Token"] = self.ingest_token
        req = urllib.request.Request(
            self.nav_cancel_url,
            data=data,
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status = int(getattr(resp, "status", 200))
                raw = resp.read()
            if not (200 <= status < 300):
                with self._lock:
                    self.failed_count += 1
                logger.warning("hub_nav_cancel_sync_non_2xx status=%s", status)
                return {"ok": False, "cancelled": False, "return_origin": False, "reason": "hub_unreachable"}
            body = json.loads(raw.decode("utf-8")) if raw else {}
            if not isinstance(body, dict):
                raise ValueError("hub response is not a JSON object")
            with self._lock:
                self.sent_count += 1
            return {
                "ok": bool(body.get("ok", True)),
                "cancelled": body.get("cancelled") is True,
                "return_origin": body.get("return_origin") is True,
                "reason": body.get("reason"),
            }
        except TimeoutError:
            with self._lock:
                self.failed_count += 1
            logger.warning("hub_nav_cancel_sync_timeout timeout_sec=%.2f", timeout)
            return {"ok": False, "cancelled": False, "return_origin": False, "reason": "hub_timeout"}
        except (urllib.error.URLError, urllib.error.HTTPError, OSError, ValueError) as exc:
            with self._lock:
                self.failed_count += 1
            if isinstance(getattr(exc, "reason", None), TimeoutError):
                logger.warning("hub_nav_cancel_sync_timeout timeout_sec=%.2f", timeout)
                return {"ok": False, "cancelled": False, "return_origin": False, "reason": "hub_timeout"}
            logger.warning("hub_nav_cancel_sync_failed error_type=%s", type(exc).__name__)
            return {"ok": False, "cancelled": False, "return_origin": False, "reason": "hub_unreachable"}

    def _post_json(self, url: str, payload: dict[str, Any]) -> bool:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.ingest_token:
            headers["X-Hub-Token"] = self.ingest_token
        req = urllib.request.Request(
            url,
            data=data,
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
                status = getattr(resp, "status", 200)
                if 200 <= int(status) < 300:
                    with self._lock:
                        self.sent_count += 1
                    return True
                logger.warning("hub_push_non_2xx status=%s", status)
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as exc:
            logger.warning("hub_push_failed error_type=%s", type(exc).__name__)
        with self._lock:
            self.failed_count += 1
        return False

    def _run_worker(self) -> None:
        while True:
            item = self._queue.get()
            try:
                if item is None:
                    return
                url, payload = item
                self._post_json(url, payload)
            except Exception as exc:  # noqa: BLE001
                logger.error("hub_bridge_worker_error error_type=%s", type(exc).__name__)
            finally:
                self._queue.task_done()

    def flush(self, timeout: float = 3.0) -> bool:
        """Wait until queued items are processed (bounded by timeout)."""
        deadline = datetime.now(CN_TZ).timestamp() + max(0.05, float(timeout))
        while self._queue.unfinished_tasks > 0:
            if datetime.now(CN_TZ).timestamp() >= deadline:
                return False
            threading.Event().wait(0.01)
        return True

    def stop(self, timeout: float = 2.0) -> None:
        """Stop the background worker cleanly."""
        self._stop_event.set()
        worker = self._worker
        if worker is not None and worker.is_alive():
            try:
                self._queue.put_nowait(None)
            except queue.Full:
                pass
            worker.join(timeout=timeout)
        self._worker = None
