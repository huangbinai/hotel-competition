"""Real D model client and business handler with in-memory model and SDK callbacks."""

import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest

from deploy.scripts.dialogue_rehearsal import _engine_module


GUIDE = "带我去前台"
ACK = "我会尝试申请带您去前台，请等候确认。"


def chunk(content=None, reason=None, *, index=0, reply_id="reply", **extra):
    delta = SimpleNamespace(content=content, **extra)
    choice = SimpleNamespace(index=index, delta=delta, finish_reason=reason)
    return SimpleNamespace(id=reply_id, choices=[choice])


def completion(reason="stop", *, index=0, **extra):
    message = {"role": "assistant", "content": ACK, **extra}
    return SimpleNamespace(choices=[SimpleNamespace(index=index, message=message, finish_reason=reason)])


@pytest.fixture
def model(monkeypatch, tmp_path):
    api = ModuleType("openai")
    api.APITimeoutError = TimeoutError
    monkeypatch.setitem(sys.modules, "openai", api)
    with _engine_module() as entry:
        from handlers.business_handler import BusinessHandler
        from llm_client import LlmClient

        create = Mock()
        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        monkeypatch.setattr(LlmClient, "_get_client", lambda self: client)

        def make_client(stream):
            return LlmClient("", "test", "memory://test", "hotel", "", {"user_input_label": ""},
                             {"user_message": "{text}"}, stream_enabled=stream)

        def run(result, *, stream=True):
            create.return_value = result
            handler = BusinessHandler.__new__(BusinessHandler)
            handler.config = SimpleNamespace(timeout_reply_text="请稍后再试。")
            handler.knowledge_retriever = None
            handler.llm = make_client(stream)
            hub = Mock()
            engine = entry.HotelDialogueEngine.__new__(entry.HotelDialogueEngine)
            engine.metrics = entry.MetricsLogger(tmp_path / "turn.jsonl", hub_bridge=hub)
            engine.control_state = entry.DialogueControlState()
            engine.conversation = entry.ConversationManager()
            engine.asr_corrector = entry.AsrCorrector([])
            engine.ota_manager = Mock()
            engine.ota_manager.evaluate_and_trigger.return_value = (None, False)
            engine.tts_state = None
            engine.scope_router = Mock()
            engine.scope_router.classify.return_value = SimpleNamespace(route="business")
            engine.llm_waiting_replies = {}
            engine.llm_timeout_replies = {"business": handler.config.timeout_reply_text}
            engine.route_dispatcher = Mock()
            engine.route_dispatcher.dispatch.side_effect = lambda route, ctx: handler.handle(ctx)
            engine.handle_text_request(agent_id="guest", event_id="event", raw_text=GUIDE, param=None,
                                       response=entry.UnifiedResponseAdapter(Mock(), "llm"))
            create.assert_called_once()
            assert create.call_args.kwargs["stream"] is stream
            assert create.call_args.kwargs["messages"][0]["content"].endswith(ACK)
            hub.push_dialogue_metrics.assert_called_once()
            hub.push_nav_request.assert_called_once()
            return (hub.push_dialogue_metrics.call_args.args[0]["payload"]["resolved"],
                    hub.push_nav_request.call_args.args[0]["payload"]["dispatch_requested"])

        yield SimpleNamespace(run=run, client=make_client(False), create=create)


@pytest.mark.parametrize("reason", [None, "", "length", "content_filter", "tool_calls", "error", "STOP"])
@pytest.mark.parametrize("stream", [False, True])
def test_even_a_complete_guide_sentence_requires_normal_stop(model, stream, reason):
    reply = [chunk(ACK), chunk(reason=reason)] if stream else completion(reason)
    assert model.run(reply, stream=stream) == (False, False)


@pytest.mark.parametrize("stream", [False, True])
def test_explicit_normal_stop_with_text_allows_a_request(model, stream):
    reply = [chunk(ACK[:5]), chunk(ACK[5:], "stop")] if stream else completion()
    assert model.run(reply, stream=stream) == (True, True)


def test_terminal_chunk_can_be_followed_by_usage_statistics(model):
    usage = SimpleNamespace(choices=[], usage=SimpleNamespace(total_tokens=70))
    assert model.run([chunk(role="assistant"), chunk(ACK), chunk(reason="stop"), usage]) == (True, True)


@pytest.mark.parametrize("reply", [
    [chunk(ACK)],
    [chunk(ACK), SimpleNamespace(choices=[], usage={})],
    [chunk(ACK, "stop"), chunk("不能带路。")],
    [chunk(ACK, "stop"), chunk(reason="stop")],
    [chunk(ACK, "stop"), SimpleNamespace(choices=[], usage={}, error="failed")],
    [chunk(ACK), SimpleNamespace(choices=[SimpleNamespace(delta={}, finish_reason="stop")])],
    [chunk(ACK), SimpleNamespace(choices=[SimpleNamespace(index=0, delta=7, finish_reason="stop")])],
    [chunk(ACK), SimpleNamespace(choices=[SimpleNamespace(index=0, delta={"refusal": "拒绝"}, finish_reason="stop")])],
    [chunk(ACK[:5]), chunk(ACK[5:], "stop", index=1)],
    [chunk(ACK[:5]), chunk(ACK[5:], "stop", reply_id="replacement")],
    [chunk(ACK, "stop", index=False)],
    [chunk(ACK, "stop", refusal="拒绝")],
    [chunk(ACK, "stop", tool_calls=[{}])],
    [chunk(ACK), chunk(["extra"], "stop")],
    [SimpleNamespace(choices=chunk(ACK, "stop").choices + chunk("other", index=1).choices)],
])
def test_incomplete_mixed_or_conflicting_stream_is_not_a_turn(model, reply):
    assert model.run(reply) == (False, False)


@pytest.mark.parametrize("reply", [
    SimpleNamespace(choices=completion().choices + completion(index=1).choices),
    SimpleNamespace(choices=completion().choices, error="failed"),
    SimpleNamespace(choices=[SimpleNamespace(finish_reason="stop", message={"content": ACK})]),
    SimpleNamespace(choices=[SimpleNamespace(index=0, message={"content": ACK})]),
    completion(index=1), completion(index=False), completion(refusal="拒绝"), completion(tool_calls=[{}]),
])
def test_ambiguous_nonstream_completion_is_not_a_turn(model, reply):
    assert model.run(reply, stream=False) == (False, False)


@pytest.mark.parametrize("failure", ["read", "close"])
def test_stream_failure_after_stop_propagates_before_success(model, failure):
    class Stream:
        def __iter__(self):
            yield chunk(ACK, "stop")
            if failure == "read":
                raise RuntimeError("stream failed")

        def close(self):
            if failure == "close":
                raise RuntimeError("close failed")

    assert model.run(Stream()) == (False, False)


@pytest.mark.parametrize("tool_choice", ["auto", "required"])
def test_tool_selection_keeps_the_existing_message_and_arguments(model, tool_choice):
    tools = [{"type": "function", "function": {"name": "business"}}]
    call = {"type": "function", "function": {"name": "business", "arguments": "{}"}}
    reply = completion("tool_calls", content=None, tool_calls=[call])
    model.create.return_value = reply
    message = model.client.complete_message([], tools=tools, tool_choice=tool_choice)
    assert message == reply.choices[0].message
    assert model.create.call_args.kwargs["tools"] == tools
    assert model.create.call_args.kwargs["tool_choice"] == tool_choice
