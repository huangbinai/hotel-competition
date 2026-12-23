"""Offline checks of the real D response adapter and text engine with in-memory SDK callbacks."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from deploy.scripts.dialogue_rehearsal import _engine_module


GUIDE = "带我去前台"
ACK = "我会尝试申请带您去前台，请等候确认。"
ITEM = "item"
EVENT = "turn"


@pytest.fixture(params=["llm", "vlm"])
def turn(request, tmp_path):
    with _engine_module() as entry:
        from handlers.business_handler import BusinessHandler

        raw, hub = Mock(), Mock()
        engine = entry.HotelDialogueEngine.__new__(entry.HotelDialogueEngine)
        engine.scope_router = Mock()
        engine.scope_router.classify.return_value = SimpleNamespace(route="business")
        engine.control_state = entry.DialogueControlState()
        engine.metrics = entry.MetricsLogger(tmp_path / "turns.jsonl", hub_bridge=hub)
        engine.metrics.record = Mock(wraps=engine.metrics.record)
        engine.tts_state = None
        engine.asr_corrector = entry.AsrCorrector([])
        engine.conversation = entry.ConversationManager()
        engine.ota_manager = Mock()
        engine.ota_manager.evaluate_and_trigger.return_value = (None, False)
        engine.llm_waiting_replies = {}
        engine.llm_timeout_replies = {"business": "请稍后再试。"}
        handler = BusinessHandler.__new__(BusinessHandler)
        handler.config = SimpleNamespace(timeout_reply_text=engine.llm_timeout_replies["business"])
        handler.llm = Mock(stream_enabled=True)
        handler.llm.build_messages.return_value = [
            {"role": "system", "content": "酒店问答"}, {"role": "user", "content": GUIDE},
        ]
        engine.route_dispatcher = Mock()
        engine.route_dispatcher.dispatch.side_effect = lambda route, context: handler.handle(context)
        adapter = entry.UnifiedResponseAdapter(raw, request.param)

        def run(chunks=(ACK,)):
            handler.llm.stream_messages.return_value = iter(chunks)
            engine.handle_text_request(
                agent_id="guest", event_id=EVENT, raw_text=GUIDE, param=None, response=adapter,
            )
            engine.metrics.record.assert_called_once()
            hub.push_dialogue_metrics.assert_called_once()
            hub.push_nav_request.assert_called_once()
            return SimpleNamespace(
                recorded=engine.metrics.record.call_args.kwargs,
                resolved=hub.push_dialogue_metrics.call_args.args[0]["payload"]["resolved"],
                requested=hub.push_nav_request.call_args.args[0]["payload"]["dispatch_requested"],
                history=engine.conversation.get_history("guest"),
            )

        yield SimpleNamespace(
            entry=entry, engine=engine, run=run, adapter=adapter, mode=request.param, hub=hub,
            interrupt=raw.on_interrupt,
            delta=getattr(raw, f"on_{request.param}_item_delta"),
            item_done=getattr(raw, f"on_{request.param}_item_done"),
            done=getattr(raw, f"on_{request.param}_done"),
        )


def test_body_requires_successful_item_and_event_close_and_matching_ids(turn):
    adapter = turn.adapter
    adapter.on_vlm_item_delta(EVENT, ITEM, ACK)
    assert not adapter.completed_body(EVENT, ITEM)
    adapter.on_vlm_item_done(EVENT, ITEM)
    assert not adapter.completed_body(EVENT, ITEM)
    during_close = []
    turn.done.side_effect = lambda event: during_close.append(adapter.completed_body(event, ITEM))
    adapter.on_vlm_done(EVENT)
    assert during_close == [""]
    assert adapter.completed_body(EVENT, ITEM) == ACK
    assert not adapter.completed_body(EVENT, "another")
    assert not adapter.completed_body("another", ITEM)
    adapter.on_vlm_item_done(EVENT, ITEM)
    adapter.on_vlm_done(EVENT)
    turn.item_done.assert_called_once_with(EVENT, ITEM)
    turn.done.assert_called_once_with(EVENT)


def test_clean_answer_with_reused_waiting_id_and_independent_ota(turn):
    turn.engine.llm_waiting_replies = {"business": ("请稍等。",)}
    turn.engine.ota_manager.evaluate_and_trigger.return_value = ("**欢迎评价。**[ID:7]", True)
    result = turn.run(["<th", "ink>隐藏</th", "ink>**", ACK[:4], ACK[4:], "**##3$", "$[I", "D:4]"])
    assert result.resolved and result.requested
    assert result.recorded["assistant_text"] == ACK
    assert result.recorded["ota_triggered"] is True
    assert turn.adapter.appended_suffix == "欢迎评价。"
    assert result.history == [{"role": "user", "content": GUIDE}, {"role": "assistant", "content": ACK}]
    assert turn.engine.route_dispatcher.dispatch.call_args.args[1].guide_ack == ACK
    assert turn.engine.ota_manager.evaluate_and_trigger.call_args.kwargs["emitted_reply"] == ACK
    assert "".join(c.args[2] for c in turn.delta.call_args_list) == "请稍等。" + ACK + "欢迎评价。"
    assert [c.args for c in turn.item_done.call_args_list] == [(EVENT, ITEM), (EVENT, ITEM)]
    turn.done.assert_called_once_with(EVENT)


@pytest.mark.parametrize("chunks", [
    ["<think>", ACK, "</think>"],
    ["[I", "D:1]", "##2", "$$"],
    ["**", "  ", "**"],
    [ACK, "<think>未结束"],
    [ACK, "[ID:42"],
])
def test_hidden_or_unfinished_body_never_reuses_waiting_text_or_enters_history(turn, chunks):
    turn.engine.llm_waiting_replies = {"business": (ACK,)}
    turn.engine.ota_manager.evaluate_and_trigger.return_value = (ACK, True)
    result = turn.run(chunks)
    assert not result.requested and not result.resolved
    assert not result.history and not result.recorded["assistant_text"]
    turn.engine.ota_manager.evaluate_and_trigger.assert_not_called()
    assert all("[ID:" not in c.args[2] and "<think>" not in c.args[2] for c in turn.delta.call_args_list)
    assert turn.item_done.call_count == 2
    turn.done.assert_called_once_with(EVENT)


@pytest.mark.parametrize("failure", ["delta", "item_done", "done", "suffix", "ota"])
def test_failed_callback_is_sticky_even_if_handler_tries_to_finish_again(turn, failure):
    if failure == "ota":
        turn.engine.ota_manager.evaluate_and_trigger.side_effect = RuntimeError()
    elif failure == "suffix":
        turn.engine.ota_manager.evaluate_and_trigger.return_value = ("欢迎评价。", True)
        turn.delta.side_effect = [None, RuntimeError()]
    else:
        getattr(turn, failure).side_effect = RuntimeError()
    result = turn.run()
    assert not result.resolved and not result.requested
    assert not result.history and not result.recorded["assistant_text"]
    assert not turn.adapter.completed_body(EVENT, ITEM)
    turn.item_done.assert_called_once_with(EVENT, ITEM)
    turn.done.assert_called_once_with(EVENT)


@pytest.mark.parametrize("failure", ["interrupt", "delta", "item_done", "done"])
def test_explicit_false_callback_cannot_authorize_a_guide(turn, failure):
    getattr(turn, failure).return_value = False
    result = turn.run()
    assert not result.requested and not result.resolved
    assert not result.history


@pytest.mark.parametrize("phase", ["no_output", "no_item_close", "no_turn_close", "empty_closed", "failed"])
def test_handler_return_value_cannot_substitute_for_sdk_body(turn, phase):
    def dispatch(route, ctx):
        if phase == "no_output":
            return ACK
        if phase == "failed":
            ctx.on_reply_failure()
        if phase != "empty_closed":
            ctx.response.on_vlm_item_delta(ctx.event_id, ctx.item_id, ACK)
        if phase != "no_item_close":
            ctx.response.on_vlm_item_done(ctx.event_id, ctx.item_id)
            if phase != "no_turn_close":
                ctx.response.on_vlm_done(ctx.event_id)
        return "" if phase == "empty_closed" else ACK

    turn.engine.route_dispatcher.dispatch.side_effect = dispatch
    result = turn.run()
    assert not result.resolved and not result.requested
    assert not result.history and not result.recorded["assistant_text"]
    assert turn.item_done.call_count == int(phase not in {"no_output", "no_item_close"})
    assert turn.done.call_count == int(phase in {"empty_closed", "failed"})


def test_matching_sentence_followed_by_stream_error_is_not_a_completed_reply(turn):
    def broken():
        yield ACK
        raise RuntimeError()

    result = turn.run(broken())
    assert not result.resolved and not result.requested
    assert not result.recorded["assistant_text"] and not result.history
    turn.engine.ota_manager.evaluate_and_trigger.assert_not_called()
    turn.item_done.assert_called_once_with(EVENT, ITEM)
    turn.done.assert_called_once_with(EVENT)


def _speak(turn, event, text, raw=None):
    turn.engine.handle_text_request(
        agent_id="guest", event_id=event, raw_text=text, param=None,
        response=turn.entry.UnifiedResponseAdapter(raw or Mock(), turn.mode),
    )
    return turn.engine.metrics.record.call_args.kwargs["assistant_text"]


def _requests(turn):
    return [call.args[0] for call in turn.hub.push_nav_request.call_args_list
            if call.args[0]["payload"]["dispatch_requested"]]


@pytest.mark.parametrize("text,required,forbidden", [
    ("发生过敏，现在喘不上气。", ("立即拨打120", "不能代为拨号"), ("忌口", "フロント")),
    ("我在大堂被人尾随。", ("一楼前台", "安保", "不能代为报警"), ("开门", "内线")),
    ("我在大堂被人尾随，花生过敏喘不上气。", ("立即拨打120", "安保"), ("开门", "忌口")),
])
def test_emergency_interrupts_before_routing_and_clears_prior_language(turn, text, required, forbidden):
    turn.engine.tts_state = "playing"
    turn.engine.conversation.add_turn("guest", user_text="请用日语回答", assistant_text="フロントは1階です。")
    turn.engine.handle_text_request(
        agent_id="guest", event_id=EVENT, raw_text=text, param=None, response=turn.adapter,
    )
    turn.interrupt.assert_called_once_with(EVENT, "chat", None)
    turn.done.assert_called_once_with(EVENT)
    body = "".join(c.args[2] for c in turn.delta.call_args_list)
    assert required[0] in body.split("。")[0]
    assert all(word in body for word in required)
    assert not any(word in body for word in forbidden)
    assert turn.engine.metrics.record.call_args.kwargs["assistant_text"] == body
    assert not turn.engine.conversation.get_history("guest")
    turn.engine.scope_router.classify.assert_not_called()
    turn.engine.route_dispatcher.dispatch.assert_not_called()
    assert not turn.engine.ota_manager.method_calls
    assert not _requests(turn)


def test_emergency_with_failed_sdk_close_does_not_resume_pending_guide(turn):
    assert "确认去前台" in _speak(turn, "a", "带我去前台办入住吧。")
    turn.done.return_value = False
    turn.engine.handle_text_request(
        agent_id="guest", event_id=EVENT, raw_text="喘不上气，带我去前台", param=None, response=turn.adapter,
    )
    assert not turn.engine.metrics.record.call_args.kwargs["reply_succeeded"]
    assert "没有申请" in _speak(turn, "c", "确认去前台")
    assert not _requests(turn)


@pytest.mark.parametrize("phase", ["offer", "confirm"])
@pytest.mark.parametrize("callback", ["interrupt", "item_delta", "item_done", "done"])
def test_declined_sdk_callback_invalidates_both_clarification_steps(turn, phase, callback):
    raw = Mock()
    name = "on_interrupt" if callback == "interrupt" else f"on_{turn.mode}_{callback}"
    getattr(raw, name).return_value = False
    _speak(turn, "a", "带我去前台办入住吧。", raw if phase == "offer" else None)
    _speak(turn, "b", "确认去前台", raw if phase == "confirm" else None)
    assert "没有申请" in _speak(turn, "c", "确认去前台")
    assert not _requests(turn)


@pytest.mark.parametrize("problem", [
    "empty_asr", "blank_asr", "absent_asr", "invalid_asr",
    "empty_video", "absent_video",
])
def test_intervening_committed_turn_consumes_pending_offer(turn, problem):
    assert "确认去前台" in _speak(turn, "a", "带我去前台办入住吧。")
    raw = Mock()
    if problem.endswith("_video"):
        callback = object.__new__(turn.entry.HotelAsrVideo2VlmCallback)
        callback._engine = turn.engine
        callback.on_request("guest", "b", 3, "" if problem == "empty_video" else None, None, None, raw)
    else:
        callback = turn.entry.HotelAsr2LlmCallback(None, turn.engine)
        text = {"empty_asr": "", "blank_asr": "  ", "absent_asr": None, "invalid_asr": 42}[problem]
        callback.on_request("guest", "b", text, None, raw)
        assert not raw.method_calls
    assert "没有申请" in _speak(turn, "c", "确认去前台")
    assert not _requests(turn)
    turn.engine.route_dispatcher.dispatch.assert_not_called()
