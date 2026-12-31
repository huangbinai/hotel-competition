"""Use fake WebSockets and callback barriers to force ASR lifecycle races."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import sys
import threading
from types import SimpleNamespace

import pytest

from hotel_bot.config import Settings
from hotel_bot.dialogue.slow_channel import SlowChannel
from hotel_bot.dialogue.volc_asr import VolcRealtimeAsrConfig, VolcRealtimeAsrSession
from test_voice_nav_regressions import _build_env, _FakeAsr, _FakeVoiceResponse


PCM = b"\x00\x08" * 3200


def offline_slow_channel(create):
    channel = SlowChannel.from_settings(Settings(mock=True, voice_enabled=False), business_timeout_sec=0.1)
    channel._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    return channel


def test_stream_open_after_timeout_closes_without_reading_first_chunk():
    creating, release, closed = threading.Event(), threading.Event(), threading.Event()
    reads = []

    class LateStream:
        def __iter__(self):
            reads.append(True)
            return iter(())

        def close(self):
            closed.set()

    def create(**kwargs):
        creating.set()
        assert release.wait(3)
        return LateStream()

    channel = offline_slow_channel(create)
    try:
        with pytest.raises(TimeoutError, match="first_chunk"):
            channel._call_openai_stream([], [], lambda part: None)
        assert creating.is_set()
    finally:
        release.set()
    assert closed.wait(1) and not reads


@pytest.mark.parametrize("fail_callback", [False, True])
def test_stream_cancellation_closes_once_without_waiting_for_blocked_network_cleanup(fail_callback):
    closing, release, worker_done = threading.Event(), threading.Event(), threading.Event()
    close_calls = []

    class Stream:
        def __iter__(self):
            try:
                delta = SimpleNamespace(content="欢迎光临。", tool_calls=[])
                yield SimpleNamespace(choices=[SimpleNamespace(delta=delta)])
                assert closing.wait(3)
            finally:
                worker_done.set()

        def close(self):
            close_calls.append(True)
            closing.set()
            assert release.wait(3)

    def callback(part):
        if fail_callback:
            raise ValueError("consumer stopped")

    channel = offline_slow_channel(lambda **kw: Stream())
    with ThreadPoolExecutor() as pool:
        response = pool.submit(channel._call_openai_stream, [], [], callback)
        try:
            assert closing.wait(1), "abandoning a stream must close it even on a callback error"
            assert worker_done.wait(1)
            error = response.exception(timeout=1)
            assert isinstance(error, ValueError if fail_callback else TimeoutError)
        finally:
            closing.set()
            release.set()
    assert len(close_calls) == 1


@pytest.fixture
def voice(monkeypatch):
    _, _, robot, _, _, db, adapter = _build_env()
    commits = []
    monkeypatch.setattr(adapter, "handle_audio_commit", lambda *args, **kw: commits.append(args[2]))
    try:
        yield adapter, commits
    finally:
        adapter.stop()
        robot.shutdown()
        db.close()


@pytest.fixture
def offline_sdk(voice, monkeypatch):
    adapter, _ = voice
    adapter.mode = "asr2llm"
    adapter.settings = replace(adapter.settings, voice_enabled=True, agibot_app_id="local-test",
                               agibot_app_key="fake", agibot_app_secret="fake")

    class Sdk:
        instance = None
        initialized = 0
        released = 0
        fail = False

        @classmethod
        def get(cls, app_id):
            return cls.instance

        @classmethod
        def create(cls, **kwargs):
            if cls.instance is None:
                cls.instance = cls()
            return cls.instance

        def register_auth(self, callback):
            pass

        def register_asr2_llm(self, callback):
            self.callback = callback

        def initialize(self):
            Sdk.initialized += 1
            if Sdk.fail:
                raise RuntimeError("connect failed")

        def release(self):
            Sdk.released += 1
            Sdk.instance = None

    sdk = SimpleNamespace(AgentAuthCallback=object, AgentSdk=Sdk, IdGenerator=SimpleNamespace(generate_item_id=lambda: "item"))
    monkeypatch.setitem(sys.modules, "linksoul_agentsdk", sdk)
    monkeypatch.setitem(sys.modules, "linksoul_agentsdk.passive", SimpleNamespace(Asr2LlmCallback=object, Audio2LlmCallback=object))
    return adapter, Sdk


def test_concurrent_adapter_starts_register_once_and_never_take_over_a_shared_sdk(offline_sdk):
    adapter, sdk = offline_sdk
    with ThreadPoolExecutor() as pool:
        assert all(pool.map(lambda _: adapter.start(), range(6)))
    assert sdk.initialized == 1
    callback = sdk.instance.callback
    other = type(adapter)(adapter.settings, adapter.engine, mode=adapter.mode)
    try:
        assert not other.start()
        assert sdk.instance.callback is callback
    finally:
        other.stop()
    assert sdk.released == 0
    adapter.stop()
    assert sdk.released == 1


def test_failed_sdk_start_releases_partial_instance_before_retry(offline_sdk):
    adapter, sdk = offline_sdk
    sdk.fail = True
    assert not adapter.start()
    assert not adapter.active and sdk.instance is None and sdk.released == 1
    sdk.fail = False
    assert adapter.start()
    adapter.stop()
    assert sdk.released == 2


def test_retired_sdk_cannot_update_current_speech_state(offline_sdk):
    adapter, sdk = offline_sdk
    assert adapter.start()
    old = sdk.instance.callback
    adapter.stop()
    assert adapter.start()
    sdk.instance.callback.on_state("agent", "now", "tts_status", {"state": "playing"})
    old.on_state("agent", "old", "tts_status", {"state": "finished"})
    assert adapter.tts_state == "playing"


def test_stop_during_final_echo_check_invalidates_commit(voice, monkeypatch):
    adapter, commits = voice
    asr = _FakeAsr(["late"])
    callback = adapter._build_audio_callback(None, asr)
    callback.on_request("agent", "event", 0, PCM, None, _FakeVoiceResponse())

    def stop_during_check(*args):
        adapter.stop()
        return False

    monkeypatch.setattr(adapter, "_resolve_commit_captured", stop_during_check)
    callback.on_request("agent", "event", 2, PCM, None, _FakeVoiceResponse())
    assert not commits


def test_abort_while_connecting_never_writes_to_late_socket():
    connecting, allow = threading.Event(), threading.Event()
    sent = []

    class Socket:
        closed = False

        def send_binary(self, frame):
            sent.append(frame)

        def close(self, **kw):
            self.closed = True

    ws = Socket()

    def connect(*args, **kwargs):
        connecting.set()
        assert allow.wait(3)
        return ws

    session = VolcRealtimeAsrSession(VolcRealtimeAsrConfig(api_key="offline"), ws_factory=connect)
    with ThreadPoolExecutor() as pool:
        session.start()
        try:
            assert connecting.wait(1)
            abort = pool.submit(session.abort)
            assert session._abort_event.wait(1)
        finally:
            allow.set()
        abort.result(timeout=2)
    assert ws.closed and not sent


def test_finish_does_not_overtake_a_chunk_being_queued(monkeypatch):
    session = VolcRealtimeAsrSession(VolcRealtimeAsrConfig(api_key="offline"))
    entered, release = threading.Event(), threading.Event()
    monkeypatch.setattr(session, "_run_sender", lambda: None)
    put = session._queue.put

    def delay(item):
        if item[0] == "chunk":
            entered.set()
            assert release.wait(3)
        put(item)

    monkeypatch.setattr(session._queue, "put", delay)
    session._done_event.set()
    with ThreadPoolExecutor() as pool:
        first = pool.submit(session.append, PCM)
        try:
            assert entered.wait(1)
            last = pool.submit(session.finish, b"\x01\x00")
            # Allow the contender to run without making correctness depend on
            # a particular scheduler time slice.
            if not last.done():
                try:
                    last.result(timeout=0.1)
                except TimeoutError:
                    pass
        finally:
            release.set()
        first.result(timeout=1)
        assert last.result(timeout=1)[2] == len(PCM) + 2
    assert list(session._queue.queue) == [("chunk", PCM), ("final", b"\x01\x00")]


def test_duplicate_finish_and_append_after_abort_never_add_audio(monkeypatch):
    session = VolcRealtimeAsrSession(VolcRealtimeAsrConfig(api_key="offline"))
    monkeypatch.setattr(session, "_run_sender", lambda: None)
    session._done_event.set()
    session.finish(PCM)
    session.finish(PCM)
    session.abort()
    session.append(PCM)
    session.finish(PCM)
    assert session.total_bytes == len(PCM)
    assert list(session._queue.queue) == [("final", PCM)]


@pytest.mark.parametrize("fails", [True, False])
def test_old_final_cannot_abort_or_commit_over_a_replacement(voice, fails):
    adapter, commits = voice
    asr = _FakeAsr(["old", "new"])
    old, new = asr._sessions
    entered, release = threading.Event(), threading.Event()

    def finish(final_chunk):
        entered.set()
        assert release.wait(3)
        if fails:
            raise RuntimeError("stale socket")
        return "old", 2.0, len(PCM)

    old.finish = finish
    callback = adapter._build_audio_callback(None, asr)

    def audio(flag):
        callback.on_request("agent", "reused", flag, PCM, None, _FakeVoiceResponse())

    audio(0)
    with ThreadPoolExecutor() as pool:
        last = pool.submit(audio, 2)
        try:
            assert entered.wait(1)
            audio(0)
        finally:
            release.set()
        last.result(timeout=2)
    assert not new.aborted and not commits
    audio(2)
    assert commits == ["new"]


def test_stop_aborts_finalizing_session_and_ignores_late_callbacks(voice):
    adapter, commits = voice
    asr = _FakeAsr(["late", "after stop"])
    first, second = asr._sessions
    entered, release = threading.Event(), threading.Event()

    def finish(final_chunk):
        entered.set()
        assert release.wait(3)
        return "late", 2.0, len(PCM)

    first.finish = finish
    callback = adapter._build_audio_callback(None, asr)
    with ThreadPoolExecutor() as pool:
        last = pool.submit(callback.on_request, "agent", "evt", 2, PCM, None, _FakeVoiceResponse())
        try:
            assert entered.wait(1)
            adapter.stop()
        finally:
            release.set()
        last.result(timeout=2)
    callback.on_request("agent", "later", 0, PCM, None, _FakeVoiceResponse())
    assert first.aborted and not commits
    assert not second.started and not adapter._active_asr_sessions
