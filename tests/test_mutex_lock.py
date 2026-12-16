"""Offline unit tests for hub/mutex_lock.py priority and preemption rules."""

from __future__ import annotations

import pytest

from hub.mutex_lock import LockLease, RobotMutexLock, TaskPriority


@pytest.mark.asyncio
async def test_priority_preemption_and_idle_pms_rule() -> None:
    lock = RobotMutexLock(low_battery_threshold_pct=20.0)
    preemptions: list[tuple[str, str]] = []

    async def _on_preempt(old: LockLease, new: LockLease) -> None:
        preemptions.append((old.task_id, new.task_id))

    lock.set_preemption_callback(_on_preempt)
    assert lock.is_idle is True
    assert lock.can_claim_pms_task() is True

    # P5 PMS reception acquires when idle
    res_p5 = await lock.acquire("pms_1", TaskPriority.PMS_RECEPTION, "module_b", "vip_welcome")
    assert res_p5.acquired is True
    assert lock.can_claim_pms_task() is False

    # P4 navigation preempts P5 PMS
    res_p4 = await lock.acquire("nav_1", TaskPriority.NAV_GOTO, "module_a", "goto_poi")
    assert res_p4.acquired is True
    assert res_p4.preempted is not None and res_p4.preempted.task_id == "pms_1"

    # P5 cannot acquire when P4 is active
    res_p5_blocked = await lock.acquire("pms_2", TaskPriority.PMS_RECEPTION, "module_b", "guide_check_in")
    assert res_p5_blocked.acquired is False
    assert res_p5_blocked.reason == "robot_busy"

    # P2 program preempts P4 navigation and pauses proactive dialogue
    res_p2 = await lock.acquire("prog_1", TaskPriority.PROGRAM_PERFORMING, "module_c", "wedding_show")
    assert res_p2.acquired is True
    assert lock.is_proactive_dialogue_paused() is True
    assert lock.can_claim_pms_task() is False

    # P4 cannot preempt P2
    res_p4_denied = await lock.acquire("nav_2", TaskPriority.NAV_GOTO, "module_a", "goto_poi")
    assert res_p4_denied.acquired is False
    assert res_p4_denied.reason == "lower_or_equal_priority"

    # P0 E-Stop preempts P2 immediately
    res_p0 = await lock.acquire("estop_1", TaskPriority.ESTOP_FAULT, "module_a", "estop")
    assert res_p0.acquired is True
    assert ("prog_1", "estop_1") in preemptions

    assert await lock.release("estop_1") is True
    assert lock.is_idle is True


@pytest.mark.asyncio
async def test_p3_atomic_protection_and_low_battery_gate() -> None:
    lock = RobotMutexLock(low_battery_threshold_pct=20.0)

    # P3 check-in FSM / elevator escort is atomic by default
    res_p3 = await lock.acquire("chk_1", TaskPriority.CHECKIN_OR_ELEVATOR, "hub", "checkin_fsm")
    assert res_p3.acquired is True
    assert res_p3.lease is not None and res_p3.lease.atomic is True

    # P2 cannot preempt an atomic P3 session
    res_p2 = await lock.acquire("prog_1", TaskPriority.PROGRAM_PERFORMING, "module_c", "dance")
    assert res_p2.acquired is False
    assert res_p2.reason == "atomic_task_in_progress"

    # P1 manual override CAN preempt atomic P3
    res_p1 = await lock.acquire("mgr_stop", TaskPriority.MANUAL_OVERRIDE, "module_c", "manual_stop")
    assert res_p1.acquired is True
    await lock.release("mgr_stop")

    # Low battery (<20%) blocks new cloud dispatch (P2/P4/P5) while allowing P6/P0/P1
    lock.set_battery_state(15.0, charging=False)
    assert lock.can_claim_pms_task() is False
    for prio in (TaskPriority.PROGRAM_PERFORMING, TaskPriority.NAV_GOTO, TaskPriority.PMS_RECEPTION):
        denied = await lock.acquire(f"t_{prio.name}", prio, "hub", "test")
        assert denied.acquired is False
        assert denied.reason == "low_battery_recharging"

    res_p6 = await lock.acquire("chg_1", TaskPriority.RECHARGING, "module_a", "auto_recharge")
    assert res_p6.acquired is True
