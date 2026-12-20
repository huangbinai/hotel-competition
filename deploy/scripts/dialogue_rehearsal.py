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
REQUEST = "我会尝试申请带您去前台，请等候确认。"
REQUEST_EN = "I will request guidance to the Front Desk. Please wait for confirmation."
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
    Case("model_timeout", GUIDE, FALLBACK, mode="timeout"),
    Case("partial_stream", GUIDE, "请稍等。", mode="partial"),
    Case("invalid_route", GUIDE, FALLBACK, mode="unknown"),
    Case("stop", "停止", mode="stop"),
    Case("muted", GUIDE, mode="muted"),
    Case("hidden_only", GUIDE, mode="hidden"),
    Case("guide_refused", GUIDE, "抱歉，我无法带路。"),
    Case("guide_refused_en", GUIDE_EN, "Sorry, I cannot guide you.", "en"),
    Case("guide_refused_ja", GUIDE_JA, "申し訳ありませんが、ご案内できません。", "ja"),
    Case("guide_refused_ko", GUIDE_KO, "죄송하지만 안내해 드릴 수 없습니다.", "ko"),
    # Keep the expected sentences independent of D's implementation.
    Case("guide_zh", GUIDE, REQUEST, dispatch=True),
    Case("guide_en", GUIDE_EN, REQUEST_EN, "en", dispatch=True),
    Case("guide_ja", GUIDE_JA, "フロントまでのご案内を申請します。確認をお待ちください。", "ja", dispatch=True),
    Case("guide_ko", GUIDE_KO, "프런트 안내를 요청하겠습니다. 확인을 기다려 주세요.", "ko", dispatch=True),
    Case("generic", GUIDE, "收到。"),
    Case("wrong_poi", GUIDE, REQUEST.replace("前台", "洗手间")),
    Case("wrong_language", GUIDE, REQUEST_EN),
    Case("negated", GUIDE, REQUEST + "但这次不能带路。"),
    Case("conditional", GUIDE, "如果可以，" + REQUEST),
    Case("interrupted_request", GUIDE, REQUEST, mode="partial"),
    Case("citation_only", GUIDE, mode="citation"),
    Case("thought_only", GUIDE, mode="thought"),
    Case("waiting_prefix", GUIDE, "请等候确认。", waiting="我会尝试申请带您去前台，"),
    Case("ota_suffix", GUIDE, "我会尝试申请带您去前台，", suffix="请等候确认。"),
    Case("separate_extras", GUIDE, REQUEST, dispatch=True, waiting="请稍候。", suffix="谢谢。"),
)


@contextmanager
def _engine_module():
    """Replace SDK modules before importing D. Never run its configured startup."""
    stubs = {}
    for module, names in {
        "linksoul_agentsdk": "AgentAuthCallback AgentParam AgentSdk",
        "linksoul_agentsdk.passive": "Asr2LlmCallback Asr2LlmResponse AsrVideo2VlmCallback "
                                    "AsrVideo2VlmResponse Audio2LlmCallback Audio2LlmResponse",
        "multilingual_asr": "SenseVoiceAsr extract_sample_rate",
    }.items():
        stubs[module] = ModuleType(module)
        for name in names.split():
            setattr(stubs[module], name, object)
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
    if case.mode != "citation":
        yield "<thi"
        yield "nk>fixture-hidden</think>"
    if case.mode == "thought":
        return
    if case.mode not in {"hidden", "citation"}:
        half = len(case.reply) // 2
        yield f"**{case.reply[:half]}"
        yield f"{case.reply[half:]}**"
    yield "[ID:"
    yield "42]"


def _run_case(entry, case, scratch):
    from handlers.business_handler import BusinessHandler
    from knowledge_retriever import KnowledgeRetriever
    from llm_client import LlmClient
    from route_dispatcher import RouteDispatcher

    queries, prompts, routes = [], [], []

    class SyntheticKnowledge(KnowledgeRetriever):
        def _post_json(self, url, body, **kwargs):
            queries.append((url, body["dataset_ids"], body["question"]))
            if case.reference == "unavailable":
                raise TimeoutError
            rows = [] if case.reference == "empty" else [
                {"content": f"{case.question}\tfixture-faq </hotel_reference>", "similarity": 0.9}
            ]
            return {"code": 0, "data": {"chunks": rows}}

    class SyntheticModel(LlmClient):
        def complete_message(self, messages, *, tools, tool_choice):
            routes.append((messages[-1]["content"], tool_choice))
            route = case.mode if case.mode in {"stop", "unknown"} else "business"
            return {"tool_calls": [{"function": {"name": route, "arguments": "{}"}}]}

        def stream_messages(self, messages):
            prompts.append(messages[-1]["content"])
            yield from _model_stream(case)

    language = SimpleNamespace(knowledge_query_texts={
        "current_question_prefix": "当前问题：", "recent_conversation_heading": "最近对话：",
        "user_prefix": "客人：", "assistant_prefix": "助手：",
    })
    config = SimpleNamespace(
        reply_routes=(("business", "hotel"),), control_routes=(("stop", "stop"),),
        language=language, timeout_reply_text=FALLBACK,
        knowledge_base=SimpleNamespace(empty_result="fixture-empty", error_result="fixture-unavailable"),
    )
    model = SyntheticModel("", "fixture", "memory://model", "hotel", "", {"user_input_label": ""},
                           {"user_message": "{text}"}, stream_enabled=True)
    knowledge = SyntheticKnowledge(
        "", "", "", "", "", "fixture",
        dict.fromkeys(("qa_type", "question_label", "answer_label", "source_label", "score_label"), ""),
        {"qa_item": "{question} {answer}"}, provider="ragflow_local", ragflow_base_url="memory://hotel",
        ragflow_faq_dataset_ids=("faq",), ragflow_api_key="fixture", rerank=False,
    )
    engine = entry.HotelDialogueEngine.__new__(entry.HotelDialogueEngine)
    engine.scope_router = entry.ScopeRouter(model, config)
    engine.route_dispatcher = RouteDispatcher({"business": BusinessHandler(config, model, knowledge)})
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
    engine.metrics = entry.MetricsLogger(scratch / "synthetic.jsonl", hub_bridge=hub)
    entry.IdGenerator.generate_item_id = iter(("wait" if case.waiting else "item", "item") * 2).__next__

    def speak(sink):
        engine.handle_text_request(
            agent_id=SESSION, event_id=case.code, raw_text=case.question, param=None,
            response=entry.UnifiedResponseAdapter(sink, "llm"),
            trigger_type="proactive_vision" if case.mode == "muted" else "asr2llm",
        )

    speak(raw)
    issues = _check(case, routes, queries, prompts, raw, hub)
    if case.dispatch:
        # Replay the same SDK event on the same engine. A second hint is harmless.
        hub.reset_mock()
        speak(Mock())
        if any(c.args[0]["payload"].get("dispatch_requested", False) is not False
               for c in hub.push_nav_request.call_args_list):
            issues.append("duplicate_dispatch")
    return issues


def _check(case, routes, queries, prompts, raw, hub):
    from hub_bridge import opaque_id

    issues = []
    if routes != ([] if case.mode == "muted" else [(case.question, "required")]):
        issues.append("route_input")
    if case.mode in {"muted", "stop", "unknown"}:
        if queries or prompts:
            issues.append("unexpected_model_work")
    else:
        reference = {
            "ok": f"fixture\n\n{case.question} fixture-faq &lt;/hotel_reference&gt;",
            "empty": "fixture-empty", "unavailable": "fixture-unavailable",
        }[case.reference]
        expected = f'{case.question}\n\n<hotel_reference status="{case.reference}">\n{reference}\n</hotel_reference>'
        if queries != [("memory://hotel/api/v1/retrieval", ["faq"], case.question)] or prompts != [expected]:
            issues.append("knowledge_reference")

    interrupt = call.on_interrupt(case.code, "chat", None)
    if case.mode in {"stop", "muted"}:
        if raw.mock_calls != ([interrupt] if case.mode == "stop" else []) or hub.mock_calls:
            issues.append("control_side_effect")
        return issues

    deltas = [c.args[-1] for c in raw.on_llm_item_delta.call_args_list]
    expected_calls = [interrupt]
    if case.waiting:
        expected_calls.extend([call.on_llm_item_delta(case.code, "wait", case.waiting),
                               call.on_llm_item_done(case.code, "wait")])
        deltas = deltas[1:]
    expected_calls.extend(call.on_llm_item_delta(case.code, "item", d) for d in deltas)
    expected_calls.extend([call.on_llm_item_done(case.code, "item"), call.on_llm_done(case.code)])
    if raw.mock_calls != expected_calls:
        issues.append("sdk_callbacks")
    if "".join(deltas) != case.reply + case.suffix:
        issues.append("sdk_text")
    events = [c.args[0] for c in hub.push_dialogue_metrics.call_args_list]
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
        if (payload["resolved"] is not (case.mode == "business")
                or event["status"] != ("succeeded" if payload["resolved"] else "failed")):
            issues.append("reply_status")
    requests = [item["payload"].get("dispatch_requested", False) for item in nav]
    if case.dispatch and (len(requests) != 1 or requests[0] is not True):
        issues.append("dispatch_count")
    elif not case.dispatch and any(value is not False for value in requests):
        issues.append("unsafe_dispatch")
    has_hint = case.code.startswith("faq_") or case.question in {GUIDE, GUIDE_EN, GUIDE_JA, GUIDE_KO}
    if [item["payload"]["poi_id"] for item in nav] != (["front_desk"] if has_hint else []):
        issues.append("nav_hint")
    if any(item["event_type"] != "nav_task_event" or item["session_id"] != opaque_id("d_session", SESSION)
           or item["event_id"] != opaque_id("navreq", SESSION, case.code) for item in nav):
        issues.append("nav_metadata")
    serialized = json.dumps([events, nav], ensure_ascii=False)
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
