"""Shared lobby navigation dispatch for manager commands and dialogue requests."""

from __future__ import annotations

import asyncio
from typing import Any

from .a_ws_gateway import RobotOfflineError, RobotWSGateway
from .config import get_poi_map
from .mutex_lock import TaskPriority


class GuideRejected(RuntimeError):
    """A request did not receive a positive navigation ACK."""


async def dispatch_guide(
    gateway: RobotWSGateway, *, task_id: str, poi_id: str, auto_return_origin: bool = True,
    manager: str | None = None, spoken_intro: str = "",
    lang: str = "zh", origin_return_confirmed: bool = False,
) -> dict[str, Any]:
    poi = get_poi_map()[poi_id]
    poi_name = poi["name_zh"]
    guide_name = poi.get("guide_name_zh") or poi_name
    norm_lang = lang if lang in {"zh", "en", "ja", "ko"} else "zh"
    mutex = gateway.mutex_lock
    if not gateway.is_online:
        raise GuideRejected("robot_offline")
    if gateway.state.estop or gateway.state.active_mode in {"ESTOP", "FAULT"}:
        raise GuideRejected("robot_locked")
    if manager is None:
        if poi_id == "charging_station":
            raise GuideRejected("operator_only")
        if poi_id == "welcome_origin" and origin_return_confirmed is not True:
            raise GuideRejected("operator_only")
        if not mutex.is_idle or gateway.state.active_mode != "IDLE" or gateway.state.estop is not False:
            raise GuideRejected("robot_busy")
    effective_auto_return = False if poi_id in {"welcome_origin", "charging_station"} else bool(auto_return_origin)
    acq = await mutex.acquire(
        task_id, TaskPriority.NAV_GOTO, "module_c" if manager else "module_d",
        "nav_guide", atomic=False,
        metadata={"poi_id": poi_id, "poi_name": poi_name, "manager": manager, "lang": norm_lang},
    )
    if not acq.acquired:
        raise GuideRejected(acq.reason)
    if mutex.current_lease() is not acq.lease:
        raise GuideRejected("preempted")
    try:
        default_intro = (
            "餐厅在楼上，机器人无法乘梯，我先带您到一楼电梯口，请随我来。"
            if poi_id == "restaurant"
            else "行李寄存可在前台办理，请随我前往前台。"
            if poi_id == "luggage"
            else f"请随我前往{guide_name}"
        )
        ack = await gateway.goto_poi(
            poi_id, task_id=task_id, auto_return_origin=effective_auto_return,
            spoken_intro=spoken_intro.strip() or default_intro,
            lang=norm_lang, wait_ack=True,
        )
    except (TimeoutError, asyncio.CancelledError) as exc:
        # The command may be running even without an ACK. Cancel by the exact
        # task ID, retaining the lease until A reports the outcome.
        if mutex.current_lease() is acq.lease and gateway.is_online:
            try:
                cancel = await gateway.cancel_task(task_id, reason="goto_unconfirmed")
                if cancel.get("reject_reason") == "TASK_NOT_ACTIVE":
                    await mutex.release(task_id, reason="not_active")
            except (RobotOfflineError, TimeoutError, OSError):
                pass
        if isinstance(exc, asyncio.CancelledError):
            raise
        raise GuideRejected("goto_unconfirmed") from None
    except (RobotOfflineError, OSError, ValueError) as exc:
        await mutex.release(task_id, reason="goto_dispatch_failed")
        raise GuideRejected("goto_dispatch_failed") from exc
    if ack.get("accepted") is not True:
        await mutex.release(task_id, reason="goto_rejected")
        raise GuideRejected(ack.get("reject_reason") or "robot_rejected")
    return ack
