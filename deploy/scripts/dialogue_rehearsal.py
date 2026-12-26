"""Exercise D's text-to-callback path using fixed in-memory model and retrieval replies."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
import importlib.util
import json
import logging
from pathlib import Path
import sys
import tempfile
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, call, patch


SDK = Path(__file__).resolve().parents[2] / "modules/module_d_dialogue/03_hotel_agent_sdk"
GUIDE = "带我去前台"
GUIDE_EN = "Please guide me to the front desk."
GUIDE_JA = "フロントまで案内してください。"
GUIDE_KO = "프런트로 안내해 주세요."
FAQ_LLM = "早餐几点开始？"
REQUEST = "好的，请随我前往前台。"
REQUEST_EN = "Sure, please follow me to the Front Desk."
REQUEST_JA = "承知いたしました。フロントまでご案内いたします。どうぞお越しください。"
REQUEST_KO = "네, 프런트(으)로 안내해 드리겠습니다. 따라오세요."
REJECTED_BUSY = "抱歉，当前我正在执行其他任务，暂时无法带路，请稍后再试。"
REJECTED_BUSY_EN = "Sorry, I am currently busy with another task and cannot guide you right now. Please try again shortly."
REJECTED_BUSY_JA = "申し訳ございません。ただいま別の作業中のためご案内できません。少し経ってからもう一度お声がけください。"
REJECTED_BUSY_KO = "죄송합니다. 현재 다른 작업을 수행 중이라 안내가 어렵습니다. 잠시 후 다시 요청해 주세요."
FALLBACK = "请稍后再试。"
SESSION = "offline-fixture-session"


@dataclass(frozen=True)
class Case:
    code: str
    question: str
    reply: str = ""
    lang: str = "zh"
    reference: str = "ok"
    mode: str = "business"
    dispatch: bool = False
    waiting: str = ""
    suffix: str = ""


CASES = (
    Case("faq_zh", "前台在哪里？", "前台在一楼。"),
    Case("faq_en", "Where is the front desk?", "The front desk is on level one.", "en"),
    Case("faq_ja", "フロントはどこですか？", "フロントは一階です。", "ja"),
    Case("faq_ko", "프런트는 어디에 있나요?", "프런트는 1층에 있습니다.", "ko"),
    Case("no_hit", "今天的实时房价是多少？", "请向酒店核实实时价格。", reference="empty"),
    Case("refusal", "你能替我核验身份并发卡吗？", "我不能代办，请向工作人员咨询。", reference="empty"),
    Case("retrieval_error", "今晚还有空房吗？", "暂时无法查询，请咨询酒店。", reference="unavailable"),
    Case("model_timeout", FAQ_LLM, FALLBACK, mode="timeout"),
    Case("partial_stream", FAQ_LLM, "请稍等。", mode="partial"),
    Case("invalid_route", FAQ_LLM, FALLBACK, mode="unknown"),
    Case("stop", "停止", mode="stop"),
    Case("muted", GUIDE, mode="muted"),
    Case("hidden_only", FAQ_LLM, mode="hidden"),
    Case("guide_refused", GUIDE, REJECTED_BUSY, mode="busy"),
    Case("guide_refused_en", GUIDE_EN, REJECTED_BUSY_EN, "en", mode="busy"),
    Case("guide_refused_ja", GUIDE_JA, REJECTED_BUSY_JA, "ja", mode="busy"),
    Case("guide_refused_ko", GUIDE_KO, REJECTED_BUSY_KO, "ko", mode="busy"),
    # 1-turn deterministic direct guide bypasses LLM and sync-dispatches to Hub.
    Case("guide_zh", GUIDE, REQUEST, mode="direct", dispatch=True),
    Case("guide_en", GUIDE_EN, REQUEST_EN, "en", mode="direct", dispatch=True),
    Case("guide_ja", GUIDE_JA, REQUEST_JA, "ja", mode="direct", dispatch=True),
    Case("guide_ko", GUIDE_KO, REQUEST_KO, "ko", mode="direct", dispatch=True),
    Case("generic", FAQ_LLM, "收到。"),
    Case("wrong_poi", "不要带我去洗手间", "好的，如需帮助请告诉我。"),
    Case("wrong_language", "Where is the front desk?", REQUEST_EN, "en"),
    Case("negated", "不要带我去前台", "好的，如需帮助请告诉我。"),
    Case("conditional", "如果有空请带我去前台", "好的，如需帮助请告诉我。"),
    Case("interrupted_request", FAQ_LLM, "早餐时间为七点到十点。", mode="partial"),
    Case("markdown_only", FAQ_LLM, mode="markdown"),
    Case("thought_only", FAQ_LLM, mode="thought"),
    Case("waiting_prefix", FAQ_LLM, "七点开始。", waiting="请稍等，"),
    Case("ota_suffix", FAQ_LLM, "七点开始。", suffix="欢迎评价。"),
    Case("separate_extras", FAQ_LLM, "七点开始。", waiting="请稍候。", suffix="谢谢。"),
)


@contextmanager
def _engine_module():
    """Replace SDK modules before importing D. Never run its configured startup."""
    class FakeAsrCallback:
        def __init__(self, sdk):
            self.sdk = sdk

    stubs = {}
    for module, names in {
        "linksoul_agentsdk": "AgentAuthCallback AgentParam AgentSdk",
        "linksoul_agentsdk.passive": "Asr2LlmCallback Asr2LlmResponse AsrVideo2VlmCallback "
                                    "AsrVideo2VlmResponse",
    }.items():
        stubs[module] = ModuleType(module)
        for name in names.split():
            setattr(stubs[module], name, object)
    stubs["linksoul_agentsdk.passive"].Asr2LlmCallback = FakeAsrCallback
    stubs["linksoul_agentsdk"].IdGenerator = SimpleNamespace(generate_item_id=lambda: "item")
    previous = logging.root.manager.disable
    try:
        logging.disable(logging.CRITICAL)
        with patch.dict(sys.modules, stubs), patch.object(sys, "path", [str(SDK), *sys.path]):
            spec = importlib.util.spec_from_file_location("offline_dialogue", SDK / "main.py")
            entry = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(entry)
            yield entry
    finally:
        logging.disable(previous)


def _model_stream(case):
    if case.mode == "timeout":
        raise TimeoutError
    if case.mode == "partial":
        yield case.reply
        raise RuntimeError
    if case.mode != "markdown":
        yield "<thi"
        yield "nk>fixture-hidden</think>"
    if case.mode == "thought":
        return
    if case.mode not in {"hidden", "markdown"}:
        half = len(case.reply) // 2
        yield f"**{case.reply[:half]}"
        yield f"{case.reply[half:]}**"
    else:
        yield "**#**"


def _run_case(entry, case, scratch):
    from handlers.business_handler import BusinessHandler
    from llm_client import LlmClient
    from route_dispatcher import RouteDispatcher

    prompts, routes = [], []

    class SyntheticModel(LlmClient):
        def complete_message(self, messages, *, tools, tool_choice):
            routes.append((messages[-1]["content"], tool_choice))
            route = case.mode if case.mode in {"stop", "unknown"} else "business"
            return {"tool_calls": [{"function": {"name": route, "arguments": "{}"}}]}

        def stream_messages(self, messages):
            prompts.append(messages)
            yield from _model_stream(case)

    config = SimpleNamespace(
        reply_routes=(("business", "hotel"),), control_routes=(("stop", "stop"),),
        timeout_reply_text=FALLBACK,
        knowledge_base=SimpleNamespace(enabled=False),
    )
    model = SyntheticModel("", "fixture", "memory://model", "hotel", "SYSTEM_PROMPT", {"user_input_label": ""},
                           {"user_message": "{text}"}, stream_enabled=True)
    engine = entry.HotelDialogueEngine.__new__(entry.HotelDialogueEngine)
    engine.scope_router = entry.ScopeRouter(model, config, fast_route=False)
    engine.route_dispatcher = RouteDispatcher(
        {"business": BusinessHandler(config, model, inline_knowledge_text="fixture-hotel-knowledge")}
    )
    engine.control_state = entry.DialogueControlState()
    engine.control_state.set_proactive_mute(case.mode == "muted")
    engine.asr_corrector = entry.AsrCorrector([])
    engine.conversation = entry.ConversationManager()
    engine.ota_manager = Mock()
    engine.ota_manager.evaluate_and_trigger.return_value = (case.suffix, None)
    engine.llm_waiting_replies = {"business": (case.waiting,)} if case.waiting else {}
    engine.tts_state = None
    engine.llm_timeout_replies = {"business": FALLBACK}
    raw, hub = Mock(), Mock()
    if case.mode == "busy":
        hub.dispatch_nav_request_sync.return_value = {
            "ok": False, "dispatched": False, "reason": "robot_busy", "task_id": None,
        }
    else:
        hub.dispatch_nav_request_sync.return_value = {
            "ok": True, "dispatched": True, "reason": None, "task_id": "nav_rehearsal",
        }
    engine.metrics = entry.MetricsLogger(scratch / "synthetic.jsonl", hub_bridge=hub)
    entry.IdGenerator.generate_item_id = iter(("wait" if case.waiting else "item", "item") * 2).__next__

    def speak(sink):
        if case.mode == "muted":
            engine.handle_text_request(
                agent_id=SESSION, event_id=case.code, raw_text=case.question, param=None,
                response=entry.UnifiedResponseAdapter(sink, "llm"), trigger_type="proactive_vision",
            )
        else:
            entry.HotelAsr2LlmCallback(None, engine).on_request(SESSION, case.code, case.question, None, sink)

    speak(raw)
    issues = _check(case, routes, prompts, raw, hub)
    if case.dispatch:
        # Replay the same SDK event on the same engine. Must not dispatch twice.
        hub.reset_mock()
        speak(Mock())
        if hub.dispatch_nav_request_sync.call_count > 0 or any(
            c.args[0]["payload"].get("dispatch_requested", False) is not False
            for c in hub.push_nav_request.call_args_list
        ):
            issues.append("duplicate_dispatch")
    return issues


def _check(case, routes, prompts, raw, hub):
    from hub_bridge import opaque_id

    issues = []
    if routes != ([] if case.mode == "muted" else [(case.question, "required")]):
        issues.append("route_input")
    if case.mode in {"muted", "stop", "unknown", "direct", "busy"}:
        if prompts:
            issues.append("unexpected_model_work")
    else:
        if len(prompts) != 1:
            issues.append("knowledge_reference")
        else:
            msgs = prompts[0]
            sys_content = str(msgs[0].get("content", "")) if msgs else ""
            user_content = str(msgs[-1].get("content", "")) if msgs else ""
            if "<hotel_knowledge>\nfixture-hotel-knowledge\n</hotel_knowledge>" not in sys_content:
                issues.append("knowledge_reference")
            if case.question not in user_content:
                issues.append("knowledge_reference")

    interrupt = call.on_interrupt(case.code, "chat", None)
    if case.mode in {"stop", "muted"}:
        if raw.mock_calls != ([interrupt] if case.mode == "stop" else []) or hub.mock_calls:
            issues.append("control_side_effect")
        return issues

    deltas = [c.args[-1] for c in raw.on_llm_item_delta.call_args_list]
    expected_calls = [interrupt]
    if case.waiting and case.mode not in {"direct", "busy"}:
        expected_calls.extend([call.on_llm_item_delta(case.code, "wait", case.waiting),
                               call.on_llm_item_done(case.code, "wait")])
        deltas = deltas[1:]
    expected_calls.extend(call.on_llm_item_delta(case.code, "item", d) for d in deltas)
    expected_calls.extend([call.on_llm_item_done(case.code, "item"), call.on_llm_done(case.code)])
    if raw.mock_calls != expected_calls:
        issues.append("sdk_callbacks")
    expected_text = case.reply if case.mode in {"direct", "busy"} else case.reply + case.suffix
    if "".join(deltas) != expected_text:
        issues.append("sdk_text")
    events = [c.args[0] for c in hub.push_dialogue_metrics.call_args_list]
    sync_nav = [c.args[0] for c in hub.dispatch_nav_request_sync.call_args_list]
    nav = [c.args[0] for c in hub.push_nav_request.call_args_list]
    if len(events) != 1:
        issues.append("turn_count")
    else:
        event, payload = events[0], events[0]["payload"]
        if (event["event_type"] != "dialogue_turn_metrics" or payload["lang"] != case.lang
                or event["event_id"] != opaque_id("d_turn", SESSION, case.code)
                or event["session_id"] != opaque_id("d_session", SESSION)
                or payload["route"] != ("timeout" if case.mode == "unknown" else "business")
                or payload.get("wakeup_to_first_audio_ms") is not None):
            issues.append("turn_metadata")
        ok_modes = {"business", "direct", "busy"}
        if (payload["resolved"] is not (case.mode in ok_modes)
                or event["status"] != ("succeeded" if payload["resolved"] else "failed")):
            issues.append("reply_status")
    dispatched = [item for item in sync_nav if item["payload"].get("dispatch_requested") is True] + [
        item for item in nav if item["payload"].get("dispatch_requested") is True
    ]
    if case.dispatch and len(dispatched) != 1:
        issues.append("dispatch_count")
    elif not case.dispatch and case.mode != "busy" and dispatched:
        issues.append("unsafe_dispatch")
    if case.mode == "busy" and len(sync_nav) != 1:
        issues.append("dispatch_count")
    all_nav = sync_nav + nav
    if any(item["event_type"] != "nav_task_event" or item["session_id"] != opaque_id("d_session", SESSION)
           or item["event_id"] != opaque_id("navreq", SESSION, case.code) for item in all_nav):
        issues.append("nav_metadata")
    serialized = json.dumps([events, all_nav], ensure_ascii=False)
    if any(value and value in serialized for value in (case.question, case.reply, SESSION, "fixture-hidden")):
        issues.append("event_privacy")
    return issues


def rehearse():
    failures = {}
    with _engine_module() as entry, tempfile.TemporaryDirectory(prefix="hotel-dialogue-") as tmp:
        for case in CASES:
            try:
                issues = _run_case(entry, case, Path(tmp))
            except Exception:
                issues = ["case_error"]
            if issues:
                failures[case.code] = issues
    return {
        "mode": "offline", "source": "simulation", "cases": len(CASES),
        "passed": len(CASES) - len(failures), "failures": failures,
        "field_accepted": False, "model_answers": 0, "accuracy_pct": None, "first_audio_ms": None,
    }


class SafeParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "参数无效，请使用 dialogue [--json]。\n")


def main(argv=None):
    parser = SafeParser(description="酒店 D 四语文本离线演练，不接入真实语音或模型。", allow_abbrev=False)
    parser.add_argument("--json", action="store_true", help="输出脱敏 JSON 摘要")
    args = parser.parse_args(argv)
    try:
        result = rehearse()
    except Exception:
        print("离线演练未完成，请检查本机 D 源码和临时目录。", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, allow_nan=False))
    else:
        print(f"酒店 D 离线演练通过 {result['passed']}/{result['cases']}，未测真实问答准确率或声学首音。")
        for code, issues in result["failures"].items():
            print(code, *issues)
    return int(bool(result["failures"]))


def _offline_only(event, args):
    if event.startswith("socket.") or event in {"subprocess.Popen", "os.system", "os.posix_spawn"}:
        raise PermissionError("offline")


if __name__ == "__main__":
    sys.addaudithook(_offline_only)
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
