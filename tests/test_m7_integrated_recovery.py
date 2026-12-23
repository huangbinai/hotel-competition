"""Cross-module M7 failures with loopback WebSockets, temporary DBs and simulated A/D."""

import asyncio
import json
from contextlib import asynccontextmanager, suppress

import httpx
import pytest
import websockets

from deploy.scripts.rehearsal_smoke import _assert_receipts, _bound_demo_doc
from hub.mutex_lock import TaskPriority
from modules.module_a_nav.nanhu_nav.nanhu.navigation.hub import Controller, Simulation, client
from modules.module_a_nav.nanhu_nav.nanhu.navigation.hub.protocol import envelope


async def until(predicate):
    async with asyncio.timeout(4):
        while not predicate():
            await asyncio.sleep(0.01)


@asynccontextmanager
async def connect_a(ctrl, http_url, cfg):
    task = asyncio.create_task(client.session(ctrl, http_url.replace("http:", "ws:"), cfg.robot_device_token))
    try:
        await until(lambda: ctrl.last_pong is not None and ctrl.server_time is not None)
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


@pytest.mark.asyncio
async def test_lost_policy_ack_reconnect_retries_once_and_obsolete_ack_does_not_confirm(live_hub_factory, tmp_path):
    app, _, url, cfg = await live_hub_factory()
    mgr = app.state.whitelist_sync
    pending = mgr.update_whitelist([1], [1, 18])
    device = cfg.robot_device_id

    def connect():
        return websockets.connect(f"{url}?device_id={device}", proxy=None,
                                  additional_headers={"Authorization": f"Bearer {cfg.robot_device_token}"})

    async def read(ws, kind):
        frame = json.loads(await asyncio.wait_for(ws.recv(), 2))
        assert frame["type"] == kind
        return frame

    async def heartbeat(ws):
        await ws.send(json.dumps(ctrl.heartbeat()))
        await read(ws, "hub.pong")

    with Controller(device, tmp_path / "a.sqlite", Simulation(_bound_demo_doc())) as ctrl:
        ctrl.connected()
        async with connect() as first:
            await heartbeat(first)
            original = await read(first, "cmd.sync_floor_whitelist")
            old_ack = ctrl.receive(original)
            assert old_ack["payload"]["accepted"] is True
            # Drop this ACK, then replace the old socket while the sender is waiting.
            async with connect() as second:
                ctrl.connected()
                await heartbeat(second)
                retry = await read(second, "cmd.sync_floor_whitelist")
                assert retry["payload"]["cmd_id"] != original["payload"]["cmd_id"]
                assert retry["payload"]["updated_at"] == pending["updated_at"]
                await second.send(json.dumps(old_ack))
                await heartbeat(second)
                assert mgr.get_whitelist() == pending
                ack = ctrl.receive(retry)
                assert ack["payload"]["accepted"] is True
                await second.send(json.dumps(ack))
                await until(lambda: mgr.get_whitelist()["synced_to_robot"])
                assert mgr.get_whitelist()["last_sync_cmd_id"] == retry["payload"]["cmd_id"]
                await heartbeat(second)
                assert not ctrl.elevator("deny", "guest", 12, "CALLING_ELEVATOR")
        async with connect() as third:
            await heartbeat(third)
            await heartbeat(third)
            assert app.state.robot_gateway.wire_commands_sent == 2


@pytest.mark.asyncio
async def test_reconnect_rechecks_version_after_late_ack(live_hub_factory):
    app, _, url, cfg = await live_hub_factory()
    mgr = app.state.whitelist_sync
    device = cfg.robot_device_id
    async with websockets.connect(f"{url}?device_id={device}", proxy=None,
                                  additional_headers={"Authorization": f"Bearer {cfg.robot_device_token}"}) as ws:
        async def send(kind, **payload):
            await ws.send(json.dumps(envelope(device, kind, payload)))

        await send("robot.heartbeat", active_mode="IDLE", battery_pct=85, estop=False)
        assert json.loads(await asyncio.wait_for(ws.recv(), 2))["type"] == "hub.pong"
        old = json.loads(await asyncio.wait_for(ws.recv(), 2))["payload"]
        current = mgr.update_whitelist([1], [1, 18])
        await send("cmd.ack", cmd_id=old["cmd_id"], accepted=True)
        fresh = json.loads(await asyncio.wait_for(ws.recv(), 2))["payload"]
        assert fresh["updated_at"] == current["updated_at"] and fresh["guest_floors"] == [1]
        assert mgr.get_whitelist() == current
        await send("cmd.ack", cmd_id=fresh["cmd_id"], accepted=False, reject_reason="STALE_WHITELIST")
        await send("robot.heartbeat", active_mode="IDLE", battery_pct=85, estop=False)
        assert json.loads(await asyncio.wait_for(ws.recv(), 2))["type"] == "hub.pong"
        assert mgr.get_whitelist() == current
        assert app.state.robot_gateway.wire_commands_sent == 2


@pytest.mark.asyncio
async def test_replayed_abort_and_pending_revoke_do_not_resume_show(live_hub_factory, tmp_path, fake_d):
    hooks, dialogue = fake_d
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=hooks), base_url="http://fake-d") as http:
        app, url, _, cfg = await live_hub_factory(dialogue_http_client=http)
        state = app.state
        runner = state.program_runner
        runner.save_program({
            "program_id": "show", "name": "迎宾", "theme": "wedding", "description": "模拟",
            "schedule": {"mode": "manual"},
            "items": [{"item_id": "one", "order": 0, "offset_sec": 0, "duration_sec": 1,
                       "type": "gesture", "params": {"action_id": "wave_hands"}}],
        })
        backend = Simulation(_bound_demo_doc(), measure=lambda: 2.4)
        with Controller(cfg.robot_device_id, tmp_path / "a.sqlite", backend) as ctrl:
            async with connect_a(ctrl, url, cfg):
                await until(lambda: state.whitelist_sync.get_whitelist()["synced_to_robot"])
                run = await runner.start_program("show")
                await until(lambda: ctrl.action is not None)
                cid = ctrl.action["cmd_id"]
                assert dialogue.proactive_muted
            result = await runner.wait_for_run(run["run_id"], timeout=3)
            assert result["status"] == "FAILED" and state.mutex_lock.is_idle
            assert backend.safe_pose and ctrl.action is None
            assert [x["muted"] for x in dialogue.mute_history] == [True, False]
            pending = await state.whitelist_sync.update_and_sync([1], [1, 18])
            assert pending["reason"] == "robot_offline"
            async with connect_a(ctrl, url, cfg):
                def aborts():
                    return [e["payload"] for e in state.db.list_events(event_type="program_execution_event")
                            if e["payload"].get("cmd_id") == cid and e["payload"].get("action_status") == "ABORTED"]

                await until(lambda: aborts() and state.whitelist_sync.get_whitelist()["synced_to_robot"])
                assert len(aborts()) == 1 and aborts()[0]["error"] == "HUB_DISCONNECTED"
                assert ctrl.journal.policy()["guest_floors"] == [1]
                assert runner.list_runs() == [result] and not runner.is_running
                assert not dialogue.proactive_muted and not state.robot_gateway._action_futures
                assert not any(e["payload"]["phase"] in {"COMPLETED", "STOPPED"}
                               for e in state.db.list_events(event_type="program_execution_event"))


@pytest.mark.asyncio
async def test_auto_return_lease_survives_first_arrival_until_replayed_cancel(live_hub_factory, tmp_path):
    app, url, _, cfg = await live_hub_factory()
    state = app.state
    clock = [0.0]
    backend = Simulation(_bound_demo_doc(), clock=lambda: clock[0])
    with Controller(cfg.robot_device_id, tmp_path / "nav.sqlite", backend, clock=lambda: clock[0]) as ctrl:
        async with connect_a(ctrl, url, cfg):
            await state.mutex_lock.acquire("guide", TaskPriority.NAV_GOTO, "module_c", "nav_guide")
            ack = await state.robot_gateway.goto_poi("self_checkin", task_id="guide")
            assert ack["accepted"]
            clock[0] = backend.agent.duration + 0.01
            ctrl.tick()
            await until(lambda: any(e["payload"]["nav_status"] == "ARRIVED"
                                    for e in state.db.list_events(event_type="nav_task_event")))
            assert state.mutex_lock.current_lease().task_id == "guide"
        assert ctrl.nav is None and backend.ready() is None
        async with connect_a(ctrl, url, cfg):
            await until(lambda: state.mutex_lock.is_idle)
            events = state.db.list_events(event_type="nav_task_event")
            assert [e["payload"]["nav_status"] for e in events] == ["CANCELLED", "ARRIVED", "STARTED"]
            assert events[0]["payload"]["reason"] == "HUB_DISCONNECTED"


@pytest.mark.parametrize("kind", ["cmd.checkin_gesture", "cmd.play_action"])
def test_rehearsal_rejects_busy_even_if_a_completion_was_seen(kind):
    payload = {"cmd_id": "cmd1", "state": "DONE"} if kind == "cmd.checkin_gesture" else {"cmd_id": "cmd1", "item_index": 2}
    commands = [(kind, payload, {"cmd_id": "cmd1", "accepted": False, "reject_reason": "BUSY"})]
    events = [{"payload": {"cmd_id": "cmd1", "phase": "ACTION_PROGRESS", "action_status": "COMPLETED"}}]
    with pytest.raises(AssertionError, match="BUSY"):
        _assert_receipts(commands, events, [(kind, payload.get("state", 2))])
