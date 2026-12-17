"""100% offline tests for local a3u-rag (RAGFlow + Rerank) and Ollama adapters."""

from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SDK_DIR = REPO_ROOT / "modules" / "module_d_dialogue" / "03_hotel_agent_sdk"
if str(SDK_DIR) not in sys.path:
    sys.path.insert(0, str(SDK_DIR))

from app_config import AgentConfig, KnowledgeBaseConfig, LlmModelConfig, load_project_config
from hotel_extensions import UnifiedResponseAdapter
from knowledge_retriever import KnowledgeRetriever
from scope_router import ScopeRouter, ScopeRouterConfig


class _MockRagAndRerankServer:
    """Offline mock HTTP server for RAGFlow /api/v1/retrieval and Rerank /v1/rerank."""

    def __init__(self) -> None:
        self.retrieval_requests: list[dict[str, Any]] = []
        self.rerank_requests: list[dict[str, Any]] = []
        parent = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt: str, *args: Any) -> None:
                return

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0") or "0")
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                if self.path == "/api/v1/retrieval":
                    parent.retrieval_requests.append(payload)
                    ds_ids = payload.get("dataset_ids", [])
                    if ds_ids == ["faq_ds_1"]:
                        chunks = [
                            {
                                "id": "faq_1",
                                "content": "问题：早餐几点开始？\t回答：自助早餐周一至周五07:00-10:00，周末及节假日延长至10:30，位于13楼嘉咖啡西餐厅。",
                                "document_name": None,
                                "document_keyword": "01_中文高频FAQ.xlsx",
                                "similarity": 0.72,
                            },
                            {
                                "id": "faq_low",
                                "content": "Question: 健身房在哪？\nAnswer: 健身房位于13楼。",
                                "document_name": "01_中文高频FAQ.xlsx",
                                "similarity": 0.55,
                            },
                        ]
                    else:
                        chunks = [
                            {
                                "id": "doc_1",
                                "content": "13楼嘉咖啡西餐厅提供每日自助早餐，周末延至10:30。",
                                "document_name": "01_酒店全景与设施指南.md",
                                "similarity": 0.68,
                            }
                        ]
                    resp_obj = {"code": 0, "data": {"chunks": chunks}}
                elif self.path == "/v1/rerank":
                    parent.rerank_requests.append(payload)
                    docs = payload.get("documents", [])
                    results = []
                    for idx, doc in enumerate(docs):
                        if "自助早餐周一至周五" in doc:
                            score = 0.94
                        elif "13楼嘉咖啡西餐厅提供每日自助早餐" in doc:
                            score = 0.81
                        else:
                            score = 0.12
                        results.append({"index": idx, "relevance_score": score})
                    resp_obj = {"results": results}
                else:
                    self.send_response(404)
                    self.end_headers()
                    return

                body = json.dumps(resp_obj).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._httpd.daemon_threads = True
        self.base_url = f"http://127.0.0.1:{self._httpd.server_port}"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()


def test_llm_config_ollama_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    base_payload = {
        "provider": "openai_compatible",
        "base_url": "https://api.deepseek.com/v1",
        "api_key_env": "BUSINESS_LLM_API_KEY",
        "model": "deepseek-flash",
        "temperature": 0.15,
        "max_tokens": 450,
        "timeout_seconds": 6.0,
        "business_timeout_seconds": 12.0,
        "stream": True,
        "extra_body": {"thinking": {"type": "disabled"}},
    }

    default_cfg = LlmModelConfig.from_dict(base_payload)
    assert default_cfg.base_url == "https://api.deepseek.com/v1"
    assert default_cfg.model == "deepseek-flash"
    assert default_cfg.extra_body == {"thinking": {"type": "disabled"}}

    monkeypatch.setenv("HOTEL_LLM_BASE_URL", "http://127.0.0.1:11434/v1")
    monkeypatch.setenv("HOTEL_LLM_MODEL", "qwen3:14b")
    monkeypatch.setenv("HOTEL_LLM_TIMEOUT_SEC", "15.0")
    monkeypatch.setenv("HOTEL_LLM_BUSINESS_TIMEOUT_SEC", "20.0")

    ollama_cfg = LlmModelConfig.from_dict(base_payload)
    assert ollama_cfg.base_url == "http://127.0.0.1:11434/v1"
    assert ollama_cfg.model == "qwen3:14b"
    assert ollama_cfg.timeout_seconds == 15.0
    assert ollama_cfg.business_timeout_seconds == 20.0
    assert ollama_cfg.extra_body == {"reasoning_effort": "none"}

    monkeypatch.setenv("HOTEL_LLM_THINK_MODE", "none")
    no_think_cfg = LlmModelConfig.from_dict(base_payload)
    assert no_think_cfg.extra_body is None


def test_kb_config_ragflow_local_validation_and_agibot_compat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agibot_payload = {
        "enabled": True,
        "api_url": "https://open.agibot.com/api/V1/open-portal/app/retriever/search/agent_kb",
        "context_prompt": "ctx",
        "empty_result": "empty",
        "error_result": "err",
    }
    agibot_cfg = KnowledgeBaseConfig.from_dict(agibot_payload)
    assert agibot_cfg.provider == "agibot"
    assert agibot_cfg.api_url is not None

    monkeypatch.setenv("HOTEL_KB_PROVIDER", "ragflow_local")
    monkeypatch.setenv("RAGFLOW_BASE_URL", "http://127.0.0.1:9380")
    monkeypatch.setenv("RAGFLOW_API_KEY", "test-key")
    monkeypatch.setenv("RAGFLOW_FAQ_DATASET_IDS", "faq1, faq2")
    monkeypatch.setenv("RAGFLOW_DOC_DATASET_IDS", "doc1")
    monkeypatch.setenv("RERANK_BASE_URL", "http://127.0.0.1:11435/v1/rerank")
    monkeypatch.setenv("RERANK_SCORE_THRESHOLD", "0.25")

    local_cfg = KnowledgeBaseConfig.from_dict(
        {
            "enabled": True,
            "context_prompt": "ctx",
            "empty_result": "empty",
            "error_result": "err",
        }
    )
    assert local_cfg.provider == "ragflow_local"
    assert local_cfg.ragflow_faq_dataset_ids == ("faq1", "faq2")
    assert local_cfg.ragflow_doc_dataset_ids == ("doc1",)
    assert local_cfg.rerank_score_threshold == 0.25


def test_knowledge_retriever_ragflow_local_and_rerank() -> None:
    project_cfg = load_project_config(SDK_DIR / "config.json")
    lang_texts = project_cfg["language"]["knowledge_texts"]
    layouts = project_cfg["prompt_layout"]["knowledge"]

    server = _MockRagAndRerankServer()
    try:
        kb_cfg = KnowledgeBaseConfig(
            enabled=True,
            top_k=5,
            rerank=True,
            score_threshold=0.0,
            timeout_seconds=5.0,
            business_timeout_seconds=5.0,
            context_prompt="以下是酒店知识库结果：",
            empty_result="未找到",
            error_result="检索失败",
            provider="ragflow_local",
            ragflow_base_url=server.base_url,
            ragflow_api_key="ragflow-secret-test",
            ragflow_faq_dataset_ids=("faq_ds_1",),
            ragflow_doc_dataset_ids=("doc_ds_1",),
            ragflow_vector_weight=0.6,
            rerank_base_url=f"{server.base_url}/v1/rerank",
            rerank_model="BAAI/bge-reranker-v2-m3",
            rerank_score_threshold=0.5,
        )
        agent = AgentConfig(
            app_id="app",
            app_key="key",
            app_secret="sec",
            agent_code="code",
            sdk_url="wss://example.invalid",
        )
        retriever = KnowledgeRetriever.from_config(kb_cfg, agent, lang_texts, layouts)

        query = "当前问题：早餐几点开始？\n最近对话：\n客人：你好\n迎宾助手：欢迎光临"
        context = retriever.retrieve_context(query)

        assert len(server.retrieval_requests) == 2
        assert server.retrieval_requests[0]["question"] == "早餐几点开始？"
        assert len(server.rerank_requests) == 1
        assert "自助早餐周一至周五07:00-10:00" in context
        assert "13楼嘉咖啡西餐厅提供每日自助早餐" in context
        assert "健身房位于13楼" not in context
        assert "类型：官方问答" in context
    finally:
        server.close()


def test_unified_response_adapter_strips_split_think_citations_and_markdown() -> None:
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


def test_scope_router_tolerates_non_empty_dict_arguments() -> None:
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

    config = ScopeRouterConfig.from_file(SDK_DIR / "config.json")
    router = ScopeRouter(llm_client=_FakeLlm(), config=config)
    result = router.classify("早餐几点", session_id="s1", event_id="e1")
    assert result.route == "business"
