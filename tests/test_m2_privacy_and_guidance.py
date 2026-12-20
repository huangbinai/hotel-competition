"""D telemetry, command intent and OTA privacy without a running SDK."""

from __future__ import annotations

import importlib.util
import json
import logging
import sys
import types
import urllib.request
from pathlib import Path
from unittest.mock import Mock

import pytest

SDK = Path(__file__).resolve().parents[1] / "modules/module_d_dialogue/03_hotel_agent_sdk"
if str(SDK) not in sys.path:
    sys.path.insert(0, str(SDK))

from hub_bridge import DialogueControlState, HubBridge
from metrics_logger import MetricsLogger
from ota_manager import OTA_SPOKEN_SUFFIX, OtaReviewManager, OtaScreenServer


def _record(metrics, text, **kwargs):
    args = {
        "session_id": "test_session", "event_id": "turn_1", "user_text": text,
        "normalized_text": text, "route": "business", "assistant_text": "好的", "elapsed_ms": 428.5,
    }
    args.update(kwargs)
    inputs = {key: args[key] for key in ("session_id", "event_id", "user_text", "normalized_text",
                                         "trigger_type", "mute") if key in args}
    return metrics.record(**args, guide_turn=metrics.begin_guide(**inputs))


def test_turn_metadata_only_in_jsonl_and_both_hub_events(tmp_path):
    bridge = Mock(spec=HubBridge)
    path = tmp_path / "metrics.jsonl"
    metrics = MetricsLogger(log_path=path, hub_bridge=bridge)
    recorded = _record(
        metrics, "我叫张三，带我去前台", session_id="手机13812340000", event_id="李四",
        normalized_text="请带我去前台", assistant_text="王五，您的身份证号码是330100199001011122。",
    )
    dialogue = bridge.push_dialogue_metrics.call_args.args[0]
    nav = bridge.push_nav_request.call_args.args[0]
    assert json.loads(path.read_text(encoding="utf-8")) == recorded
    assert recorded["event_id"] == dialogue["event_id"] != nav["event_id"]
    assert recorded["session_id"] == dialogue["session_id"] == nav["session_id"]
    assert recorded["wakeup_to_first_audio_ms"] is None
    assert dialogue["payload"]["wakeup_to_first_audio_ms"] is None
    assert dialogue["payload"]["total_elapsed_ms"] == 428.5
    serialized = json.dumps([recorded, dialogue, nav], ensure_ascii=False)
    for forbidden in ("张三", "李四", "王五", "13812340000", "330100199001011122",
                      "带我去", "user_text", "normalized_text", "assistant_text"):
        assert forbidden not in serialized


@pytest.mark.parametrize(("value", "expected"), [(0, 0), (155.23, 155.2), (-1, None), (float("nan"), None)])
def test_only_valid_first_audio_samples_are_reported(tmp_path, value, expected):
    bridge = Mock(spec=HubBridge)
    metrics = MetricsLogger(tmp_path / "turns.jsonl", hub_bridge=bridge)
    record = _record(metrics, "你好", wakeup_to_first_audio_ms=value)
    assert record["wakeup_to_first_audio_ms"] == expected
    assert bridge.push_dialogue_metrics.call_args.args[0]["payload"]["wakeup_to_first_audio_ms"] == expected


@pytest.mark.parametrize(("text", "poi", "reply"), [
    ("请带我去自助入住机", "self_checkin", "我会尝试申请带您去自助入住机，请等候确认。"),
    ("您好，带我去二楼会议室", "meeting_stairs", "我会尝试申请带您去二楼会议区指引口，请等候确认。"),
    ("Please guide me to the front desk.", "front_desk",
     "I will request guidance to the Front Desk. Please wait for confirmation."),
    ("フロントまで案内してください。", "front_desk", "フロントまでのご案内を申請します。確認をお待ちください。"),
    ("프런트로 안내해 주세요", "front_desk", "프런트 안내를 요청하겠습니다. 확인을 기다려 주세요."),
])
def test_explicit_guidance_is_idempotent_per_turn(tmp_path, text, poi, reply):
    bridge = Mock(spec=HubBridge)
    metrics = MetricsLogger(tmp_path / "turns.jsonl", hub_bridge=bridge)
    for turn in ("turn_1", "turn_1", "turn_2"):
        _record(metrics, text, event_id=turn, assistant_text=reply)
    first, retry, next_turn = [call.args[0] for call in bridge.push_nav_request.call_args_list]
    assert first["event_id"] == retry["event_id"] != next_turn["event_id"]
    assert first["payload"]["dispatch_requested"] is True
    assert retry["payload"]["dispatch_requested"] is False
    assert next_turn["payload"]["dispatch_requested"] is True
    assert first["payload"]["poi_id"] == poi


@pytest.mark.parametrize(("text", "overrides"), [
    ("前台在哪里", {}), ("请问前台怎么走", {}), ("不要带我去前台", {}),
    ("请带我去电梯口或者前台", {}), ("我想知道“带我去前台”怎么翻译", {}),
    ("带我去前台，如果有空的话", {}), ("带我去充电桩", {}), ("带我去退房", {}),
    ("Do not take me to the front desk.", {}), ("Where is the front desk?", {}),
    ("フロントに案内しないでください", {}), ("프런트로 안내해 주지 마세요", {}),
    ("带我去前台", {"trigger_type": "proactive_vision"}), ("带我去前台", {"event_id": ""}),
    ("带我去前台", {"route": "timeout"}), ("带我去前台", {"reply_succeeded": False}),
    ("带我去前台", {"escalated_to_human": True}), ("带我去前台", {"normalized_text": "带我去电梯"}),
    ("我叫你不要，带我去前台", {}), ("我叫你别再，带我去前台", {}), ("我叫张三，带我去前台", {}),
    ("Take me to 前台", {}), ("带我去front desk", {}), ("带我去前台", {"reply_succeeded": "yes"}),
])
def test_location_hints_never_authorize_motion(tmp_path, text, overrides):
    bridge = Mock(spec=HubBridge)
    metrics = MetricsLogger(tmp_path / "turns.jsonl", hub_bridge=bridge)
    _record(metrics, text, assistant_text="我会尝试申请带您去前台，请等候确认。", **overrides)
    assert bridge.push_nav_request.call_args.args[0]["payload"]["dispatch_requested"] is False


def test_ota_never_forwards_freeform_replies_to_screen_or_webhook():
    manager = OtaReviewManager(webhook_url="")
    queue = manager.subscribe()
    try:
        _, triggered = manager.evaluate_and_trigger(
            session_id="敏感会话", user_text="谢谢", emitted_reply="王五您好", route="business",
        )
        assert triggered
        snapshot = manager.get_snapshot()
        assert snapshot["spoken_text"] == OTA_SPOKEN_SUFFIX["zh"]
        webhook = manager._build_webhook_event(snapshot)
        manual = manager.trigger_screen(trigger_source="王五", spoken_text="王五的个人资料")
        output = queue.get_nowait() + json.dumps([snapshot, webhook, manual], ensure_ascii=False)
        assert "王五" not in output and "敏感会话" not in output
    finally:
        manager.close()


def test_health_does_not_echo_checkin_notes_or_session_id():
    manager = OtaReviewManager(webhook_url="")
    control = DialogueControlState()
    control.handle_checkin_fsm("WAIT_ID", session_id="王五", detail="13812340000")
    server = OtaScreenServer(manager, host="127.0.0.1", port=0, control_state=control)
    server.start()
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{server.port}/api/health", timeout=2) as response:
            event = json.load(response)["last_checkin_event"]
        assert event["state"] == "WAIT_ID"
        assert event["session_id"] != "王五" and event["detail"] is None
        assert control.get_last_checkin_event()["detail"] == "13812340000"
    finally:
        server.stop()
        manager.close()


def test_sdk_entrypoint_suppresses_payloads_and_exceptions(monkeypatch, caplog):
    for module, attrs in {
        "linksoul_agentsdk": "AgentAuthCallback AgentParam AgentSdk IdGenerator",
        "linksoul_agentsdk.passive": "Asr2LlmCallback Asr2LlmResponse AsrVideo2VlmCallback "
                                    "AsrVideo2VlmResponse Audio2LlmCallback Audio2LlmResponse",
        "multilingual_asr": "SenseVoiceAsr extract_sample_rate",
    }.items():
        stub = types.ModuleType(module)
        for key in attrs.split():
            setattr(stub, key, object)
        monkeypatch.setitem(sys.modules, module, stub)
    spec = importlib.util.spec_from_file_location("d_offline_entry", SDK / "main.py")
    entry = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(entry)
    for name in entry._DIALOGUE_LOGGERS | {"linksoul_agentsdk.client"}:
        monkeypatch.setattr(logging.getLogger(name), "filters", [])
    for handler in logging.getLogger().handlers:
        monkeypatch.setattr(handler, "filters", [])
    caplog.set_level(logging.INFO)
    entry._install_dialogue_log_filters()
    secret = "王五13812340000"
    entry.log_conversation(agent_id=secret, event_id=secret, user_text=secret, intent="business",
                           assistant_text=secret, elapsed_ms=25.6)
    for name in ("llm_client", "hotel_extensions", "multilingual_asr", "skill_handler",
                 "scope_router", "linksoul_agentsdk.client", "linksoul_agentsdk.other", "knowledge_retriever"):
        try:
            raise ValueError(secret)
        except ValueError:
            logging.getLogger(name).exception("request body=%s", secret)
    assert secret not in caplog.text
    assert "elapsed_ms=25.6" in caplog.text and "sdk_warning_or_error" in caplog.text
