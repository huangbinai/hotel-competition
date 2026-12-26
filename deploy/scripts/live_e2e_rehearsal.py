"""M11 four-end protocol rehearsal. Only the upstream hardware and voice input are synthetic."""

from __future__ import annotations

import argparse
import asyncio
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from datetime import datetime, timedelta
from http.server import ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import socket
import struct
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from uuid import uuid4

import httpx
import uvicorn

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT, ROOT / "modules/module_b_pms/src", ROOT / "modules/module_d_dialogue/03_hotel_agent_sdk"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from deploy.scripts.offline_pms import create_offline_pms, loopback_only

# Install the process-wide guard before any hotel app or SDK module is imported.
if __name__ == "__main__":
    sys.addaudithook(loopback_only)
    os.environ.update(HOTEL_SKILL_ISOLATION="true", MOCK_ROBOT_ENABLED="false", NO_PROXY="127.0.0.1,localhost")

from hotel_b.tasks import LEASE_SECONDS, now as pms_now
from hotel_callbacks import create_hotel_callbacks
from hub.config import HubConfig
from hub.mutex_lock import TaskPriority
from hub_bridge import DialogueControlState, HubBridge, opaque_id
from metrics_logger import MetricsLogger
from modules.module_a_nav.live import hdu_bridge as hdu
from modules.module_a_nav.live.aimdk_actions import RESOURCE_MAP
from modules.module_a_nav.live.bridge_client import BridgeClient, BridgeError
from modules.module_a_nav.live.controller import LiveController
from modules.module_a_nav.live.nav_executor import ORIGIN, POI_IDS
from modules.module_a_nav.nanhu_nav.nanhu.navigation.hub.client import session
from modules.module_c_dashboard.backend.main import create_app
from ota_manager import OtaReviewManager

HOST = "127.0.0.1"
MUTE_PATH = "/api/control/proactive-mute"  # robot_ws_protocol and hotel_callbacks wire spelling
MOTIONS = {"wave_hands": "v32_danhui_Skeleton0_ta", "bow_welcome": "v31_jugongzhixie2_Skeleton1",
           "hand_heart": "v31_heart_pose"}


def _bindings():
    return {"map_id": 17, "pois": {
        poi: {"target": dict(source="map", id=i, x=float(i), y=0.0, yaw=0.1),
              "path": "/rpc/aimdk.protocol.PncService/PlanningNaviToGoal",
              "payload": {"map_id": 17, "target_id": i}}
        for i, poi in enumerate(sorted(POI_IDS), 1)}}


def _bridge_resources():
    resources = json.loads(RESOURCE_MAP.read_text(encoding="utf-8"))
    groups = {"actions": "action", "gestures": "checkin_gesture", "expressions": "expression", "dances": "dance"}
    return {kind: {k: v for k, v in resources[group].items() if v is not None} for group, kind in groups.items()}


def _cloud(distance):
    fields = [SimpleNamespace(name=name, offset=i * 4, datatype=7, count=1) for i, name in enumerate("xyz")]
    return SimpleNamespace(width=1, height=1, point_step=12, row_step=12, fields=fields,
                           is_bigendian=False, data=struct.pack("<fff", distance, 0.0, 0.8))


class _FakeRobotRpc(hdu.HttpRpc):
    """Select the native PlayMotion code path, with no real RPC transport or routes."""

    def __init__(self):
        # Bridge uses route membership for capabilities. Never construct an HDU connection.
        self.routes = {name: (HOST, 0, f"/rpc/aimdk.protocol.PncService/{name}") for name in (
            *hdu.PNC_GOALS, "Telemetry", "ActionCancel", "PlayMotion", "StopMotion", "GetAction",
            "CheckinGesture", "ActionStatus", "ActionStop", "PlayTTS", "GetAudioStatus", "StopTTSTraceId")}
        self.disabled = set()
        self.calls = []
        self.battery = 92
        self.distance = 2.5
        self.motion = None
        self.hold_motion = False
        self.running_frames = 0
        self.unexpected = []

    def calls_for(self, method):
        return [body for name, body in self.calls if name == method]

    def call(self, method, payload):
        self.calls.append((method, dict(payload)))
        success = {"header": {"code": "0"}, "state": "CommonState_SUCCESS"}
        if method == "Telemetry":
            return dict(ok=True, data=dict(map_id=17, pose=dict(x=1., y=0., yaw=.1, floor="1F"),
                        localization_ok=True, stationary=True, motion_free=True, battery_pct=[95, self.battery],
                        charging=False, estop=False, motion_action="MotionControlAction_MOTION", alerts=[], blockers=[]))
        if method in ("PlanningNaviToGoal", "ActionCancel"):
            return dict(success, task_id=payload["task_id"])
        if method == "ActionGetState":
            return dict(success, task_id=payload["task_id"], state="PncServiceState_SUCCESS")
        if method in ("PlayTTS", "StopTTSTraceId"):
            return dict(success, trace_id=payload["trace_id"])
        if method == "GetAudioStatus":
            return dict(ok=True, trace_id=payload["trace_id"], tts_status="TTSStatusType_End")
        if method == "CheckinGesture":
            return dict(ok=True, accepted=True, cmd_id=payload["cmd_id"], status="COMPLETED")
        if method == "PlayMotion":
            self.motion = payload["motion_name"]
            self.running_frames = 0
            return success
        if method == "StopMotion":
            self.motion = None
            return success
        self.unexpected.append(method)
        raise ValueError("unexpected upstream method")

    def sample(self, bridge):
        bridge.sensor.update("pointcloud", _cloud(self.distance), source="/perception/pcl_filtered_body")
        # V3.3 MotionControlMotionInfoChannel. A named motion must actually be
        # observed running and then idle before Bridge can confirm completion.
        ms = bridge.clock()
        stamp = b"\x18" + hdu.ros_rpc._varint(ms)
        header = b"\x12" + bytes([len(stamp)]) + stamp
        motion = b""
        if self.motion:
            name = self.motion.encode()
            motion = b"\x08\x01\x1a" + bytes([len(name)]) + name
            self.running_frames += 1
            if self.running_frames >= 2 and not self.hold_motion:
                self.motion = None
        data = b"\x0a" + bytes([len(header)]) + header + b"\x1a\x00\x42" + bytes([len(motion)]) + motion
        bridge.ros.receive(hdu.MOTION_TOPIC, SimpleNamespace(serialization_type="pb", data=data), ms * 10**6)


class _LoopbackBridge(ThreadingHTTPServer):
    daemon_threads = False
    allow_reuse_address = False

    def __init__(self, bridge, errors):
        self.bridge = bridge
        self.errors = errors
        self.token = uuid4().hex.encode("ascii")
        super().__init__((HOST, 0), hdu.Handler)

    def handle_error(self, request, client_address):
        self.errors.append("bridge_handler")

    @contextmanager
    def running(self):
        watchdog = threading.Thread(target=self.bridge.watchdog, name="m11-watchdog")
        server = threading.Thread(target=self.serve_forever, args=(.05,), name="m11-bridge")
        watchdog.start()
        server.start()
        try:
            yield BridgeClient(f"http://{HOST}:{self.server_port}", token=self.token.decode(), timeout=1.)
        finally:
            self.shutdown()
            server.join()
            self.bridge.close()
            watchdog.join()
            self.server_close()


class _Controller(LiveController):
    """Observe actual WebSocket commands and consecutive stationary frames without advancing clocks."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.commands = []
        self.stops = []

    def receive(self, frame):
        ack = super().receive(frame)
        if frame["type"].startswith("cmd."):
            self.commands.append((frame["type"], frame["payload"], ack["payload"]))
        return ack

    def tick(self):
        leg = self.nav.active
        before = leg.stationary_frames if leg else 0
        super().tick()
        if leg and leg.stationary_frames != before:
            self.stops.append((leg.task_id, leg.poi_id, leg.stationary_frames, leg.last_stamp))


class _Dialogue:
    def __init__(self, hub_url, token, tmp):
        self.control_state = DialogueControlState()
        self.cues = []
        base = hub_url + "/api/hub/events/"
        self.bridge = HubBridge(dialogue_push_url=base + "dialogue", ota_webhook_url=base + "ota-screen",
                                nav_request_url=base + "nav-request", ingest_token=token, timeout_sec=5.)
        self.ota_manager = OtaReviewManager(webhook_url=self.bridge.ota_webhook_url, hub_bridge=self.bridge)
        # MetricsLogger owns the real GuideConfirmation.begin/finish pair and dispatch decision.
        self.metrics = MetricsLogger(tmp / "turns.jsonl", hub_bridge=self.bridge)

    def is_proactive_blocked(self):
        return self.control_state.proactive_muted

    def accept_checkin(self, record):
        self.cues.append(record)
        return True

    async def flush(self):
        assert await asyncio.to_thread(self.bridge.flush, 6.)
        assert self.bridge.failed_count == self.bridge.dropped_count == 0

    async def turn(self, event, text, answer=""):
        args = dict(session_id="rehearsal", event_id=event, user_text=text, normalized_text=text,
                    mute=self.control_state.guide_mute_state)
        turn = self.metrics.begin_guide(**args)
        self.metrics.record(**args, guide_turn=turn, assistant_text=turn.reply or answer,
                            route="business", elapsed_ms=0.)
        await self.flush()
        return turn

    async def close(self):
        self.ota_manager.close()
        await asyncio.to_thread(self.bridge.stop)


async def _until(predicate, timeout=10.):
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(.04)


def _socket(stack):
    sock = stack.enter_context(socket.socket())
    sock.bind((HOST, 0))
    return sock, f"http://{HOST}:{sock.getsockname()[1]}"


@asynccontextmanager
async def _serve(app, sock):
    config = uvicorn.Config(app, host=HOST, port=0, access_log=False, log_config=None,
                            proxy_headers=False, lifespan="on", ws="websockets-sansio")
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        await _until(lambda: server.started or task.done())
        assert server.started and not task.done()
        yield
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, 10.)


async def _request(client, method, path, body=None, status=200):
    response = await client.request(method, path, json=body)
    if response.status_code != status:
        raise AssertionError(f"{method} {path.split('/')[2]} HTTP {response.status_code}")
    return response.json()


class _Tracks:
    def __init__(self, state, ctrl, rpc, dialogue, hub, pms, hooks, tmp):
        self.state, self.ctrl, self.rpc, self.d = state, ctrl, rpc, dialogue
        self.hub, self.pms, self.hooks, self.tmp = hub, pms, hooks, tmp
        self.gateway, self.mutex = state.robot_gateway, state.mutex_lock

    def commands_since(self, mark):
        return [c for c in self.ctrl.commands[mark:] if c[0] != "cmd.display_head_screen"]

    def events(self, kind, source=None):
        return list(reversed(self.state.db.list_events(event_type=kind, source_module=source, limit=500)))

    def navigation(self, task):
        return [(e["payload"]["nav_status"], e["payload"]["poi_id"])
                for e in self.events("nav_task_event", "module_a") if e["task_id"] == task]

    def progress(self, cmd):
        return [e["payload"] for e in self.events("program_execution_event", "module_a")
                if e["payload"].get("cmd_id") == cmd and e["payload"]["phase"] == "ACTION_PROGRESS"]

    def checked_action(self, command, kind, owner, index=0, terminal="COMPLETED"):
        actual, body, ack = command
        assert actual == "cmd." + kind and ack["accepted"] is True and ack["cmd_id"] == body["cmd_id"]
        assert body.get("program_id", body.get("session_id")) == owner
        reports = self.progress(body["cmd_id"])
        assert reports and all(r["program_id"] == owner and r["item_index"] == index for r in reports)
        statuses = [r["action_status"] for r in reports]
        instant = kind == "checkin_gesture" and body["gesture_target"] == "step_back_privacy"
        assert statuses == ([terminal] if instant else ["STARTED", terminal])
        assert reports[-1]["error"] == ("ESTOP" if terminal == "ABORTED" else None)
        return body

    async def arrived(self, task, poi, auto=False):
        legs = [poi, ORIGIN] if auto else [poi]
        expected = [("STARTED", poi), ("ARRIVED", poi)]
        if auto:
            expected.extend([("RETURNING_ORIGIN", ORIGIN), ("ARRIVED", ORIGIN)])
        await _until(lambda: self.ctrl.nav.active is None and self.mutex.is_idle, 20.)
        assert self.navigation(task) == expected
        frames = [(p, n, stamp) for tid, p, n, stamp in self.ctrl.stops if tid == task]
        assert [(p, n) for p, n, _ in frames] == [(p, n) for p in legs for n in (1, 2)]
        assert all(a[2] < b[2] for a, b in zip(frames, frames[1:]))
        goals = self.rpc.calls_for("PlanningNaviToGoal")[-len(legs):]
        assert [g["target_id"] for g in goals] == [self.ctrl.nav.goals[p]["target"]["id"] for p in legs]
        assert [g["task_id"] for g in goals] == [p["task_id"] for p in self.rpc.calls_for("ActionGetState")[-len(legs):]]

    async def track1(self):
        mark = len(self.ctrl.commands)
        for lang, question, answer in (
            ("zh", "前台在哪里？", "前台在一楼大堂。"), ("en", "Where is the front desk?", "In the first-floor lobby."),
            ("ja", "フロントはどこですか？", "一階ロビーです。"), ("ko", "프런트가 어디에 있나요?", "1층 로비에 있습니다."),
        ):
            turn = await self.d.turn(lang, question, answer)
            assert turn.lang == lang and turn.poi is None
        metrics = self.events("dialogue_turn_metrics", "module_d")
        assert len(metrics) == 4 and {e["payload"]["lang"] for e in metrics} == {"zh", "en", "ja", "ko"}
        assert all(e["payload"]["resolved"] and e["payload"]["wakeup_to_first_audio_ms"] is None for e in metrics)
        # 2-turn safety check still applies to explicit return-to-origin requests.
        origin_offer = "请返回迎宾原点"
        assert "确认返回迎宾原点" in (await self.d.turn("decline_offer", origin_offer)).reply
        assert (await self.d.turn("decline", "取消")).poi is None
        assert (await self.d.turn("stale", "确认返回迎宾原点")).poi is None
        hints = self.events("nav_task_event", "module_d")
        assert opaque_id("navreq", "rehearsal", "decline_offer") in {e["event_id"] for e in hints}
        assert all(e["task_id"] is None and not e["payload"]["dispatch_requested"]
                   and e["payload"]["reason"] == "intent_only" for e in hints)
        assert len(self.ctrl.commands) == mark and self.mutex.is_idle
        # Explicit 1F guide request now dispatches directly in 1 turn.
        direct_turn = await self.d.turn("direct_front_desk", "带我去前台办入住吧。")
        assert direct_turn.dispatch_ready is True and direct_turn.poi == "front_desk"
        (kind, body, ack), = self.commands_since(mark)
        assert kind == "cmd.goto_poi" and ack["accepted"] and body["auto_return_origin"] and body["poi_id"] == "front_desk"
        dispatch, = [e for e in self.events("nav_task_event", "module_d") if e["payload"]["dispatch_requested"]]
        assert dispatch["task_id"] == body["task_id"] and dispatch["event_id"] == opaque_id("navreq", "rehearsal", "direct_front_desk")
        await self.arrived(body["task_id"], "front_desk", auto=True)
        await _until(lambda: self.d.ota_manager.get_snapshot()["total_triggers"] == 1)
        await self.d.flush()
        screen = await _request(self.hub, "GET", "/api/screen/state")
        assert (screen["action"], screen["trigger_source"], screen["lang"]) == ("SHOW_OTA_QR", "nav_arrived", "zh")
        return dict(languages=sorted(e["payload"]["lang"] for e in metrics), confirmed_trips=1,
                    unconfirmed_trips=0, stationary_frames_per_leg=2, returned_to=ORIGIN, ota=screen["action"],
                    ota_initiator="hub_on_nav_arrived", dialogue_input="synthetic_text")

    async def goto(self, poi):
        result = await _request(self.hub, "POST", "/api/robot/goto-poi", dict(poi_id=poi, auto_return_origin=False))
        assert result["ack"]["accepted"] is True
        return result["task_id"]

    async def track2(self):
        assert len(self.ctrl.nav.goals) == 9 and set(self.ctrl.nav.goals) == POI_IDS
        for poi in sorted(POI_IDS - {ORIGIN}):
            await self.arrived(await self.goto(poi), poi)
        task = await self.goto("self_checkin")
        await _until(lambda: self.navigation(task) == [("STARTED", "self_checkin")])
        ticket = self.ctrl.nav.active.ticket
        cancelled = await _request(self.hub, "POST", "/api/robot/cancel-nav", {})
        assert cancelled["robot_notified"] and cancelled["task_id"] == task
        await _until(lambda: self.mutex.is_idle)
        assert self.navigation(task) == [("STARTED", "self_checkin"), ("CANCELLED", "self_checkin")]
        assert self.rpc.calls_for("ActionCancel") == [{"task_id": ticket}]
        # Cancellation terminates a task. Return is a separate authorized manager command.
        await self.arrived(await self.goto(ORIGIN), ORIGIN)
        self.rpc.battery = 19
        await _until(lambda: self.mutex.low_battery_blocked and self.gateway.state.battery_pct == 19)
        assert any(a["code"] == "LOW_BATTERY" for a in self.gateway.state.alerts)
        assert self.ctrl.nav.validate_command({"poi_id": "front_desk"}, self.ctrl.bridge.telemetry()) == "LOW_BATTERY"
        assert not self.mutex.can_claim_pms_task()
        mark = len(self.ctrl.commands)
        await _request(self.hub, "POST", "/api/robot/goto-poi", {"poi_id": "front_desk"}, 409)
        assert len(self.ctrl.commands) == mark
        self.rpc.battery = 92
        await _until(lambda: self.gateway.business_ready() and self.mutex.is_idle)
        return dict(pois=sorted(POI_IDS), cancelled=True, return_command=ORIGIN, battery_gate="LOW_BATTERY")

    async def track3(self):
        await _until(self.gateway.business_ready)
        password = (self.tmp / "frontdesk-password.txt").read_text(encoding="utf-8").strip()
        await _request(self.pms, "POST", "/api/staff/login", {"password": password})
        today = pms_now().date()
        # Canary values belong only to the temporary staff order, never to logs or reports.
        private = dict(full_name="陈测试", phone="13900008888", document_no="330402199202020022")
        order = dict(**private, document_type="id_card", is_vip=True, room_type="king", guest_count=1,
                     check_in_date=today.isoformat(), check_out_date=(today + timedelta(days=1)).isoformat(),
                     check_in_time="00:00", check_out_time="12:00", channel="frontdesk", nightly_rate_cents=48800,
                     payment_method="wechat", payment_status="paid", notes="")
        created = await _request(self.pms, "POST", "/api/staff/orders", order)
        mark = len(self.ctrl.commands)
        event = str(uuid4())
        await _request(self.pms, "POST", "/api/sandbox/events",
                       dict(type="start_check_in", order_id=created["order_id"], event_id=event))
        await _request(self.pms, "POST", "/api/sandbox/stock", dict(item="water", stock=1))
        await _until(lambda: self.events("pms_task_event"), LEASE_SECONDS)
        tasks = await _request(self.pms, "GET", "/api/tasks")
        receipt, = [t for t in tasks if t["event_id"] == event and t["kind"] == "vip_welcome"]
        assert receipt["status"] == "acknowledged"
        created_at, claimed, received = (datetime.fromisoformat(receipt[k]) for k in ("created_at", "claimed_at", "received_at"))
        assert created_at <= claimed <= received < created_at + timedelta(seconds=LEASE_SECONDS)
        task = "pms_" + receipt["task_id"]
        await _until(lambda: len(self.events("pms_task_event")) >= 2 and self.mutex.is_idle, 25.)
        events = self.events("pms_task_event")
        assert [e["payload"]["pms_status"] for e in events] == ["acknowledged", "completed"]
        assert all(e["task_id"] == task for e in events) and self.state.pms_bridge.claimed_count == 1
        greeting, navigation = self.commands_since(mark)
        body = self.checked_action(greeting, "play_tts", task)
        assert events[0]["payload"]["guest_salutation"] in ("贵宾", "陈贵宾")
        assert events[0]["payload"]["guest_salutation"] in body["text"]
        assert navigation[0] == "cmd.goto_poi" and navigation[1]["task_id"] == task and navigation[2]["accepted"]
        await self.arrived(task, "front_desk", auto=True)
        summary = await _request(self.hub, "GET", "/api/dashboard/summary")
        pms = summary["pms_summary"]
        assert pms["vip_welcome_count"] == 1
        assert any(r["item"] == "water" and r["stock"] == 1 for r in pms["replenishment_alerts"])
        stock = await _request(self.pms, "GET", "/api/replenishment")
        assert any(r["item"] == "water" and r["stock"] == 1 for r in stock["items"])
        exposed = json.dumps([tasks, summary, self.events(None), self.ctrl.commands, self.rpc.calls_for("PlayTTS")],
                             ensure_ascii=False)
        assert not any(value in exposed for value in private.values())
        return dict(vip="completed", ack_ms=round((received - created_at).total_seconds() * 1000),
                    sla_sec=LEASE_SECONDS, masked=True, replenishment="water")

    async def checkin(self, lang, steps):
        await _until(self.gateway.business_ready)
        spec = json.loads((ROOT / "contracts/checkin_fsm.schema.json").read_text(encoding="utf-8"))["states"]
        current = None
        for target in ("ARRIVED", *steps):
            mark, rpc_mark, cues = len(self.ctrl.commands), len(self.rpc.calls), len(self.d.cues)
            if current is None:
                path = "/api/checkin/sessions"
                request = dict(start_request_id="start_" + lang, lang=lang, arrival_source="simulated_arrival")
            else:
                path = f"/api/checkin/sessions/{current['session_id']}/transition"
                request = dict(target_state=target, proof_source="simulated_kiosk", expected_version=current["version"],
                               request_id=f"step_{current['version']}")
            current = (await _request(self.hub, "POST", path, request))["session"]
            state = "ERR_ESCALATE_HUMAN" if target == "ERR_RETRY" and current["retry_count"] == 2 else target
            assert current["current_state"] == state and current["gesture_status"] == "completed"
            assert current["prompt_status"] == "confirmed"
            cmds = self.commands_since(mark)
            command = cmds[0]
            cue, = self.d.cues[cues:]
            body = self.checked_action(command, "checkin_gesture", current["session_id"])
            if len(cmds) > 1:
                assert len(cmds) == 2 and cmds[1][0] == "cmd.play_tts"
                assert cmds[1][1]["program_id"] == f"checkin_tts:{current['session_id']}"
                assert cmds[1][1]["text"] == cue["speech_text"] and cmds[1][1]["lang"] == lang
            assert body["state"] == cue["state"] == state and cue["session_id"] == current["session_id"]
            assert cue["lang"] == lang and cue["d_speech_key"] == spec[state]["d_speech_key"]
            gesture = spec[state]["a_gesture"]
            assert body["gesture_target"] == cue["a_gesture"] == gesture
            writes = [(m, p) for m, p in self.rpc.calls[rpc_mark:]
                      if m not in ("Telemetry", "PlayTTS", "GetAudioStatus", "StopTTSTraceId")]
            if gesture == "step_back_privacy":
                assert not writes and self.ctrl.bridge.telemetry()["stationary"] is True
            else:
                name = MOTIONS["bow_welcome" if gesture == "apology" else "wave_hands"]
                assert writes == [("PlayMotion", {"motion_name": name})]
        return current

    async def track4(self):
        ota_before = self.d.ota_manager.get_snapshot()["total_triggers"]
        failed = await self.checkin("zh", ("WAIT_ID", "ERR_RETRY", "WAIT_ID", "ERR_RETRY"))
        assert failed["escalated"] and failed["retry_count"] == 2 and failed["current_state"] == "ERR_ESCALATE_HUMAN"
        assert failed["close_reason"] == "checkin_retry_exceeded" and self.d.cues[-1]["escalated_to_human"]
        alerts = await _request(self.hub, "GET", "/api/alerts?unacknowledged_only=true")
        assist, = [a for a in alerts["items"] if a["category"] == "front_desk_assist"]
        assert assist["session_id"] == failed["session_id"]
        done = await self.checkin("ko", ("WAIT_ID", "WAIT_FACE", "PAY_NOTICE", "ISSUE_CARD", "DONE"))
        assert done["guidance_outcome"] == "completed_verified" and done["ota_triggered"] and self.d.cues[-1]["ota_triggered"]
        await self.d.flush()
        screen = await _request(self.hub, "GET", "/api/screen/state")
        assert screen["action"] == "SHOW_OTA_QR" and screen["lang"] == "ko" and screen["trigger_source"] == "checkin_done"
        assert self.d.ota_manager.get_snapshot()["total_triggers"] == ota_before + 1
        return dict(cues=len(self.d.cues), privacy_stationary=True, retry_count=failed["retry_count"],
                    escalation=assist["category"], outcome=done["guidance_outcome"], ota=screen["action"])

    async def track5(self):
        await _until(self.gateway.business_ready)
        result = await _request(self.hub, "PUT", "/api/whitelist/floors",
                                dict(guest_floors=[1, 2, 12], staff_floors=[1, 2, 12, 18], auto_sync=True))
        policy = result["whitelist"]
        assert result["synced"] and result["cmd_id"] == policy["last_sync_cmd_id"]
        assert self.ctrl.journal.policy() == {k: policy[k] for k in ("guest_floors", "staff_floors", "updated_at")}
        assert self.ctrl.floor_allowed("staff", 18) and self.ctrl.floor_allowed("guest", 12)
        assert not self.ctrl.elevator("guest_block", "guest", 18, "CALLING_ELEVATOR")
        await _until(lambda: self.events("elevator_task_event", "module_a") and not self.ctrl.driver.is_busy())
        event, = self.events("elevator_task_event", "module_a")
        assert event["task_id"] == "guest_block" and event["payload"]["phase"] == "WHITELIST_BLOCKED"
        assert event["payload"]["target_floor"] == 18 and event["payload"]["role"] == "guest"
        assert self.rpc.calls_for("PlayTTS")[-1]["text"] == event["payload"]["detail"]
        return dict(journal_synced=True, guest_floor=18, phase=event["payload"]["phase"])

    async def mute(self, muted):
        result = await _request(self.hooks, "GET", MUTE_PATH)
        assert result["ok"] and result["program_id"] == "etiquette" and result["proactive_muted"] is muted
        assert self.d.is_proactive_blocked() is muted
        assert self.d.control_state.get_proactive_mute()["reason"] == ("program_performing" if muted else "program_ended")

    async def start_show(self):
        result = await _request(self.hub, "POST", "/api/programs/etiquette/start", {"trigger_source": "manual"})
        assert self.mutex.current_lease().priority == TaskPriority.PROGRAM_PERFORMING
        assert not self.mutex.can_claim_pms_task()
        await self.mute(True)
        return result["run"]["run_id"]

    async def track6(self):
        await _until(self.gateway.business_ready)
        self.rpc.distance = 1.5
        await _until(lambda: self.ctrl.bridge.clearance().min_obstacle_m == 1.5)
        scan = await self.gateway.check_clearance_2m("blocked")
        assert scan["clearance_ok"] is False and scan["min_obstacle_m"] == 1.5 and scan["reason"] == "CLEARANCE_BLOCKED"
        blocked = await self.gateway.play_dance("welcome_dance_01", program_id="blocked")
        assert blocked["accepted"] is False and blocked["reject_reason"] == "CLEARANCE_BLOCKED"
        await _until(lambda: self.progress(blocked["cmd_id"]))
        failure, = self.progress(blocked["cmd_id"])
        assert failure["action_status"] == "FAILED" and failure["error"] == "CLEARANCE_BLOCKED"
        self.rpc.distance = 2.5
        await _until(lambda: self.ctrl.bridge.clearance().min_obstacle_m == 2.5)
        items = [("gesture", {"action_id": name}) for name in MOTIONS]
        items.append(("speech", dict(text="欢迎光临", lang="zh", speed=1.)))
        program = dict(program_id="etiquette", name="大堂迎宾礼", theme="lobby_activity", schedule={"mode": "manual"},
                       mutex_policy=dict(lock_robot=True, pause_proactive_dialogue=True, pause_pms_claim=True),
                       items=[dict(item_id=f"item_{i}", order=i, offset_sec=i * .5, duration_sec=.5, type=kind, params=params)
                              for i, (kind, params) in enumerate(items)])
        await _request(self.hub, "POST", "/api/programs", program)
        mark, moves = len(self.ctrl.commands), len(self.rpc.calls_for("PlayMotion"))
        run = await self.start_show()
        finished = await self.state.program_runner.wait_for_run(run, timeout=15.)
        assert finished["status"] == "COMPLETED" and self.mutex.is_idle
        await self.mute(False)
        commands = self.commands_since(mark)
        assert len(commands) == 4
        for i, name in enumerate(MOTIONS):
            assert self.checked_action(commands[i], "play_action", "etiquette", i)["action_id"] == name
        assert [p["motion_name"] for p in self.rpc.calls_for("PlayMotion")[moves:]] == list(MOTIONS.values())
        speech = self.checked_action(commands[-1], "play_tts", "etiquette", 3)
        assert self.rpc.calls_for("PlayTTS")[-1]["trace_id"] == speech["cmd_id"]

        # Keep a signed-off greeting running. A dance is never started, even for the stop test.
        self.rpc.hold_motion = True
        mark = len(self.ctrl.commands)
        run = await self.start_show()
        await _until(lambda: self.rpc.motion == MOTIONS["wave_hands"] and self.rpc.running_frames >= 2)
        stop = await _request(self.hub, "POST", "/api/robot/estop", {})
        assert stop["program_stopped"] and stop["robot_notified"]
        assert self.ctrl.bridge.health()["estop_latched"] and self.ctrl.journal.stopped()
        assert self.rpc.calls_for("StopMotion") == [{}] and not self.ctrl.driver.is_busy()
        stopped = await self.state.program_runner.wait_for_run(run)
        assert stopped["status"] == "STOPPED" and "unconfirmed" not in (stopped["error"] or "")
        await self.mute(False)
        action, estop = self.commands_since(mark)
        assert estop[0] == "cmd.estop" and estop[2]["accepted"] is True
        await _until(lambda: self.gateway.state.estop is True and self.mutex.current_lease() is not None
                     and self.mutex.current_lease().priority == TaskPriority.ESTOP_FAULT)
        self.checked_action(action, "play_action", "etiquette", terminal="ABORTED")
        try:
            self.ctrl.bridge.aimdk_tts(dict(trace_id="after_stop", text="test", lang="en", speed=1.))
        except BridgeError as exc:
            assert exc.code == "ESTOP_LATCHED"
        else:
            raise AssertionError("post-stop write accepted")
        assert not self.rpc.unexpected and not self.rpc.calls_for("SelectDanceType")
        return dict(program=finished["status"], actions=list(MOTIONS), tts=True, mute_path=MUTE_PATH,
                    mute_restored=True, min_obstacle_m=scan["min_obstacle_m"], clearance=blocked["reject_reason"],
                    interrupted=stopped["status"], estop_latched=True, dance_starts=0)


async def _exercise(tmp, report):
    async with AsyncExitStack() as stack:
        b_socket, b_url = _socket(stack)
        d_socket, d_url = _socket(stack)
        c_socket, hub_url = _socket(stack)
        cfg = HubConfig(deploy_mode="lan_fallback", hub_host=HOST, hub_port=c_socket.getsockname()[1],
                        hub_db_path=tmp / "hub.sqlite", hotel_content_db_path=tmp / "content.sqlite",
                        admin_password=uuid4().hex, jwt_secret=uuid4().hex, robot_device_token=uuid4().hex,
                        hub_ingest_token=uuid4().hex, mock_robot_enabled=False, pms_inventory_source="sandbox",
                        dialogue_base_url=d_url, pms_base_url=b_url, pms_poll_interval_sec=.25, pms_summary_sync_sec=.5)
        d = _Dialogue(hub_url, cfg.hub_ingest_token, tmp)
        stack.push_async_callback(d.close)
        await stack.enter_async_context(_serve(create_offline_pms(tmp / "pms.sqlite"), b_socket))
        await stack.enter_async_context(_serve(create_hotel_callbacks(d), d_socket))
        app = create_app(cfg, start_background_tasks=True, frontend_dist_dir=tmp / "no_static_files")
        await stack.enter_async_context(_serve(app, c_socket))
        state = app.state
        rpc = _FakeRobotRpc()
        bridge = hdu.Bridge(rpc, allow_motion=True, sensor=hdu.ClearanceSensor(), resources=_bridge_resources())
        server = _LoopbackBridge(bridge, report["background_errors"])
        client = stack.enter_context(server.running())
        ctrl = stack.enter_context(_Controller(cfg.robot_device_id, tmp / "a.sqlite", client,
                                               mode="live", bindings=_bindings(), resource_map=RESOURCE_MAP))
        assert server.server_address[0] == HOST and server.server_port != hdu.ADDRESS[1]
        assert ctrl.mode == "live" and not ctrl.backend.simulation and state.mock_robot is None
        hub, pms, hooks = [await stack.enter_async_context(httpx.AsyncClient(base_url=url, trust_env=False, timeout=10.))
                           for url in (hub_url, b_url, d_url)]
        login = await _request(hub, "POST", "/api/auth/login", dict(username=cfg.admin_username, password=cfg.admin_password))
        hub.headers["Authorization"] = "Bearer " + login["access_token"]
        tracks = _Tracks(state, ctrl, rpc, d, hub, pms, hooks, tmp)

        async def tick():
            while True:
                rpc.sample(bridge)
                ctrl.tick()
                await asyncio.sleep(.04)

        async def websocket():
            await session(ctrl, hub_url.replace("http://", "ws://"), cfg.robot_device_token)
            raise RuntimeError("unexpected robot disconnect")

        async with asyncio.TaskGroup() as group:
            workers = [group.create_task(tick()), group.create_task(websocket())]
            try:
                await _until(lambda: tracks.gateway.business_ready() and ctrl.server_time is not None
                             and state.whitelist_sync.get_whitelist()["synced_to_robot"] and tracks.mutex.is_idle)
                health = await _request(hub, "GET", "/api/health")
                assert health["mock_robot_enabled"] is False and health["robot"]["online"] is True
                report.update(mock_robot_enabled=health["mock_robot_enabled"], mode=ctrl.mode,
                              bridge_port=server.server_port, transport="loopback_ws")
                for number, run in enumerate((tracks.track1, tracks.track2, tracks.track3,
                                              tracks.track4, tracks.track5, tracks.track6), 1):
                    started = time.monotonic()
                    evidence = await run()
                    report["tracks"].append(dict(track=number, status="PASS", evidence=evidence,
                                                 ms=round((time.monotonic() - started) * 1000)))
                await d.flush()
                assert not rpc.unexpected and not state.pms_bridge.last_error and not state.dialogue_client.last_error
                assert all(ack["cmd_id"] == body["cmd_id"] for _, body, ack in ctrl.commands)
                report.update(commands=len(ctrl.commands), d_failed=d.bridge.failed_count, d_dropped=d.bridge.dropped_count,
                              b_receiver="hotel_b.receiver" in sys.modules)
                assert report["b_receiver"] is False
            finally:
                for worker in workers:
                    worker.cancel()


class _Errors(logging.Handler):
    def __init__(self, errors):
        super().__init__(logging.ERROR)
        self.errors = errors

    def emit(self, record):
        self.errors.append(record.name + ":" + record.levelname)


def _failure(exc):
    if isinstance(exc, BaseExceptionGroup):
        return [_failure(child) for child in exc.exceptions]
    # No exception messages or local values: they may include staff data or tokens.
    tb = exc.__traceback__
    while tb.tb_next:
        tb = tb.tb_next
    return f"{type(exc).__name__} at {tb.tb_frame.f_code.co_name}:{tb.tb_lineno}"


async def run_rehearsal():
    errors = []
    report = dict(ok=False, tracks=[], background_errors=errors, hardware="synthetic_rpc",
                  skill_isolation=os.environ.get("HOTEL_SKILL_ISOLATION") == "true")
    if not __debug__ or not report["skill_isolation"]:
        return dict(report, failure="requires assertions and skill isolation")
    loop = asyncio.get_running_loop()
    previous, hook = loop.get_exception_handler(), threading.excepthook
    logger = _Errors(errors)
    logging.getLogger().addHandler(logger)
    loop.set_exception_handler(lambda _, ctx: errors.append(type(ctx.get("exception")).__name__))
    threading.excepthook = lambda args: errors.append(args.exc_type.__name__)
    try:
        with tempfile.TemporaryDirectory(prefix="m11-live-") as directory:
            await _exercise(Path(directory), report)
    except Exception as exc:
        report["failure"] = _failure(exc)
    finally:
        threading.excepthook = hook
        loop.set_exception_handler(previous)
        logging.getLogger().removeHandler(logger)
    report["ok"] = len(report["tracks"]) == 6 and not errors and "failure" not in report
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    report = asyncio.run(run_rehearsal())
    print(json.dumps(report, indent=None if args.json else 2))
    return int(not report["ok"])


if __name__ == "__main__":
    raise SystemExit(main())
