"""Offline tests for pure-cloud CAG Module D startup, isolation, routing and response adapter."""

import json
import os
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

import pytest

from deploy.scripts import deploy_preflight as pf, hotel_qa
from deploy.scripts.dialogue_rehearsal import SDK, _engine_module


APP_FIELDS = ("AGIBOT_APP_ID", "AGIBOT_APP_KEY", "AGIBOT_APP_SECRET")
AI_FIELDS = ("SCOPE_ROUTER_LLM_API_KEY", "GENERAL_CHAT_LLM_API_KEY", "BUSINESS_LLM_API_KEY")


@pytest.fixture
def entry(monkeypatch):
    data = pf.env(SDK / ".env.example")
    assert data["AGIBOT_AGENT_CODE"] == "AI_AGENT_4d183159"
    assert data["HOTEL_SKILL_ISOLATION"] == "true"
    assert data["HOTEL_KB_PROVIDER"] == "inline_context"
    assert data["HOTEL_LLM_BASE_URL"].startswith("https://")
    assert all(data[k] == "" for k in (*APP_FIELDS, *AI_FIELDS, *pf.HOOKS, "HUB_INGEST_TOKEN"))
    data.update(dict.fromkeys((*APP_FIELDS, *AI_FIELDS, "VOLC_ASR_API_KEY"), "offline-fixture"))
    monkeypatch.chdir(SDK)
    with patch.dict(os.environ, data, clear=True), _engine_module() as module:
        module._load_dotenv_if_present = Mock()
        module._install_dialogue_log_filters = Mock()
        module.AgentSdk = Mock()
        module.OtaScreenServer = Mock()
        yield module


def test_startup_has_only_one_passive_callback_and_no_implicit_cloud_hooks(entry, tmp_path):
    os.environ["HOTEL_INPUT_MODE"] = "asr2llm"
    for key in pf.HOOKS:
        os.environ.pop(key, None)
    entry.HotelAsr2LlmCallback = Mock()
    entry.time = SimpleNamespace(sleep=Mock(side_effect=KeyboardInterrupt))
    entry.MetricsLogger = Mock(return_value=entry.MetricsLogger(tmp_path / "turns.jsonl", auto_hub_bridge=False))
    entry.main()
    sdk = entry.AgentSdk.create.return_value
    entry.AgentSdk.create.assert_called_once()
    assert [call[0] for call in sdk.method_calls] == [
        "register_auth", "register_asr2_llm", "initialize", "release",
    ]
    sdk.register_asr2_llm.assert_called_once_with(entry.HotelAsr2LlmCallback.return_value)
    client, engine = entry.HotelAsr2LlmCallback.call_args.args
    assert client is sdk
    bridge = engine.hub_bridge
    assert bridge.dialogue_push_url == bridge.nav_request_url == bridge.ota_webhook_url == ""
    assert entry.OtaScreenServer.call_args.kwargs["host"] == "127.0.0.1"
    entry.OtaScreenServer.return_value.stop.assert_called_once()


@pytest.mark.parametrize("bad", [
    {"HOTEL_SKILL_ISOLATION": "false"},
    {"AGIBOT_AGENT_CODE": "other-agent"}, {"AGIBOT_APP_SECRET": ""},
    {"HOTEL_KB_PROVIDER": "agibot"},
    {"HOTEL_KB_PROVIDER": "ragflow_local"},
    {"HOTEL_KB_PROVIDER": "inline_context", "HOTEL_KB_INLINE_PATH": "config/nonexistent.md"},
    {"HOTEL_LLM_BASE_URL": ""}, {"BUSINESS_LLM_API_KEY": " "},
    {"HOTEL_LLM_BASE_URL": "http://ark.cn-beijing.volces.com/api/v3"},
    {"HOTEL_LLM_BASE_URL": "http://127.0.0.1:11434/v1"},
    {"HOTEL_LLM_BASE_URL": "https://user:pass@ark.cn-beijing.volces.com/api/v3"},
    {"HOTEL_INPUT_MODE": "audio2llm", "VOLC_ASR_API_KEY": ""},
    {"OTA_SCREEN_HOST": "0.0.0.0"},
])
def test_legacy_or_incomplete_env_never_starts_sdk_or_listener(entry, bad):
    os.environ.update(bad)
    with pytest.raises(ValueError) as error:
        entry.main()
    assert "offline-fixture" not in str(error.value)
    entry.OtaScreenServer.assert_not_called()
    entry.AgentSdk.create.assert_not_called()


def test_default_cag_config_is_pure_inline_context(entry, monkeypatch):
    routes = entry.load_reply_route_configs("config.json")
    assert all(r.llm.base_url == "https://ark.cn-beijing.volces.com/api/v3" for r in routes)
    assert all(r.llm.model == "deepseek-v4-1-flash-261214" for r in routes)
    assert all(r.llm.extra_body == {"thinking": {"type": "disabled"}} for r in routes)
    business, = [r for r in routes if r.knowledge_base.enabled]
    assert business.knowledge_base.provider == "inline_context"
    assert business.knowledge_base.inline_knowledge_path == "config/hotel_knowledge_full.md"

    from app_config import KnowledgeBaseConfig, LlmModelConfig

    monkeypatch.setenv("HOTEL_KB_PROVIDER", "ragflow_local")
    with pytest.raises(ValueError, match="inline_context"):
        KnowledgeBaseConfig.from_dict({"enabled": True, "context_prompt": "ctx", "empty_result": "e", "error_result": "err"})

    monkeypatch.setenv("HOTEL_LLM_THINK_MODE", "ollama")
    with pytest.raises(ValueError, match="HOTEL_LLM_THINK_MODE"):
        LlmModelConfig.from_dict({
            "provider": "openai_compatible",
            "base_url": "https://ark.cn-beijing.volces.com/api/v3",
            "api_key_env": "BUSINESS_LLM_API_KEY",
            "model": "deepseek-v4-1-flash-261214",
        })


@pytest.mark.parametrize(("switch", "text", "expected"), [
    (None, "请挥手", "暂时无法执行动作"), ("true", "请跳舞", "暂时无法执行动作"),
    ("", "Wave please", "can't perform actions"), ("0", "手を振って", "動作はできません"),
    ("off", "손을 흔들어 주세요", "동작을 수행할 수 없습니다"), ("flase", "请比心", "暂时无法执行动作"),
])
def test_platform_asr_skill_isolation_replies_without_action_or_false_success(entry, tmp_path, switch, text, expected):
    if switch is None:
        os.environ.pop("HOTEL_SKILL_ISOLATION")
    else:
        os.environ["HOTEL_SKILL_ISOLATION"] = switch
    hub, raw = Mock(), Mock()
    path = tmp_path / "turns.jsonl"
    engine = entry.HotelDialogueEngine(metrics=entry.MetricsLogger(path, hub_bridge=hub))
    engine.scope_router.classify = Mock(return_value=SimpleNamespace(route=entry.ScopeRoute.SKILL))
    engine.skill_handler._select_action = Mock(side_effect=AssertionError("No skill selection during isolation"))
    callback = entry.HotelAsr2LlmCallback(None, engine)
    try:
        callback.on_request("guest", "turn", text, None, raw)
        raw.on_asr_final.assert_not_called()
        assert raw.method_calls[0][0] == "on_interrupt"
        engine.skill_handler._select_action.assert_not_called()
        raw.on_skill.assert_not_called()
        assert expected in "".join(c.args[2] for c in raw.on_llm_item_delta.call_args_list)
        raw.on_llm_item_done.assert_called_once_with("turn", "item")
        raw.on_llm_done.assert_called_once_with("turn")
        event = json.loads(path.read_text(encoding="utf-8"))
        assert event["trigger_type"] == "asr2llm" and event["route"] == "skill"
        assert event["resolved"] is False
        assert hub.push_dialogue_metrics.call_args.args[0]["payload"]["resolved"] is False
        hub.push_nav_request.assert_not_called()
    finally:
        engine.close()


def test_platform_text_corrections_are_stable_across_dictionary_and_120_questions(entry):
    from metrics_logger import detect_language

    corrector = entry.AsrCorrector.from_file()
    assert corrector.normalize("可小馆在几楼？") == "禾小馆在几楼？"
    assert corrector.normalize("由全包厢在几楼？") == "由拳包厢在几楼？"
    assert corrector.normalize("林州会客厅跟科盛厅在几楼？") == "菱舟会客厅跟科圣厅在几楼？"
    assert corrector.normalize("VIP 12有全包厢，在12楼还是三楼？") == "VIP 12由拳包厢，在12楼还是三楼？"
    assert corrector.normalize("林州医院和龙泉包厢") == "林州医院和龙泉包厢"
    mapping = json.loads((SDK / "config/asr_confusion_map.json").read_bytes())
    for target, variants in mapping.items():
        assert corrector.normalize(target) == target
        for variant in variants:
            assert corrector.normalize(variant) == target
    expected = {
        "EVAL-079": ["槜李湖"], "EVAL-080": ["曜大堂吧"], "EVAL-081": ["范蠡湖光"],
        "EVAL-082": ["由拳包厢", "禾兴包厢"], "EVAL-083": ["菱舟会客厅", "科圣厅"],
        "EVAL-084": ["湘家荡"], "EVAL-085": ["马家浜"], "EVAL-086": ["禾小馆", "云禾中餐厅"],
        "EVAL-087": ["梅湾寻幽"], "EVAL-088": ["文虎酱鸭"],
    }
    for case in hotel_qa.load_cases():
        original = case["测试问句"]
        text = corrector.normalize(original)
        assert corrector.normalize(text) == text
        assert detect_language(text) == case["语种"]
        if case["ID"] in expected:
            assert all(name in text for name in expected[case["ID"]])
        else:
            assert text == original


def test_explicit_opt_out_preserves_original_skill_path_with_fake_sdk(entry):
    os.environ["HOTEL_SKILL_ISOLATION"] = "false"
    handler = entry.SkillHandler()
    action = SimpleNamespace(skill_name="type", skill_value="fixture", reply_text="fixture reply")
    handler._select_action = Mock(return_value=(action, None))
    raw = Mock()
    try:
        with patch("skill_handler._build_param", return_value="fixture-param"):
            result = handler.handle("fixture", event_id="turn", item_id="item",
                                    response=entry.UnifiedResponseAdapter(raw, "llm"))
        raw.on_skill.assert_called_once_with("turn", "item", "type", "fixture", "fixture-param")
        assert result.skill_sent and result.assistant_text == "fixture reply"
    finally:
        handler.close()


def test_unified_response_adapter_strips_split_think_citations_and_markdown(entry):
    from hotel_extensions import UnifiedResponseAdapter

    class _FakeRawResponse:
        def __init__(self) -> None:
            self.deltas: list[str] = []
            self.item_done = False
            self.done = False

        def on_interrupt(self, event_id: str, itype: str, tips: str | None) -> None:
            return None

        def on_llm_item_delta(self, event_id: str, item_id: str, delta: str) -> None:
            self.deltas.append(delta)

        def on_llm_item_done(self, event_id: str, item_id: str) -> None:
            self.item_done = True

        def on_llm_done(self, event_id: str) -> None:
            self.done = True

    raw = _FakeRawResponse()
    adapter = UnifiedResponseAdapter(raw, mode="llm")
    adapter.set_before_done_hook(lambda text: f" **欢迎好评** [ID:1] ({len(text)})")

    chunks = [
        "<th",
        "ink>内部推理不应播报</thi",
        "nk>早餐在",
        "**13楼**嘉咖啡##0$$",
        "西餐厅，[ID:",
        "2]时间是07:00",
        "-10:00。",
    ]
    for c in chunks:
        adapter.on_vlm_item_delta("ev1", "it1", c)
    adapter.on_vlm_item_done("ev1", "it1")
    adapter.on_vlm_done("ev1")

    emitted = "".join(raw.deltas)
    assert "<think>" not in emitted
    assert "内部推理" not in emitted
    assert "##0$$" not in emitted
    assert "[ID:" not in emitted
    assert "*" not in emitted
    assert "#" not in emitted
    assert "早餐在13楼嘉咖啡西餐厅，时间是07:00-10:00。" in emitted
    assert "欢迎好评" in emitted
    assert raw.item_done and raw.done


def test_scope_router_tolerates_non_empty_dict_arguments(entry):
    from scope_router import ScopeRouter, ScopeRouterConfig

    class _FakeLlm:
        def build_messages(
            self, text: str, *, history: list[dict[str, str]] | None = None
        ) -> list[dict[str, Any]]:
            return [{"role": "user", "content": text}]

        def complete_message(
            self,
            messages: list[dict[str, Any]],
            *,
            tools: list[dict[str, Any]] | None = None,
            tool_choice: str | dict[str, Any] | None = None,
        ) -> dict[str, Any]:
            return {
                "role": "assistant",
                "tool_calls": [
                    {
                        "type": "function",
                        "function": {
                            "name": "business",
                            "arguments": '{"query": "早餐几点"}',
                        },
                    }
                ],
            }

    config = ScopeRouterConfig.from_file(SDK / "config.json")
    router = ScopeRouter(llm_client=_FakeLlm(), config=config)
    result = router.classify("早餐几点", session_id="s1", event_id="e1")
    assert result.route == "business"
