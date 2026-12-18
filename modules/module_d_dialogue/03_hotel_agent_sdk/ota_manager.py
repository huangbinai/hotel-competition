from __future__ import annotations

import json
import logging
import os
import queue
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from hub_bridge import DialogueControlState, HubBridge, build_ota_screen_event, opaque_id
from metrics_logger import detect_language

logger = logging.getLogger(__name__)
CN_TZ = timezone(timedelta(hours=8))

STATIC_DIR = Path(__file__).resolve().parent / "static"
QR_DIR = STATIC_DIR / "qr"

# 服务结束 / 道谢告别关键词（四语）
_SERVICE_END_KEYWORDS: tuple[str, ...] = (
    # 中文
    "谢谢",
    "感谢",
    "多谢",
    "再见",
    "拜拜",
    "先走了",
    "知道了",
    "明白了",
    "清楚了",
    "帮大忙",
    "辛苦了",
    "好的好的",
    "没问题了",
    "不用了",
    "够了",
    # 英文
    "thank",
    "thanks",
    "goodbye",
    "bye",
    "see you",
    "appreciate",
    "that's all",
    "thats all",
    "great help",
    # 日文
    "ありがとう",
    "感謝",
    "さようなら",
    "バイバイ",
    "わかりました",
    "助かりました",
    "たすかりました",
    # 韩文
    "감사",
    "고맙",
    "고마워",
    "안녕히",
    "알겠",
    "도움",
    "수고",
)

# 客人主动询问好评/评价激励关键词（首轮也直接触发大屏）
_EXPLICIT_OTA_KEYWORDS: tuple[str, ...] = (
    "好评",
    "评价",
    "五星",
    "打分",
    "携程",
    "美团",
    "大众点评",
    "点评",
    "激励",
    "小礼品",
    "review",
    "rating",
    "5-star",
    "five star",
    "trip.com",
    "ctrip",
    "レビュー",
    "ひょうか",
    "리뷰",
    "별점",
)

# 回复中已包含 OTA 好评引导的判定词（避免重复拼接口播）
_REPLY_HAS_OTA_KEYWORDS: tuple[str, ...] = (
    "好评",
    "五星",
    "评价",
    "二维码",
    "5-star",
    "five-star",
    "review",
    "qr code",
    "レビュー",
    "ごひょうか",
    "キューアール",
    "리뷰",
    "별점",
    "큐알",
)

# 确定性兜底口播话术（日语 100% 纯假名零汉字防 TTS 串中文，韩语零汉字）
OTA_SPOKEN_SUFFIX: dict[str, str] = {
    "zh": "如果您对今天的服务还满意，欢迎扫描大屏上的二维码为我们点亮五星好评，凭截图可在前台领取酒店专属小礼遇。",
    "en": "If you enjoyed our service today, feel free to scan the screen QR code for a 5-star review and show your screenshot at the front desk for a complimentary hotel thank-you gift.",
    "ja": "ほんじつの ごあんないに ごまんぞくいただけましたら、がめんの キューアールコードから ごひょうかを おねがいいたします。フロントにて ささやかな おれいのしなを ごよういしております。",
    "ko": "오늘 서비스가 만족스러우셨다면 화면의 큐알코드로 별점 오점 리뷰를 남겨 주시고 프런트에서 소정의 감사 선물을 받아 가세요.",
}

# 外部任务完成（如 A 带路到达 / 挑战 2 自助机取卡完成）的标准播报语
SERVICE_COMPLETE_SPEECH: dict[str, dict[str, str]] = {
    "checkin_done": {
        "zh": "房卡已顺利办好，祝您在嘉兴南湖雷迪森酒店入住愉快！欢迎扫描大屏二维码留下五星好评，凭截图可在前台领取专属小礼遇。",
        "en": "Your room card is ready—welcome to Landison Hotel Jiaxing Nanhu! Feel free to scan the screen QR code for a 5-star review and collect a thank-you gift at the front desk.",
        "ja": "ルームキーの おうけとりが かんりょういたしました。がめんの キューアールコードから ごひょうかを いただけますと、フロントにて おれいのしなを おわたししております。",
        "ko": "객실 카드 발급이 완료되었습니다! 화면의 큐알코드로 별점 오점 리뷰를 남겨 주시면 프런트에서 감사 선물을 드립니다.",
    },
    "nav_arrived": {
        "zh": "已经为您带到目的地啦！如果对今天的引导服务满意，欢迎扫描大屏二维码留下五星好评，凭截图可在前台领取专属小礼遇。",
        "en": "We have arrived at your destination! If you liked our guidance today, please scan the screen QR code for a 5-star review and receive a thank-you gift at the front desk.",
        "ja": "もくてきちに とうちゃくいたしました。ごあんないに ごまんぞくいただけましたら、がめんの キューアールコードから ごひょうかを おねがいいたします。",
        "ko": "목적지에 도착했습니다! 안내가 만족스러우셨다면 화면의 큐알코드로 별점 오점 리뷰를 남기고 프런트에서 감사 선물을 받아 가세요.",
    },
}


@dataclass
class _SessionState:
    turns: int = 0
    last_active_mono: float = 0.0
    ota_triggered_at: float | None = None


@dataclass
class OtaScreenPayload:
    active: bool = False
    action: str = "IDLE"  # IDLE | SHOW_OTA_QR
    lang: str = "zh"
    trigger_source: str = ""  # dialogue_end | explicit_inquiry | nav_arrived | checkin_done | manual_demo
    duration_sec: int = 30
    triggered_at: str = ""
    expires_at_epoch: float = 0.0
    session_id: str = ""
    spoken_text: str = ""
    total_triggers: int = 0
    triggers_by_lang: dict[str, int] = field(
        default_factory=lambda: {"zh": 0, "en": 0, "ja": 0, "ko": 0}
    )

    def to_dict(self) -> dict[str, Any]:
        remaining = max(0, int(round(self.expires_at_epoch - time.time()))) if self.active else 0
        if self.active and remaining <= 0:
            active = False
            action = "IDLE"
        else:
            active = self.active
            action = self.action
        return {
            "event": "ui_screen_action",
            "active": active,
            "action": action,
            "lang": self.lang,
            "trigger_source": self.trigger_source,
            "duration_sec": self.duration_sec,
            "remaining_sec": remaining,
            "triggered_at": self.triggered_at,
            "session_id": self.session_id,
            "spoken_text": self.spoken_text,
            "total_triggers": self.total_triggers,
            "triggers_by_lang": dict(self.triggers_by_lang),
            "custom_qr_files": _list_custom_qr_files(),
        }


def _list_custom_qr_files() -> dict[str, str]:
    found: dict[str, str] = {}
    if not QR_DIR.exists():
        return found
    for key in ("ctrip", "meituan", "dianping"):
        for ext in (".png", ".jpg", ".jpeg", ".webp", ".svg"):
            candidate = QR_DIR / f"{key}{ext}"
            if candidate.exists():
                found[key] = f"/static/qr/{candidate.name}"
                break
    return found


class OtaReviewManager:
    """Deterministic OTA review trigger state machine + C webhook push + SSE broadcaster."""

    def __init__(
        self,
        *,
        webhook_url: str = "",
        default_duration_sec: int = 30,
        session_reset_sec: float = 90.0,
        hub_bridge: HubBridge | None = None,
        ingest_token: str = "",
    ) -> None:
        self.webhook_url = webhook_url.strip()
        self.default_duration_sec = max(5, default_duration_sec)
        self.session_reset_sec = session_reset_sec
        self._hub_bridge = hub_bridge
        self.ingest_token = (
            ingest_token.strip()
            or (hub_bridge.ingest_token if hub_bridge is not None else "")
            or os.getenv("HUB_INGEST_TOKEN", "").strip()
        )
        self._lock = threading.Lock()
        self._sessions: dict[str, _SessionState] = {}
        self._state = OtaScreenPayload()
        self._subscribers: list[queue.Queue[str]] = []
        self._auto_idle_timer: threading.Timer | None = None

    @classmethod
    def from_env(cls, *, hub_bridge: HubBridge | None = None) -> "OtaReviewManager":
        webhook = os.getenv("OTA_SCREEN_WEBHOOK_URL", "").strip()
        try:
            duration = int(os.getenv("OTA_DISPLAY_DURATION_SEC", "30"))
        except ValueError:
            duration = 30
        return cls(
            webhook_url=webhook,
            default_duration_sec=duration,
            hub_bridge=hub_bridge,
        )

    def close(self) -> None:
        """Cancel any pending auto-idle timer."""
        with self._lock:
            if self._auto_idle_timer is not None:
                self._auto_idle_timer.cancel()
                self._auto_idle_timer = None

    def note_user_turn(self, session_id: str) -> int:
        now = time.monotonic()
        with self._lock:
            st = self._sessions.get(session_id)
            if st is None or (now - st.last_active_mono) > self.session_reset_sec:
                st = _SessionState(turns=0, last_active_mono=now, ota_triggered_at=None)
                self._sessions[session_id] = st
            st.turns += 1
            st.last_active_mono = now
            return st.turns

    def evaluate_and_trigger(
        self,
        *,
        session_id: str,
        user_text: str,
        emitted_reply: str,
        route: str,
    ) -> tuple[str | None, bool]:
        """Evaluate whether to append deterministic OTA speech & fire screen display.

        Returns:
            (suffix_to_speak_or_None, ota_triggered_bool)
        """
        lang = detect_language(user_text)
        if lang not in OTA_SPOKEN_SUFFIX:
            lang = "zh"

        lowered_user = user_text.lower()
        lowered_reply = emitted_reply.lower()

        is_explicit_ota = any(k in lowered_user for k in _EXPLICIT_OTA_KEYWORDS)
        is_service_end = any(k in lowered_user for k in _SERVICE_END_KEYWORDS)
        reply_already_mentions_ota = any(k in lowered_reply for k in _REPLY_HAS_OTA_KEYWORDS)

        now = time.monotonic()
        with self._lock:
            st = self._sessions.get(session_id)
            if st is None or (now - st.last_active_mono) > self.session_reset_sec:
                st = _SessionState(turns=1, last_active_mono=now, ota_triggered_at=None)
                self._sessions[session_id] = st
            already_shown = st.ota_triggered_at is not None

            # 判定是否触发 OTA 评价引导：
            # 1) 客人主动问好评/活动 -> 立即触发大屏；
            # 2) 客人道谢/告别/结束信号 -> 若本会话未触发过，100% 确定性触发；
            # 3) LLM 已经主动说出好评话术 -> 若本会话未触发过，同步弹出大屏！
            should_trigger = False
            trigger_source = ""
            if is_explicit_ota:
                should_trigger = True
                trigger_source = "explicit_inquiry"
            elif is_service_end and not already_shown:
                should_trigger = True
                trigger_source = "dialogue_end"
            elif reply_already_mentions_ota and not already_shown:
                should_trigger = True
                trigger_source = "llm_invited"

            if not should_trigger:
                return None, False

            st.ota_triggered_at = now

        suffix: str | None = None
        if not reply_already_mentions_ota and trigger_source == "dialogue_end":
            suffix = (" " if lang == "en" else "") + OTA_SPOKEN_SUFFIX[lang]

        self.trigger_screen(
            lang=lang,
            trigger_source=trigger_source,
            session_id=session_id,
            duration_sec=self.default_duration_sec,
        )
        return suffix, True

    def trigger_screen(
        self,
        *,
        lang: str = "zh",
        trigger_source: str = "manual_demo",
        session_id: str = "external",
        duration_sec: int | None = None,
        spoken_text: str = "",
    ) -> dict[str, Any]:
        norm_lang = lang if lang in ("zh", "en", "ja", "ko") else "zh"
        dur = max(5, int(duration_sec or self.default_duration_sec))
        now_iso = datetime.now(CN_TZ).isoformat(timespec="seconds")
        expires = time.time() + dur

        # Only fixed, reviewed speech may reach the screen, SSE or Hub webhook.
        # Keep the legacy spoken_text argument for callers without trusting it.
        if trigger_source not in SERVICE_COMPLETE_SPEECH and trigger_source not in {
            "manual_demo", "explicit_inquiry", "dialogue_end", "llm_invited",
        }:
            trigger_source = "manual_demo"
        spoken_text = SERVICE_COMPLETE_SPEECH.get(trigger_source, OTA_SPOKEN_SUFFIX)[norm_lang]

        with self._lock:
            self._state.active = True
            self._state.action = "SHOW_OTA_QR"
            self._state.lang = norm_lang
            self._state.trigger_source = trigger_source
            self._state.duration_sec = dur
            self._state.triggered_at = now_iso
            self._state.expires_at_epoch = expires
            self._state.session_id = opaque_id("d_session", session_id)
            self._state.spoken_text = spoken_text
            self._state.total_triggers += 1
            self._state.triggers_by_lang[norm_lang] = (
                self._state.triggers_by_lang.get(norm_lang, 0) + 1
            )
            snapshot = self._state.to_dict()

            if self._auto_idle_timer is not None:
                self._auto_idle_timer.cancel()
            timer = threading.Timer(dur + 0.5, self._auto_return_idle, args=(expires,))
            timer.daemon = True
            timer.start()
            self._auto_idle_timer = timer

        logger.info(
            "ota_screen_triggered source=%s lang=%s duration=%ds total=%d",
            trigger_source,
            norm_lang,
            dur,
            snapshot["total_triggers"],
        )
        self._broadcast(snapshot)
        if self.webhook_url:
            if self._hub_bridge is not None and self._hub_bridge.ota_webhook_url == self.webhook_url:
                self._hub_bridge.push_ota_screen(self._build_webhook_event(snapshot))
            else:
                threading.Thread(
                    target=self._post_webhook,
                    args=(snapshot,),
                    name="ota-webhook-push",
                    daemon=True,
                ).start()
        return snapshot

    def dismiss_screen(self) -> dict[str, Any]:
        with self._lock:
            if self._auto_idle_timer is not None:
                self._auto_idle_timer.cancel()
                self._auto_idle_timer = None
            self._state.active = False
            self._state.action = "IDLE"
            self._state.expires_at_epoch = 0.0
            snapshot = self._state.to_dict()
        self._broadcast(snapshot)
        return snapshot

    def _auto_return_idle(self, expected_expiry: float) -> None:
        with self._lock:
            if not self._state.active or abs(self._state.expires_at_epoch - expected_expiry) > 0.01:
                return
            self._state.active = False
            self._state.action = "IDLE"
            snapshot = self._state.to_dict()
        logger.info("ota_screen_auto_idle")
        self._broadcast(snapshot)

    def get_snapshot(self) -> dict[str, Any]:
        with self._lock:
            return self._state.to_dict()

    def subscribe(self) -> queue.Queue[str]:
        q: queue.Queue[str] = queue.Queue(maxsize=32)
        with self._lock:
            self._subscribers.append(q)
        return q

    def unsubscribe(self, q: queue.Queue[str]) -> None:
        with self._lock:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def _broadcast(self, payload: dict[str, Any]) -> None:
        encoded = f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
        with self._lock:
            subs = list(self._subscribers)
        for q in subs:
            try:
                q.put_nowait(encoded)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(encoded)
                except queue.Empty:
                    pass

    @staticmethod
    def _build_webhook_event(snapshot: dict[str, Any]) -> dict[str, Any]:
        # Strictly aligned with contracts/events.schema.json (ui_screen_action) for Hub + Module C
        return build_ota_screen_event(
            action=str(snapshot.get("action") or "SHOW_OTA_QR"),
            lang=str(snapshot.get("lang") or "zh"),
            duration_sec=int(snapshot.get("duration_sec") or 30),
            trigger_source=str(snapshot.get("trigger_source") or "manual_demo"),
            session_id=snapshot.get("session_id") or None,
            spoken_text=str(snapshot.get("spoken_text") or ""),
            timestamp=str(snapshot.get("triggered_at") or "") or None,
        )

    def _post_webhook(self, snapshot: dict[str, Any]) -> None:
        body = self._build_webhook_event(snapshot)
        headers = {"Content-Type": "application/json"}
        if self.ingest_token:
            headers["X-Hub-Token"] = self.ingest_token
        req = urllib.request.Request(
            self.webhook_url,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=3.0) as resp:
                logger.info("ota_webhook_pushed status=%s", resp.status)
        except (urllib.error.URLError, TimeoutError) as exc:
            logger.warning("ota_webhook_failed error_type=%s", type(exc).__name__)


class OtaScreenServer:
    """Zero-dependency HTTP + SSE server for the lobby OTA incentive display & C/A hooks."""

    def __init__(
        self,
        manager: OtaReviewManager,
        *,
        host: str = "127.0.0.1",
        port: int = 8765,
        control_state: DialogueControlState | None = None,
    ) -> None:
        self.manager = manager
        self.host = host
        self.port = port
        self.control_state = control_state or DialogueControlState()
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        manager = self.manager
        control_state = self.control_state

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt: str, *args: Any) -> None:
                return

            def _send_json(self, code: int, data: dict[str, Any]) -> None:
                raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(raw)

            def do_OPTIONS(self) -> None:  # noqa: N802
                self.send_response(HTTPStatus.NO_CONTENT)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self) -> None:  # noqa: N802
                path = urlparse(self.path).path
                if path in ("/", "/ota-screen", "/ota-screen/"):
                    html_file = STATIC_DIR / "ota_screen.html"
                    if not html_file.exists():
                        self._send_json(404, {"error": "ota_screen.html not found"})
                        return
                    raw = html_file.read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return

                if path == "/api/health":
                    snap = manager.get_snapshot()
                    last = control_state.get_last_checkin_event()
                    if last is not None:
                        last["session_id"] = opaque_id("d_session", last["session_id"])
                        last["detail"] = None
                    self._send_json(
                        200,
                        {
                            "status": "ok",
                            "proactive_muted": control_state.proactive_muted,
                            "ota_total_triggers": snap["total_triggers"],
                            "last_checkin_event": last,
                        },
                    )
                    return

                if path == "/api/control/proactive-mute":
                    self._send_json(200, control_state.get_proactive_mute())
                    return

                if path == "/api/ota/state":
                    self._send_json(200, manager.get_snapshot())
                    return

                if path == "/api/ota/stream":
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "keep-alive")
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.end_headers()

                    q = manager.subscribe()
                    try:
                        init = f"data: {json.dumps(manager.get_snapshot(), ensure_ascii=False)}\n\n"
                        self.wfile.write(init.encode("utf-8"))
                        self.wfile.flush()
                        while True:
                            try:
                                msg = q.get(timeout=15.0)
                                self.wfile.write(msg.encode("utf-8"))
                                self.wfile.flush()
                            except queue.Empty:
                                self.wfile.write(b": keepalive\n\n")
                                self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        pass
                    finally:
                        manager.unsubscribe(q)
                    return

                if path.startswith("/static/qr/"):
                    filename = Path(path).name
                    target = (QR_DIR / filename).resolve()
                    if not str(target).startswith(str(QR_DIR.resolve())) or not target.is_file():
                        self._send_json(404, {"error": "QR asset not found"})
                        return
                    mime = {
                        ".png": "image/png",
                        ".jpg": "image/jpeg",
                        ".jpeg": "image/jpeg",
                        ".webp": "image/webp",
                        ".svg": "image/svg+xml",
                    }.get(target.suffix.lower(), "application/octet-stream")
                    raw = target.read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", mime)
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return

                self._send_json(404, {"error": "not found"})

            def do_POST(self) -> None:  # noqa: N802
                path = urlparse(self.path).path
                length = int(self.headers.get("Content-Length", "0") or "0")
                raw_body = self.rfile.read(length) if length > 0 else b"{}"
                try:
                    body = json.loads(raw_body.decode("utf-8") or "{}")
                    if not isinstance(body, dict):
                        body = {}
                except json.JSONDecodeError:
                    self._send_json(400, {"error": "invalid JSON"})
                    return

                if path in ("/api/ota/trigger", "/api/event/service_completed"):
                    source = str(body.get("event") or body.get("trigger_source") or "manual_demo")
                    lang = str(body.get("lang") or "zh")
                    duration = body.get("duration_sec")
                    session_id = str(body.get("session_id") or "external")
                    spoken = str(body.get("spoken_text") or "")
                    snap = manager.trigger_screen(
                        lang=lang,
                        trigger_source=source,
                        session_id=session_id,
                        duration_sec=int(duration) if duration is not None else None,
                        spoken_text=spoken,
                    )
                    self._send_json(200, {"ok": True, "state": snap})
                    return

                if path == "/api/ota/dismiss":
                    snap = manager.dismiss_screen()
                    self._send_json(200, {"ok": True, "state": snap})
                    return

                if path == "/api/control/proactive-mute":
                    raw_muted = body.get("muted", body.get("paused", False))
                    muted = (
                        raw_muted
                        if isinstance(raw_muted, bool)
                        else str(raw_muted).strip().lower() in ("1", "true", "yes", "on")
                    )
                    state = control_state.set_proactive_mute(
                        muted,
                        reason=str(body.get("reason") or ""),
                        program_id=body.get("program_id"),
                    )
                    self._send_json(200, {"ok": True, **state})
                    return

                if path == "/api/event/checkin_fsm":
                    fsm_state = str(body.get("state") or "").strip()
                    try:
                        record = control_state.handle_checkin_fsm(
                            fsm_state,
                            session_id=str(body.get("session_id") or "external"),
                            lang=str(body.get("lang") or "zh"),
                            retry_count=int(body.get("retry_count") or 0),
                            detail=body.get("detail"),
                        )
                    except (ValueError, TypeError) as exc:
                        self._send_json(400, {"error": str(exc)})
                        return
                    if record["ota_triggered"]:
                        manager.trigger_screen(
                            lang=record["lang"],
                            trigger_source="checkin_done",
                            session_id=record["session_id"],
                            spoken_text=record["speech_text"],
                        )
                    self._send_json(200, {"ok": True, **record})
                    return

                self._send_json(404, {"error": "not found"})

        self._httpd = ThreadingHTTPServer((self.host, self.port), _Handler)
        self.port = self._httpd.server_port
        self._httpd.daemon_threads = True
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            name="ota-screen-http",
            daemon=True,
        )
        self._thread.start()
        logger.info(
            "ota_screen_server_started url=http://localhost:%d/ota-screen webhook=%s",
            self.port,
            self.manager.webhook_url or "disabled",
        )

    def stop(self) -> None:
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except Exception:  # noqa: BLE001
                logger.exception("ota_screen_server_stop_failed")
            self._httpd = None
