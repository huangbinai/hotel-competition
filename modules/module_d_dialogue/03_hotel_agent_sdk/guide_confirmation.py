"""Single outstanding, destination-specific clarification. No SDK, audio or network I/O."""

from __future__ import annotations

from dataclasses import dataclass
import re
from threading import Lock
import time

from hub_bridge import VALID_TRIGGER_TYPES, opaque_id


WINDOW = 20.0
_PURPOSE = {
    "front_desk": r"办(?:理)?入住|退房|开发票",
    "self_checkin": r"办(?:理)?入住",
    "luggage": r"寄存(?:一下)?行李",
    "ballroom": r"参加(?:会议|婚宴)",
}
_BACKGROUND = {
    "luggage": r"我想(?:先)?寄存(?:一下)?行李[，,]",
    "elevator": r"我要去(?:12|13|十二|十三)楼吃饭[，,]",
}
_DESTINATIONS = frozenset({*_PURPOSE, "restroom", "elevator", "lobby_bar"})
_DECLINED = "这次没有申请带路。如需带路，请重新说出目的地。"


def compound(text, poi, name):
    """Accept only a whole, single-place utterance with an explicit request to guide."""
    dest = re.escape(name)
    if poi in _PURPOSE and re.fullmatch(
        rf"(?:请|麻烦你?)?带我[去到]{dest}(?:{_PURPOSE[poi]})(?:吧)?[。！.!]?", text
    ):
        return True
    prefix = rf"(?:{_BACKGROUND[poi]})?" if poi in _BACKGROUND else ""
    return bool(re.fullmatch(
        rf"{prefix}(?:请问)?{dest}在哪(?:里)?[？?，,]?(?:可以|能)(?:带我去|带我过去|带路)吗[？?。]?", text
    ))


@dataclass(frozen=True)
class GuideTurn:
    key: str
    session: str
    epoch: int
    reply: str = ""
    poi: str | None = None
    deadline: float | None = None
    direct_allowed: bool = False


def turn_key(session_id, event_id, user_text, normalized_text, trigger_type):
    return opaque_id("guide", session_id, event_id, user_text, normalized_text, trigger_type)


class GuideConfirmation:
    def __init__(self, catalog):
        self._names = {pid: row["name_zh"] for pid, row in catalog.items() if pid in _DESTINATIONS
                       and row["name_zh"] in row.get("guide_targets", [])}
        self._lock = Lock()
        self._current = self._pending = None
        self._seen = {}

    def clear(self):
        with self._lock:
            self._current = self._pending = None

    def begin(self, session_id, event_id, user_text, normalized_text, trigger_type, hint, mute, location_reply=""):
        with self._lock:
            now = time.monotonic()
            pending, self._pending = self._pending, None
            muted, epoch = mute
            key = turn_key(session_id, event_id, user_text, normalized_text, trigger_type)
            session = opaque_id("d_session", session_id)
            event = opaque_id("d_turn", session_id, event_id)
            self._seen = {k: v for k, v in self._seen.items() if v >= now}
            eligible = (session_id.strip() and event_id.strip() and not muted
                        and trigger_type in VALID_TRIGGER_TYPES and trigger_type != "proactive_vision"
                        and event not in self._seen and len(self._seen) < 2048)
            if len(self._seen) < 2048:
                self._seen.setdefault(event, now + 2 * WINDOW)
            raw, text = user_text.strip(), normalized_text.strip()
            turn = GuideTurn(key, session, epoch, direct_allowed=bool(eligible and not pending))
            if eligible and raw == text:
                if location_reply:
                    turn = GuideTurn(key, session, epoch, location_reply)
                elif text.startswith("确认去"):
                    turn = GuideTurn(key, session, epoch, _DECLINED)
                    if pending:
                        earlier, deadline = pending
                        name = self._names[earlier.poi]
                        if (earlier.session == session and earlier.epoch == epoch and now <= deadline
                                and text.rstrip("。！.!") == "确认去" + name):
                            turn = GuideTurn(key, session, epoch, f"我会尝试申请带您去{name}，请等候确认。",
                                             earlier.poi, deadline)
                elif hint in self._names and compound(text, hint, self._names[hint]):
                    name = self._names[hint]
                    limit = "只能带您到大堂电梯口。" if hint == "elevator" else ""
                    turn = GuideTurn(key, session, epoch, f"{limit}如需带路，请说“确认去{name}”。", hint)
                elif pending and text.rstrip("。！.!") in {"好", "好的", "是", "确认", "取消", "算了", "走吧"}:
                    turn = GuideTurn(key, session, epoch, _DECLINED)
            self._current = turn
            return turn

    def finish(self, turn, key, success, reply, mute):
        """Consume the turn once. A later input or mute transition invalidates slow replies."""
        with self._lock:
            if self._current is not turn:
                return False, None
            self._current = None
            if not success or turn.key != key or mute != (False, turn.epoch):
                return False, None
            if not turn.poi or reply != turn.reply:
                return turn.direct_allowed, None
            now = time.monotonic()
            if turn.deadline is None:
                self._pending = (turn, now + WINDOW)
            elif now <= turn.deadline:
                return False, turn.poi
            return False, None
