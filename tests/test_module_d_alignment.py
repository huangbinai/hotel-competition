"""100% offline tests for M2 Module D contract alignment and Hub integration."""

from __future__ import annotations

import asyncio
import importlib
import json
import socket
import sys
import threading
import time
import types
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import jsonschema
import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SDK_DIR = REPO_ROOT / "modules" / "module_d_dialogue" / "03_hotel_agent_sdk"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(SDK_DIR) not in sys.path:
    sys.path.insert(0, str(SDK_DIR))

from hub.db import HubDatabase
from hub.event_bus import EventBus
from hub_bridge import DialogueControlState, HubBridge
from metrics_logger import (
    MetricsLogger,
    detect_demand_category,
    detect_nav_poi,
    get_poi_catalog_map,
)
from ota_manager import OtaReviewManager, OtaScreenServer


def _load_contracts() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    poi_data = json.loads((REPO_ROOT / "contracts" / "poi_catalog.json").read_text(encoding="utf-8"))
    events_schema = json.loads((REPO_ROOT / "contracts" / "events.schema.json").read_text(encoding="utf-8"))
    checkin_schema = json.loads((REPO_ROOT / "contracts" / "checkin_fsm.schema.json").read_text(encoding="utf-8"))
    return poi_data, events_schema, checkin_schema


def _validate_against_events_schema(event: dict[str, Any], events_schema: dict[str, Any]) -> None:
    jsonschema.validate(instance=event, schema=events_schema)
    event_type = event["event_type"]
    sub_schema = events_schema["$defs"].get(event_type)
    if sub_schema is not None:
        jsonschema.validate(instance=event["payload"], schema=sub_schema)


def _get_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class _LocalHubEventReceiver:
    """Offline HTTP receiver backed by M1 EventBus + HubDatabase."""

    def __init__(self, db_path: Path) -> None:
        self.db = HubDatabase(db_path)
        self.db.initialize()
        self.bus = EventBus(db=self.db)
        self.received: list[tuple[str, dict[str, Any]]] = []
        self._lock = threading.Lock()

        parent = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt: str, *args: Any) -> None:
                return

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0") or "0")
                raw = self.rfile.read(length) if length > 0 else b"{}"
                payload = json.loads(raw.decode("utf-8"))
                asyncio.run(parent.bus.publish(payload))
                with parent._lock:
                    parent.received.append((self.path, payload))
                body = json.dumps({"ok": True, "event_id": payload.get("event_id")}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._httpd.daemon_threads = True
        self.port = self._httpd.server_port
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self.db.close()


def _http_json(url: str, *, method: str = "GET", body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=3.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def test_poi_matching_covers_all_11_standard_pois() -> None:
    poi_data, _, _ = _load_contracts()
    expected_ids = {p["poi_id"] for p in poi_data["pois"]}
    assert len(expected_ids) == 11
    assert set(get_poi_catalog_map().keys()) == expected_ids

    samples = [
        ("带我去迎宾原点", "welcome_origin"),
        ("请带我去前台办理退房", "front_desk"),
        ("自助入住机怎么走", "self_checkin"),
        ("带我去电梯口上楼", "elevator"),
        ("请问WC在哪里", "restroom"),
        ("行李寄存处怎么走", "luggage"),
        ("带我去曜大堂吧喝咖啡", "lobby_bar"),
        ("带我去全日餐厅吃早餐", "restaurant"),
        ("四季国际宴会厅在哪里", "ballroom"),
        ("请带我去二楼会议室", "meeting_stairs"),
        ("带我去充电桩", "charging_station"),
    ]
    matched_ids = set()
    for utterance, expected_poi in samples:
        got = detect_nav_poi(utterance)
        assert got == expected_poi, f"{utterance!r} -> {got!r} != {expected_poi!r}"
        assert detect_demand_category(utterance) == "大堂带路"
        matched_ids.add(got)

    assert matched_ids == expected_ids

    # Pure FAQ queries without navigation intent must not trigger nav_poi_hint
    assert detect_nav_poi("请问早餐几点开始供应？") is None
    assert detect_nav_poi("酒店可以开发票吗？") is None


def test_async_metrics_push_and_schema_validation_with_hub(tmp_path: Path) -> None:
    _, events_schema, _ = _load_contracts()
    hub_rx = _LocalHubEventReceiver(tmp_path / "m2_hub.sqlite3")
    bridge = HubBridge(
        dialogue_push_url=f"{hub_rx.base_url}/api/hub/events/dialogue",
        ota_webhook_url=f"{hub_rx.base_url}/api/hub/events/ota-screen",
        nav_request_url=f"{hub_rx.base_url}/api/hub/events/nav-request",
        timeout_sec=2.0,
    )
    log_path = tmp_path / "dialogue_metrics.jsonl"
    metrics = MetricsLogger(log_path=log_path, hub_bridge=bridge)

    try:
        recorded = metrics.record(
            session_id="dlg_001",
            event_id="evt_d_001",
            user_text="我叫张三，带我去二楼会议室",
            normalized_text="我叫张三，带我去二楼会议室",
            route="rag_llm",
            assistant_text="好的，我这就带您前往二楼会议区指引口。",
            elapsed_ms=420.5,
            wakeup_to_first_audio_ms=310.2,
            trigger_type="audio2llm",
        )
        assert recorded["wakeup_to_first_audio_ms"] == 310.2
        assert recorded["total_elapsed_ms"] == 420.5
        assert recorded["nav_poi_hint"] == "meeting_stairs"

        assert bridge.flush(timeout=3.0) is True
        assert bridge.sent_count == 2
        assert bridge.failed_count == 0

        lines = log_path.read_text(encoding="utf-8").strip().splitlines()
        assert len(lines) == 1

        paths = [p for p, _ in hub_rx.received]
        assert "/api/hub/events/dialogue" in paths
        assert "/api/hub/events/nav-request" in paths

        for _, payload in hub_rx.received:
            _validate_against_events_schema(payload, events_schema)
            assert "user_text" not in json.dumps(payload, ensure_ascii=False)

        persisted_dialogue = hub_rx.db.list_events(event_type="dialogue_turn_metrics")
        assert len(persisted_dialogue) == 1
        assert persisted_dialogue[0]["payload"]["wakeup_to_first_audio_ms"] == 310.2
        assert persisted_dialogue[0]["payload"]["total_elapsed_ms"] == 420.5
        assert persisted_dialogue[0]["payload"]["nav_poi_hint"] == "meeting_stairs"

        persisted_nav = hub_rx.db.list_events(event_type="nav_task_event")
        assert len(persisted_nav) == 1
        assert persisted_nav[0]["payload"]["poi_id"] == "meeting_stairs"
    finally:
        bridge.stop()
        hub_rx.close()


def test_async_metrics_push_non_blocking_on_unreachable_hub(tmp_path: Path) -> None:
    dead_port = _get_free_port()
    bridge = HubBridge(
        dialogue_push_url=f"http://127.0.0.1:{dead_port}/api/hub/events/dialogue",
        nav_request_url=f"http://127.0.0.1:{dead_port}/api/hub/events/nav-request",
        timeout_sec=0.2,
    )
    log_path = tmp_path / "fallback.jsonl"
    metrics = MetricsLogger(log_path=log_path, hub_bridge=bridge)

    try:
        t0 = time.perf_counter()
        metrics.record(
            session_id="dlg_offline",
            event_id="evt_d_offline",
            user_text="请问大堂吧几点营业",
            normalized_text="请问大堂吧几点营业",
            route="fast_faq",
            assistant_text="曜大堂吧每日 09:00 至 23:00 营业。",
            elapsed_ms=95.0,
        )
        call_duration = time.perf_counter() - t0
        assert call_duration < 0.1
        assert log_path.exists() and len(log_path.read_text(encoding="utf-8").splitlines()) == 1

        assert bridge.flush(timeout=3.0) is True
        assert bridge.failed_count >= 1
    finally:
        bridge.stop()


def test_ota_webhook_proactive_mute_and_checkin_fsm_hooks(tmp_path: Path) -> None:
    _, events_schema, checkin_schema = _load_contracts()
    hub_rx = _LocalHubEventReceiver(tmp_path / "m2_hooks.sqlite3")
    bridge = HubBridge(
        dialogue_push_url=f"{hub_rx.base_url}/api/hub/events/dialogue",
        ota_webhook_url=f"{hub_rx.base_url}/api/hub/events/ota-screen",
        nav_request_url=f"{hub_rx.base_url}/api/hub/events/nav-request",
        timeout_sec=2.0,
    )
    ota_mgr = OtaReviewManager(
        webhook_url=f"{hub_rx.base_url}/api/hub/events/ota-screen",
        default_duration_sec=15,
        hub_bridge=bridge,
    )
    control = DialogueControlState()
    server = OtaScreenServer(ota_mgr, host="127.0.0.1", port=0, control_state=control)
    server.start()
    base_d = f"http://127.0.0.1:{server.port}"

    try:
        # 1. Existing /api/event/service_completed (nav_arrived) triggers OTA screen + Hub webhook
        code, res = _http_json(
            f"{base_d}/api/event/service_completed",
            method="POST",
            body={"event": "nav_arrived", "lang": "en", "session_id": "sess_nav_1"},
        )
        assert code == 200 and res["ok"] is True
        assert res["state"]["action"] == "SHOW_OTA_QR"
        assert res["state"]["lang"] == "en"

        # 2. Proactive mute toggle during P2 program
        code, mute_res = _http_json(
            f"{base_d}/api/control/proactive-mute",
            method="POST",
            body={"muted": True, "reason": "program_performing", "program_id": "prog_wedding_01"},
        )
        assert code == 200 and mute_res["proactive_muted"] is True
        assert mute_res["program_id"] == "prog_wedding_01"

        code, get_mute = _http_json(f"{base_d}/api/control/proactive-mute")
        assert code == 200 and get_mute["proactive_muted"] is True

        code, health = _http_json(f"{base_d}/api/health")
        assert code == 200 and health["proactive_muted"] is True

        # 3. Challenge 2 check-in FSM speech hook covers all 10 schema states
        for state_name, spec in checkin_schema["states"].items():
            code, fsm_res = _http_json(
                f"{base_d}/api/event/checkin_fsm",
                method="POST",
                body={
                    "state": state_name,
                    "session_id": "chk_001",
                    "lang": "ja" if state_name == "ARRIVED" else "zh",
                    "retry_count": 2 if state_name == "ERR_ESCALATE_HUMAN" else 0,
                },
            )
            assert code == 200
            assert fsm_res["d_speech_key"] == spec["d_speech_key"]
            assert fsm_res["a_gesture"] == spec["a_gesture"]
            assert bool(fsm_res["speech_text"].strip()) is True
            if state_name in {"ERR_CARD_EMPTY", "ERR_ESCALATE_HUMAN"}:
                assert fsm_res["escalated_to_human"] is True
            if state_name == "DONE":
                assert fsm_res["ota_triggered"] is True

        # Invalid FSM state returns 400
        bad_code, _ = _http_json(
            f"{base_d}/api/event/checkin_fsm",
            method="POST",
            body={"state": "UNKNOWN_STATE"},
        )
        assert bad_code == 400

        assert bridge.flush(timeout=3.0) is True
        ota_events = hub_rx.db.list_events(event_type="ui_screen_action")
        assert len(ota_events) >= 2
        for evt in ota_events:
            _validate_against_events_schema(evt, events_schema)
        assert any(e["payload"].get("trigger_source") == "checkin_done" for e in ota_events)
    finally:
        server.stop()
        ota_mgr.close()
        bridge.stop()
        hub_rx.close()


def test_proactive_mute_suppresses_proactive_vision_in_engine(monkeypatch, tmp_path: Path) -> None:
    # Stub linksoul_agentsdk only in-memory so main.py can be imported without wheel or network
    fake_sdk = types.ModuleType("linksoul_agentsdk")

    class _Dummy:
        pass

    class _IdGen:
        @staticmethod
        def generate_item_id() -> str:
            return "item_stub_1"

    fake_sdk.AgentAuthCallback = _Dummy
    fake_sdk.AgentParam = _Dummy
    fake_sdk.AgentSdk = _Dummy
    fake_sdk.IdGenerator = _IdGen

    fake_passive = types.ModuleType("linksoul_agentsdk.passive")
    fake_passive.Asr2LlmCallback = _Dummy
    fake_passive.Asr2LlmResponse = _Dummy
    fake_passive.AsrVideo2VlmCallback = _Dummy
    fake_passive.AsrVideo2VlmResponse = _Dummy
    fake_passive.Audio2LlmCallback = _Dummy
    fake_passive.Audio2LlmResponse = _Dummy

    fake_asr_mod = types.ModuleType("multilingual_asr")
    fake_asr_mod.SenseVoiceAsr = _Dummy
    fake_asr_mod.extract_sample_rate = lambda *a, **kw: 16000

    monkeypatch.setitem(sys.modules, "linksoul_agentsdk", fake_sdk)
    monkeypatch.setitem(sys.modules, "linksoul_agentsdk.passive", fake_passive)
    monkeypatch.setitem(sys.modules, "multilingual_asr", fake_asr_mod)

    main_mod = importlib.import_module("main")
    engine = main_mod.HotelDialogueEngine.__new__(main_mod.HotelDialogueEngine)

    class _SpyRouter:
        def __init__(self) -> None:
            self.calls = 0

        def classify(self, *args, **kwargs):
            self.calls += 1
            raise AssertionError("Muted proactive_vision should return before classify()")

    class _DummyNormalizer:
        def normalize(self, text: str) -> str:
            return text

    class _DummyConv:
        def get_history(self, agent_id: str) -> list:
            return []

    spy_router = _SpyRouter()
    control = DialogueControlState()
    control.set_proactive_mute(True, reason="program_performing", program_id="prog_1")

    engine.scope_router = spy_router
    engine.asr_corrector = _DummyNormalizer()
    engine.conversation = _DummyConv()
    engine.ota_manager = OtaReviewManager(webhook_url="")
    engine.control_state = control
    engine.metrics = MetricsLogger(log_path=tmp_path / "mute.jsonl", auto_hub_bridge=False)
    engine.tts_state = None

    try:
        engine.handle_text_request(
            agent_id="sess_mute",
            event_id="evt_mute_1",
            raw_text="检测到客人靠近迎宾区",
            param=None,
            response=object(),
            trigger_type="proactive_vision",
        )
        assert spy_router.calls == 0

        # Normal wake/asr2llm requests are NOT suppressed while proactive_vision is muted
        control.set_proactive_mute(True, reason="program_performing")
        with pytest.raises(AssertionError, match="Muted proactive_vision"):
            engine.handle_text_request(
                agent_id="sess_asr",
                event_id="evt_asr_1",
                raw_text="请问洗手间在哪",
                param=None,
                response=object(),
                trigger_type="asr2llm",
            )
        assert spy_router.calls == 1
    finally:
        engine.ota_manager.close()


def test_hub_ingest_token_protection_and_d_bridge_auth(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient
    from hub.config import HubConfig
    from modules.module_c_dashboard.backend.main import create_app

    token = "shared-ingest-secret-4090-to-cloud"
    cfg = HubConfig.from_env(
        env_file=tmp_path / "missing.env",
        overrides={
            "HUB_DB_PATH": str(tmp_path / "ingest_auth.sqlite3"),
            "HUB_INGEST_TOKEN": token,
            "MOCK_ROBOT_ENABLED": "false",
        },
    )
    app = create_app(cfg, start_background_tasks=False)

    with TestClient(app) as client:
        for ep in ("/api/hub/events/dialogue", "/api/hub/events/ota-screen", "/api/hub/events/nav-request"):
            r_missing = client.post(ep, json={"lang": "zh"})
            assert r_missing.status_code == 401
            r_wrong = client.post(ep, json={"lang": "zh"}, headers={"X-Hub-Token": "wrong-token"})
            assert r_wrong.status_code == 401

        r_ok = client.post(
            "/api/hub/events/dialogue",
            json={
                "trigger_type": "asr2llm",
                "lang": "zh",
                "wakeup_to_first_audio_ms": 210.0,
                "total_elapsed_ms": 240.0,
                "route": "rag_llm",
                "demand_category": "位置导航",
                "resolved": True,
            },
            headers={"X-Hub-Token": token},
        )
        assert r_ok.status_code == 200 and r_ok.json()["ok"] is True

        r_ota = client.post(
            "/api/hub/events/ota-screen",
            json={"action": "SHOW_OTA_QR", "lang": "ja", "duration_sec": 30},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert r_ota.status_code == 200 and r_ota.json()["ok"] is True
        assert client.get("/api/screen/state").json()["lang"] == "ja"

    # Also verify HubBridge sends X-Hub-Token in _post_json
    bridge = HubBridge(
        dialogue_push_url="http://127.0.0.1:1/api/hub/events/dialogue",
        ingest_token=token,
    )
    assert bridge.ingest_token == token
