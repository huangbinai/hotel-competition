"""Priority slot-stack coordinator for A3-Ultra curved head-screen playback."""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
import logging
import threading
import time
from typing import Any, Callable


logger = logging.getLogger(__name__)


class HeadScreenPriority(IntEnum):
    """Strict head-screen priority layers (lower numeric value wins)."""

    SAFETY = 0
    PROGRAM = 1
    WORKFLOW = 2
    OTA = 3
    DIALOGUE = 4
    IDLE = 5


@dataclass
class _ScreenSlot:
    source: str
    asset_id: str
    repeat: int
    wire_priority: int
    layer: int
    expires_at: float | None
    seq: int


class HeadScreenCoordinator:
    """Thread-safe priority slot stack with deduplication and single-timer TTL auto-revert."""

    DEFAULT_SOURCE = "idle"
    DEFAULT_ASSET_ID = "hotel_expr_neutral"
    DEFAULT_REPEAT = -1
    DEFAULT_WIRE_PRIORITY = 100

    def __init__(
        self,
        play_fn: Callable[[str, int, int], dict[str, Any]],
        *,
        on_played: Callable[[str, int, str, int], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._play_fn = play_fn
        self._on_played = on_played
        self._clock = clock
        self._lock = threading.RLock()
        self._slots: dict[str, _ScreenSlot] = {}
        self._seq: int = 0
        self._timer: threading.Timer | None = None
        self._closed: bool = False
        # Track the last hardware-played state so identical loops (-1) are deduplicated.
        self._applied_source: str = self.DEFAULT_SOURCE
        self._applied_asset_id: str = self.DEFAULT_ASSET_ID
        self._applied_repeat: int = self.DEFAULT_REPEAT
        self._applied_layer: int = int(HeadScreenPriority.IDLE)

    def _prune_locked(self, now: float) -> None:
        expired = [
            src
            for src, slot in self._slots.items()
            if slot.expires_at is not None and now >= slot.expires_at
        ]
        for src in expired:
            del self._slots[src]

    def _pick_winner_locked(self, now: float) -> tuple[str, str, int, int, int]:
        self._prune_locked(now)
        if not self._slots:
            return (
                self.DEFAULT_SOURCE,
                self.DEFAULT_ASSET_ID,
                self.DEFAULT_REPEAT,
                self.DEFAULT_WIRE_PRIORITY,
                int(HeadScreenPriority.IDLE),
            )
        winner = min(self._slots.values(), key=lambda s: (s.layer, -s.seq))
        return (
            winner.source,
            winner.asset_id,
            winner.repeat,
            winner.wire_priority,
            winner.layer,
        )

    def _reschedule_timer_locked(self, now: float) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if self._closed:
            return
        soonest: float | None = None
        for slot in self._slots.values():
            if slot.expires_at is not None:
                if soonest is None or slot.expires_at < soonest:
                    soonest = slot.expires_at
        if soonest is None:
            return
        delay = max(0.005, soonest - now)
        timer = threading.Timer(delay, self._on_timer_fired)
        timer.name = "hotel-head-screen-ttl"
        timer.daemon = True
        self._timer = timer
        timer.start()

    def _on_timer_fired(self) -> None:
        try:
            self._reconcile()
        except Exception:
            logger.exception("head_screen_ttl_reconcile_failed")

    def _reconcile(self, *, requested_source: str | None = None) -> dict[str, Any]:
        with self._lock:
            if self._closed:
                if requested_source is not None:
                    return {"ok": False, "error": "SERVICE_CLOSED", "detail": "头屏服务已关闭"}
                return {
                    "ok": True,
                    "source": self._applied_source,
                    "asset_id": self._applied_asset_id,
                    "repeat": self._applied_repeat,
                    "layer": self._applied_layer,
                    "deduped": True,
                }
            now = self._clock()
            source, asset_id, repeat, wire_prio, layer = self._pick_winner_locked(now)
            self._reschedule_timer_locked(now)
            if requested_source is not None and requested_source != source:
                return {"ok": True, "deferred": True, "active_source": source,
                        "active_asset_id": asset_id, "active_layer": layer}
            same_loop = (
                repeat == -1
                and self._applied_repeat == -1
                and self._applied_asset_id == asset_id
            )
            # A lower-priority TTL expiry must not restart an active countdown.
            same_one_shot = (requested_source is None and self._applied_repeat == repeat == 1
                             and source == self._applied_source and asset_id == self._applied_asset_id)
            if same_loop or same_one_shot:
                self._applied_source = source
                self._applied_layer = layer
                return {
                    "ok": True,
                    "source": source,
                    "asset_id": asset_id,
                    "repeat": repeat,
                    "layer": layer,
                    "deduped": True,
                }

        # Invoke hardware play outside lock so I/O never blocks other slots or timers.
        res = self._play_fn(asset_id, repeat, wire_prio)
        if res.get("ok") is not True or res.get("accepted") is False or res.get("error"):
            return {"ok": False, "error": res.get("error") or "SCREEN_REJECTED",
                    "detail": res.get("detail") or "头屏未接受播放请求", "result": res}
        with self._lock:
            if self._closed:
                # The observer may already have torn down the event store.
                return {"ok": False, "error": "SERVICE_CLOSED", "detail": "头屏服务已关闭", "result": res}
            self._applied_source = source
            self._applied_asset_id = asset_id
            self._applied_repeat = repeat
            self._applied_layer = layer
            latest = self._pick_winner_locked(self._clock())
        if latest[:3] != (source, asset_id, repeat):
            # A late hardware reply must not leave a cleared or preempted
            # program covering the winning safety slot. Never lock around I/O.
            current = self._reconcile()
            if requested_source is not None and current.get("ok"):
                return {**current, "deferred": True, "active_source": current.get("source")}
            return current
        if self._on_played is not None:
            try:
                self._on_played(asset_id, repeat, source, layer)
            except Exception:
                logger.exception("head_screen_on_played_failed asset=%s source=%s", asset_id, source)
        return {
            "ok": True,
            "source": source,
            "asset_id": asset_id,
            "repeat": repeat,
            "layer": layer,
            "deduped": False,
            "result": res,
        }

    def set_slot(
        self,
        source: str,
        asset_id: str,
        *,
        repeat: int = -1,
        wire_priority: int = 100,
        layer: int | HeadScreenPriority = HeadScreenPriority.WORKFLOW,
        ttl_sec: float | None = None,
    ) -> dict[str, Any]:
        """Insert or update a named source slot and apply if it wins priority."""
        clean_source = str(source or "manual").strip() or "manual"
        eff_layer = int(layer)
        eff_ttl = None if ttl_sec is None else max(0.0, float(ttl_sec))
        with self._lock:
            if self._closed:
                return {"ok": False, "error": "SERVICE_CLOSED", "detail": "头屏服务已关闭"}
            now = self._clock()
            self._prune_locked(now)
            self._seq += 1
            expires_at = (now + eff_ttl) if eff_ttl is not None else None
            requested = _ScreenSlot(
                source=clean_source,
                asset_id=asset_id,
                repeat=int(repeat),
                wire_priority=int(wire_priority),
                layer=eff_layer,
                expires_at=expires_at,
                seq=self._seq,
            )
            prior = self._slots.get(clean_source)
            self._slots[clean_source] = requested
            win_source, win_asset, _, _, win_layer = self._pick_winner_locked(now)
            if win_source != clean_source:
                # Deferred content ages in the queue. Do not reveal an old
                # promotion after a higher priority show has finished.
                self._reschedule_timer_locked(now)
                return {
                    "ok": True,
                    "asset_id": asset_id,
                    "repeat": int(repeat),
                    "deferred": True,
                    "active_asset_id": win_asset,
                    "active_source": win_source,
                    "active_layer": win_layer,
                }
            # A winning safety banner must have its full display interval
            # even if dispatch or the HDU acknowledgement is slow.
            requested.expires_at = None
        rollback = False
        try:
            result = self._reconcile(requested_source=clean_source)
            if result.get("ok") is not True:
                rollback = True
            return result
        except Exception:
            rollback = True
            raise
        finally:
            with self._lock:
                if self._slots.get(clean_source) is requested:
                    now = self._clock()
                    if rollback:
                        if prior is None:
                            self._slots.pop(clean_source, None)
                        else:
                            self._slots[clean_source] = prior
                        self._reschedule_timer_locked(now)
                    elif eff_ttl is not None:
                        requested.expires_at = now + eff_ttl
                        self._reschedule_timer_locked(now)

    def clear_source(self, source: str) -> dict[str, Any]:
        """Remove a single source slot and reconcile to the next highest slot or neutral."""
        return self.clear_sources([source])

    @property
    def sequence(self) -> int:
        with self._lock:
            return self._seq

    def clear_sources(self, sources: list[str] | tuple[str, ...] | set[str], *,
                      through_seq: int | None = None) -> dict[str, Any]:
        """Remove one or more source slots and reconcile to the next highest slot or neutral."""
        with self._lock:
            removed = False
            for src in sources:
                if src in self._slots and (through_seq is None or self._slots[src].seq <= through_seq):
                    del self._slots[src]
                    removed = True
        reconciled = self._reconcile()
        reconciled["cleared"] = removed
        return reconciled

    def current_state(self) -> dict[str, Any]:
        """Return a thread-safe snapshot of the active winning slot and stack."""
        with self._lock:
            now = self._clock()
            source, asset_id, repeat, wire_prio, layer = self._pick_winner_locked(now)
            return {
                "source": source,
                "asset_id": asset_id,
                "repeat": repeat,
                "wire_priority": wire_prio,
                "layer": layer,
                "applied_asset_id": self._applied_asset_id,
                "active_sources": sorted(self._slots.keys()),
            }

    def shutdown(self) -> None:
        """Cancel any pending TTL timer and prevent future timer reconciliations."""
        with self._lock:
            self._closed = True
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
