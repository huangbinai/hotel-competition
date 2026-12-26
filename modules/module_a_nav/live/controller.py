"""Control-PC owner for robot_ws_protocol v1.0. Journal stays on the WSS thread."""

from __future__ import annotations

from collections import deque
import json
import logging
from threading import Event, Lock, Thread
from time import monotonic
from types import SimpleNamespace
from uuid import uuid4

from ..nanhu_nav.nanhu.navigation.hub import client, protocol
from ..nanhu_nav.nanhu.navigation.hub.journal import Journal, digest
from .aimdk_actions import RESOURCE_MAP, AimdkActionDriver, action_state
from .bridge_client import BridgeError, error_code, finite
from .interfaces import ActionDriverProtocol, ActionState, BridgeClientProtocol
from .nav_executor import CATALOG, NavExecutor, battery_pct, protection


logger = logging.getLogger(__name__)

LEASE_FAIL_SEC = 3.5
TELEMETRY_ACTIVE_MAX_AGE_SEC = 3.0
_FATAL_LEASE_ERRORS = frozenset({
    "ESTOP", "ESTOP_LATCHED", "LEASE_EXPIRED", "LEASE_BUSY", "MOTION_NOT_AUTHORIZED",
})

_STALL_WARN_PROMPTS: dict[str, str] = {
    "zh": "前方通道受阻，请借过一下，谢谢。",
    "en": "The path ahead is blocked—please excuse me for a moment, thank you.",
    "ja": "前方がふさがっております。恐れ入りますが少しお通りいただけますでしょうか。",
    "ko": "앞쪽 통로가 막혀 있습니다. 잠시만 비켜 주시면 감사하겠습니다.",
}
_NAV_STALL_FAIL_PROMPTS: dict[str, str] = {
    "zh": "抱歉，前方通道持续受阻，本次带路暂已停止，如需帮助请随时叫我或联系前台。",
    "en": "Sorry, the path ahead remains blocked, so guidance has stopped. Please let me know or contact the front desk if you need help.",
    "ja": "申し訳ございません。前方が進めない状態が続いておりますため、ご案内を停止いたしました。ご用がございましたらフロントまでお声がけください。",
    "ko": "죄송합니다. 앞쪽 통로가 계속 막혀 있어 안내를 중단했습니다. 도움이 필요하시면 프런트에 문의해 주세요.",
}


def _poi_name(poi_id: str, lang: str = "zh") -> str:
    try:
        rows = json.loads(CATALOG.read_text(encoding="utf-8"))["pois"]
        for row in rows:
            if row.get("poi_id") != poi_id:
                continue
            if lang == "en" and (row.get("guide_name_en") or row.get("name_en")):
                return str(row.get("guide_name_en") or row.get("name_en"))
            if lang in ("ja", "ko"):
                import re
                script = r"[\u3040-\u30ff]" if lang == "ja" else r"[\uac00-\ud7af]"
                hit = next((str(s) for s in row.get("voice_triggers", []) if re.search(script, str(s))), None)
                if hit:
                    return hit
            if row.get("name_zh"):
                return str(row["name_zh"])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return poi_id


ARRIVAL_GESTURE_BY_POI: dict[str, str] = {
    "restroom": "/agibot/data/resources/default/motion/guide_towards/wbc.mcap",
    "front_desk": "/agibot/data/resources/custom/motion/zuoqing_Skeleton0/zuoqing_Skeleton0.mcap",
    "luggage": "/agibot/data/resources/custom/motion/zuoqing_Skeleton0/zuoqing_Skeleton0.mcap",
    "self_checkin": "/agibot/data/resources/custom/motion/zuoqing_Skeleton0/zuoqing_Skeleton0.mcap",
    "elevator": "/agibot/data/resources/custom/motion/zuoqing_Skeleton0/zuoqing_Skeleton0.mcap",
    "restaurant": "/agibot/data/resources/custom/motion/zuoqing_Skeleton0/zuoqing_Skeleton0.mcap",
    "ballroom": "/agibot/data/resources/custom/motion/youqing_Skeleton0/youqing_Skeleton0.mcap",
}
ARRIVAL_GESTURE_META: dict[str, tuple[str, int]] = {
    "/agibot/data/resources/default/motion/guide_towards/wbc.mcap": ("point_front", 7480),
    "/agibot/data/resources/custom/motion/zuoqing_Skeleton0/zuoqing_Skeleton0.mcap": ("point_left", 7090),
    "/agibot/data/resources/custom/motion/youqing_Skeleton0/youqing_Skeleton0.mcap": ("point_right", 6770),
}

_ARRIVAL_PROMPTS: dict[str, dict[str, str]] = {
    "restroom": {
        "zh": "洗手间就在前方通道内，您直接往里走即可，有需要随时叫我。",
        "en": "The restroom is right down the hallway ahead—please go straight in. Let me know anytime if you need assistance.",
        "ja": "お手洗いは前方の通路を進んだ先にございます。ご用がございましたらいつでもお声がけください。",
        "ko": "화장실은 앞쪽 통로 안쪽에 있습니다. 그대로 들어가시면 됩니다. 도움이 필요하시면 언제든 불러 주세요.",
    },
    "front_desk": {
        "zh": "已到达前台，请您在此办理入住、退房或咨询，祝您入住愉快，有需要随时叫我。",
        "en": "We have arrived at the Front Desk. You can check in, check out, or ask for assistance here. Enjoy your stay!",
        "ja": "フロントに到着いたしました。チェックインやお手続きはこちらで承ります。どうぞごゆっくりお過ごしください。",
        "ko": "프런트에 도착했습니다. 체크인 및 각종 문의는 이곳에서 도와드립니다. 즐거운 투숙 되세요.",
    },
    "luggage": {
        "zh": "已到达前台，行李寄存可直接请前台工作人员为您办理，有需要随时叫我。",
        "en": "We have arrived at the Front Desk—our staff here will be happy to store your luggage. Let me know if you need anything else!",
        "ja": "フロントに到着いたしました。お荷物のお預かりはフロントスタッフにお申し付けください。",
        "ko": "프런트에 도착했습니다. 수하물 보관은 프런트 직원에게 바로 요청하시면 됩니다.",
    },
    "self_checkin": {
        "zh": "已到达自助入住机，请在屏幕点击“有预订入住”并按提示刷身份证办理，祝您办理顺利。",
        "en": "We have arrived at the Self Check-in Kiosk. Please tap check-in on the screen and follow the prompts to scan your ID.",
        "ja": "セルフチェックイン機に到着いたしました。画面の案内に沿って手続きを進めてください。",
        "ko": "셀프 체크인 기기에 도착했습니다. 화면 안내에 따라 신분증을 스캔하고 체크인을 진행해 주세요.",
    },
    "elevator": {
        "zh": "已到达一楼电梯口，请您乘梯前往对应楼层，祝您入住愉快，有需要随时叫我。",
        "en": "We have arrived at the first-floor elevator lobby. Please take the elevator to your floor. Enjoy your stay!",
        "ja": "1階のエレベーター前に到着いたしました。目的の階までエレベーターでお上がりください。",
        "ko": "1층 엘리베이터 앞에 도착했습니다. 원하시는 층으로 엘리베이터를 이용해 이동해 주세요.",
    },
    "restaurant": {
        "zh": "已到达一楼电梯口。餐厅在楼上，机器人无法进电梯，请您自行乘电梯前往，祝您用餐愉快。",
        "en": "We have arrived at the first-floor elevator lobby. The restaurant is upstairs and I cannot enter the elevator—please take the elevator up. Enjoy your meal!",
        "ja": "1階のエレベーター前に到着しました。レストランは上の階にありロボットは乗れませんので、エレベーターでお上がりください。お食事をお楽しみください。",
        "ko": "1층 엘리베이터 앞에 도착했습니다. 레스토랑은 위층에 있어 로봇은 탑승할 수 없으니 엘리베이터를 이용해 올라가 주세요. 즐거운 식사 되세요.",
    },
    "ballroom": {
        "zh": "已到达四季国际宴会厅，请向前进入会议与宴会区域，祝您参会愉快，有需要随时叫我。",
        "en": "We have arrived at the Four Seasons Ballroom. Please head right inside for the conference and banquet area. Have a wonderful event!",
        "ja": "フォーシーズンズ宴会場に到着いたしました。前方の会議・宴会エリアへお進みください。",
        "ko": "포시즌스 연회장에 도착했습니다. 앞쪽 회의 및 연회 구역으로 입장해 주세요. 즐거운 행사 되세요.",
    },
}


def _arrival_prompt_text(poi_id: str, lang: str, override: str = "") -> str:
    if override.strip():
        return override.strip()
    norm_lang = lang if lang in ("zh", "en", "ja", "ko") else "zh"
    prompts = _ARRIVAL_PROMPTS.get(poi_id)
    if prompts:
        return prompts[norm_lang]
    name = _poi_name(poi_id, norm_lang)
    if norm_lang == "en":
        return f"We have arrived at the {name}. Enjoy your stay, and let me know anytime if you need assistance."
    if norm_lang == "ja":
        return f"{name}に到着いたしました。ご用がございましたらいつでもお声がけください。"
    if norm_lang == "ko":
        return f"{name}에 도착했습니다. 도움이 필요하시면 언제든 불러 주세요."
    return f"已到达{name}，祝您一切顺利，有需要随时叫我。"


def _cancel_return_prompt_text(lang: str) -> str:
    if lang == "en":
        return "Okay, guidance is cancelled. I am returning to the welcome origin."
    if lang == "ja":
        return "承知いたしました。ご案内を中止し、迎賓位置へ戻ります。"
    if lang == "ko":
        return "알겠습니다. 안내를 취소하고 환영 위치로 돌아가겠습니다."
    return "好的，已为您取消带路，我先返回迎宾位了。"


class _Lease:
    """One owner per connection. Never request reset_expired or adopt another session."""

    def __init__(self, bridge, clock, session_id):
        self.bridge, self.clock = bridge, clock
        self.session_id = session_id
        self.done = Event()
        self.deadline = 0.0
        self.renewed = None
        self.error = None
        self.last_error = None

    def renew(self):
        started = self.clock()
        if self.done.is_set() or started >= self.deadline:
            return
        try:
            # A stalled WSS loop must not buy five more seconds on each renewal.
            ttl = max(1000, min(5000, int((self.deadline - started) * 1000)))
            data = self.bridge.renew_lease(self.session_id, ttl)
            if data.get("estop_latched") is True:
                self.error = "ESTOP"
            elif (data.get("ok") is not True or data.get("session_id") != self.session_id
                  or data.get("estop_latched") is not False or data.get("lease_expired") is not False):
                self.error = "LEASE_UNCONFIRMED"
            else:
                self.renewed = started
                self.last_error = None
        except (BridgeError, OSError) as exc:
            code = getattr(exc, "code", "LEASE_UNAVAILABLE")
            if code in _FATAL_LEASE_ERRORS:
                self.error = code
            else:
                self.last_error = code

    def start(self, deadline):
        self.deadline = deadline
        self.renew()
        if not self.error and self.renewed is not None:
            Thread(target=self._run, name="hotel-hdu-lease", daemon=True).start()

    def _run(self):
        # No SQLite access or WSS/PNC blocking on this thread.
        while not self.error:
            wait = 0.5 if self.last_error or self.renewed is None else max(
                0.1, min(0.5, self.renewed + 0.5 - self.clock())
            )
            if self.done.wait(wait):
                return
            if self.clock() >= self.deadline:
                return
            self.renew()

    def failure(self):
        if self.error:
            return self.error
        if self.done.is_set() or self.renewed is None:
            return self.last_error or "LEASE_UNAVAILABLE"
        if self.clock() - self.renewed >= LEASE_FAIL_SEC:
            return self.last_error or "LEASE_UNAVAILABLE"
        return None


class LiveController:
    def __init__(self, device: str, path, bridge: BridgeClientProtocol, *, mode="observe",
                 bindings=None, driver: ActionDriverProtocol | None = None, resource_map=RESOURCE_MAP,
                 clock=monotonic, return_dwell_sec: float = 0.0, arrival_gesture_enabled: bool = False):
        if mode not in ("observe", "live") or not protocol.identifier(device):
            raise ValueError("Invalid mode or device")
        self.device, self.bridge, self.mode, self.clock = device, bridge, mode, clock
        self.backend = SimpleNamespace(simulation=False)  # nanhu_nav.client session contract
        self.nav = (NavExecutor(
            bridge, bindings, clock=clock, return_dwell_sec=return_dwell_sec,
            before_return=lambda: self._stop_arrival_gesture("nav_returning_origin"),
        ) if mode == "live" else None)
        self.driver = driver if driver is not None else AimdkActionDriver(
            bridge, resource_map, before_send=self._before_action_send, clock=clock)
        self.journal = Journal(path, device, False)
        self._state_lock = Lock()
        self._session_id = uuid4().hex
        self.pending, self.sent = self.journal.pending, self.journal.sent
        self.latched = self.journal.stopped()
        self.last_pong = self.server_time = self.lease = None
        self.pongs = deque(maxlen=256)
        self._sample = {}
        self._sample_at = self._next_tick = float("-inf")
        self._health_error = None
        self._session_ready = False
        self._prompt_id = None
        self.arrival_gesture_enabled = bool(arrival_gesture_enabled)
        self._arrival_gesture_active = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        try:
            self.disconnected()
        finally:
            self.journal.db.close()

    async def run(self, base: str, token: str):
        await client.run(self, base, token)

    def connected(self):
        if self.last_pong is not None:
            self.disconnected()
        self.last_pong = self.clock()
        self._session_ready = False
        self._health_error = None
        self._sample = {}
        try:
            health = self.bridge.health()
            if health.get("estop_latched") is True:
                self._latch()
            if self.nav:
                if health.get("ok") is not True or health.get("allow_motion") is not True:
                    self._health_error = "MOTION_NOT_AUTHORIZED"
                elif health.get("estop_latched") is not False:
                    self._health_error = "ESTOP_UNCONFIRMED"
                elif health.get("lease_expired") is not False:
                    self._health_error = "LEASE_EXPIRED"
                elif health.get("active_session_id") not in (None, self._session_id):
                    self._health_error = "BRIDGE_BUSY"
                elif any(health.get(key) is not None for key in (
                        "active_pnc_task_id", "active_action_cmd_id", "active_tts_trace_id")):
                    self._health_error = "BRIDGE_BUSY"
        except (BridgeError, OSError):
            self._health_error = "BRIDGE_UNAVAILABLE"
        self._check_stop_receipt()
        self._refresh()
        self._next_tick = self.clock() + .2

    def _refresh(self):
        try:
            sample = self.bridge.telemetry()
        except (BridgeError, OSError):
            return
        if sample.get("estop") is True and not self.latched:
            self._latch()
        stamp = sample.get("timestamp_ms")
        with self._state_lock:
            if sample.get("ok") is not True or type(stamp) is not int or stamp < 0:
                self._sample = {}
            elif stamp > self._sample.get("timestamp_ms", -1):
                self._sample_at = self.clock()
                self._sample = sample

    def _fresh(self, *, active: bool = False):
        max_age = TELEMETRY_ACTIVE_MAX_AGE_SEC if active else 1.0
        with self._state_lock:
            return self._sample if self.clock() - self._sample_at < max_age else {}

    def _before_action_send(self, kind: str = ""):
        is_tts = (kind == "play_tts")
        sample = self._fresh(active=bool(is_tts and self.nav and self.nav.active))
        return self._inhibit(sample, starting=not is_tts)

    def _latch(self):
        self.latched = True
        if self.lease:
            self.lease.done.set()
        with self.journal.db:
            self.journal.latch()

    def _check_stop_receipt(self):
        if (self.nav and self.nav.stop_unconfirmed) or getattr(self.driver, "stop_unconfirmed", False):
            self._health_error = "STOP_UNCONFIRMED"
            if self.lease:
                self.lease.done.set()

    def disconnected(self):
        self.last_pong = None
        self._session_ready = False
        if self.lease:
            self.lease.done.set()
            self.lease = None
        self._stop("HUB_DISCONNECTED")

    def watchdog(self) -> bool:
        if self.last_pong is not None and self.clock() - self.last_pong >= 5:
            self.disconnected()
        return self.last_pong is not None

    def _pong(self, frame):
        try:
            server_time = protocol.timestamp(frame["payload"].get("server_time"))
        except (ValueError, OverflowError):
            return
        if (frame["msg_id"] in self.pongs
                or (self.server_time is not None and server_time <= self.server_time)):
            return
        self.server_time = server_time
        self.pongs.append(frame["msg_id"])
        self.last_pong = self.clock()
        self._session_ready = True
        if self.nav and not self.latched and not self._health_error:
            if self.lease is None:
                self.lease = _Lease(self.bridge, self.clock, self._session_id)
                self.lease.start(self.last_pong + 5)
            else:
                self.lease.deadline = self.last_pong + 5
            if self.lease.error == "ESTOP":
                self._latch()
                self._stop("ESTOP")

    def _inhibit(self, sample, *, starting=False):
        if self.latched:
            return "ESTOP"
        if not self.nav:
            return "OBSERVE_ONLY"
        if self._health_error:
            return self._health_error
        if not self._session_ready or self.last_pong is None or self.clock() - self.last_pong >= 5:
            return "HUB_DISCONNECTED"
        if self.nav.stop_unconfirmed or getattr(self.driver, "stop_unconfirmed", False):
            return "STOP_UNCONFIRMED"
        lease = self.lease
        if not lease:
            return "LEASE_UNAVAILABLE"
        return lease.failure() or protection(sample, self.nav.map_id, starting=starting)

    def heartbeat(self):
        # client.session reads this on a worker. Do not touch the SQLite connection here.
        job = self.nav.active if self.nav else None
        action = self.driver.active_action()
        sample = self._fresh(active=bool(job))
        reason = self._inhibit(sample, starting=not (job or action))
        mode = "IDLE"
        if self.latched or sample.get("estop") is True:
            mode = "ESTOP"
        elif sample.get("charging") is True:
            mode = "RECHARGING"
        elif job:
            mode = "NAVIGATING"
        elif action:
            mode = (
                "CHECKIN_GUIDE"
                if (action.kind == "checkin_gesture"
                    or (action.kind == "play_tts" and action.program_id.startswith("checkin_tts:")))
                else "PROGRAM_PERFORMING"
            )
        elif reason and self.nav:
            mode = "FAULT"
        codes = ["OBSERVE_ONLY"] if self.mode == "observe" else []
        if reason and reason not in codes:
            codes.append(reason)
        if sample.get("alerts") or sample.get("blockers"):
            codes.append("HDU_ALERT")
        alerts = [dict(code=code, severity="warn", message=code) for code in codes]
        # Preserve unknown telemetry as null and forward only the WSS pose fields.
        pose = sample.get("pose")
        if (isinstance(pose, dict) and all(finite(pose.get(k)) for k in ("x", "y", "yaw"))
                and isinstance(pose.get("floor"), str) and pose["floor"].strip()):
            pose = {key: pose[key] for key in ("x", "y", "yaw", "floor")}
        else:
            pose = None
        data = {key: sample.get(key) if type(sample.get(key)) is bool else None
                for key in ("charging", "estop")}
        data["localization_ok"] = sample.get("localization_ok") is True and pose is not None
        data.update(battery_pct=battery_pct(sample), pose=pose, active_mode=mode, alerts=alerts,
                    current_task_id=job.task_id if job else None)
        return protocol.envelope(self.device, "robot.heartbeat", data)

    def ack(self, cmd_id, reason):
        return protocol.envelope(self.device, "cmd.ack",
                                 dict(cmd_id=cmd_id, accepted=reason is None, reject_reason=reason))

    def receive(self, frame):
        if not self.watchdog() or not protocol.valid_frame(self.device, frame):
            return None
        kind, data = frame["type"], frame["payload"]
        if kind == "hub.pong":
            self._pong(frame)
            return None
        if not kind.startswith("cmd."):
            return None
        kind, cmd = kind[4:], data.get("cmd_id")
        if not protocol.identifier(cmd):
            return self.ack(None, "INVALID_CMD_ID")
        try:
            signature = digest(kind, data)
        except (ValueError, RecursionError, OverflowError):
            return self.ack(cmd, "INVALID_PAYLOAD")
        with self.journal.db:
            known = self.journal.lookup(cmd)
            if known:
                previous, reason, last, active = known
                if previous != signature:
                    return self.ack(cmd, "CMD_ID_CONFLICT")
                if last and not active:
                    self.journal.queue(last)
                return self.ack(cmd, reason)
            reason = protocol.validate(kind, data)
            report = None
            if not reason:
                if kind == "sync_floor_whitelist":
                    reason = self.journal.sync(data)
                elif kind == "check_floor_access":
                    pass
                elif kind == "display_head_screen":
                    try:
                        reply = self.bridge.head_screen_play(dict(
                            cmd_id=cmd,
                            asset_id=data["asset_id"],
                            repeat=data["repeat"],
                            priority=data.get("priority", 100),
                        ))
                        if reply.get("ok") is not True or reply.get("accepted") is not True:
                            reason = error_code(reply, "HEAD_SCREEN_UNAVAILABLE")
                    except BridgeError as exc:
                        reason = exc.code or "HEAD_SCREEN_UNAVAILABLE"
                    except (OSError, AttributeError):
                        reason = "HEAD_SCREEN_UNAVAILABLE"
                elif kind == "check_clearance_2m":
                    report = self.driver.check_clearance(2.0)
                    if report.min_obstacle_m is None:
                        reason = "CLEARANCE_UNAVAILABLE"
                elif kind == "estop" and self.nav:
                    self._latch()
                    try:
                        result = self.bridge.estop(cmd, data["reason"])
                        if (result.get("ok") is not True or result.get("cmd_id") != cmd
                                or result.get("estop_latched") is not True):
                            reason = "ESTOP_UNCONFIRMED"
                    except (BridgeError, OSError):
                        reason = "ESTOP_UNCONFIRMED"
                    self._stop("ESTOP")
                elif kind == "clear_estop" and self.nav:
                    try:
                        result = self.bridge.clear_estop(cmd, data["reason"])
                        if (result.get("ok") is not True
                                or result.get("estop_latched") is not False
                                or result.get("lease_expired") is not False):
                            reason = error_code(result, "UNLOCK_UNCONFIRMED")
                    except BridgeError as exc:
                        reason = exc.code or "UNLOCK_FAILED"
                    except (OSError, AttributeError):
                        reason = "BRIDGE_UNAVAILABLE"
                    if not reason:
                        self.latched = False
                        self.journal.clear_latch()
                        self._health_error = None
                        self.nav.stop_unconfirmed = False
                        if hasattr(self.driver, "stop_unconfirmed"):
                            self.driver.stop_unconfirmed = False
                        if self.lease is not None:
                            self.lease.done.set()
                        self._session_id = uuid4().hex
                        self.lease = _Lease(self.bridge, self.clock, self._session_id)
                        self.lease.start((self.last_pong if self.last_pong is not None else self.clock()) + 5)
                        with self._state_lock:
                            self._sample = {}
                            self._sample_at = float("-inf")
                        self._refresh()
                else:
                    reason = self._check(kind, data)
                    if not reason and kind == "play_dance":
                        report = self.driver.check_clearance(2.0)
                        if not report.clearance_ok:
                            reason = report.reason or "CLEARANCE_UNAVAILABLE"
                        else:
                            reason = self._inhibit(self._fresh(), starting=True)
            task = data["task_id"] if kind == "goto_poi" and not reason else None
            self.journal.record(cmd, signature, reason, task)
            if report is not None and (kind == "check_clearance_2m" or reason):
                self.journal.emit("safety.clearance_2m_result", report.to_payload(cmd, data["program_id"]), cmd)
            if kind in protocol.PROGRAM and reason in (
                    "RESOURCE_UNMAPPED", "CLEARANCE_BLOCKED", "CLEARANCE_UNAVAILABLE"):
                self._progress(action_state(kind, data, "FAILED", reason))
        # Commit the idempotency key before any non-idempotent hardware request.
        if not reason:
            with self.journal.db:
                if kind == "display_head_screen":
                    pass
                elif kind == "check_floor_access":
                    self._check_floor_access(data["task_id"], data["role"], data["target_floor"])
                elif kind == "goto_poi":
                    self._navigation(self.nav.start(data, self._sample))
                elif kind == "cancel_task":
                    return_origin = data.get("return_origin") is True
                    lang = data.get("lang")
                    cancel_reason = "nav_returning_origin" if return_origin else "HUB_CANCELLED"
                    self._stop_arrival_gesture(cancel_reason)
                    if self._prompt_id is not None:
                        self.driver.abort(cancel_reason)
                        self._prompt_id = None
                    self._navigation(self.nav.cancel_task(
                        data["task_id"], return_origin=return_origin, lang=lang,
                    ))
                elif kind in protocol.PROGRAM:
                    if kind == "checkin_gesture" and self._is_checkin_tts_active():
                        aborted = self.driver.abort("CHECKIN_NEXT_STEP")
                        if aborted:
                            self._progress(aborted)
                    state = self.driver.start(kind, data)
                    report = getattr(self.driver, "last_clearance", None) or report
                    if kind == "play_dance" and report is not None:
                        self.journal.emit("safety.clearance_2m_result",
                                          report.to_payload(cmd, data["program_id"]))
                    self._progress(state)
        self.watchdog()
        return self.ack(cmd, reason)

    def _is_checkin_tts_active(self) -> bool:
        active = self.driver.active_action()
        return (
            active is not None
            and active.kind == "play_tts"
            and active.program_id.startswith("checkin_tts:")
        )

    def _check(self, kind, data):
        if not self.nav:
            return "OBSERVE_ONLY"
        if kind == "cancel_task":
            if not self.nav.active or self.nav.active.task_id != data["task_id"]:
                return "TASK_NOT_ACTIVE"
            return None
        preempt_checkin_tts = (kind == "checkin_gesture" and self._is_checkin_tts_active())
        if self.nav.active or (self.driver.is_busy() and not preempt_checkin_tts):
            return "BUSY"
        sample = self._fresh()
        reason = self._inhibit(sample, starting=True)
        if reason:
            return reason
        if kind == "goto_poi":
            if self.journal.known_task(data["task_id"]):
                return "TASK_ID_CONFLICT"
            return self.nav.validate_command(data, sample)
        return self.driver.validate_command(kind, data, allow_preempt_checkin_tts=preempt_checkin_tts)

    def _trigger_arrival_gesture(self, cmd_id: str, poi_id: str) -> None:
        if not self.arrival_gesture_enabled or self.mode != "live":
            return
        resource_id = ARRIVAL_GESTURE_BY_POI.get(poi_id)
        if not resource_id:
            return
        action_id, duration_ms = ARRIVAL_GESTURE_META[resource_id]
        try:
            reply = self.bridge.aimdk_action({
                "cmd_id": f"{cmd_id}:arrived_gesture",
                "program_id": "nav_arrived",
                "item_index": 0,
                "kind": "action",
                "action_id": action_id,
                "resource_id": resource_id,
                "duration_ms": duration_ms,
                "require_clearance_2m": False,
                "clearance_tier": "arrival_gesture",
            })
            self._arrival_gesture_active = bool(isinstance(reply, dict) and reply.get("accepted") is True)
        except (BridgeError, OSError, RuntimeError, ValueError):
            self._arrival_gesture_active = False

    def _stop_arrival_gesture(self, reason: str) -> None:
        if not self._arrival_gesture_active:
            return
        self._arrival_gesture_active = False
        try:
            self.bridge.aimdk_stop(reason, include_tts=False)
        except TypeError:
            try:
                self.bridge.aimdk_stop(reason)
            except (BridgeError, OSError, RuntimeError, ValueError):
                pass
        except (BridgeError, OSError, RuntimeError, ValueError):
            pass

    def _navigation(self, event):
        self._check_stop_receipt()
        status = event.payload.get("status")
        reason = event.payload.get("reason")
        poi_id = event.payload.get("poi_id")
        logger.info(
            "nav_event task=%s poi=%s status=%s reason=%s elapsed_ms=%s",
            event.payload.get("task_id"), poi_id, status, reason, event.payload.get("elapsed_ms"),
        )
        cancel_returning = (reason == "CANCEL_RETURNING_ORIGIN" and not event.terminal)
        if status == "RETURNING_ORIGIN" or cancel_returning:
            self._stop_arrival_gesture("nav_returning_origin")
        if not cancel_returning:
            self.journal.emit("nav.status", event.payload, event.cmd_id, active=not event.terminal)
        if (
            status == "AVOIDING_OBSTACLE"
            and reason in ("STALL_PROMPT", "PNC_PAUSED_STALL")
            and self.nav and not self.driver.is_busy()
        ):
            active = self.nav.active
            lang = active.lang if active and active.lang in _STALL_WARN_PROMPTS else "zh"
            try:
                warn_cmd = f"{event.cmd_id}:stallwarn:{int(self.clock() * 1000)}"
                state = self.driver.start("play_tts", {
                    "cmd_id": warn_cmd,
                    "program_id": "nav_stall",
                    "item_index": 0,
                    "text": _STALL_WARN_PROMPTS[lang],
                    "lang": lang,
                    "speed": 1.0,
                })
                if state and state.status == "STARTED":
                    self._prompt_id = warn_cmd
            except Exception:  # noqa: BLE001
                pass
            return
        if (
            status == "FAILED"
            and reason in ("NAV_STALL_TIMEOUT", "PNC_PAUSED_TIMEOUT", "PNC_FAILED")
            and not self.latched and self.nav and not self.driver.is_busy()
        ):
            lang = self.nav.last_lang if self.nav.last_lang in _NAV_STALL_FAIL_PROMPTS else "zh"
            try:
                fail_cmd = f"{event.cmd_id}:navfail"
                state = self.driver.start("play_tts", {
                    "cmd_id": fail_cmd,
                    "program_id": "nav_stall",
                    "item_index": 0,
                    "text": _NAV_STALL_FAIL_PROMPTS[lang],
                    "lang": lang,
                    "speed": 1.0,
                })
                if state and state.status == "STARTED":
                    self._prompt_id = fail_cmd
            except Exception:  # noqa: BLE001
                pass
            return
        should_arrived_prompt = (
            status == "ARRIVED" and poi_id != "welcome_origin"
            and not event.terminal and self.nav and self.nav.return_dwell_sec > 0
        )
        if (should_arrived_prompt or cancel_returning) and self.nav and not self.driver.is_busy():
            if should_arrived_prompt:
                self._trigger_arrival_gesture(event.cmd_id, str(poi_id or ""))
            active = self.nav.active
            lang = active.lang if active else "zh"
            override = active.arrival_spoken if (active and should_arrived_prompt) else ""
            prompt_text = (
                _cancel_return_prompt_text(lang)
                if cancel_returning
                else _arrival_prompt_text(str(poi_id or ""), lang, override)
            )
            try:
                suffix = "cancelret" if cancel_returning else "arrived"
                prompt_cmd = f"{event.cmd_id}:{suffix}"
                state = self.driver.start("play_tts", {
                    "cmd_id": prompt_cmd,
                    "program_id": "nav_arrived",
                    "item_index": 0,
                    "text": prompt_text,
                    "lang": lang,
                    "speed": 1.0,
                })
                if state and state.status == "STARTED":
                    self._prompt_id = prompt_cmd
                    self.nav.begin_tts_wait(10.0)
            except Exception:  # noqa: BLE001
                pass

    def _progress(self, state: ActionState):
        self._check_stop_receipt()
        if state.cmd_id == self._prompt_id:
            if state.status != "STARTED":
                self._prompt_id = None
                if self.nav is not None:
                    self.nav.finish_tts_wait()
            return
        self.journal.emit("action.progress", state.to_payload(), state.cmd_id, active=state.status == "STARTED")

    def _stop(self, reason):
        self._stop_arrival_gesture(reason)
        with self.journal.db:
            if self.nav and self.nav.active:
                self._navigation(self.nav.abort(reason))
            if self.driver.is_busy():
                state = self.driver.abort(reason)
                if state:
                    self._progress(state)

    def tick(self):
        if not self.watchdog() or self.clock() < self._next_tick:
            return
        self._next_tick = self.clock() + .2
        self._refresh()
        if not self.watchdog() or not self.nav:
            return
        sample = self._fresh(active=bool(self.nav.active))
        reason = self._inhibit(sample)
        if reason == "ESTOP" and not self.latched:
            self._latch()
        if reason and not (reason == "LOCAL_PROTECTION" and self.nav.active):
            if self.nav.active:
                logger.warning(
                    "nav_inhibit_stop task=%s poi=%s reason=%s",
                    self.nav.active.task_id, self.nav.active.poi_id, reason,
                )
            self._stop(reason)
            return
        with self.journal.db:
            if self.nav.active:
                for event in self.nav.tick(sample):
                    self._navigation(event)
            if self.driver.is_busy():
                state = self.driver.poll()
                if state and state.status != "STARTED":
                    self._progress(state)
        self.watchdog()

    def floor_allowed(self, role: str, floor: int) -> bool:
        return (role in ("guest", "staff") and type(floor) is int
                and floor in self.journal.policy().get(role + "_floors", []))

    def _check_floor_access(self, task: str, role: str, floor: int) -> bool:
        """Evaluate local floor allowlist without issuing any elevator or chassis motion."""
        allowed = self.floor_allowed(role, floor)
        role_label = "员工" if role == "staff" else "宾客"
        if allowed:
            detail = f"{floor}F 在{role_label}白名单内，本机权限核验放行（未启用物理梯控）"
            with self.journal.db:
                self.journal.escort_status(dict(
                    task_id=task, role=role, target_floor=floor,
                    phase="ARRIVED_FLOOR", detail=detail,
                ))
            return True
        prompt = "该楼层未授权，请联系前台。"
        with self.journal.db:
            self.journal.escort_status(dict(
                task_id=task, role=role, target_floor=floor,
                phase="WHITELIST_BLOCKED", detail=prompt,
            ))
        if (self.nav is not None and self.driver is not None
                and not self._inhibit(self._fresh(), starting=True)
                and not self.driver.is_busy() and not self.nav.active):
            self._prompt_id = uuid4().hex
            self._progress(self.driver.start("play_tts", dict(
                cmd_id=self._prompt_id, program_id=task, item_index=0, text=prompt, lang="zh", speed=1.0)))
        return False

    def elevator(self, task, role, floor, phase, detail="") -> bool:
        """Local permission gate only. M10 has no physical elevator actuator."""
        if not protocol.identifier(task) or phase not in protocol.PHASES or not self.watchdog():
            return False
        if not self.journal.escort_allowed(task, role, floor):
            return False
        if self.floor_allowed(role, floor) and phase != "WHITELIST_BLOCKED":
            return self._inhibit(self._fresh(), starting=True) is None
        prompt = "该楼层未授权，请联系前台。"
        with self.journal.db:
            self.journal.escort_status(dict(
                task_id=task, role=role if role in ("guest", "staff") else None,
                target_floor=floor if type(floor) is int and abs(floor) <= 10000 else None,
                phase="WHITELIST_BLOCKED", detail=prompt,
            ))
        if (not self._inhibit(self._fresh(), starting=True)
                and not self.driver.is_busy() and not self.nav.active):
            self._prompt_id = uuid4().hex
            self._progress(self.driver.start("play_tts", dict(
                cmd_id=self._prompt_id, program_id=task, item_index=0, text=prompt, lang="zh", speed=1.0)))
        return False
