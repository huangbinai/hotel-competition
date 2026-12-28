"""Wave 7 Gate 1 black-box acceptance tests across M1, M2, and M3."""

from __future__ import annotations

from pathlib import Path
import shutil
import time
from typing import Any

from fastapi.testclient import TestClient

from hotel_bot.config import ROOT, Settings
from hotel_bot.db import Database
from hotel_bot.dialogue.asr_corrector import AsrCorrector
from hotel_bot.dialogue.engine import DialogueEngine
from hotel_bot.dialogue.fast_channel import FastChannel
from hotel_bot.dialogue.linksoul_adapter import LinkSoulAdapter
from hotel_bot.dialogue.models import ToolCall
from hotel_bot.dialogue.slow_channel import SlowChannel
from hotel_bot.robot.backend import MockRobotBackend
from hotel_bot.robot.service import DEFAULT_LOBBY_TOUR_POIS, RobotService
from hotel_bot.state import AppState
from hotel_bot.web.app import create_app


class _FakeResponse:
    def __init__(self) -> None:
        self.asr_finals: list[str] = []
        self.interrupted = 0
        self.deltas: list[str] = []
        self.done = 0

    def on_asr_final(self, _event_id: str, text: str) -> bool:
        self.asr_finals.append(text)
        return True

    def on_interrupt(self, _event_id: str, _kind: str, _extra: Any) -> None:
        self.interrupted += 1

    def on_llm_item_delta(self, _event_id: str, _item_id: str, chunk: str) -> None:
        self.deltas.append(chunk)

    def on_llm_item_done(self, _event_id: str, _item_id: str) -> None:
        pass

    def on_llm_done(self, _event_id: str) -> None:
        self.done += 1


class _FakeSession:
    final_confirmed = True

    def __init__(self, script_text: str) -> None:
        self.script_text = script_text
        self.total_bytes = 0

    def start(self) -> None:
        pass

    def append(self, buf: bytes) -> None:
        if buf:
            self.total_bytes += len(buf)

    def finish(self, final_chunk: bytes | None = None) -> tuple[str, float, int]:
        if final_chunk:
            self.append(final_chunk)
        return self.script_text, 95.0, self.total_bytes

    def abort(self) -> None:
        pass


class _QueuedAsr:
    def __init__(self) -> None:
        self.scripts: list[str] = []

    def create_session(self, sample_rate: int = 16000) -> _FakeSession:
        assert self.scripts, "no scripted ASR utterance queued"
        return _FakeSession(self.scripts.pop(0))


def _wait_until(pred, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.01)
    return pred()


def _build_dialogue_env(*, clock=None, llm_caller=None, auto_return_origin: bool = False):
    settings = Settings.load()
    pois = settings.load_pois()["pois"]
    db = Database(":memory:")
    db.open()
    state = AppState(db, pois=pois, mock=True)
    backend = MockRobotBackend()
    robot = RobotService(
        backend,
        state,
        db,
        pois=pois,
        auto_return_origin=auto_return_origin,
        nav_poll_interval_sec=0.01,
        tour_stop_dwell_sec=0.02,
        return_dwell_sec=0.02,
    )
    fast = FastChannel.from_files(settings.fast_intents_path, settings.pois_path)
    slow = SlowChannel.from_settings(settings, llm_caller=llm_caller)
    corrector = AsrCorrector.from_file(settings.asr_corrections_path)
    engine = DialogueEngine(
        fast_channel=fast,
        slow_channel=slow,
        asr_corrector=corrector,
        robot_service=robot,
        state=state,
        db=db,
        clock=clock or time.monotonic,
    )
    return settings, engine, robot, backend, state, db


def test_acceptance_voice_refusal_regression_and_post_tts_attraction_recs() -> None:
    now_t = [100.0]
    llm_hits = 0

    def unexpected_llm(messages: list[dict[str, Any]], tools: list[dict[str, Any]]):
        nonlocal llm_hits
        llm_hits += 1
        return "好的。", [], 64

    settings, engine, robot, backend, _, db = _build_dialogue_env(
        clock=lambda: now_t[0],
        llm_caller=unexpected_llm,
    )
    try:
        adapter = LinkSoulAdapter(settings, engine, clock=lambda: now_t[0])
        asr = _QueuedAsr()
        cb = adapter._build_audio_callback(None, asr)
        pcm = b"\x01\x00" * 160

        for idx, raw_utterance in enumerate(("要去殷冰点。", "带我去迎宾殿。", "带我去迎迎宾点。")):
            # Prior bot reply TTS finishes -> idle, then guest speaks 0.5s into post-TTS tail.
            assert adapter.process_text_event("a1", f"pre_{idx}", "你能做什么", _FakeResponse()) == "replied"
            adapter.handle_state("a1", f"play_{idx}", "tts_status", '{"state": "playing"}')
            adapter.handle_state("a1", f"idle_{idx}", "tts_status", '{"state": "idle"}')
            now_t[0] += 0.50

            backend.commands.clear()
            asr.scripts.append(raw_utterance)
            resp = _FakeResponse()
            cb.on_request("a1", f"refusal_{idx}", 0, pcm, None, resp)
            now_t[0] += 1.20
            cb.on_request("a1", f"refusal_{idx}", 2, pcm, None, resp)

            assert resp.done == 1, f"utterance {raw_utterance!r} was dropped"
            assert resp.asr_finals and "迎宾点" in resp.asr_finals[0]
            assert any(
                c["cmd"] == "navigate" and c["poi_id"] == "welcome_origin" for c in backend.commands
            ), f"expected goto_poi('welcome_origin') for {raw_utterance!r}, got {backend.commands}"
            robot.cancel_nav(return_origin=False)
            now_t[0] += 5.0

        # End-to-end "推荐几个附近的旅游景点。" after flag=0 in 0.5s post-TTS tail -> NOT dropped.
        assert adapter.process_text_event("a1", "pre_rec", "酒店在哪里", _FakeResponse()) == "replied"
        adapter.handle_state("a1", "play_rec", "tts_status", '{"state": "playing"}')
        adapter.handle_state("a1", "idle_rec", "tts_status", '{"state": "idle"}')
        now_t[0] += 0.50

        backend.commands.clear()
        asr.scripts.append("推荐几个附近的旅游景点。")
        rec_resp = _FakeResponse()
        cb.on_request("a1", "rec_0", 0, pcm, None, rec_resp)
        now_t[0] += 1.20
        cb.on_request("a1", "rec_0", 2, pcm, None, rec_resp)

        reply_text = "".join(rec_resp.deltas)
        assert rec_resp.asr_finals == ["推荐几个附近的旅游景点。"]
        assert rec_resp.done == 1
        assert 10 <= len(reply_text) <= 90
        assert any(name in reply_text for name in ("槜李湖", "南湖", "月河"))
        assert not any(c["cmd"] == "navigate" for c in backend.commands)
        assert llm_hits == 0
    finally:
        robot.shutdown()
        db.close()


def test_acceptance_dialogue_multi_point_lobby_tour_flows() -> None:
    def tour_llm(messages: list[dict[str, Any]], tools: list[dict[str, Any]]):
        return "", [ToolCall("guide_tour", {"poi_ids": ["front_desk", "self_checkin"]})], 128

    _, engine, robot, backend, state, db = _build_dialogue_env(
        llm_caller=tour_llm,
        auto_return_origin=False,
    )
    try:
        # 1. Fast whole-lobby tour via DialogueEngine ("带我参观大堂")
        fast_tour = engine.handle_text("acc_fast_tour", "带我参观大堂")
        assert fast_tour.channel == "fast"
        assert fast_tour.intent == "guide_tour"
        assert fast_tour.tool_results[0]["ok"] is True
        assert fast_tour.tool_results[0]["poi_ids"] == list(DEFAULT_LOBBY_TOUR_POIS)

        for idx, expected_poi in enumerate(DEFAULT_LOBBY_TOUR_POIS):
            assert _wait_until(
                lambda n=idx + 1: sum(1 for c in backend.commands if c["cmd"] == "navigate") >= n,
                timeout=1.5,
            )
            nav_cmd = [c for c in backend.commands if c["cmd"] == "navigate"][idx]
            assert nav_cmd["poi_id"] == expected_poi
            backend.complete_nav(nav_cmd["task_id"], "SUCCEEDED")

        assert _wait_until(lambda: state.get_active_task() is None, timeout=1.5)
        events = db.list_events(limit=60)
        assert sum(1 for e in events if e["category"] == "nav" and e["name"] == "tour_stop_arrived") == len(
            DEFAULT_LOBBY_TOUR_POIS
        )
        assert any(
            e["category"] == "nav"
            and e["name"] == "tour_completed"
            and e["payload"]["poi_ids"] == list(DEFAULT_LOBBY_TOUR_POIS)
            for e in events
        )

        # 2. Multi-stop natural query via DialogueEngine -> SlowChannel ("先去前台再去自助入住机")
        backend.commands.clear()
        slow_tour = engine.handle_text("acc_slow_tour", "先去前台再去自助入住机")
        assert slow_tour.channel == "slow"
        assert slow_tour.intent == "guide_tour"
        assert slow_tour.tool_results[0]["ok"] is True
        assert slow_tour.tool_results[0]["poi_ids"] == ["front_desk", "self_checkin"]

        for idx, expected_poi in enumerate(("front_desk", "self_checkin")):
            assert _wait_until(
                lambda n=idx + 1: sum(1 for c in backend.commands if c["cmd"] == "navigate") >= n,
                timeout=1.5,
            )
            nav_cmd = [c for c in backend.commands if c["cmd"] == "navigate"][idx]
            assert nav_cmd["poi_id"] == expected_poi
            backend.complete_nav(nav_cmd["task_id"], "SUCCEEDED")

        assert _wait_until(lambda: state.get_active_task() is None, timeout=1.5)
        nav_pois = [c["poi_id"] for c in backend.commands if c["cmd"] == "navigate"]
        assert nav_pois == ["front_desk", "self_checkin"]
    finally:
        robot.shutdown()
        db.close()


def test_acceptance_http_tour_and_charging_interlock_denial(tmp_path: Path) -> None:
    (tmp_path / "config").mkdir(parents=True, exist_ok=True)
    for name in ("pois.json", "fast_intents.yaml", "prompts.yaml", "hotel_knowledge.md", "asr_corrections.json"):
        shutil.copy2(ROOT / "config" / name, tmp_path / "config" / name)

    isolated = Settings(root=tmp_path, mock=True, voice_enabled=False, llm_api_key="")
    app = create_app(isolated, mock=True, enable_voice=False, mock_auto_complete_nav_sec=0.03)

    with TestClient(app) as client:
        # Speed up dwell/poll timers for fast deterministic acceptance execution.
        app.state.robot.nav_poll_interval_sec = 0.01
        app.state.robot.tour_stop_dwell_sec = 0.02
        app.state.robot.return_dwell_sec = 0.02

        resp = client.post(
            "/api/robot/tour",
            json={"poi_ids": ["front_desk", "self_checkin"], "lang": "zh",
                  "motion_revision": client.get("/api/state").json()["motion_revision"]},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is True
        assert body["mode"] == "tour"
        assert body["poi_ids"] == ["front_desk", "self_checkin"]

        assert _wait_until(lambda: app.state.state.get_active_task() is None, timeout=2.5)
        nav_pois = [c["poi_id"] for c in app.state.backend.commands if c["cmd"] == "navigate"]
        assert nav_pois == ["front_desk", "self_checkin", "welcome_origin"]

        events = app.state.db.list_events(limit=60)
        assert sum(1 for e in events if e["category"] == "nav" and e["name"] == "tour_stop_arrived") == 2
        assert any(
            e["category"] == "nav"
            and e["name"] == "tour_completed"
            and e["payload"]["poi_ids"] == ["front_desk", "self_checkin"]
            for e in events
        )

        # Safety interlock denial: charging=True -> polite refusal without motion.
        nav_count_before = sum(1 for c in app.state.backend.commands if c["cmd"] == "navigate")
        with app.state.backend._lock:
            app.state.backend.mock_telemetry["charging"] = True

        denied_http = client.post(
            "/api/robot/tour",
            json={"poi_ids": ["front_desk", "self_checkin"], "lang": "zh",
                  "motion_revision": client.get("/api/state").json()["motion_revision"]},
        )
        assert denied_http.status_code == 200
        denied_body = denied_http.json()
        assert denied_body["ok"] is False
        assert denied_body["error"] == "ROBOT_CHARGING"
        assert "充电" in denied_body["detail"]

        denied_dialogue = client.post(
            "/api/dialogue/test",
            json={"text": "带我参观大堂", "session_id": "acc_charging"},
        )
        assert denied_dialogue.status_code == 200
        dlg_body = denied_dialogue.json()
        assert dlg_body["tool_results"][0]["ok"] is False
        assert dlg_body["tool_results"][0]["error"] == "ROBOT_CHARGING"
        assert "充电" in dlg_body["reply"]
        assert sum(1 for c in app.state.backend.commands if c["cmd"] == "navigate") == nav_count_before
