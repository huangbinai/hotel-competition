"""Wave 5 tests: LinkSoul busy-state decoupling, OTA QR head-screen hook, dialogue & workflow screen lifecycle, and app wiring."""

from __future__ import annotations

from pathlib import Path
import shutil
import threading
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
from hotel_bot.robot.head_screen import HeadScreenPriority
from hotel_bot.robot.service import RobotService
from hotel_bot.state import AppState
from hotel_bot.web.app import create_app
from hotel_bot.workflows import WorkflowManager


class _FakeVoiceResponse:
    def __init__(self, *, on_delta_cb=None) -> None:
        self.interrupted = 0
        self.deltas: list[str] = []
        self.done = 0
        self._on_delta_cb = on_delta_cb

    def on_interrupt(self, event_id: str, kind: str, extra: Any) -> None:
        self.interrupted += 1

    def on_vlm_item_delta(self, event_id: str, item_id: str, chunk: str) -> None:
        self.deltas.append(chunk)
        if callable(self._on_delta_cb):
            self._on_delta_cb(chunk)

    def on_vlm_item_done(self, event_id: str, item_id: str) -> None:
        pass

    def on_vlm_done(self, event_id: str) -> None:
        self.done += 1


def _build_env(*, llm_caller=None, clock=None, checkin_idle_timeout_sec: float = 120.0):
    settings = Settings.load()
    pois = settings.load_pois()["pois"]
    db = Database(":memory:")
    db.open()
    state = AppState(db, pois=pois, mock=True)
    backend = MockRobotBackend()
    robot = RobotService(backend, state, db, pois=pois)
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
    wf = WorkflowManager(db, robot, state, checkin_idle_timeout_sec=checkin_idle_timeout_sec, mock_max_step_sec=0.25)
    return settings, engine, robot, backend, state, db, wf


def test_linksoul_voice_busy_decoupled_from_external_aimdk_echo_guard() -> None:
    now_t = [100.0]
    settings, engine, robot, _, _, db, wf = _build_env(clock=lambda: now_t[0])
    try:
        adapter = LinkSoulAdapter(settings, engine, clock=lambda: now_t[0])
        assert adapter.is_voice_busy() is False
        assert adapter.is_speaking_or_echo_guard() is False

        # 1. External AimDK TTS arms echo guard, NEVER LinkSoul voice_busy!
        adapter.notify_external_tts("已到达一楼电梯口，餐厅在楼上，请您自行乘电梯前往，祝您用餐愉快。", "zh")
        assert adapter.is_speaking_or_echo_guard() is True
        assert adapter.is_voice_busy() is False

        # 2. notify_external_tts_done tightens echo-guard tail to ~1.2s
        adapter.notify_external_tts_done()
        now_t[0] += 1.0
        assert adapter.is_speaking_or_echo_guard() is True
        now_t[0] += 0.3
        assert adapter.is_speaking_or_echo_guard() is False

        # 3. LinkSoul playing state marks BOTH voice_busy and echo_guard
        adapter.handle_state("a1", "e1", "tts_status", '{"state": "playing"}')
        assert adapter.is_voice_busy() is True
        assert adapter.is_speaking_or_echo_guard() is True

        # Transition playing -> finished clears voice_busy immediately while keeping 1.2s echo tail
        adapter.handle_state("a1", "e2", "tts_status", '{"state": "finished"}')
        assert adapter.is_voice_busy() is False
        assert adapter.is_speaking_or_echo_guard() is True
        now_t[0] += 1.3
        assert adapter.is_speaking_or_echo_guard() is False

        # 4. During process_text_event turn execution, _turn_in_progress makes is_voice_busy() True
        observed_busy_during_turn: list[bool] = []
        resp = _FakeVoiceResponse(on_delta_cb=lambda _c: observed_busy_during_turn.append(adapter.is_voice_busy()))
        status = adapter.process_text_event("a1", "e3", "早餐几点", resp)
        assert status == "replied"
        assert observed_busy_during_turn and all(observed_busy_during_turn)
        # Immediately after emitting reply, _linksoul_busy_until stays True for dynamic reply duration
        assert adapter.is_voice_busy() is True
        now_t[0] += 10.0
        assert adapter.is_voice_busy() is False
    finally:
        wf.shutdown()
        robot.shutdown()
        db.close()


def test_dialogue_head_screen_linkage_ota_qr_and_layer_protection() -> None:
    def fake_llm(messages: list[dict[str, Any]], tools: list[dict[str, Any]]):
        return "不客气，祝您入住愉快。", [], 256

    _, engine, robot, backend, state, db, wf = _build_env(llm_caller=fake_llm)
    try:
        # 1. Idle normal FAQ reply sets DIALOGUE hotel_expr_smile
        r_faq = engine.handle_text("s1", "早餐几点")
        assert r_faq.channel == "fast"
        assert robot.last_head_screen == "hotel_expr_smile"

        # 2. Safety denial sets DIALOGUE hotel_expr_apology
        state.set_motion_paused(True, "维护中")
        r_denied = engine.handle_text("s2", "带我去前台")
        assert r_denied.tool_results[0]["ok"] is False
        assert robot.last_head_screen == "hotel_expr_apology"
        state.set_motion_paused(False, "")

        # 3. Praise/thanks triggers OTA QR in matching language (zh / en / ja / ko), overriding DIALOGUE
        for sid, utterance, expected_asset in (
            ("ota_zh", "谢谢你，你们酒店服务真好！", "hotel_ota_qr_zh"),
            ("ota_en", "Thank you, the service here is wonderful!", "hotel_ota_qr_en"),
            ("ota_ja", "親切なご案内をありがとうございます！", "hotel_ota_qr_ja"),
            ("ota_ko", "친절한 서비스 정말 감사합니다!", "hotel_ota_qr_ko"),
        ):
            engine.handle_text(sid, utterance)
            assert robot.last_head_screen == expected_asset, f"expected {expected_asset} for {sid}, got {robot.last_head_screen}"

        # 4. Active PROGRAM / WORKFLOW screen is NEVER overridden by DIALOGUE or OTA
        robot.play_head_screen("hotel_banner_wedding", layer=HeadScreenPriority.PROGRAM, source="program")
        assert robot.last_head_screen == "hotel_banner_wedding"
        engine.handle_text("s3", "健身房几点开")
        assert robot.last_head_screen == "hotel_banner_wedding"
        state.trigger_ota("praise_during_show", lang="zh", session_id="s3")
        assert robot.last_head_screen == "hotel_banner_wedding"

        # Clearing PROGRAM reveals the lower-priority OTA slot cleanly
        robot.clear_head_screen_source("program")
        assert robot.last_head_screen == "hotel_ota_qr_zh"

        # 5. Active WORKFLOW screen also blocks DIALOGUE override
        robot.play_head_screen("hotel_expr_guiding", layer=HeadScreenPriority.WORKFLOW, source="nav")
        assert robot.last_head_screen == "hotel_expr_guiding"
        engine.handle_text("s4", "洗衣房在哪")
        assert robot.last_head_screen == "hotel_expr_guiding"
    finally:
        wf.shutdown()
        robot.shutdown()
        db.close()


def test_program_and_checkin_head_screen_lifecycle_and_tts_preemption() -> None:
    _, _, robot, backend, state, db, wf = _build_env(checkin_idle_timeout_sec=0.06)
    try:
        # 1. Program starts, executes head_screen + speech steps, then latches SAFETY estop ->
        #    program finally MUST NOT wipe SAFETY screen!
        prog = wf.create_program(
            name="安全联锁测试节目",
            theme="lobby_activity",
            items=[
                {"type": "head_screen", "asset_id": "hotel_banner_wedding", "duration_sec": 0.03},
                {"type": "speech", "text": "欢迎各位宾客莅临南湖雷迪森酒店。", "duration_sec": 0.25},
            ],
        )
        started = wf.start_program(prog["program_id"])
        assert started["ok"] is True
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and not any(c["cmd"] == "play_tts" for c in backend.commands):
            time.sleep(0.01)

        robot.trigger_estop("test_safety_latch")
        assert robot.last_head_screen == "hotel_banner_clearance_warn"
        wf.stop_program()
        # Program cleared only "program" source; SAFETY estop screen stays latched!
        assert robot.last_head_screen == "hotel_banner_clearance_warn"

        # Program speech TTS used is_interrupted=True
        tts_cmds = [c for c in backend.commands if c["cmd"] == "play_tts"]
        assert any(c.get("is_interrupted") is True for c in tts_cmds)

        robot.clear_estop("unlock")
        assert robot.last_head_screen == "hotel_expr_neutral"
        backend.commands.clear()

        # 2. Check-in companion uses WORKFLOW/checkin source, is_interrupted=True, TTL on completed/handoff
        chk = wf.start_checkin("陈先生", "zh")
        assert chk["ok"] is True
        sid = chk["session"]["session_id"]
        assert robot.last_head_screen == "hotel_expr_welcome"
        assert backend.commands[-1]["cmd"] == "play_tts" and backend.commands[-1]["is_interrupted"] is True

        # Confirm the two guest-reported milestones and end without elevator guidance.
        assert wf.advance_checkin(sid)["session"]["step"] == "scan_id"
        assert wf.advance_checkin(sid)["session"]["step"] == "face_verify"
        assert wf.advance_checkin(sid, confirmed=True)["session"]["step"] == "take_card"
        assert wf.advance_checkin(sid, confirmed=True)["session"]["step"] == "elevator_offer"
        done_res = wf.cancel_checkin(sid)
        assert done_res["session"]["step"] == "completed"
        assert robot.last_head_screen == "hotel_expr_happy"
        # All check-in TTS calls pass is_interrupted=True
        assert all(c["is_interrupted"] is True for c in backend.commands if c["cmd"] == "play_tts")

        # Handoff sets apology screen with TTL
        chk2 = wf.start_checkin("林女士", "en")
        sid2 = chk2["session"]["session_id"]
        wf.handoff_checkin(sid2, "manual_help")
        assert robot.last_head_screen == "hotel_expr_apology"

        # Cancel clears "checkin" source immediately -> neutral
        chk3 = wf.start_checkin("周先生", "zh")
        sid3 = chk3["session"]["session_id"]
        wf.cancel_checkin(sid3)
        assert robot.last_head_screen == "hotel_expr_neutral"

        # Quiet expiry clears only the companion screen and never interrupts a guest.
        backend.commands.clear()
        chk4 = wf.start_checkin("王女士", "zh")
        sid4 = chk4["session"]["session_id"]
        time.sleep(0.08)
        expired = wf.check_checkin_timeouts()
        assert sid4 in expired
        assert robot.last_head_screen == "hotel_expr_neutral"
        assert [c["text"] for c in backend.commands if c["cmd"] == "play_tts"] == [chk4["prompt"]]
    finally:
        wf.shutdown()
        robot.shutdown()
        db.close()


def test_create_app_wires_all_wave5_hooks_ota_qr_and_swapped_point_actions(tmp_path: Path) -> None:
    (tmp_path / "config").mkdir()
    for name in ("pois.json", "fast_intents.yaml", "prompts.yaml", "hotel_knowledge.md", "asr_corrections.json"):
        shutil.copy2(ROOT / "config" / name, tmp_path / "config" / name)

    def fake_llm(messages: list[dict[str, Any]], tools: list[dict[str, Any]]):
        return "非常感谢您的认可，欢迎再来！", [], 512

    isolated = Settings(root=tmp_path, mock=True, voice_enabled=False, llm_api_key="")
    app = create_app(isolated, mock=True, enable_voice=False, llm_caller=fake_llm)

    with TestClient(app) as client:
        # 1. Confirm all 5 bidirectional hooks are wired in lifespan
        assert app.state.robot._tts_observer is not None
        assert app.state.robot._tts_done_observer is not None
        assert app.state.robot._voice_busy_checker is not None
        assert app.state.voice._moving_checker is not None
        assert app.state.state._ota_observer is not None

        # 2. Praise dialogue turn triggers OTA QR on head screen automatically
        d = client.post("/api/dialogue/test", json={"text": "谢谢你，你们服务太贴心了！", "session_id": "w5_ota"})
        assert d.status_code == 200
        assert app.state.robot.last_head_screen == "hotel_ota_qr_zh"

        # 3. point_left / point_right actions succeed cleanly via API with swapped physical .mcap paths
        pl = client.post("/api/robot/action", json={"gesture_id": "point_left", "lang": "zh"})
        assert pl.status_code == 200 and pl.json()["ok"] is True
        pr = client.post("/api/robot/action", json={"gesture_id": "point_right", "lang": "zh"})
        assert pr.status_code == 200 and pr.json()["ok"] is True

        act_cmds = [c for c in app.state.backend.commands if c["cmd"] == "play_action"]
        left_cmd = next(c for c in act_cmds if c["action_id"] == "point_left")
        right_cmd = next(c for c in act_cmds if c["action_id"] == "point_right")
        assert left_cmd["resource_id"].endswith("youqing_Skeleton0.mcap")
        assert right_cmd["resource_id"].endswith("zuoqing_Skeleton0.mcap")


def test_unsolicited_wakeup_tts_short_echo_tail_allows_immediate_guide_and_asr_homophone() -> None:
    now_t = [200.0]
    settings, engine, robot, backend, _, db, wf = _build_env(clock=lambda: now_t[0])
    try:
        adapter = LinkSoulAdapter(settings, engine, clock=lambda: now_t[0])

        # 1. Unsolicited short wake-up TTS ("我在呢") without a prior bot reply uses short 0.15s tail
        adapter.handle_state("a1", "w1", "tts_status", '{"state": "playing"}')
        assert adapter.is_speaking_or_echo_guard() is True
        adapter.handle_state("a1", "w2", "tts_status", '{"state": "finished"}')
        assert adapter.is_speaking_or_echo_guard() is True
        now_t[0] += 0.25
        assert adapter.is_speaking_or_echo_guard() is False

        # Immediate post-wake command with ASR homophone "迎宾殿" normalizes to "迎宾点" and navigates
        resp = _FakeVoiceResponse()
        status = adapter.process_text_event("a1", "g1", "带我去迎宾殿。", resp)
        assert status == "replied"
        nav_cmds = [c for c in backend.commands if c["cmd"] == "navigate"]
        assert nav_cmds and nav_cmds[-1]["poi_id"] == "welcome_origin"

        # 2. Bot-emitted reply followed by tts_status playing -> finished keeps 1.0s echo tail
        adapter.handle_state("a1", "r1", "tts_status", '{"state": "playing"}')
        adapter.handle_state("a1", "r2", "tts_status", '{"state": "finished"}')
        now_t[0] += 0.5
        assert adapter.is_speaking_or_echo_guard() is True
        now_t[0] += 0.6
        assert adapter.is_speaking_or_echo_guard() is False
    finally:
        wf.shutdown()
        robot.shutdown()
        db.close()
