"""Exercise the D turn boundary with fake speech and no SDK/LLM connections."""

import importlib.util
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest

SDK = Path(__file__).resolve().parents[1] / "modules/module_d_dialogue/03_hotel_agent_sdk"
if str(SDK) not in sys.path:
    sys.path.insert(0, str(SDK))

import guide_confirmation
from hub_bridge import DialogueControlState, HubBridge
from metrics_logger import MetricsLogger


ASK, YES = "带我去前台办入住吧。", "确认去前台"


@pytest.fixture
def turns(tmp_path):
    return MetricsLogger(tmp_path / "turn.jsonl", hub_bridge=Mock(spec=HubBridge))


def requests(logger):
    return [c.args[0] for c in logger.hub_bridge.push_nav_request.call_args_list
            if c.args[0]["payload"]["dispatch_requested"]]


def begin(logger, seq, text, session="guest-private", normalized=None, trigger="asr2llm", mute=(False, 0)):
    args = dict(session_id=session, event_id=seq, user_text=text,
                normalized_text=text if normalized is None else normalized, trigger_type=trigger, mute=mute)
    turn = logger.begin_guide(**args)
    return dict(**args, guide_turn=turn, assistant_text=turn.reply or "收到", route="business", elapsed_ms=100)


def say(logger, seq, text, **kwargs):
    args = begin(logger, seq, text, **kwargs)
    logger.record(**args)
    return args["guide_turn"].reply


ACK = "我会尝试申请带您去前台，请等候确认。"


@pytest.mark.parametrize("place,floor", [
    ("南湖厅", 13), ("云禾", 12), ("禾小馆", 12), ("草坪", 1),
    ("嬉水池", 1), ("年代厅", 1), ("禾城会客厅", 1), ("中兴厅", 2),
])
def test_information_only_names_cannot_redirect_to_unrelated_waypoints(turns, place, floor):
    from metrics_logger import detect_demand_category, direct_guide_reply

    text = "带我去" + place
    assert f"{floor}楼" in say(turns, "a", text, trigger="audio2llm")
    assert not direct_guide_reply(text, text)
    assert detect_demand_category(place + "在哪里？") == "楼层包厢"
    say(turns, "b", "确认去电梯口", trigger="audio2llm")
    assert not requests(turns)


def test_official_audio_route_allows_named_front_desk_only_after_correct_reply(turns):
    from metrics_logger import direct_guide_reply

    for n, text in enumerate(("带我去餐厅", "带我去二楼会议室", "带我去曜大堂吧", "带我去汽车充电桩", "前台在哪里？", "带我去迎宾原点")):
        assert not direct_guide_reply(text, text)
        say(turns, str(n), text, trigger="audio2llm")
    assert not requests(turns)
    args = begin(turns, "named", "带我去前台", trigger="audio2llm")
    turns.record(**{**args, "assistant_text": direct_guide_reply("带我去前台", "带我去前台")})
    assert [e["payload"]["poi_id"] for e in requests(turns)] == ["front_desk"]


def test_review_messages_never_depend_on_a_screen_or_promise_a_reward():
    from hub_bridge import OTA_SPOKEN_SUFFIX

    for lang, word in {"zh": "原预订平台", "en": "original booking platform", "ja": "ご予約", "ko": "예약하신"}.items():
        text = OTA_SPOKEN_SUFFIX[lang]
        assert word in text
        assert all(term not in text.lower() for term in ("扫码", "五星", "礼品", "gift", "scan", "qr", "特典をプレゼント", "선물"))


def test_direct_ack_requires_live_turn_and_is_consumed_once(turns):
    args = begin(turns, "direct", "带我去前台")
    args["assistant_text"] = ACK
    without_turn = {key: value for key, value in args.items() if key != "guide_turn"}
    turns.record(**without_turn)
    turns.record(**args)
    assert not requests(turns)
    current = {**begin(turns, "next", "带我去前台"), "assistant_text": ACK}
    turns.record(**current)
    turns.record(**current)
    turns.record(**{**begin(turns, "next", "带我去前台"), "assistant_text": ACK})
    assert len(requests(turns)) == 1


@pytest.mark.parametrize("change", [
    {"route": "skill"}, {"route": "chat"}, {"route": "timeout"}, {"mute": (True, 1)},
    {"mute": (False, 2)}, {"event_id": "changed"}, {"session_id": "another"},
    {"trigger_type": "proactive_vision"}, {"normalized_text": "带我去洗手间"},
    {"reply_succeeded": False}, {"escalated_to_human": True},
    {"assistant_text": ACK + "请去别处。"}, {"assistant_text": "如果有空，" + ACK},
    {"assistant_text": ACK.removesuffix("。")}, {"assistant_text": "好的"}, {"assistant_text": "收到"},
])
def test_even_a_matching_direct_request_has_to_pass_every_guard(turns, change):
    args = begin(turns, "a", "带我去前台")
    turns.record(**{**args, "assistant_text": ACK, **change})
    assert not requests(turns)


def test_direct_reply_cannot_overtake_cancellation_or_replace_pending_confirmation(turns):
    slow = {**begin(turns, "a", "带我去前台"), "assistant_text": ACK}
    say(turns, "b", "取消")
    turns.record(**slow)
    assert YES in say(turns, "c", ASK)
    turns.record(**{**begin(turns, "d", "带我去前台"), "assistant_text": ACK})
    say(turns, "e", YES)
    assert not requests(turns)


def test_never_expand_single_turn_or_infer_ambiguous_destination(turns):
    # First turn offers restaurant (now supported by M12.5).
    assert "一楼电梯口（餐厅在楼上，需自行乘电梯前往）" in say(turns, "r1", "全日餐厅在哪？能带我去吗？")
    say(turns, "r2", "取消")
    assert not requests(turns)
    for n, text in enumerate((
        "我不想带我去前台办入住", "带我去前台办入住，再去洗手间", "如果有空请带我去前台办入住",
        "“请带我去前台办入住”是什么意思？", "前台在哪里？", "充电桩在哪？能带我去吗？",
        "迎宾原点在哪？能带路吗？", "行李寄存处还是前台？能带我过去吗？",
        "我想先寄存一下行李，前台在哪？能带我去吗？", "如果我说确认去前台呢", "确认去前台",
    )):
        assert "请说" not in say(turns, f"a{n}", text)
        say(turns, f"b{n}", YES)
        assert not requests(turns)


@pytest.mark.parametrize("reply", [
    "取消", "确认去洗手间", "确认去前台吗", "不确认去前台", "确认去前台再上楼",
    "确认去前台？", "“确认去前台”", "带我去洗手间", "我想问一下",
])
def test_other_turn_consumes_the_offer(turns, reply):
    assert YES in say(turns, "a", ASK)
    say(turns, "b", reply)
    say(turns, "c", YES)
    assert not requests(turns)


@pytest.mark.parametrize("change", [
    {"reply_succeeded": False}, {"escalated_to_human": True}, {"route": "skill"}, {"route": "timeout"},
    {"route": "chat"}, {"assistant_text": "其他回复"}, {"assistant_text": ""}, {"session_id": "another"},
    {"mute": (True, 1)}, {"mute": (False, 2)}, {"event_id": "forged"}, {"normalized_text": "确认去电梯口"},
])
def test_only_successful_corresponding_turn_can_offer_or_confirm(turns, change):
    turns.record(**{**begin(turns, "a", ASK), **change})
    say(turns, "b", YES)
    say(turns, "c", ASK)
    turns.record(**{**begin(turns, "d", YES), **change})
    assert not requests(turns)


@pytest.mark.parametrize("kwargs", [
    {"session": "other"}, {"session": ""}, {"trigger": "proactive_vision"}, {"trigger": "invalid"},
    {"normalized": "确认去自助入住机"}, {"mute": (True, 1)}, {"mute": (False, 2)},
])
def test_confirmation_is_bound_to_utterance_and_mute_generation(turns, kwargs):
    say(turns, "a", ASK)
    say(turns, "b", YES, **kwargs)
    assert not requests(turns)


def test_deadline_supersession_retries_and_privacy(turns, monkeypatch, tmp_path):
    clock = SimpleNamespace(now=1.0)
    monkeypatch.setattr(guide_confirmation, "time", SimpleNamespace(monotonic=lambda: clock.now))
    say(turns, "a", ASK)
    clock.now += 19
    say(turns, "a", ASK)
    clock.now += 2
    say(turns, "b", YES)
    say(turns, "c", ASK)
    clock.now += 20.01
    say(turns, "d", YES)
    slow = begin(turns, "e", ASK)
    say(turns, "f", "取消")
    turns.record(**slow)
    say(turns, "g", YES)
    say(turns, "h", ASK)
    slow = begin(turns, "i", YES)
    say(turns, "j", "取消")
    turns.record(**slow)
    say(turns, "k", ASK)
    slow = begin(turns, "l", YES)
    clock.now += 21
    turns.record(**slow)
    assert not requests(turns)
    assert "大堂电梯口" in say(turns, "m", "我要去12楼吃饭，电梯口在哪？能带路吗？")
    confirm = begin(turns, "private-n", "确认去电梯口。")
    for _ in range(2):
        turns.record(**confirm)
    say(turns, "private-n", "确认去电梯口。")
    event, = requests(turns)
    assert event["payload"]["poi_id"] == "elevator"
    saved = (tmp_path / "turn.jsonl").read_text("utf-8") + str(turns.hub_bridge.mock_calls)
    assert all(s not in saved for s in ["guest-private", "private-n", ASK, YES, "我要去12楼吃饭"])


@pytest.fixture
def engine(monkeypatch, turns):
    for module, names in {
        "linksoul_agentsdk": "AgentAuthCallback AgentParam AgentSdk",
        "linksoul_agentsdk.passive": "Asr2LlmCallback Asr2LlmResponse AsrVideo2VlmCallback "
                                    "AsrVideo2VlmResponse",
    }.items():
        stub = ModuleType(module)
        for name in names.split():
            setattr(stub, name, object)
        monkeypatch.setitem(sys.modules, module, stub)
    sys.modules["linksoul_agentsdk"].IdGenerator = SimpleNamespace(generate_item_id=lambda: "stub")
    spec = importlib.util.spec_from_file_location("d_guide_offline", SDK / "main.py")
    entry = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(entry)
    eng = entry.HotelDialogueEngine.__new__(entry.HotelDialogueEngine)
    eng.scope_router = Mock()
    eng.scope_router.classify.return_value = SimpleNamespace(route="business")
    eng.control_state = DialogueControlState()
    eng.metrics, eng.tts_state = turns, None
    eng.asr_corrector = entry.AsrCorrector.from_file()
    eng.conversation, eng.ota_manager = Mock(), Mock()
    eng.ota_manager.evaluate_and_trigger.return_value = ("", None)
    eng.llm_waiting_replies = {}
    eng.route_dispatcher = Mock()
    eng.route_dispatcher.dispatch.side_effect = AssertionError("Unexpected external reply route")

    def speak(seq, text, raw=None):
        raw = raw or Mock()
        eng.handle_text_request(agent_id="guest", event_id=seq, raw_text=text, param=None,
                                response=entry.UnifiedResponseAdapter(raw, "llm"))
        return "".join(c.args[-1] for c in raw.on_llm_item_delta.call_args_list)

    return eng, speak, entry


def test_engine_emits_clarification_then_requires_an_uninterrupted_reply(engine, turns):
    eng, speak, entry = engine
    assert YES in speak("a", ASK)
    assert not requests(turns)
    eng.control_state.set_proactive_mute(True)
    eng.control_state.set_proactive_mute(False)
    assert "没有申请" in speak("b", YES)
    speak("c", ASK)
    eng.scope_router.classify.return_value.route = entry.ScopeRoute.STOP
    speak("d", "停止")
    eng.scope_router.classify.return_value.route = "business"
    speak("e", YES)
    speak("f", ASK)
    eng.tts_state = "playing"
    speak("g", YES)
    eng.tts_state = None
    speak("h", YES)
    speak("i", ASK)
    raw = Mock()
    raw.on_llm_done.side_effect = RuntimeError("aborted response")
    with pytest.raises(RuntimeError):
        speak("j", YES, raw)
    speak("k", YES)
    assert not requests(turns)
    assert YES in speak("l", ASK)
    assert "尝试申请" in speak("m", YES)
    assert [e["payload"]["poi_id"] for e in requests(turns)] == ["front_desk"]
    eng.route_dispatcher.dispatch.assert_not_called()


@pytest.mark.parametrize("error", [TimeoutError, RuntimeError])
def test_partial_or_fallback_model_reply_never_authorizes_a_direct_command(engine, turns, error):
    from handlers.business_handler import BusinessHandler

    eng, speak, _ = engine
    handler = BusinessHandler.__new__(BusinessHandler)
    handler.config = SimpleNamespace(timeout_reply_text="请稍后重试")
    handler.llm = Mock(stream_enabled=True)
    handler.llm.build_messages.side_effect = lambda *a, **kw: [
        {"role": "system", "content": "酒店问答"}, {"role": "user", "content": a[0]}]

    def partial(*args):
        yield "稍等"
        raise error()

    handler.llm.stream_messages.side_effect = partial
    eng.route_dispatcher.dispatch.side_effect = lambda route, ctx: handler.handle(ctx)
    assert speak("a", "带我去前台") == "请稍后重试"
    assert not requests(turns)
    assert turns.hub_bridge.push_dialogue_metrics.call_args.args[0]["payload"]["resolved"] is False
    handler.llm.stream_messages.side_effect = lambda *args: iter(["收到"])
    speak("b", "带我去前台")
    assert not requests(turns)
    ack = "我会尝试申请带您去前台，请等候确认。"
    handler.llm.stream_messages.side_effect = lambda *args: iter([ack[:6], ack[6:]])
    assert speak("c", "带我去前台") == ack
    assert handler.llm.stream_messages.call_args.args[0][0]["content"].endswith(ack)
    assert len(requests(turns)) == 1


@pytest.mark.parametrize("error", [TimeoutError, RuntimeError])
@pytest.mark.parametrize("started", [True, False])
def test_chat_failure_cannot_count_as_completed_text_even_after_a_full_sentence(engine, turns, error, started):
    from handlers.general_chat_handler import GeneralChatHandler

    eng, speak, _ = engine
    eng.scope_router.classify.return_value.route = "general_chat"
    eng.llm_timeout_replies = {"general_chat": "请稍后再试。"}
    handler = GeneralChatHandler.__new__(GeneralChatHandler)
    handler.config = SimpleNamespace(timeout_reply_text="请稍后再试。")
    handler.llm = Mock(stream_enabled=True)

    def broken(*args, **kwargs):
        if started:
            yield ACK
        raise error()

    handler.llm.stream.side_effect = broken
    eng.route_dispatcher.dispatch.side_effect = lambda route, ctx: handler.handle(ctx)
    speak("chat-a", "带我去前台")
    assert not requests(turns)
    assert turns.hub_bridge.push_dialogue_metrics.call_args.args[0]["payload"]["resolved"] is False
    eng.ota_manager.evaluate_and_trigger.assert_not_called()
    eng.conversation.add_turn.assert_not_called()


@pytest.mark.parametrize("ask,confirm", [
    ("带我去前台办入住吧。", "好的，确认去前台"),
    ("带我去前台办入住吧。", "嗯，确认去前台吧"),
    ("带我去前台办入住吧。", "请确认去前台"),
    ("带我去前台办入住吧。", "我确认去前台"),
    ("带我去前台办入住吧。", "确认前往前台"),
    ("带我去前台办入住吧。", "确认，去前台"),
    ("带我去前台办入住吧。", "好的，去前台"),
    ("带我去前台办入住吧。", "是的，去前台，谢谢"),
    ("Can you guide me to the front desk?", "Yes, confirm going to front desk, please."),
    ("フロントまで案内してもらえますか？", "はい、フロントへ案内を確認します。"),
    ("프런트로 안내해 주실 수 있나요?", "네, 프런트 안내 확인합니다."),
])
def test_natural_polite_destination_confirmations_dispatch_once(turns, ask, confirm):
    offer = say(turns, "offer-1", ask, trigger="audio2llm")
    assert offer
    assert not requests(turns)
    reply = say(turns, "confirm-1", confirm, trigger="audio2llm")
    assert reply
    assert [e["payload"]["poi_id"] for e in requests(turns)] == ["front_desk"]


@pytest.mark.parametrize("bad_confirm", [
    "好的，确认去前台吗？",
    "好的，不要确认去前台",
    "好的，去洗手间",
    "请带我去前台",
    "去前台",
])
def test_unsafe_or_ambiguous_natural_confirmations_still_fail(turns, bad_confirm):
    assert YES in say(turns, "offer-bad", ASK, trigger="audio2llm")
    say(turns, "confirm-bad", bad_confirm, trigger="audio2llm")
    say(turns, "confirm-retry", YES, trigger="audio2llm")
    assert not requests(turns)


def test_affirm_go_without_pending_offer_is_not_treated_as_decline(turns):
    reply = say(turns, "no-pending", "好的，去前台", trigger="audio2llm")
    assert "没有申请" not in reply
    assert not requests(turns)


@pytest.mark.parametrize("text,expected_prompt,confirm,expected_poi", [
    ("麻烦带我去一下1楼洗手间。", "确认去洗手间", "确认去洗手间", "restroom"),
    ("帮我带路去四季宴会厅吧。", "确认去四季国际宴会厅", "确认去四季国际宴会厅", "ballroom"),
    ("Can you guide me to the self-check-in kiosk?", "confirm going to Self Check-in Kiosk", "confirm going to Self Check-in Kiosk", "self_checkin"),
    ("フロントまで案内してもらえますか？", "フロントへ案内を確認", "フロントへ案内を確認", "front_desk"),
    ("셀프 체크인 기계로 안내해 주실 수 있나요?", "셀프 체크인 안내 확인", "셀프 체크인 안내 확인", "self_checkin"),
])
def test_generalized_multilingual_guide_requests_require_confirmation(
    turns, text, expected_prompt, confirm, expected_poi,
):
    offer = say(turns, "m1", text, trigger="audio2llm")
    assert expected_prompt in offer
    assert not requests(turns)
    # Explicit cancellation consumes the offer without moving.
    say(turns, "m2", "cancel" if expected_poi == "self_checkin" and "confirm" in expected_prompt else "取消", trigger="audio2llm")
    say(turns, "m3", confirm, trigger="audio2llm")
    assert not requests(turns)
    # Exact localized confirmation after a fresh offer dispatches once.
    assert expected_prompt in say(turns, "m4", text, trigger="audio2llm")
    say(turns, "m5", confirm, trigger="audio2llm")
    assert [e["payload"]["poi_id"] for e in requests(turns)] == [expected_poi]


@pytest.mark.parametrize("text", [
    "能直接带我坐电梯上18楼洗衣服吗？",
    "我想先去前台寄存行李，能带我过去吗？",
    "Don't guide me to the front desk.",
    "もし空いていたらフロントまで案内してもらえますか？",
    "안내 필요 없어요 프런트",
])
def test_upper_floor_ambiguous_negated_and_conditional_requests_never_offer(turns, text):
    reply = say(turns, "s1", text, trigger="audio2llm")
    assert reply == ""
    assert not requests(turns)

