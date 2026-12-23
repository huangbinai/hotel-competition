"""Offline unit tests for Volcengine SAUC v3 (bigmodel_nostream) binary protocol and audio2llm."""

from __future__ import annotations

import gzip
import io
import json
import math
import os
import queue
import struct
from types import SimpleNamespace
from unittest.mock import Mock, patch
import wave

import pytest

from deploy.scripts import deploy_preflight as pf
from deploy.scripts.dialogue_rehearsal import SDK, _engine_module


def _tone_pcm16(duration_s: float = 0.4, sr: int = 16000, amp: int = 6000) -> bytes:
    n = int(sr * duration_s)
    samples = [int(amp * math.sin(2.0 * math.pi * 440.0 * i / sr)) for i in range(n)]
    return struct.pack(f"<{n}h", *samples)


def _wrap_wav(pcm: bytes, sr: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm)
    return buf.getvalue()


def _encode_server_full_resp(seq: int, payload: dict, *, is_last: bool = False) -> bytes:
    flags = 0b0011 if is_last else 0b0001
    header = bytes((0x11, (0b1001 << 4) | flags, (0b0001 << 4) | 0b0001, 0x00))
    body = gzip.compress(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    return header + struct.pack(">i", seq) + struct.pack(">I", len(body)) + body


def _encode_server_error_resp(code: int, message: str) -> bytes:
    header = bytes((0x11, (0b1111 << 4) | 0b0000, (0b0001 << 4) | 0b0001, 0x00))
    body = gzip.compress(json.dumps({"message": message}, ensure_ascii=False).encode("utf-8"))
    return header + struct.pack(">i", code) + struct.pack(">I", len(body)) + body


def _decode_client_frame(raw: bytes) -> tuple[bytes, int, bytes]:
    header = raw[:4]
    seq = struct.unpack(">i", raw[4:8])[0]
    size = struct.unpack(">I", raw[8:12])[0]
    compressed = raw[12 : 12 + size]
    assert len(compressed) == size
    return header, seq, gzip.decompress(compressed)


class _FakeVolcWs:
    """In-memory fake WebSocket simulating Volcengine SAUC v3 binary frames."""

    def __init__(self, transcript: str, *, error_code: int = 0) -> None:
        self.sent_frames: list[tuple[bytes, int, bytes]] = []
        self.closed = False
        self.timeout: float | None = None
        self.header: list[str] = []
        self.url: str = ""
        self._incoming: queue.Queue[bytes] = queue.Queue()
        self._transcript = transcript
        self._error_code = error_code

    def settimeout(self, timeout: float) -> None:
        self.timeout = timeout

    def send(self, _raw) -> None:
        raise AssertionError("SAUC v3 requires binary frames via send_binary(), not text send()")

    def send_binary(self, raw: bytes) -> None:
        header, seq, payload = _decode_client_frame(raw)
        self.sent_frames.append((header, seq, payload))
        msg_type = header[1] >> 4
        flags = header[1] & 0x0F
        if msg_type == 0b0001:  # CLIENT_FULL_REQUEST
            if self._error_code:
                self._incoming.put(_encode_server_error_resp(self._error_code, "auth_failed"))
            else:
                self._incoming.put(_encode_server_full_resp(seq, {"result": {"text": ""}}, is_last=False))
        elif msg_type == 0b0010 and (flags & 0x02):  # last audio packet
            self._incoming.put(
                _encode_server_full_resp(
                    seq,
                    {"result": {"text": self._transcript}},
                    is_last=True,
                )
            )

    def recv(self) -> bytes:
        try:
            return self._incoming.get(timeout=self.timeout or 0.05)
        except queue.Empty as exc:
            raise TimeoutError("no frame") from exc

    def close(self) -> None:
        self.closed = True


@pytest.mark.parametrize(
    "transcript",
    [
        "前台在哪里？",
        "Where is the gym and laundry room?",
        "フロントはどこですか？",
        "프런트는 어디에 있나요?",
    ],
)
def test_volc_sauc_binary_protocol_and_four_languages(monkeypatch, transcript):
    monkeypatch.syspath_prepend(str(SDK))
    import volc_asr

    created: list[_FakeVolcWs] = []

    def factory(url, *, header, timeout):
        ws = _FakeVolcWs(transcript)
        ws.url = url
        ws.header = list(header)
        created.append(ws)
        return ws

    cfg = volc_asr.VolcRealtimeAsrConfig(
        api_key="test-secret-key",
        enable_auto_lang=True,
        keywords=volc_asr.load_default_keywords(),
    )
    asr = volc_asr.VolcRealtimeAsr(cfg, ws_factory=factory)
    sess = asr.create_session(sample_rate=16000)

    raw_pcm = _tone_pcm16(0.4, 16000)
    wav_first = _wrap_wav(raw_pcm[:3200], 16000)
    sess.start()
    sess.append(wav_first)
    sess.append(raw_pcm[3200:9600])
    text, asr_ms, total_bytes = sess.finish(final_chunk=raw_pcm[9600:])

    assert text == transcript
    assert asr_ms >= 0.0
    assert total_bytes == len(raw_pcm)
    assert len(created) == 1
    ws = created[0]
    assert ws.url == "wss://openspeech.bytedance.com/api/v3/sauc/bigmodel_nostream"
    assert "X-Api-Key: test-secret-key" in ws.header
    assert "X-Api-Resource-Id: volc.seedasr.sauc.duration" in ws.header
    assert any(h.startswith("X-Api-Request-Id: ") and len(h) > 20 for h in ws.header)
    assert ws.closed

    # Verify full client request frame
    first_header, first_seq, first_body = ws.sent_frames[0]
    assert first_header == bytes((0x11, 0x11, 0x11, 0x00))
    assert first_seq == 1
    req_json = json.loads(first_body.decode("utf-8"))
    assert req_json["audio"]["format"] == "pcm"
    assert req_json["audio"]["rate"] == 16000
    assert "language" not in req_json["audio"]
    assert req_json["request"]["model_name"] == "bigmodel"
    assert req_json["request"]["enable_auto_lang"] is True
    assert "corpus" not in req_json["request"]

    # Verify audio frames sequence and concatenation
    audio_frames = ws.sent_frames[1:]
    assert len(audio_frames) >= 2
    expected_seq = 2
    for hdr, seq, _ in audio_frames[:-1]:
        assert hdr == bytes((0x11, 0x21, 0x11, 0x00))
        assert seq == expected_seq
        expected_seq += 1
    last_hdr, last_seq, _ = audio_frames[-1]
    assert last_hdr == bytes((0x11, 0x23, 0x11, 0x00))
    assert last_seq == -expected_seq

    decoded_audio = b"".join(payload for _, _, payload in audio_frames)
    assert decoded_audio == raw_pcm


def test_empty_final_chunk_sends_negative_seq_and_returns_transcript(monkeypatch):
    monkeypatch.syspath_prepend(str(SDK))
    import volc_asr

    created: list[_FakeVolcWs] = []

    def factory(url, *, header, timeout):
        ws = _FakeVolcWs("朝食は何時からですか？")
        created.append(ws)
        return ws

    cfg = volc_asr.VolcRealtimeAsrConfig(api_key="k", enable_auto_lang=True)
    sess = volc_asr.VolcRealtimeAsrSession(cfg, sample_rate=16000, ws_factory=factory)
    raw_pcm = _tone_pcm16(0.3, 16000)
    sess.start()
    sess.append(raw_pcm)
    text, asr_ms, total_bytes = sess.finish(final_chunk=None)

    assert text == "朝食は何時からですか？"
    assert asr_ms >= 0.0
    assert total_bytes == len(raw_pcm)
    ws = created[0]
    last_hdr, last_seq, last_payload = ws.sent_frames[-1]
    assert last_hdr == bytes((0x11, 0x23, 0x11, 0x00))
    assert last_seq < 0
    assert last_payload == b""


def test_auto_lang_mutex_with_hotwords_corpus(monkeypatch):
    monkeypatch.syspath_prepend(str(SDK))
    import volc_asr

    keywords = ("由拳包厢", "菱舟会客厅")
    cfg_auto = volc_asr.VolcRealtimeAsrConfig(api_key="k", enable_auto_lang=True, keywords=keywords)
    sess_auto = volc_asr.VolcRealtimeAsrSession(cfg_auto, sample_rate=16000)
    payload_auto = sess_auto._build_full_client_payload()
    assert payload_auto["request"]["enable_auto_lang"] is True
    assert "corpus" not in payload_auto["request"]

    cfg_zh = volc_asr.VolcRealtimeAsrConfig(
        api_key="k",
        enable_auto_lang=False,
        language="zh-CN",
        keywords=keywords,
    )
    sess_zh = volc_asr.VolcRealtimeAsrSession(cfg_zh, sample_rate=16000)
    payload_zh = sess_zh._build_full_client_payload()
    assert payload_zh["audio"]["language"] == "zh-CN"
    assert "enable_auto_lang" not in payload_zh["request"]
    ctx = json.loads(payload_zh["request"]["corpus"]["context"])
    assert ctx == {"hotwords": [{"word": "由拳包厢"}, {"word": "菱舟会客厅"}]}

    # Empty language + enable_auto_lang=False still allows hotwords.
    cfg_no_auto = volc_asr.VolcRealtimeAsrConfig(api_key="k", enable_auto_lang=False, keywords=keywords)
    payload_no_auto = volc_asr.VolcRealtimeAsrSession(cfg_no_auto)._build_full_client_payload()
    assert "language" not in payload_no_auto["audio"]
    assert "enable_auto_lang" not in payload_no_auto["request"]
    assert "corpus" in payload_no_auto["request"]


def test_short_or_silent_audio_skips_ws(monkeypatch):
    monkeypatch.syspath_prepend(str(SDK))
    import volc_asr

    created: list[_FakeVolcWs] = []

    def factory(url, *, header, timeout):
        ws = _FakeVolcWs("should not happen")
        created.append(ws)
        return ws

    cfg = volc_asr.VolcRealtimeAsrConfig(api_key="k")
    sess = volc_asr.VolcRealtimeAsrSession(cfg, sample_rate=16000, ws_factory=factory)
    text, asr_ms, total_bytes = sess.finish(final_chunk=_tone_pcm16(0.05))
    assert (text, asr_ms) == ("", 0.0)
    assert total_bytes > 0
    assert not created

    silent = b"\x00\x00" * 6400
    sess2 = volc_asr.VolcRealtimeAsrSession(cfg, sample_rate=16000, ws_factory=factory)
    text2, _, _ = sess2.finish(final_chunk=silent)
    assert text2 == ""
    assert not created


def test_server_error_response_degrades_gracefully(monkeypatch):
    monkeypatch.syspath_prepend(str(SDK))
    import volc_asr

    def factory(url, *, header, timeout):
        return _FakeVolcWs("", error_code=45000010)

    cfg = volc_asr.VolcRealtimeAsrConfig(api_key="bad-key")
    sess = volc_asr.VolcRealtimeAsrSession(cfg, sample_rate=16000, ws_factory=factory)
    text, asr_ms, total_bytes = sess.finish(final_chunk=_tone_pcm16(0.3))
    assert text == ""
    assert asr_ms >= 0.0
    assert total_bytes > 0


def test_audio2llm_callback_routes_to_cag_pipeline(monkeypatch):
    monkeypatch.chdir(SDK)
    with _engine_module() as entry:
        import volc_asr

        engine = object.__new__(entry.HotelDialogueEngine)
        engine.tts_state = None
        engine.tts_state_updated_at = None
        engine._last_reply_chars = 0
        engine.asr_corrector = entry.AsrCorrector.from_file()
        engine.control_state = SimpleNamespace(proactive_muted=False, guide_mute_state=None)
        engine.metrics = Mock()
        engine.metrics.begin_guide.return_value = SimpleNamespace(reply="", direct_allowed=False)
        engine.conversation = Mock()
        engine.conversation.get_history.return_value = []
        engine.scope_router = Mock()
        engine.scope_router.classify.return_value = SimpleNamespace(route="business")
        engine.llm_waiting_replies = {}
        engine.llm_timeout_replies = {"business": "请稍后再试。"}
        engine.route_dispatcher = Mock()

        def dispatch(route, ctx):
            assert route == "business"
            ctx.response.on_vlm_item_delta(ctx.event_id, ctx.item_id, "すぐに120番へ連絡してください。")
            ctx.response.on_vlm_item_done(ctx.event_id, ctx.item_id)
            ctx.response.on_vlm_done(ctx.event_id)
            return "すぐに120番へ連絡してください。"

        engine.route_dispatcher.dispatch.side_effect = dispatch
        engine.ota_manager = Mock()
        engine.ota_manager.evaluate_and_trigger.return_value = (None, False)

        def factory(url, *, header, timeout):
            return _FakeVolcWs("アレルギーで息ができません")

        asr = volc_asr.VolcRealtimeAsr(
            volc_asr.VolcRealtimeAsrConfig(api_key="k"),
            ws_factory=factory,
        )
        cb = entry.HotelAudio2LlmCallback(Mock(), engine, asr)
        pcm = _tone_pcm16(0.4)
        sink = Mock()
        param = SimpleNamespace(get_ext_param=lambda: {"sampleRate": 16000})

        cb.on_request("guest", "ev-ja-emerg", 0, pcm[:3200], param, sink)
        cb.on_request("guest", "ev-ja-emerg", 1, pcm[3200:9600], param, sink)
        cb.on_request("guest", "ev-ja-emerg", 2, pcm[9600:], param, sink)

        sink.on_asr_final.assert_called_once_with("ev-ja-emerg", "アレルギーで息ができません")
        sink.on_interrupt.assert_called_once_with("ev-ja-emerg", "chat", None)
        sink.on_llm_done.assert_called_once_with("ev-ja-emerg")
        emitted = "".join(c.args[2] for c in sink.on_llm_item_delta.call_args_list)
        assert "120番" in emitted
        engine.scope_router.classify.assert_called_once()
        engine.route_dispatcher.dispatch.assert_called_once()


def test_validate_competition_config_and_main_registration(monkeypatch):
    data = pf.env(SDK / ".env.example")
    data.update({
        "AGIBOT_APP_ID": "a", "AGIBOT_APP_KEY": "k", "AGIBOT_APP_SECRET": "s",
        "SCOPE_ROUTER_LLM_API_KEY": "k", "GENERAL_CHAT_LLM_API_KEY": "k", "BUSINESS_LLM_API_KEY": "k",
        "HOTEL_INPUT_MODE": "audio2llm",
    })
    monkeypatch.chdir(SDK)
    with patch.dict(os.environ, data, clear=True), _engine_module() as entry:
        with pytest.raises(ValueError, match="VOLC_ASR_API_KEY"):
            entry._validate_competition_config("AI_AGENT_4d183159")

        os.environ["VOLC_ASR_API_KEY"] = "test-volc-key"
        entry._validate_competition_config("AI_AGENT_4d183159")

        entry._load_dotenv_if_present = Mock()
        entry._install_dialogue_log_filters = Mock()
        entry.AgentSdk = Mock()
        entry.OtaScreenServer = Mock()
        entry.HotelAudio2LlmCallback = Mock()
        entry.time = SimpleNamespace(
            sleep=Mock(side_effect=KeyboardInterrupt),
            monotonic=entry.time.monotonic,
            perf_counter=entry.time.perf_counter,
        )
        entry.main()
        sdk = entry.AgentSdk.create.return_value
        assert [c[0] for c in sdk.method_calls] == [
            "register_auth", "register_audio2_llm", "initialize", "release",
        ]
        sdk.register_audio2_llm.assert_called_once_with(entry.HotelAudio2LlmCallback.return_value)
