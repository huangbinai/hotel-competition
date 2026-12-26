"""M12.5 tests: natural confirmation, origin return, dual cancel, arrival TTS/dwell, expression fallback, checkin timeout."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from hub.a_ws_gateway import RobotWSGateway
from hub.checkin_fsm import CHECKIN_GESTURE_TIMEOUT_SEC, CheckinFsmManager
from hub.config import HubConfig
from hub.db import HubDatabase
from hub.event_bus import EventBus
from hub.mutex_lock import RobotMutexLock, TaskPriority
from hub.navigation import GuideRejected, dispatch_guide
from hub.program_runner import ProgramRunner
from modules.module_a_nav.live.controller import LiveController
from modules.module_a_nav.live.interfaces import ActionState
from modules.module_a_nav.live.nav_executor import NavExecutor, POI_IDS
from modules.module_c_dashboard.backend.main import create_app

SDK = Path(__file__).resolve().parents[1] / "modules/module_d_dialogue/03_hotel_agent_sdk"
if str(SDK) not in sys.path:
    sys.path.insert(0, str(SDK))

import guide_confirmation
from hub_bridge import HubBridge, build_nav_cancel_event
from metrics_logger import MetricsLogger, direct_guide_reply

CN_TZ = timezone(timedelta(hours=8))


class _Clock:
    def __init__(self, start: float = 0.0):
        self.now = start

    def __call__(self) -> float:
        return self.now


def _bindings() -> dict:
    return {
        "map_id": 17,
        "pois": {
            name: {
                "target": {"source": "map", "id": idx, "x": float(idx), "y": 0.0, "yaw": 0.0},
                "path": "/rpc/aimdk.protocol.PncService/PlanningNaviToGoal",
                "payload": {"map_id": 17, "target_id": idx},
            }
            for idx, name in enumerate(sorted(POI_IDS), 1)
        },
    }


def _sample(ts_ms: int) -> dict:
    return {
        "ok": True,
        "timestamp_ms": ts_ms,
        "map_id": 17,
        "pose": {"x": 1.0, "y": 0.0, "yaw": 0.0, "floor": "1F"},
        "localization_ok": True,
        "stationary": True,
        "motion_free": True,
        "battery_pct": [85, 85],
        "charging": False,
        "estop": False,
        "alerts": [],
        "blockers": [],
    }


class _FakeBridge:
    def __init__(self):
        self.nav_calls: list[dict] = []
        self.cancel_calls: list[int] = []
        self.tts_calls: list[dict] = []
        self.tts_stops: list[str] = []
        self.tts_state = "PLAYING"
        self.pnc_result = "ARRIVED"
        self.sample = _sample(1000)

    def health(self):
        return {"ok": True, "allow_motion": True, "estop_latched": False, "lease_expired": False}

    def renew_lease(self, session_id: str, ttl_ms: int = 5000):
        return {"ok": True, "session_id": session_id, "ttl_ms": ttl_ms,
                "expires_in_ms": ttl_ms, "lease_expired": False, "estop_latched": False}

    def telemetry(self):
        return deepcopy(self.sample)

    def clearance(self, radius_m: float = 2.0):
        raise AssertionError("unexpected clearance call")

    def pnc_navigate(self, payload: dict):
        self.nav_calls.append(deepcopy(payload))
        return {"ok": True, "task_id": payload["task_id"], "accepted": True}

    def pnc_state(self, task_id: int):
        return {"ok": True, "task_id": task_id, "state": self.pnc_result, "cached": False, "next_poll_in_ms": 5000}

    def pnc_control(self, task_id: int, action: str):
        if action == "cancel":
            self.cancel_calls.append(task_id)
        return {"ok": True, "task_id": task_id, "action": action, "accepted": True}

    def aimdk_tts(self, payload: dict):
        self.tts_calls.append(deepcopy(payload))
        return {"ok": True, "trace_id": payload["trace_id"], "accepted": True, "tts_status": self.tts_state}

    def aimdk_tts_status(self, trace_id: str):
        return {"ok": True, "trace_id": trace_id, "tts_status": self.tts_state}

    def aimdk_tts_stop(self, trace_id: str):
        self.tts_stops.append(trace_id)
        return {"ok": True, "trace_id": trace_id, "stopped": True}

    def aimdk_expression(self, payload: dict):
        raise AssertionError("unexpected expression call")

    def aimdk_action(self, payload: dict):
        raise AssertionError("unexpected action call")

    def aimdk_action_status(self, cmd_id: str):
        raise AssertionError("unexpected action status call")

    def aimdk_stop(self, reason: str):
        return {"ok": True, "stopped_tts": False, "stopped_action": False}

    def estop(self, cmd_id: str, reason: str):
        return {"ok": True, "cmd_id": cmd_id, "estop_latched": True}


def _begin(logger, seq, text, *, session="guest-m12", normalized=None, trigger="audio2llm", mute=(False, 0)):
    args = dict(
        session_id=session, event_id=seq, user_text=text,
        normalized_text=text if normalized is None else normalized,
        trigger_type=trigger, mute=mute,
    )
    turn = logger.begin_guide(**args)
    return dict(**args, guide_turn=turn, assistant_text=turn.reply or "收到", route="business", elapsed_ms=80)


def _say(logger, seq, text, **kwargs):
    args = _begin(logger, seq, text, **kwargs)
    logger.record(**args)
    return args["guide_turn"]


def _nav_reqs(logger):
    return [c.args[0] for c in logger.hub_bridge.push_nav_request.call_args_list
            if c.args[0]["payload"]["dispatch_requested"]]


def _nav_cancels(logger):
    return [c.args[0] for c in logger.hub_bridge.push_nav_cancel.call_args_list]


@pytest.mark.parametrize("ask,expected_poi,expected_lang,expected_kw", [
    ("带我去前台办入住吧。", "front_desk", "zh", "前台"),
    ("麻烦带我去会议室吧。", "ballroom", "zh", "四季国际宴会厅"),
    ("帮我带路去四季宴会厅吧。", "ballroom", "zh", "四季国际宴会厅"),
    ("帮我带路去行李寄存处吧。", "luggage", "zh", "前台"),
    ("麻烦带我去全日餐厅吧。", "restaurant", "zh", "电梯口"),
    ("带我去嘉咖啡早餐厅吧。", "restaurant", "zh", "电梯口"),
    ("Can you guide me to the front desk?", "front_desk", "en", "Front Desk"),
    ("フロントまで案内してもらえますか？", "front_desk", "ja", "フロント"),
    ("프런트로 안내해 주실 수 있나요?", "front_desk", "ko", "프런트"),
])
def test_direct_guide_dispatches_in_one_turn_with_natural_reply(tmp_path, ask, expected_poi, expected_lang, expected_kw):
    logger = MetricsLogger(tmp_path / "m.jsonl", hub_bridge=Mock(spec=HubBridge))
    turn = _say(logger, "ask-1", ask)
    assert turn.dispatch_ready is True
    assert turn.poi == expected_poi
    assert expected_kw in turn.reply
    reqs = _nav_reqs(logger)
    assert len(reqs) == 1
    assert reqs[0]["payload"]["poi_id"] == expected_poi
    assert reqs[0]["payload"]["lang"] == expected_lang


@pytest.mark.parametrize("confirm", ["好的", "行", "走吧", "好的，回迎宾原点"])
def test_pure_affirmation_and_alias_confirmations_for_origin_return(tmp_path, confirm):
    logger = MetricsLogger(tmp_path / "m.jsonl", hub_bridge=Mock(spec=HubBridge))
    offer = _say(logger, "ask-1", "请返回迎宾原点")
    assert offer.poi == "welcome_origin"
    assert not _nav_reqs(logger)
    confirmed = _say(logger, "yes-1", confirm)
    assert confirmed.poi == "welcome_origin"
    reqs = _nav_reqs(logger)
    assert len(reqs) == 1
    assert reqs[0]["payload"]["poi_id"] == "welcome_origin"
    assert reqs[0]["payload"]["origin_return_confirmed"] is True


def test_wrong_destination_and_asr_correction_handling(tmp_path):
    logger = MetricsLogger(tmp_path / "m.jsonl", hub_bridge=Mock(spec=HubBridge))
    # ASR corrected text enters 1-turn direct guide with natural accepted wording.
    assert direct_guide_reply("带我去钱台", "带我去前台") == "好的，请随我前往前台。"
    assert direct_guide_reply("带我去宴会厅", "带我去宴会厅") == "好的，请随我前往四季国际宴会厅。"
    assert direct_guide_reply("带我去入住机", "带我去入住机") == "好的，请随我前往自助入住机。"
    assert direct_guide_reply("带我去餐厅", "带我去餐厅") == ""
    direct_ballroom = _begin(logger, "direct-ballroom", "带我去宴会厅")
    logger.record(**{**direct_ballroom, "assistant_text": direct_guide_reply("带我去宴会厅", "带我去宴会厅")})
    assert [r["payload"]["poi_id"] for r in _nav_reqs(logger)] == ["ballroom"]
    turn_asr = _say(logger, "asr-1", "带我去钱台办入住", normalized="带我去前台办入住")
    assert turn_asr.poi == "front_desk" and turn_asr.dispatch_ready is True
    assert [r["payload"]["poi_id"] for r in _nav_reqs(logger)] == ["ballroom", "front_desk"]
    # Wrong destination must be rejected on 2-turn origin return.
    offer_origin = _say(logger, "orig-1", "请返回迎宾原点")
    assert offer_origin.poi == "welcome_origin"
    _say(logger, "bad-1", "好的，去洗手间")
    assert [r["payload"]["poi_id"] for r in _nav_reqs(logger)] == ["ballroom", "front_desk"]


def test_idle_origin_return_requires_two_turn_confirmation(tmp_path):
    logger = MetricsLogger(tmp_path / "m.jsonl", hub_bridge=Mock(spec=HubBridge))
    assert direct_guide_reply("回迎宾原点", "回迎宾原点") == ""
    offer = _say(logger, "ret-1", "请返回迎宾原点")
    assert offer.poi == "welcome_origin"
    assert not _nav_reqs(logger)
    _say(logger, "ret-2", "好的")
    reqs = _nav_reqs(logger)
    assert len(reqs) == 1
    assert reqs[0]["payload"]["poi_id"] == "welcome_origin"
    assert reqs[0]["payload"]["origin_return_confirmed"] is True


@pytest.mark.parametrize("phrase,expected_action,expected_lang", [
    ("取消带路", "cancel_and_return", "zh"),
    ("不用带了", "cancel_and_return", "zh"),
    ("cancel guidance", "cancel_and_return", "en"),
    ("案内をキャンセル", "cancel_and_return", "ja"),
    ("안내 취소", "cancel_and_return", "ko"),
    ("停一下", "stop_hold", "zh"),
    ("别动", "stop_hold", "zh"),
    ("don't move", "stop_hold", "en"),
    ("動かないで", "stop_hold", "ja"),
    ("움직이지 마", "stop_hold", "ko"),
])
def test_dual_semantic_voice_cancel_events(tmp_path, phrase, expected_action, expected_lang):
    logger = MetricsLogger(tmp_path / "m.jsonl", hub_bridge=Mock(spec=HubBridge))
    turn = _say(logger, "c1", phrase)
    assert turn.nav_control == expected_action
    cancels = _nav_cancels(logger)
    assert len(cancels) == 1
    assert cancels[0]["payload"]["action"] == expected_action
    assert cancels[0]["payload"]["lang"] == expected_lang


def test_bare_stop_never_triggers_nav_cancel(tmp_path):
    logger = MetricsLogger(tmp_path / "m.jsonl", hub_bridge=Mock(spec=HubBridge))
    assert guide_confirmation.extract_nav_control("停止", "zh") is None
    assert guide_confirmation.extract_nav_control("stop", "en") is None
    _say(logger, "s1", "停止")
    assert not _nav_cancels(logger)


def test_live_controller_waits_for_tts_completion_then_dwell_3s_and_supports_hold(tmp_path: Path):
    clock, bridge = _Clock(0.0), _FakeBridge()
    with LiveController("a3u-nanhu-01", tmp_path / "live.sqlite3", bridge, mode="live",
                        bindings=_bindings(), clock=clock, return_dwell_sec=3.0) as ctrl:
        ctrl.connected()

        def pong(sec: int, t: float):
            clock.now = t
            ctrl.receive({
                "msg_id": f"p{sec}", "type": "hub.pong", "device_id": "a3u-nanhu-01",
                "timestamp": f"2026-12-24T08:00:{sec:02d}+00:00",
                "payload": {"server_time": f"2026-12-24T08:00:{sec:02d}.000+00:00"},
            })
            if ctrl.lease:
                ctrl.lease.renew()

        pong(1, 0.0)
        ack = ctrl.receive({
            "msg_id": "g1", "type": "cmd.goto_poi", "device_id": "a3u-nanhu-01",
            "timestamp": "2026-12-24T08:00:01+00:00",
            "payload": {
                "cmd_id": "c1", "task_id": "t1", "poi_id": "front_desk",
                "auto_return_origin": True, "spoken_intro": "", "lang": "en",
            },
        })
        assert ack["payload"]["accepted"] is True
        pong(2, 2.5)
        for seq, (ts, t) in enumerate(((1100, 5.1), (1200, 5.3), (1300, 5.5)), 3):
            bridge.sample = _sample(ts)
            pong(seq, t)
            ctrl.tick()
        assert len(bridge.tts_calls) == 1
        assert bridge.tts_calls[0]["lang"] == "en"
        assert "Front Desk" in bridge.tts_calls[0]["text"]
        # Still waiting for TTS after 4s (< 10s deadline).
        bridge.sample = _sample(1400)
        pong(6, 9.5)
        ctrl.tick()
        assert len(bridge.nav_calls) == 1
        # Complete TTS at t=9.8s (after 0.2s tick interval) -> must dwell 3s until t=12.8s.
        bridge.tts_state = "COMPLETED"
        bridge.sample = _sample(1500)
        pong(7, 9.8)
        ctrl.tick()
        assert len(bridge.nav_calls) == 1
        bridge.sample = _sample(1600)
        pong(8, 12.5)
        ctrl.tick()
        assert len(bridge.nav_calls) == 1
        bridge.sample = _sample(1700)
        pong(9, 13.0)
        ctrl.tick()
        assert len(bridge.nav_calls) == 2


def test_nav_executor_tts_timeout_fallback_and_cancel_return():
    clock, bridge = _Clock(0.0), _FakeBridge()
    nav = NavExecutor(bridge, _bindings(), clock=clock, return_dwell_sec=3.0)
    nav.start({"cmd_id": "c1", "task_id": "t1", "poi_id": "front_desk", "auto_return_origin": True, "lang": "ja"}, _sample(1000))
    clock.now = 5.1
    nav.tick(_sample(1100))
    nav.tick(_sample(1200))
    events = nav.tick(_sample(1300))
    assert [e.payload["status"] for e in events] == ["ARRIVED"]
    nav.begin_tts_wait(10.0)
    clock.now = 14.0
    assert nav.tick(_sample(1400)) == []  # within 10s TTS timeout
    clock.now = 15.2
    assert nav.tick(_sample(1500)) == []  # TTS timeout hit, now starting 3s dwell
    clock.now = 18.3
    ret = nav.tick(_sample(1600))
    assert [e.payload["status"] for e in ret] == ["RETURNING_ORIGIN"]

    # Hold during dwell must NOT send pnc_control(cancel) on finished leg.
    bridge.cancel_calls.clear()
    nav2 = NavExecutor(bridge, _bindings(), clock=clock, return_dwell_sec=3.0)
    nav2.start({"cmd_id": "c2", "task_id": "t2", "poi_id": "front_desk", "auto_return_origin": True}, _sample(2000))
    clock.now += 5.1
    nav2.tick(_sample(2100))
    nav2.tick(_sample(2200))
    nav2.tick(_sample(2300))
    held = nav2.cancel_task("t2", return_origin=False)
    assert held.terminal and held.payload["status"] == "CANCELLED"
    assert bridge.cancel_calls == []

    # Cancel and return while actively navigating.
    bridge.pnc_result = "RUNNING"
    nav3 = NavExecutor(bridge, _bindings(), clock=clock, return_dwell_sec=3.0)
    nav3.start({"cmd_id": "c3", "task_id": "t3", "poi_id": "front_desk", "auto_return_origin": True}, _sample(3000))
    cr = nav3.cancel_task("t3", return_origin=True, lang="ko")
    assert not cr.terminal and cr.payload["reason"] == "CANCEL_RETURNING_ORIGIN"
    assert len(bridge.cancel_calls) == 1
    clock.now += 3.1
    ret3 = nav3.tick(_sample(3100))
    assert [e.payload["status"] for e in ret3] == ["RETURNING_ORIGIN"]


@pytest.mark.asyncio
async def test_hub_dispatch_origin_return_and_nav_cancel_endpoint(tmp_path: Path):
    cfg = HubConfig(hub_db_path=tmp_path / "hub.sqlite3", mock_robot_enabled=False, hub_ingest_token="tok-123")
    app = create_app(cfg, start_background_tasks=False)
    async with app.router.lifespan_context(app):
        gw = app.state.robot_gateway
        gw._websocket = object()
        gw.state.online = True
        gw.state.estop = False
        gw.state.active_mode = "IDLE"
        gw.goto_poi = AsyncMock(return_value={"accepted": True})
        gw.cancel_task = AsyncMock(return_value={"accepted": True})
        # Without origin_return_confirmed, welcome_origin is rejected for non-manager.
        with pytest.raises(GuideRejected, match="operator_only"):
            await dispatch_guide(gw, task_id="t0", poi_id="welcome_origin")
        # Confirmed welcome_origin succeeds with auto_return_origin=False.
        ack = await dispatch_guide(gw, task_id="t1", poi_id="welcome_origin", lang="en", origin_return_confirmed=True)
        assert ack["accepted"] is True
        assert gw.goto_poi.call_args.kwargs["auto_return_origin"] is False
        assert gw.goto_poi.call_args.kwargs["lang"] == "en"

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            lease = app.state.mutex_lock.current_lease()
            lease.metadata["nav_pending"] = True
            ev = build_nav_cancel_event(
                action="cancel_and_return", session_id="s1", lang="en",
                event_id="ev_cancel_1", timestamp=datetime.now(CN_TZ).isoformat(),
            )
            r = await client.post("/api/hub/events/nav-cancel", json=ev, headers={"X-Hub-Token": "tok-123"})
            assert r.status_code == 200
            data = r.json()
            assert data["cancelled"] is True and data["return_origin"] is True
            assert gw.cancel_task.call_args.kwargs["return_origin"] is True
            assert gw.cancel_task.call_args.kwargs["lang"] == "en"


@pytest.mark.asyncio
async def test_program_runner_expression_screen_fallback_and_strict_failure(tmp_path: Path):
    cfg = HubConfig(hub_db_path=tmp_path / "prog.sqlite3", mock_robot_enabled=False)
    db = HubDatabase(cfg.hub_db_path)
    db.initialize()
    bus = EventBus(db=db)
    mutex = RobotMutexLock()
    gw = Mock()
    gw.is_online = True
    gw.business_ready.return_value = True
    gw.state = SimpleNamespace(estop=False, active_mode="IDLE")
    gw.set_expression = AsyncMock(return_value={"accepted": False, "reject_reason": "RESOURCE_UNMAPPED"})
    gw.play_tts = AsyncMock(return_value={"accepted": True, "status": "COMPLETED"})
    screens: list[dict] = []
    bus.register_handler("ui_screen_action", lambda e: screens.append(e))

    runner = ProgramRunner(cfg, db, bus, mutex, gw, dialogue_client=None)
    prog = {
        "program_id": "p_expr_fb",
        "name": "测试表情降级",
        "theme": "custom",
        "description": "",
        "mutex_policy": {"lock_robot": True, "pause_proactive_dialogue": False, "pause_pms_claim": True},
        "schedule": {"mode": "manual", "enabled": True},
        "items": [
            {"item_id": "e1", "order": 0, "offset_sec": 0, "duration_sec": 0.5,
             "type": "expression", "label": "开心", "params": {"expression_id": "happy"}},
        ],
    }
    runner.save_program(prog)
    run = await runner.start_program("p_expr_fb", time_scale=0.1)
    done = await runner.wait_for_run(run["run_id"], timeout=3.0)
    assert done["status"] == "COMPLETED"
    assert any(e["payload"].get("expression_id") == "happy" for e in screens)

    # Non-unavailable error must still fail strictly.
    gw.set_expression = AsyncMock(return_value={"accepted": False, "reject_reason": "BUSY"})
    run2 = await runner.start_program("p_expr_fb", time_scale=0.1)
    done2 = await runner.wait_for_run(run2["run_id"], timeout=3.0)
    assert done2["status"] == "FAILED"


@pytest.mark.asyncio
async def test_checkin_fsm_uses_extended_gesture_timeout(tmp_path: Path):
    assert CHECKIN_GESTURE_TIMEOUT_SEC >= 20.0
    cfg = HubConfig(
        hub_db_path=tmp_path / "chk.sqlite3", mock_robot_enabled=False, pms_inventory_source="sandbox",
    )
    db = HubDatabase(cfg.hub_db_path)
    db.initialize()
    bus = EventBus(db=db)
    mutex = RobotMutexLock()
    gw = Mock()
    gw.is_online = True
    gw.business_ready.return_value = True
    gw.send_checkin_gesture = AsyncMock(return_value={"accepted": True, "status": "COMPLETED"})
    dlg = Mock()
    dlg.trigger_checkin_fsm = AsyncMock(return_value={"ok": True})
    mgr = CheckinFsmManager(cfg, db, bus, mutex, gw, dlg)
    await mgr.start_session(start_request_id="req1", lang="zh", arrival_source="simulated_arrival")
    assert gw.send_checkin_gesture.call_args.kwargs["result_timeout_sec"] >= 20.0


def test_expanded_expressions_actions_and_dances_protocol():
    from modules.module_a_nav.nanhu_nav.nanhu.navigation.hub import protocol
    from hub.program_runner import _EXPRESSION_SCREEN_COPY

    assert len(protocol.EXPRESSIONS) == 11
    for expr in ("love", "celebrate", "wink", "guiding", "listening", "farewell"):
        assert expr in protocol.EXPRESSIONS
        assert expr in _EXPRESSION_SCREEN_COPY

    assert len(protocol.ACTIONS) == 11
    for act in ("greet_wave", "taiji_pose", "shrug_apology", "look_around"):
        assert act in protocol.ACTIONS

    assert len(protocol.DANCES) == 5
    for dance in ("simple_action_dance", "solo_dance_01"):
        assert dance in protocol.DANCES
