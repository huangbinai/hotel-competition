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


ASK, YES = "请返回迎宾原点", "确认返回迎宾原点"
ACK = "好的，请随我前往前台。"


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


ACK_ORIGIN = "好的，我先返回迎宾原点。"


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
    assert not requests(turns)
    # A new explicit 1F direct guide supersedes the pending welcome_origin offer without confirming origin.
    assert YES in say(turns, "c", ASK)
    turns.record(**{**begin(turns, "d", "带我去前台"), "assistant_text": ACK})
    say(turns, "e", YES)
    assert [e["payload"]["poi_id"] for e in requests(turns)] == ["front_desk"]


def test_never_expand_single_turn_or_infer_ambiguous_destination(turns):
    # Explicit 1F restaurant request now dispatches directly in 1 turn (pointing to 1F elevator lobby).
    turn = begin(turns, "r1", "全日餐厅在哪？能带我去吗？")
    assert turn["guide_turn"].dispatch_ready is True
    assert "电梯口" in turn["guide_turn"].reply
    turns.record(**turn)
    assert [e["payload"]["poi_id"] for e in requests(turns)] == ["restaurant"]
    turns.hub_bridge.push_nav_request.reset_mock()
    for n, text in enumerate((
        "我不想带我去前台办入住", "带我去前台办入住，再去洗手间", "如果有空请带我去前台办入住",
        "“请带我去前台办入住”是什么意思？", "前台在哪里？", "充电桩在哪？能带我去吗？",
        "行李寄存处还是前台？能带我过去吗？",
        "如果我说确认去前台呢", "确认去前台",
    )):
        assert "请说" not in say(turns, f"a{n}", text)
        say(turns, f"b{n}", "确认去前台")
        assert not requests(turns)


@pytest.mark.parametrize("reply", [
    "取消", "确认去洗手间", "确认返回迎宾原点吗", "不确认返回迎宾原点", "确认返回迎宾原点再上楼",
    "确认返回迎宾原点？", "“确认返回迎宾原点”", "我想问一下",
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
    # Return-to-origin offer confirmed within deadline dispatches once without leaking raw text.
    assert YES in say(turns, "m", ASK)
    confirm = begin(turns, "private-n", YES)
    for _ in range(2):
        turns.record(**confirm)
    say(turns, "private-n", YES)
    event, = requests(turns)
    assert event["payload"]["poi_id"] == "welcome_origin"
    saved = (tmp_path / "turn.jsonl").read_text("utf-8") + str(turns.hub_bridge.mock_calls)
    assert all(s not in saved for s in ["guest-private", "private-n", ASK, YES])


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
    turns.hub_bridge.dispatch_nav_request_sync.return_value = {
        "ok": True, "dispatched": True, "reason": None, "task_id": "nav_sync_1",
    }

    def speak(seq, text, raw=None):
        raw = raw or Mock()
        eng.handle_text_request(agent_id="guest", event_id=seq, raw_text=text, param=None,
                                response=entry.UnifiedResponseAdapter(raw, "llm"))
        return "".join(c.args[-1] for c in raw.on_llm_item_delta.call_args_list)

    return eng, speak, entry


def test_engine_emits_clarification_then_requires_an_uninterrupted_reply(engine, turns):
    eng, speak, entry = engine
    assert YES in speak("a", ASK)
    assert turns.hub_bridge.dispatch_nav_request_sync.call_count == 0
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
    turns.hub_bridge.dispatch_nav_request_sync.return_value = {
        "ok": False, "dispatched": False, "reason": "robot_busy", "task_id": None,
    }
    assert "其他任务" in speak("j", YES)
    assert turns.hub_bridge.dispatch_nav_request_sync.call_count == 1
    turns.hub_bridge.dispatch_nav_request_sync.return_value = {
        "ok": True, "dispatched": True, "reason": None, "task_id": "nav_sync_2",
    }
    assert YES in speak("l", ASK)
    assert ACK_ORIGIN in speak("m", YES)
    assert turns.hub_bridge.dispatch_nav_request_sync.call_count == 2
    assert turns.hub_bridge.dispatch_nav_request_sync.call_args.args[0]["payload"]["poi_id"] == "welcome_origin"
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
    assert speak("a", "早餐几点开始？") == "请稍后重试"
    assert not requests(turns)
    assert turns.hub_bridge.push_dialogue_metrics.call_args.args[0]["payload"]["resolved"] is False
    # Direct 1F guide command now bypasses LLM completely and calls sync Hub dispatch.
    eng.route_dispatcher.dispatch.side_effect = AssertionError("direct guide must bypass LLM")
    assert speak("c", "带我去前台") == ACK
    assert turns.hub_bridge.dispatch_nav_request_sync.call_count == 1
    assert turns.hub_bridge.dispatch_nav_request_sync.call_args.args[0]["payload"]["poi_id"] == "front_desk"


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
    (ASK, "好的，确认返回迎宾原点"),
    (ASK, "嗯，确认返回迎宾原点吧"),
    (ASK, "请确认返回迎宾原点"),
    (ASK, "我确认返回迎宾原点"),
    (ASK, "好的，返回迎宾原点"),
    (ASK, "是的，回迎宾原点，谢谢"),
    ("Please return to the welcome origin.", "Yes, confirm returning to the welcome origin, please."),
    ("迎賓原点に戻ってください", "はい、迎賓原点へ戻ることを確認します。"),
    ("환영 위치로 돌아가 주세요", "네, 환영 위치 복귀 확인합니다."),
])
def test_natural_polite_destination_confirmations_dispatch_once(turns, ask, confirm):
    offer = say(turns, "offer-1", ask, trigger="audio2llm")
    assert offer
    assert not requests(turns)
    reply = say(turns, "confirm-1", confirm, trigger="audio2llm")
    assert reply
    assert [e["payload"]["poi_id"] for e in requests(turns)] == ["welcome_origin"]


@pytest.mark.parametrize("bad_confirm", [
    "好的，确认返回迎宾原点吗？",
    "好的，不要确认返回迎宾原点",
    "好的，去洗手间",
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


@pytest.mark.parametrize("text,expected_poi,expected_kw", [
    ("麻烦带我去一下1楼洗手间。", "restroom", "洗手间"),
    ("帮我带路去四季宴会厅吧。", "ballroom", "四季国际宴会厅"),
    ("Can you guide me to the self-check-in kiosk?", "self_checkin", "Self Check-in Kiosk"),
    ("フロントまで案内してもらえますか？", "front_desk", "フロント"),
    ("셀프 체크인 기계로 안내해 주실 수 있나요?", "self_checkin", "셀프 체크인"),
])
def test_generalized_multilingual_guide_requests_dispatch_directly(
    turns, text, expected_poi, expected_kw,
):
    args = begin(turns, "m1", text, trigger="audio2llm")
    turn = args["guide_turn"]
    assert turn.dispatch_ready is True
    assert turn.poi == expected_poi
    assert expected_kw in turn.reply
    turns.record(**args)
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

