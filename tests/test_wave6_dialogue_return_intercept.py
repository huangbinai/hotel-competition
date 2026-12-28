"""Wave 6 tests: mode-aware empty-return voice interception, anti-false-stop filter, farewell short-resume, already-here."""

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
from hotel_bot.dialogue.slow_channel import SlowChannel
from hotel_bot.robot.backend import MockRobotBackend
from hotel_bot.robot.service import RobotService
from hotel_bot.state import AppState
from hotel_bot.web.app import create_app


class _FakeVoiceResponse:
    def __init__(self) -> None:
        self.interrupted = 0
        self.deltas: list[str] = []
        self.done = 0

    def on_interrupt(self, event_id: str, kind: str, extra: Any) -> None:
        self.interrupted += 1

    def on_vlm_item_delta(self, event_id: str, item_id: str, chunk: str) -> None:
        self.deltas.append(chunk)

    def on_vlm_item_done(self, event_id: str, item_id: str) -> None:
        pass

    def on_vlm_done(self, event_id: str) -> None:
        self.done += 1


def _build_env(
    *,
    llm_caller=None,
    return_dwell_sec: float = 0.2,
    return_chat_idle_sec: float = 0.25,
    return_chat_farewell_sec: float = 0.08,
    return_chat_max_hold_sec: float = 1.5,
    clock=None,
):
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
        auto_return_origin=True,
        return_dwell_sec=return_dwell_sec,
        nav_poll_interval_sec=0.01,
        return_chat_idle_sec=return_chat_idle_sec,
        return_chat_farewell_sec=return_chat_farewell_sec,
        return_chat_max_hold_sec=return_chat_max_hold_sec,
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
    adapter = LinkSoulAdapter(settings, engine, clock=clock or time.monotonic)
    robot.set_tts_observer(adapter.notify_external_tts)
    robot.set_tts_done_observer(adapter.notify_external_tts_done)
    robot.set_voice_busy_checker(adapter.is_voice_busy)
    adapter.set_moving_checker(robot.is_navigating)
    adapter.set_nav_mode_checker(robot.navigation_mode)
    adapter.set_return_pause_handler(robot.pause_return_for_chat)
    adapter.set_conversation_activity_observer(lambda is_fw: robot.note_chat_activity(is_farewell=is_fw))
    return settings, engine, robot, backend, state, db, adapter


def test_fast_channel_return_interception_and_farewell_predicates() -> None:
    fast = FastChannel.from_files(ROOT / "config" / "fast_intents.yaml", ROOT / "config" / "pois.json")
    fast.set_pending_guide("s_keep", "front_desk", now=100.0)

    # Isolated short fillers & noise MUST be rejected (no false mid-lobby stops!)
    for reject in (
        "...",
        "¡Hola!",
        "好的",
        "好的。",
        "嗯",
        "谢谢",
        "谢谢你！",
        "再见",
        "不用了",
        "ok",
        "thanks!",
        "yes",
        "bye",
        "はい",
        "ありがとう",
        "네",
        "감사합니다",
        "走",
        "hi",
    ):
        assert fast.is_valid_return_interception(reject) is False, f"should reject filler: {reject!r}"

    # Genuine guest engagement across 4 languages MUST be accepted
    for accept in (
        "停一下",
        "取消带路",
        "带我去洗手间",
        "洗手间在哪里",
        "回迎宾原点",
        "比心",
        "早餐几点",
        "你好",
        "打扰一下",
        "请问几点退房",
        "这附近有什么好玩的",
        "Hello",
        "Where is the gym?",
        "Breakfast hours please",
        "こんにちは",
        "トイレはどこですか",
        "안녕하세요",
        "조식 몇 시예요",
    ):
        assert fast.is_valid_return_interception(accept) is True, f"should accept engagement: {accept!r}"

    # Pure non-consuming check MUST NOT mutate pending_guide!
    assert fast.pop_pending_guide("s_keep", now=105.0) == "front_desk"

    # Farewell-only detection across 4 languages
    for fw in ("谢谢你", "感谢，再见！", "Thank you!", "Thanks, goodbye", "ありがとうございます", "감사합니다"):
        assert fast.is_farewell_only(fw) is True, f"expected farewell: {fw!r}"
    for not_fw in ("谢谢，请问早餐几点？", "Thanks, where is the restroom?", "谢谢，带我去前台", "早餐几点"):
        assert fast.is_farewell_only(not_fw) is False, f"not farewell-only: {not_fw!r}"


def test_outbound_navigating_still_ignores_queries_and_guide_requests() -> None:
    _, _, robot, backend, _, db, adapter = _build_env()
    try:
        nav = robot.goto_poi("front_desk", lang="zh")
        assert nav["ok"] is True
        assert robot.navigation_mode() == "outbound"

        for utterance in ("早餐几点", "带我去洗手间", "Hello, where is the gym?"):
            resp = _FakeVoiceResponse()
            assert adapter.process_text_event("g1", "e1", utterance, resp) == "ignored_moving"
            assert resp.done == 0

        # Active outbound destination untouched
        assert len([c for c in backend.commands if c["cmd"] == "navigate"]) == 1
        robot.cancel_nav(return_origin=False)
    finally:
        robot.shutdown()
        db.close()


def test_empty_return_chatter_filter_chat_pause_farewell_resume_and_pivot() -> None:
    def fake_llm(messages: list[dict[str, Any]], tools: list[dict[str, Any]]):
        return "不客气，祝您入住愉快。", [], 128

    _, _, robot, backend, state, db, adapter = _build_env(
        llm_caller=fake_llm,
        return_chat_idle_sec=0.35,
        return_chat_farewell_sec=0.06,
        return_chat_max_hold_sec=2.0,
    )
    try:
        # 1. Start manual return to welcome_origin + warm robot_pose displacement
        ret = robot.goto_poi("welcome_origin", lang="zh")
        assert ret["ok"] is True
        assert robot.navigation_mode() == "returning"
        adapter.handle_state("a1", "p1", "robot_pose", '{"x": 0.0, "y": 0.0, "yaw": 0.0}')
        adapter.handle_state("a1", "p2", "robot_pose", '{"x": 0.5, "y": 0.0, "yaw": 0.0}')

        # Ambient passerby fillers MUST be ignored without braking!
        for filler in ("好的", "谢谢", "ok", "ありがとう"):
            r_fill = _FakeVoiceResponse()
            assert adapter.process_text_event("a1", "ef", filler, r_fill) == "ignored_moving"
        assert robot.navigation_mode() == "returning"
        assert not any(c["cmd"] == "cancel_nav" for c in backend.commands)

        # Genuine FAQ question brakes return -> RETURN_PAUSED -> answers cleanly!
        r_faq = _FakeVoiceResponse()
        assert adapter.process_text_event("a1", "eq1", "早餐几点", r_faq) == "replied"
        assert "13楼" in "".join(r_faq.deltas)
        assert robot.navigation_mode() == "return_paused"
        assert any(c["cmd"] == "cancel_nav" and c["task_id"] == ret["task_id"] for c in backend.commands)

        # Clear echo/busy timers cleanly to simulate next guest turn (residual pose still warm, allowed in return_paused!)
        adapter._tts_echo_guard_until = 0.0
        adapter._linksoul_busy_until = 0.0
        r_fw = _FakeVoiceResponse()
        assert adapter.process_text_event("a1", "eq2", "谢谢你", r_fw) == "replied"
        adapter._tts_echo_guard_until = 0.0
        adapter._linksoul_busy_until = 0.0

        # Farewell short-resume auto-resumes RETURNING_ORIGIN promptly
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            if robot.navigation_mode() == "returning":
                break
            time.sleep(0.01)
        assert robot.navigation_mode() == "returning"

        # 2. During resumed RETURNING_ORIGIN, a new guide request brakes and immediately pivots to restroom!
        r_pivot = _FakeVoiceResponse()
        assert adapter.process_text_event("a1", "ep", "带我去洗手间", r_pivot) == "replied"
        assert robot.navigation_mode() == "outbound"
        assert state.get_active_task()["poi_id"] == "restroom"

        # An explicit guest wait on return outlives the conversational idle timer.
        robot.cancel_nav(return_origin=False)
        backend.commands.clear()
        ret2 = robot.goto_poi("welcome_origin", lang="zh")
        assert ret2["ok"] is True and robot.navigation_mode() == "returning"
        adapter._tts_echo_guard_until = 0.0
        adapter._linksoul_busy_until = 0.0

        r_hold = _FakeVoiceResponse()
        assert adapter.process_text_event("a1", "eh", "停一下", r_hold) == "replied"
        time.sleep(0.12)
        assert robot.navigation_mode() == "waiting_guest"
        assert state.get_active_task()["poi_id"] == "welcome_origin"
        assert adapter.process_text_event("a1", "resume", "继续返航", _FakeVoiceResponse()) == "replied"
        assert robot.navigation_mode() == "returning"
    finally:
        robot.shutdown()
        db.close()


def test_dwelling_handoff_and_4lang_already_here_replies() -> None:
    _, engine, robot, backend, state, db, _ = _build_env(return_dwell_sec=2.0)
    try:
        # Arrive at front_desk -> enter DWELLING
        nav = robot.goto_poi("front_desk", lang="zh")
        assert nav["ok"] is True
        backend.complete_nav(nav["task_id"], "SUCCEEDED")
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline and robot.navigation_mode() != "dwelling":
            time.sleep(0.01)
        assert robot.navigation_mode() == "dwelling"

        nav_count_before = len([c for c in backend.commands if c["cmd"] == "navigate"])

        # Same-POI & colocated requests in all 4 languages reply already-here WITHOUT calling navigate()
        for sid, utterance, expected_sub in (
            ("zh1", "带我去前台", "已经在"),
            ("zh2", "带我去行李寄存处", "行李寄存"),
            ("en1", "Please guide me to the front desk", "already"),
            ("ja1", "フロントに案内してください", "すでに"),
            ("ko1", "프런트 안내해 주세요", "이미"),
        ):
            res = engine.handle_text(sid, utterance)
            assert res.tool_results[0]["ok"] is True
            assert res.tool_results[0]["already_here"] is True
            assert expected_sub in res.reply.lower() if sid == "en1" else expected_sub in res.reply

        assert len([c for c in backend.commands if c["cmd"] == "navigate"]) == nav_count_before

        # Different POI during DWELLING seamlessly hands off directly to restroom (never visits welcome_origin)
        handoff = engine.handle_text("zh3", "带我去洗手间")
        assert handoff.tool_results[0]["ok"] is True
        assert handoff.tool_results[0].get("already_here") is not True
        assert state.get_active_task()["poi_id"] == "restroom"
        assert not any(c["cmd"] == "navigate" and c["poi_id"] == "welcome_origin" for c in backend.commands)
        robot.cancel_nav(return_origin=False)
    finally:
        robot.shutdown()
        db.close()


def test_create_app_wires_wave6_return_intercept_hooks(tmp_path: Path) -> None:
    (tmp_path / "config").mkdir()
    for name in ("pois.json", "fast_intents.yaml", "prompts.yaml", "hotel_knowledge.md", "asr_corrections.json"):
        shutil.copy2(ROOT / "config" / name, tmp_path / "config" / name)
    isolated = Settings(root=tmp_path, mock=True, voice_enabled=False, llm_api_key="")
    app = create_app(isolated, mock=True, enable_voice=False)

    with TestClient(app):
        voice = app.state.voice
        assert voice._nav_mode_checker is not None
        assert voice._return_pause_handler is not None
        assert voice._chat_activity_observer is not None
        assert voice._get_nav_mode() == "idle"


def test_real_linksoul_sdk_imports_and_on_llm_response_dispatch() -> None:
    from linksoul_agentsdk import AgentAuthCallback, AgentSdk, IdGenerator
    from linksoul_agentsdk.passive import Asr2LlmCallback, Asr2LlmResponse, Audio2LlmCallback, Audio2LlmResponse

    assert callable(getattr(AgentSdk, "create", None))
    assert callable(getattr(AgentAuthCallback, "on_auth_state", None))
    assert callable(getattr(IdGenerator, "generate_item_id", None))
    assert issubclass(Audio2LlmCallback, object) and issubclass(Asr2LlmCallback, object)
    for cls in (Audio2LlmResponse, Asr2LlmResponse):
        for method in ("on_interrupt", "on_llm_item_delta", "on_llm_item_done", "on_llm_done"):
            assert callable(getattr(cls, method, None)), f"{cls.__name__} missing {method}"
    assert callable(getattr(Audio2LlmResponse, "on_asr_final", None))

    class _StrictLlmResponse:
        def __init__(self) -> None:
            self.interrupted = 0
            self.chunks: list[str] = []
            self.item_done = 0
            self.done = 0

        def on_interrupt(self, event_id: str, kind: str, data: object) -> None:
            self.interrupted += 1

        def on_llm_item_delta(self, event_id: str, item_id: str, chunk: str) -> None:
            self.chunks.append(chunk)

        def on_llm_item_done(self, event_id: str, item_id: str) -> None:
            self.item_done += 1

        def on_llm_done(self, event_id: str) -> None:
            self.done += 1

    _, engine, robot, _, _, db, adapter = _build_env()
    try:
        resp = _StrictLlmResponse()
        assert adapter.process_text_event("a1", "e_llm", "早餐几点", resp) == "replied"
        assert resp.interrupted == 1
        assert resp.item_done == 1
        assert resp.done == 1
        assert "".join(resp.chunks).strip() != ""
    finally:
        robot.shutdown()
        db.close()


def test_yingbindian_guide_alias_and_single_threaded_volc_asr() -> None:
    import gzip
    import json
    import struct
    from hotel_bot.dialogue.volc_asr import VolcRealtimeAsr, VolcRealtimeAsrConfig

    # 1. "带我去迎宾点" departs immediately; idle "回迎宾点" asks confirmation.
    fast = FastChannel.from_files(ROOT / "config" / "fast_intents.yaml", ROOT / "config" / "pois.json")
    go = fast.match("带我去迎宾点", session_id="ybd1", is_navigating=False)
    assert go is not None and go.intent == "guide" and go.poi_id == "welcome_origin"
    offer = fast.match("回迎宾点", session_id="ybd2", is_navigating=False)
    assert offer is not None and offer.intent == "guide_offer" and offer.poi_id == "welcome_origin"

    # 2. Single-threaded SSL-safe VolcRealtimeAsrSession coalesces small PCM chunks and reads final transcript.
    def _encode_server_resp(seq: int, text: str, *, is_last: bool) -> bytes:
        body = gzip.compress(json.dumps({"result": {"text": text}}, ensure_ascii=False).encode("utf-8"))
        flags = 0b0011 if is_last else 0b0001
        header = bytes(((0b0001 << 4) | 1, (0b1001 << 4) | flags, (0b0001 << 4) | 0b0001, 0))
        return header + struct.pack(">i", -seq if is_last else seq) + struct.pack(">I", len(body)) + body

    class _FakeWs:
        def __init__(self, tail: str = "final") -> None:
            self.sent: list[bytes] = []
            self._recv_q: list[bytes] = []
            self.closed = False
            self.tail = tail

        def settimeout(self, _t: float) -> None:
            return None

        def send_binary(self, data: bytes) -> None:
            self.sent.append(data)
            seq = struct.unpack(">i", data[4:8])[0]
            if seq == 1 and self.tail == "premature":
                self._recv_q.append(_encode_server_resp(1, "继续", is_last=True))
            elif seq == 1:
                self._recv_q.append(_encode_server_resp(1, "", is_last=False))
            elif seq < 0 and self.tail != "final":
                self._recv_q.append(_encode_server_resp(abs(seq), "继续", is_last=False))
                if self.tail == "empty":
                    self._recv_q.append(_encode_server_resp(abs(seq) + 1, "", is_last=True))
            elif seq < 0:
                self._recv_q.append(_encode_server_resp(abs(seq), "带我去迎宾点", is_last=True))
            else:
                self._recv_q.append(_encode_server_resp(seq, "带我去", is_last=False))

        def has_pending_recv(self) -> bool:
            return bool(self._recv_q)

        def recv(self) -> bytes:
            if not self._recv_q and self.tail == "timeout":
                time.sleep(0.01)
                raise TimeoutError("no terminal frame")
            if not self._recv_q and self.tail == "disconnect":
                raise ConnectionError("closed before terminal frame")
            return self._recv_q.pop(0)

        def close(self, timeout: float = 0) -> None:
            self.closed = True

    fake_ws = _FakeWs()
    asr = VolcRealtimeAsr(
        VolcRealtimeAsrConfig(api_key="test-key-123456", timeout_seconds=2.0),
        ws_factory=lambda _url, *, header, timeout: fake_ws,
    )
    sess = asr.create_session(sample_rate=16000)
    sess.start()
    # 10 tiny 640B chunks (total 6400B = 200ms) should coalesce into fewer frames than 10!
    pcm_chunk = struct.pack("<h", 2000) * 320
    for _ in range(10):
        sess.append(pcm_chunk)
    text, ms, nbytes = sess.finish()
    assert text == "带我去迎宾点" and sess.final_confirmed
    assert nbytes == 6400
    assert ms >= 0.0
    assert len(fake_ws.sent) <= 4  # ACK request + coalesced audio + negative-seq final
    assert struct.unpack(">i", fake_ws.sent[-1][4:8])[0] < 0
    assert fake_ws.closed is True

    # One final SDK packet, no prior start/append. The ASR sender must still run.
    fake_ws = _FakeWs()
    session = asr.create_session(sample_rate=16000)
    text, _, nbytes = session.finish(final_chunk=pcm_chunk * 8 + bytes(1280))
    assert text == "带我去迎宾点" and session.final_confirmed and nbytes == 6400 and fake_ws.closed
    stats = session.signal_stats()
    assert stats["duration_ms"] == 200 and stats["zero_fraction"] == 0.2
    assert 0 < stats["rms"] < stats["peak"] == 2000 / 32768
    silence = asr.create_session(sample_rate=16000)
    assert silence.finish(final_chunk=bytes(6400))[0] == ""
    assert silence.signal_stats()["zero_fraction"] == 1
    assert not silence.final_confirmed

    for tail in ("timeout", "disconnect", "empty", "premature"):
        fake_ws = _FakeWs(tail)
        incomplete = asr.create_session()
        assert incomplete.finish(final_chunk=pcm_chunk * 10, timeout=0.5)[0] == "继续"
        assert not incomplete.final_confirmed
