"""M8.31 offline tests. Use only the public template, fake SDK and in-memory AI responses."""

import json
import os
from threading import Lock
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from deploy.scripts import deploy_preflight as pf
from deploy.scripts.dialogue_rehearsal import SDK, _engine_module


APP_FIELDS = ("AGIBOT_APP_ID", "AGIBOT_APP_KEY", "AGIBOT_APP_SECRET")
AI_FIELDS = ("SCOPE_ROUTER_LLM_API_KEY", "GENERAL_CHAT_LLM_API_KEY", "BUSINESS_LLM_API_KEY",
             "RAGFLOW_API_KEY")
DATASETS = ("RAGFLOW_FAQ_DATASET_IDS", "RAGFLOW_DOC_DATASET_IDS")


@pytest.fixture
def entry(monkeypatch):
    data = pf.env(SDK / ".env.example")
    assert data["AGIBOT_AGENT_CODE"] == "AI_AGENT_4d183159"
    assert data["HOTEL_SKILL_ISOLATION"] == "true"
    assert all(data[k] == "" for k in (*APP_FIELDS, *AI_FIELDS, *DATASETS, *pf.HOOKS, "HUB_INGEST_TOKEN"))
    data.update(dict.fromkeys((*APP_FIELDS, *AI_FIELDS), "offline-fixture"))
    data.update(RAGFLOW_FAQ_DATASET_IDS="test-faq", RAGFLOW_DOC_DATASET_IDS="test-doc")
    monkeypatch.chdir(SDK)
    with patch.dict(os.environ, data, clear=True), _engine_module() as module:
        module._load_dotenv_if_present = Mock()
        module._install_dialogue_log_filters = Mock()
        module.AgentSdk = Mock()
        module.OtaScreenServer = Mock()
        module.SenseVoiceAsr = Mock()
        yield module


def test_startup_has_only_one_passive_callback_and_no_implicit_cloud_hooks(entry, tmp_path):
    for key in pf.HOOKS:
        os.environ.pop(key)
    entry.HotelAudio2LlmCallback = Mock()
    entry.time = SimpleNamespace(sleep=Mock(side_effect=KeyboardInterrupt))
    entry.MetricsLogger = Mock(return_value=entry.MetricsLogger(tmp_path / "turns.jsonl", auto_hub_bridge=False))
    entry.main()
    sdk = entry.AgentSdk.create.return_value
    entry.AgentSdk.create.assert_called_once()
    assert [call[0] for call in sdk.method_calls] == [
        "register_auth", "register_audio2_llm", "initialize", "release",
    ]
    sdk.register_audio2_llm.assert_called_once_with(entry.HotelAudio2LlmCallback.return_value)
    client, engine, asr = entry.HotelAudio2LlmCallback.call_args.args
    assert client is sdk and asr is entry.SenseVoiceAsr.return_value
    bridge = engine.hub_bridge
    assert bridge.dialogue_push_url == bridge.nav_request_url == bridge.ota_webhook_url == ""
    assert entry.OtaScreenServer.call_args.kwargs["host"] == "127.0.0.1"
    entry.OtaScreenServer.return_value.stop.assert_called_once()


@pytest.mark.parametrize("bad", [
    {"AGIBOT_AGENT_CODE": "other-agent"}, {"AGIBOT_APP_SECRET": ""},
    {"HOTEL_KB_PROVIDER": "agibot"}, {"RAGFLOW_API_KEY": ""},
    {"RAGFLOW_DOC_DATASET_IDS": " ,", "RAGFLOW_FAQ_DATASET_IDS": ""},
    {"HOTEL_LLM_BASE_URL": ""}, {"BUSINESS_LLM_API_KEY": " "},
    {"RAGFLOW_BASE_URL": "http://127.0.0.1.other.invalid:9380"},
    {"RERANK_BASE_URL": "http://offline-fixture@127.0.0.1:11435/v1/rerank"},
    {"HOTEL_LLM_BASE_URL": "http://127.0.0.1:offline-fixture"},
    {"OTA_SCREEN_HOST": "0.0.0.0"},
])
def test_legacy_or_incomplete_env_never_starts_sdk_or_listener(entry, bad):
    os.environ.update(bad)
    with pytest.raises(ValueError) as error:
        entry.main()
    assert "offline-fixture" not in str(error.value)
    entry.OtaScreenServer.assert_not_called()
    entry.SenseVoiceAsr.assert_not_called()
    entry.AgentSdk.create.assert_not_called()


def test_local_ai_uses_only_configured_datasets_and_separate_rerank(entry):
    from knowledge_retriever import KnowledgeRetriever

    routes = entry.load_reply_route_configs("config.json")
    assert all(r.llm.base_url == "http://127.0.0.1:11434/v1" for r in routes)
    business, = [r for r in routes if r.knowledge_base.enabled]
    kb = KnowledgeRetriever.from_config(business.knowledge_base, business.agent,
                                        business.language.knowledge_texts, business.prompt_layout.knowledge)
    requests = []

    def post(url, body, *, service_name, **kwargs):
        requests.append((service_name, url, body.get("dataset_ids")))
        if service_name == "Rerank":
            assert len(body["documents"]) == 2
            return {"results": [{"index": 1, "relevance_score": 1.0}]}
        return {"code": 0, "data": {"chunks": [{"content": body["dataset_ids"][0], "similarity": 0.8}]}}

    with patch.object(KnowledgeRetriever, "_post_json", side_effect=post):
        chunks = kb._retrieve_once("前台在哪里")
    assert [item.content for item in chunks] == ["test-doc"]
    assert requests == [
        ("RAGFlow", "http://127.0.0.1:9380/api/v1/retrieval", ["test-faq"]),
        ("RAGFlow", "http://127.0.0.1:9380/api/v1/retrieval", ["test-doc"]),
        ("Rerank", "http://127.0.0.1:11435/v1/rerank", None),
    ]


@pytest.mark.parametrize(("switch", "text", "expected"), [
    (None, "请挥手", "暂时无法执行动作"), ("true", "请跳舞", "暂时无法执行动作"),
    ("", "Wave please", "can't perform actions"), ("0", "手を振って", "動作はできません"),
    ("off", "손을 흔들어 주세요", "동작을 수행할 수 없습니다"), ("flase", "请比心", "暂时无法执行动作"),
])
def test_audio_skill_isolation_replies_without_action_or_false_success(entry, tmp_path, switch, text, expected):
    if switch is None:
        os.environ.pop("HOTEL_SKILL_ISOLATION")
    else:
        os.environ["HOTEL_SKILL_ISOLATION"] = switch
    hub, raw = Mock(), Mock()
    path = tmp_path / "turns.jsonl"
    engine = entry.HotelDialogueEngine(metrics=entry.MetricsLogger(path, hub_bridge=hub))
    engine.scope_router.classify = Mock(return_value=SimpleNamespace(route=entry.ScopeRoute.SKILL))
    engine.skill_handler._select_action = Mock(side_effect=AssertionError("No skill selection during isolation"))
    audio = object.__new__(entry.HotelAudio2LlmCallback)
    audio._engine, audio._lock, audio._buffers, audio._asr = engine, Lock(), {}, Mock()
    audio._asr.transcribe_pcm.return_value = (text, "", 0)
    entry.extract_sample_rate = Mock(return_value=16000)
    try:
        for flag, buf in enumerate((b"ab", b"cd", b"ef")):
            audio.on_request("guest", "turn", flag, buf, None, raw)
        audio._asr.transcribe_pcm.assert_called_once_with(b"abcdef", sample_rate=16000)
        raw.on_asr_final.assert_called_once_with("turn", text)
        engine.skill_handler._select_action.assert_not_called()
        raw.on_skill.assert_not_called()
        assert expected in "".join(c.args[2] for c in raw.on_llm_item_delta.call_args_list)
        raw.on_llm_item_done.assert_called_once_with("turn", "item")
        raw.on_llm_done.assert_called_once_with("turn")
        event = json.loads(path.read_text(encoding="utf-8"))
        assert event["trigger_type"] == "audio2llm" and event["route"] == "skill"
        assert event["resolved"] is False
        assert hub.push_dialogue_metrics.call_args.args[0]["payload"]["resolved"] is False
        hub.push_nav_request.assert_not_called()
    finally:
        engine.close()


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
