"""Wave 7 M1 tests: ASR homophone/phonetic normalization, dynamic TTS ceiling,
stale captured_during_tts clearing, echo filtering, on_greet_signal, and VolcASR abort logging.
"""

from __future__ import annotations

import errno
import logging
import struct
import threading
import time
from typing import Any

from hotel_bot.config import ROOT, Settings
from hotel_bot.db import Database
from hotel_bot.dialogue.asr_corrector import AsrCorrector, resolve_phonetic_poi_alias
from hotel_bot.dialogue.engine import DialogueEngine
from hotel_bot.dialogue.fast_channel import FastChannel
from hotel_bot.dialogue.linksoul_adapter import LinkSoulAdapter
from hotel_bot.dialogue.slow_channel import SlowChannel
from hotel_bot.dialogue.volc_asr import VolcRealtimeAsr, VolcRealtimeAsrConfig
from hotel_bot.robot.backend import MockRobotBackend
from hotel_bot.robot.head_screen import HeadScreenPriority
from hotel_bot.robot.service import RobotService
from hotel_bot.state import AppState
from hotel_bot.workflows import WorkflowManager


class _FakeResponse:
    def __init__(self) -> None:
        self.asr_finals: list[str] = []
        self.interrupted = 0
        self.deltas: list[str] = []
        self.done = 0
        self.greet_tts: list[str] = []
        self.greet_done = 0

    def on_asr_final(self, event_id: str, text: str) -> bool:
        self.asr_finals.append(text)
        return True

    def on_interrupt(self, event_id: str, kind: str, extra: Any) -> None:
        self.interrupted += 1

    def on_llm_item_delta(self, event_id: str, item_id: str, chunk: str) -> None:
        self.deltas.append(chunk)

    def on_llm_item_done(self, event_id: str, item_id: str) -> None:
        pass

    def on_llm_done(self, event_id: str) -> None:
        self.done += 1

    def on_greet_tts_delta(self, event_id: str, delta: str) -> None:
        self.greet_tts.append(delta)

    def on_greet_tts_done(self, event_id: str) -> None:
        self.greet_done += 1


def _build_env(*, clock=None, llm_caller=None):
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
    return settings, engine, robot, backend, state, db


def test_asr_corrector_expanded_homophones_phonetics_and_stutter_dedup() -> None:
    corrector = AsrCorrector.from_file(ROOT / "config" / "asr_corrections.json")

    # Live failure & all verified 迎宾点 homophones + stutter
    for variant in (
        "要去殷冰点。",
        "带我去迎宾殿",
        "迎宾店",
        "迎宾垫",
        "银冰点",
        "阴冰点",
        "英冰点",
        "迎冰点",
        "迎滨点",
        "盈宾点",
        "迎宾电",
        "印宾点",
        "迎迎宾点",
        "因缤点",  # unseen phonetic match
    ):
        norm = corrector.normalize(variant)
        assert "迎宾点" in norm, f"failed to normalize {variant!r} -> {norm!r}"

    # Other 1F POIs & Jiaxing landmarks (dictionary + phonetic + stutter)
    cases = [
        ("带我去前抬", "带我去前台"),
        ("前前台在哪里", "前台在哪里"),
        ("自助入驻机怎么用", "自助入住机怎么用"),
        ("洗首间在哪", "洗手间在哪"),
        ("洗洗手间在哪", "洗手间在哪"),
        ("电体口在哪", "电梯口在哪"),
        ("行礼寄存处在哪", "行李寄存处在哪"),
        ("星礼记存处在哪", "行李寄存处在哪"),
        ("家咖啡西餐厅", "嘉咖啡西餐厅"),
        ("四级国际艳会厅", "四季国际宴会厅"),
        ("难胡景区怎么去", "南湖景区怎么去"),
        ("越河历史街区好玩吗", "月河历史街区好玩吗"),
        ("紫城遗址公园", "子城遗址公园"),
        ("圣母现林堂在哪", "圣母显灵堂在哪"),
        ("平山公园远吗", "瓶山公园远吗"),
        ("文声修道院", "文生修道院"),
        ("香家档好玩吗", "湘家荡好玩吗"),
        ("眉花洲", "梅花洲"),
        ("西糖古镇", "西塘古镇"),
        ("吴镇景区", "乌镇景区"),
        ("迎宾点点", "迎宾点"),
    ]
    for raw, expected in cases:
        assert corrector.normalize(raw) == expected, f"failed: {raw!r}"

    # Ordinary words & info-only terms MUST NOT be corrupted
    for safe in ("谢谢你", "挥挥手", "慢慢走", "看看风景", "大堂吧在哪", "打趟吧", "这句话的潜台词是什么", "忠餐厅在哪"):
        assert corrector.normalize(safe) == safe, f"corrupted safe text: {safe!r}"


def test_resolve_phonetic_poi_alias_checks_info_only_first() -> None:
    fast = FastChannel.from_files(ROOT / "config" / "fast_intents.yaml", ROOT / "config" / "pois.json")
    aliases = fast._guide_aliases
    info_only = fast._info_only_aliases

    # Info-only literal & phonetic queries MUST return empty set (never bypass info_only guardrail)
    for blocked in (
        "带我去中餐厅",
        "带我去忠餐厅",
        "带我去云禾",
        "带我去云河",
        "带我去南湖厅",
        "带我去南湖听",
        "带我去打趟吧",
        "带我去二楼会义室",
    ):
        assert resolve_phonetic_poi_alias(blocked, aliases, info_only_aliases=info_only) == set(), (
            f"info_only bypass for {blocked!r}"
        )

    # Valid 1F phonetic POI queries resolve accurately
    assert resolve_phonetic_poi_alias("带我去殷冰点", aliases, info_only_aliases=info_only) == {"welcome_origin"}
    assert resolve_phonetic_poi_alias("带我去音兵点", aliases, info_only_aliases=info_only) == {"welcome_origin"}
    assert resolve_phonetic_poi_alias("带我去洗首间", aliases, info_only_aliases=info_only) == {"restroom"}
    assert resolve_phonetic_poi_alias("带我去前太", aliases, info_only_aliases=info_only) == {"front_desk"}
    assert resolve_phonetic_poi_alias("带我去星礼记存处", aliases, info_only_aliases=info_only) == {"luggage"}
    assert resolve_phonetic_poi_alias("带我去西餐厅", aliases, info_only_aliases=info_only) == {"restaurant"}


def test_dynamic_tts_playing_timeout_and_failed_state_cleanup() -> None:
    now_t = [100.0]
    settings, engine, robot, _, _, db = _build_env(clock=lambda: now_t[0])
    try:
        adapter = LinkSoulAdapter(settings, engine, clock=lambda: now_t[0])

        # 1. With _last_reply_chars == 0, base_max (tts_playing_max_sec) applies cleanly
        adapter.handle_state("a1", "e0", "tts_status", '{"state": "playing"}')
        now_t[0] += 7.0
        assert adapter._is_tts_actively_playing() is True
        now_t[0] += 1.5
        assert adapter._is_tts_actively_playing() is False

        # 2. Long reply (96 chars) gets dynamic cap > 8.0s (~23.62s) so it doesn't time out prematurely
        with adapter._state_lock:
            adapter._last_reply_chars = 96
        adapter.handle_state("a1", "e1", "tts_status", '{"state": "playing"}')
        now_t[0] += 18.0
        assert adapter._is_tts_actively_playing() is True
        now_t[0] += 6.5
        assert adapter._is_tts_actively_playing() is False

        # 3. tts_status == "failed" clears _linksoul_busy_until, records _tts_ended_at, uses 0.15s tail
        with adapter._state_lock:
            adapter._last_reply_chars = 20
        adapter.handle_state("a1", "e2", "tts_status", '{"state": "playing"}')
        assert adapter.is_voice_busy() is True
        adapter.handle_state("a1", "e3", "tts_status", '{"state": "failed"}')
        assert adapter.is_voice_busy() is False
        assert adapter._tts_ended_at == now_t[0]
        assert adapter.is_speaking_or_echo_guard() is True
        now_t[0] += 0.20
        assert adapter.is_speaking_or_echo_guard() is False
    finally:
        robot.shutdown()
        db.close()


def test_audio_callback_stale_captured_retrigger_and_echo_filter() -> None:
    now_t = [100.0]

    def fake_llm(messages: list[dict[str, Any]], tools: list[dict[str, Any]]):
        return "嘉兴南湖景区距酒店约6.5公里，适合散步游玩。", [], 128

    settings, engine, robot, backend, _, db = _build_env(clock=lambda: now_t[0], llm_caller=fake_llm)
    try:
        adapter = LinkSoulAdapter(settings, engine, clock=lambda: now_t[0])

        class _FakeSession:
            final_confirmed = True

            def __init__(self, script_text: str) -> None:
                self.script_text = script_text
                self.total_bytes = 0
                self.aborted = False
                self.started = False
                self.chunks: list[bytes] = []

            def start(self) -> None:
                self.started = True

            def append(self, buf: bytes) -> None:
                if buf:
                    self.chunks.append(buf)
                    self.total_bytes += len(buf)

            def finish(self, final_chunk: bytes | None = None):
                if final_chunk:
                    self.append(final_chunk)
                return self.script_text, 120.0, self.total_bytes

            def abort(self) -> None:
                self.aborted = True

        planned_sessions: list[_FakeSession] = []

        class _FakeAsr:
            def create_session(self, sample_rate: int = 16000) -> _FakeSession:
                assert planned_sessions, "no fake session queued"
                return planned_sessions.pop(0)

        cb = adapter._build_audio_callback(None, _FakeAsr())

        # Case A: flag=0 fires during 1.0s post-TTS tail (0.3s after finished), flag=2 commits 1.5s later
        adapter.handle_state("a1", "s1", "tts_status", '{"state": "playing"}')
        adapter.handle_state("a1", "s2", "tts_status", '{"state": "finished"}')
        now_t[0] += 0.30
        sess_a = _FakeSession("推荐几个附近的旅游景点。")
        planned_sessions.append(sess_a)
        resp_a = _FakeResponse()
        cb.on_request("a1", "ev_a", 0, b"\x01\x00" * 160, None, resp_a)
        now_t[0] += 1.50
        cb.on_request("a1", "ev_a", 2, b"\x01\x00" * 160, None, resp_a)
        assert resp_a.asr_finals == ["推荐几个附近的旅游景点。"]
        assert resp_a.done == 1

        # Clear tail before Case B
        now_t[0] += 10.0

        # Case B: flag=0 fires WHILE TTS is actively playing, TTS finishes, flag=2 commits >=0.35s later
        # with "带我去迎宾殿。" -> stale captured MUST be cleared and robot navigates to welcome_origin!
        adapter._last_reply_text = "非常感谢您的反馈，祝您入住愉快。"
        adapter.handle_state("a1", "s3", "tts_status", '{"state": "playing"}')
        sess_b = _FakeSession("带我去迎宾殿。")
        planned_sessions.append(sess_b)
        resp_b = _FakeResponse()
        cb.on_request("a1", "ev_b", 0, b"\x01\x00" * 160, None, resp_b)
        adapter.handle_state("a1", "s4", "tts_status", '{"state": "finished"}')
        now_t[0] += 1.50
        cb.on_request("a1", "ev_b", 2, b"\x01\x00" * 160, None, resp_b)
        assert resp_b.asr_finals == ["带我去迎宾点。"]
        assert any(c["cmd"] == "navigate" and c["poi_id"] == "welcome_origin" for c in backend.commands)
        robot.cancel_nav(return_origin=False)
        backend.commands.clear()
        now_t[0] += 10.0

        # Case C: Genuine echo of _last_reply_text captured during playing IS still dropped at flag=2
        with adapter._state_lock:
            adapter._last_reply_text = "您说的殷冰点我这边没有查到对应点位请问您想去一楼大堂哪里"
        adapter.handle_state("a1", "s5", "tts_status", '{"state": "playing"}')
        sess_c = _FakeSession("我这边没有查到对应点位")
        planned_sessions.append(sess_c)
        resp_c = _FakeResponse()
        cb.on_request("a1", "ev_c", 0, b"\x01\x00" * 160, None, resp_c)
        adapter.handle_state("a1", "s6", "tts_status", '{"state": "finished"}')
        now_t[0] += 1.20
        cb.on_request("a1", "ev_c", 2, b"\x01\x00" * 160, None, resp_c)
        assert resp_c.done == 0

        # Case D: Command exemption — even if prior reply mentioned "前台", "带我去前台" is NEVER echo!
        with adapter._state_lock:
            adapter._last_reply_text = "前台就在一楼大堂，需要我带您过去吗？"
        adapter.handle_state("a1", "s7", "tts_status", '{"state": "playing"}')
        sess_d = _FakeSession("带我去前台")
        planned_sessions.append(sess_d)
        resp_d = _FakeResponse()
        cb.on_request("a1", "ev_d", 0, b"\x01\x00" * 160, None, resp_d)
        adapter.handle_state("a1", "s8", "tts_status", '{"state": "finished"}')
        now_t[0] += 1.20
        cb.on_request("a1", "ev_d", 2, b"\x01\x00" * 160, None, resp_d)
        assert resp_d.done == 1
        assert any(c["cmd"] == "navigate" and c["poi_id"] == "front_desk" for c in backend.commands)
        robot.cancel_nav(return_origin=False)
        backend.commands.clear()
        now_t[0] += 10.0

        # Case E: Commit within <0.35s of TTS ending when captured during playing still drops as echo
        adapter.handle_state("a1", "s9", "tts_status", '{"state": "playing"}')
        sess_e = _FakeSession("推荐几个附近的旅游景点。")
        planned_sessions.append(sess_e)
        resp_e = _FakeResponse()
        cb.on_request("a1", "ev_e", 0, b"\x01\x00" * 160, None, resp_e)
        adapter.handle_state("a1", "s10", "tts_status", '{"state": "finished"}')
        now_t[0] += 0.10
        cb.on_request("a1", "ev_e", 2, b"\x01\x00" * 160, None, resp_e)
        assert resp_e.done == 0
        now_t[0] += 10.0

        # Case F: Re-triggered flag=0 with init_bytes=0 preserves buffered audio and refreshes captured
        adapter.handle_state("a1", "s11", "tts_status", '{"state": "playing"}')
        sess_f = _FakeSession("带我去洗手间")
        planned_sessions.append(sess_f)
        cb.on_request("a1", "ev_f", 0, b"\x02\x00" * 100, None, _FakeResponse())
        cb.on_request("a1", "ev_f", 1, b"\x02\x00" * 100, None, _FakeResponse())
        assert sess_f.total_bytes == 400
        # TTS stops, then flag=0 re-triggers with init_bytes=0 -> keeps sess_f, refreshes captured=False!
        adapter.handle_state("a1", "s12", "tts_status", '{"state": "finished"}')
        now_t[0] += 1.20
        cb.on_request("a1", "ev_f", 0, b"", None, _FakeResponse())
        assert sess_f.aborted is False
        assert adapter._active_asr_sessions[("a1", "ev_f")][2] is False
        resp_f = _FakeResponse()
        cb.on_request("a1", "ev_f", 2, b"\x02\x00" * 100, None, resp_f)
        assert sess_f.total_bytes == 600
        assert resp_f.done == 1
        assert any(c["cmd"] == "navigate" and c["poi_id"] == "restroom" for c in backend.commands)
        robot.cancel_nav(return_origin=False)

        # Case G: Direct process_text_event(..., captured_during_tts=True) continues returning ignored_echo
        now_t[0] += 10.0
        assert adapter.process_text_event("a1", "ev_g", "早餐几点", _FakeResponse(), captured_during_tts=True) == "ignored_echo"
    finally:
        robot.shutdown()
        db.close()


def test_on_greet_signal_guards_head_screen_and_no_motion_no_blackout() -> None:
    from linksoul_agentsdk.passive import Asr2LlmCallback, Audio2LlmCallback

    now_t = [500.0]
    settings, engine, robot, backend, state, db = _build_env(clock=lambda: now_t[0])
    wf = WorkflowManager(db, robot, state, mock_max_step_sec=0.5)
    try:
        adapter = LinkSoulAdapter(settings, engine, clock=lambda: now_t[0], greet_cooldown_sec=25.0)
        audio_cb = adapter._build_audio_callback(None, None, base_cls=Audio2LlmCallback)
        asr_cb = adapter._build_asr_callback(None, base_cls=Asr2LlmCallback)

        # 1. Idle greet signal shows hotel_expr_welcome on head screen, NO wave_hands, NO play_tts, NO echo blackout
        resp1 = _FakeResponse()
        audio_cb.on_greet_signal("a1", "g1", None, resp1)
        assert robot.last_head_screen == "hotel_expr_welcome"
        assert not any(c["cmd"] in ("play_action", "play_mcap", "play_tts") for c in backend.commands)
        assert adapter.is_speaking_or_echo_guard() is False
        # Immediate voice query 0.15s after greet signal MUST succeed!
        now_t[0] += 0.15
        assert adapter.process_text_event("a1", "v1", "早餐几点", _FakeResponse()) == "replied"
        now_t[0] += 10.0

        # 2. Cooldown (25s) blocks second greet inside window, then allows after 25s
        assert adapter.handle_greet_signal("a1", "g2", _FakeResponse()) == "ignored_cooldown"
        now_t[0] += 20.0
        asr_cb.on_greet_signal("a1", "g3", None, _FakeResponse())
        # Still inside 25s from g1 (0.15 + 10 + 20 = 30.15s >= 25s -> actually allowed!)
        assert robot.last_head_screen == "hotel_expr_welcome"
        assert adapter.handle_greet_signal("a1", "g4", _FakeResponse()) == "ignored_cooldown"

        # 3. Guards: proactive_muted, speaking/echo, voice_busy, robot_moving, active tasks (do NOT consume cooldown)
        now_t[0] += 30.0
        state.proactive_muted = True
        assert adapter.handle_greet_signal("a1", "gm") == "ignored_muted"
        state.proactive_muted = False

        adapter.handle_state("a1", "gs", "tts_status", '{"state": "playing"}')
        assert adapter.handle_greet_signal("a1", "gsp") == "ignored_speaking"
        adapter.handle_state("a1", "gf", "tts_status", '{"state": "finished"}')
        now_t[0] += 2.0

        moving = [True]
        adapter.set_moving_checker(lambda: moving[0])
        assert adapter.handle_greet_signal("a1", "gmv") == "ignored_moving"
        moving[0] = False

        # Active checkin task blocks greet
        chk = wf.start_checkin("张先生", "zh")
        assert chk["ok"] is True
        assert adapter.handle_greet_signal("a1", "gchk") == "ignored_active_task"
        wf.cancel_checkin(chk["session"]["session_id"])

        # Since none of the blocked signals consumed cooldown, next idle greet succeeds immediately!
        assert adapter.handle_greet_signal("a1", "g_ok") == "greeted"
    finally:
        wf.shutdown()
        robot.shutdown()
        db.close()


def test_volc_asr_abort_downgrades_transport_errors_to_debug(caplog) -> None:
    import websocket

    class _AbortingWs:
        def __init__(self, exc_to_raise: Exception) -> None:
            self.exc_to_raise = exc_to_raise
            self.closed = threading.Event()

        def settimeout(self, _t: float) -> None:
            return None

        def send_binary(self, _data: bytes) -> None:
            if self.closed.is_set():
                raise self.exc_to_raise
            raise self.exc_to_raise

        def has_pending_recv(self) -> bool:
            return False

        def recv(self) -> bytes:
            raise self.exc_to_raise

        def close(self, timeout: float = 0) -> None:
            self.closed.set()

    pcm = struct.pack("<h", 2000) * 3200  # > 0.15s non-silent audio

    for exc in (
        BrokenPipeError("broken pipe"),
        OSError(errno.EBADF, "Bad file descriptor"),
        websocket.WebSocketConnectionClosedException("socket is already closed"),
    ):
        caplog.clear()
        with caplog.at_level(logging.DEBUG, logger="hotel_bot.dialogue.volc_asr"):
            ws = _AbortingWs(exc)
            asr = VolcRealtimeAsr(
                VolcRealtimeAsrConfig(api_key="test-key-secret-9999", timeout_seconds=1.0),
                ws_factory=lambda _u, *, header, timeout: ws,
            )
            sess = asr.create_session(sample_rate=16000)
            # Pre-arm abort before sender completes its send/recv so transport error occurs with _abort_event set
            sess.abort()
            sess._run_sender()

        warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
        assert warnings == [], f"unexpected warnings on aborted session ({type(exc).__name__}): {[r.message for r in warnings]}"
        debugs = [r for r in caplog.records if r.levelno == logging.DEBUG and "aborted" in r.message]
        assert debugs, f"expected debug abort log for {type(exc).__name__}"

    # Verify non-aborted transport failure STILL logs WARNING (no swallowed real errors)
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="hotel_bot.dialogue.volc_asr"):
        ws_real = _AbortingWs(BrokenPipeError("unexpected drop"))
        asr_real = VolcRealtimeAsr(
            VolcRealtimeAsrConfig(api_key="test-key-secret-9999", timeout_seconds=1.0),
            ws_factory=lambda _u, *, header, timeout: ws_real,
        )
        sess_real = asr_real.create_session(sample_rate=16000)
        sess_real.append(pcm)
        sess_real.finish()
    assert any(r.levelno == logging.WARNING and "volc_asr_transport_failed" in r.message for r in caplog.records)
