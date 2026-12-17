from __future__ import annotations

import hashlib
import hmac
import json
import logging
import queue
import random
import re
import string
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, replace
from typing import Any


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class KnowledgeChunk:
    content: str
    question: str | None = None
    answer: str | None = None
    content_type: str | None = None
    filename: str | None = None
    score: float | None = None

    def to_prompt_text(
        self,
        index: int,
        texts: dict[str, str],
        layouts: dict[str, str],
    ) -> str:
        source = self.filename or ""
        score = f"{self.score:.2f}" if self.score is not None else ""
        if self.is_qa:
            return layouts["qa_item"].format(
                index=index,
                type=texts["qa_type"],
                question_label=texts["question_label"],
                question=self.question or "",
                answer_label=texts["answer_label"],
                answer=self.answer or "",
                source_label=texts["source_label"],
                source=source,
                score_label=texts["score_label"],
                score=score,
            )
        return layouts["chunk_item"].format(
            index=index,
            type=texts["chunk_type"],
            content_label=texts["content_label"],
            content=self.content,
            source_label=texts["source_label"],
            source=source,
            score_label=texts["score_label"],
            score=score,
        )

    @property
    def is_qa(self) -> bool:
        return bool(self.question or self.answer)


_QA_EN_PATTERN = re.compile(
    r"^\s*Question\s*:\s*(.+?)\s*(?:\t+|\r?\n)+\s*Answer\s*:\s*(.+)\s*$",
    re.DOTALL | re.IGNORECASE,
)
_QA_ZH_PATTERN = re.compile(
    r"^\s*问题\s*[:：]\s*(.+?)\s*(?:\t+|\r?\n)+\s*(?:答案|回答)\s*[:：]\s*(.+)\s*$",
    re.DOTALL,
)
_CURRENT_QUESTION_PREFIX = "当前问题："
_RECENT_HEADING = "最近对话："
_USER_TURN_PREFIX = "客人："
_PRONOUN_RE = re.compile(
    r"(它|那[里个边儿位家间]|这[里个边儿位家间]|"
    r"\b(?:it|that|there|they|those|them)\b|"
    r"それ|そこ|あれ|あそこ|그것|거기|저기)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class KnowledgeRetriever:
    app_id: str
    app_key: str
    app_secret: str
    agent_code: str
    api_url: str
    context_prompt: str
    language_texts: dict[str, str]
    prompt_layouts: dict[str, str]
    top_k: int = 10
    rerank: bool = True
    check_qa_first: bool = True
    score_threshold: float = 0.0
    timeout_seconds: float = 5.0
    business_timeout_seconds: float = 5.0
    provider: str = "agibot"
    ragflow_base_url: str | None = None
    ragflow_api_key: str | None = None
    ragflow_faq_dataset_ids: tuple[str, ...] = ()
    ragflow_doc_dataset_ids: tuple[str, ...] = ()
    ragflow_vector_weight: float = 0.6
    rerank_base_url: str | None = None
    rerank_model: str = "BAAI/bge-reranker-v2-m3"
    rerank_score_threshold: float | None = None

    @classmethod
    def from_config(
        cls,
        config: Any,
        agent: Any,
        language_texts: dict[str, str],
        prompt_layouts: dict[str, str],
    ) -> "KnowledgeRetriever":
        provider = (getattr(config, "provider", "agibot") or "agibot").strip().lower()
        api_url = getattr(config, "api_url", None) or ""
        if provider == "agibot" and (not isinstance(api_url, str) or not api_url.strip()):
            raise ValueError("knowledge_base.api_url is required when enabled")
        ragflow_base_url = getattr(config, "ragflow_base_url", None)
        ragflow_api_key = getattr(config, "ragflow_api_key", None)
        ragflow_faq_dataset_ids = tuple(getattr(config, "ragflow_faq_dataset_ids", ()) or ())
        ragflow_doc_dataset_ids = tuple(getattr(config, "ragflow_doc_dataset_ids", ()) or ())
        if provider == "ragflow_local":
            if not isinstance(ragflow_base_url, str) or not ragflow_base_url.strip():
                raise ValueError("ragflow_base_url is required when provider=ragflow_local")
            if not isinstance(ragflow_api_key, str) or not ragflow_api_key.strip():
                raise ValueError("ragflow_api_key is required when provider=ragflow_local")
            if not (ragflow_faq_dataset_ids or ragflow_doc_dataset_ids):
                raise ValueError(
                    "ragflow_faq_dataset_ids or ragflow_doc_dataset_ids is required when provider=ragflow_local"
                )
        context_prompt = getattr(config, "context_prompt", None)
        if not isinstance(context_prompt, str) or not context_prompt.strip():
            raise ValueError("knowledge_base.context_prompt is required when enabled")
        return cls(
            app_id=agent.app_id,
            app_key=agent.app_key,
            app_secret=agent.app_secret,
            agent_code=agent.agent_code,
            api_url=api_url,
            context_prompt=context_prompt,
            language_texts=language_texts,
            prompt_layouts=prompt_layouts,
            top_k=getattr(config, "top_k", 10),
            rerank=getattr(config, "rerank", True),
            check_qa_first=getattr(config, "check_qa_first", True),
            score_threshold=getattr(config, "score_threshold", 0.0),
            timeout_seconds=getattr(config, "timeout_seconds", 5.0),
            business_timeout_seconds=getattr(
                config,
                "business_timeout_seconds",
                getattr(config, "timeout_seconds", 5.0),
            ),
            provider=provider,
            ragflow_base_url=ragflow_base_url,
            ragflow_api_key=ragflow_api_key,
            ragflow_faq_dataset_ids=ragflow_faq_dataset_ids,
            ragflow_doc_dataset_ids=ragflow_doc_dataset_ids,
            ragflow_vector_weight=getattr(config, "ragflow_vector_weight", 0.6),
            rerank_base_url=getattr(config, "rerank_base_url", None),
            rerank_model=getattr(config, "rerank_model", "BAAI/bge-reranker-v2-m3"),
            rerank_score_threshold=getattr(config, "rerank_score_threshold", None),
        )

    def retrieve(self, query: str) -> list[KnowledgeChunk]:
        started_at = time.perf_counter()
        returned_count = 0
        succeeded = False
        try:
            chunks = self._retrieve_with_business_timeout(query)
            returned_count = len(chunks)
            succeeded = True
            return chunks
        finally:
            elapsed_ms = (time.perf_counter() - started_at) * 1000
            logger.info(
                "knowledge_retrieval_finished agent_code=%s top_k=%s returned=%s succeeded=%s elapsed_ms=%.2f",
                self.agent_code,
                self.top_k,
                returned_count,
                succeeded,
                elapsed_ms,
            )

    def _retrieve_with_business_timeout(self, query: str) -> list[KnowledgeChunk]:
        result_queue: queue.Queue[tuple[str, Any]] = queue.Queue(maxsize=1)

        def worker() -> None:
            try:
                result_queue.put_nowait(("result", self._retrieve_once(query)))
            except Exception as exc:  # noqa: BLE001 - propagate from worker thread.
                try:
                    result_queue.put_nowait(("error", exc))
                except queue.Full:
                    pass

        thread = threading.Thread(
            target=worker,
            name="knowledge-retrieval-worker",
            daemon=True,
        )
        thread.start()

        try:
            kind, payload = result_queue.get(timeout=self.business_timeout_seconds)
        except queue.Empty as exc:
            logger.info(
                "knowledge_retrieval_business_timeout agent_code=%s top_k=%s business_timeout_seconds=%.2f",
                self.agent_code,
                self.top_k,
                self.business_timeout_seconds,
            )
            raise TimeoutError("Knowledge-base retrieval business timeout") from exc

        if kind == "error":
            raise payload
        return payload

    def _retrieve_once(self, query: str) -> list[KnowledgeChunk]:
        if self.provider == "ragflow_local":
            return self._retrieve_ragflow_local(query)
        body = {
            "agent_code": self.agent_code,
            "query": query,
            "top_k": self.top_k,
            "rerank": self.rerank,
            "check_qa_first": self.check_qa_first,
            "score_threshold": self.score_threshold,
        }
        payload = self._post(body)
        data = payload.get("data")
        if not payload.get("success") or not isinstance(data, list):
            raise RuntimeError(
                f"Knowledge-base search failed: {payload.get('message') or payload}"
            )

        chunks: list[KnowledgeChunk] = []
        for item in data:
            if not isinstance(item, dict):
                continue
            chunk = _parse_chunk(item)
            if chunk is not None:
                chunks.append(chunk)
        return chunks

    def _retrieve_ragflow_local(self, query: str) -> list[KnowledgeChunk]:
        clean_query = _normalize_local_rag_query(query)
        if not clean_query:
            return []

        page_size = max(self.top_k, 8)
        candidates: list[KnowledgeChunk] = []
        if self.ragflow_faq_dataset_ids:
            candidates.extend(
                self._query_ragflow_datasets(
                    clean_query,
                    self.ragflow_faq_dataset_ids,
                    page_size=page_size,
                    is_faq=True,
                )
            )
        if self.ragflow_doc_dataset_ids:
            candidates.extend(
                self._query_ragflow_datasets(
                    clean_query,
                    self.ragflow_doc_dataset_ids,
                    page_size=page_size,
                    is_faq=False,
                )
            )

        candidates = _deduplicate_chunks(candidates)
        if not candidates:
            return []

        if self.rerank and self.rerank_base_url:
            ranked = self._rerank_chunks(clean_query, candidates)
            threshold = (
                self.rerank_score_threshold
                if self.rerank_score_threshold is not None
                else self.score_threshold
            )
        else:
            ranked = sorted(
                candidates,
                key=lambda c: c.score if c.score is not None else -1.0,
                reverse=True,
            )[: self.top_k]
            threshold = self.score_threshold

        return [
            chunk
            for chunk in ranked
            if chunk.score is None or chunk.score >= threshold
        ]

    def _query_ragflow_datasets(
        self,
        query: str,
        dataset_ids: tuple[str, ...],
        *,
        page_size: int,
        is_faq: bool,
    ) -> list[KnowledgeChunk]:
        base = (self.ragflow_base_url or "").rstrip("/")
        url = f"{base}/api/v1/retrieval"
        body = {
            "question": query,
            "dataset_ids": list(dataset_ids),
            "page": 1,
            "page_size": page_size,
            "similarity_threshold": 0.0,
            "vector_similarity_weight": self.ragflow_vector_weight,
        }
        payload = self._post_json(
            url,
            body,
            headers={"Authorization": f"Bearer {self.ragflow_api_key}"},
            service_name="RAGFlow",
        )
        if payload.get("code") != 0:
            raise RuntimeError(
                f"RAGFlow search failed: {payload.get('message') or payload}"
            )
        data = payload.get("data")
        raw_chunks = data.get("chunks") if isinstance(data, dict) else None
        if not isinstance(raw_chunks, list):
            raise RuntimeError(f"RAGFlow returned invalid chunks payload: {payload}")

        chunks: list[KnowledgeChunk] = []
        for item in raw_chunks:
            if not isinstance(item, dict):
                continue
            chunk = _parse_ragflow_chunk(item, is_faq=is_faq)
            if chunk is not None:
                chunks.append(chunk)
        return chunks

    def _rerank_chunks(
        self,
        query: str,
        candidates: list[KnowledgeChunk],
    ) -> list[KnowledgeChunk]:
        payload = self._post_json(
            self.rerank_base_url or "",
            {
                "model": self.rerank_model,
                "query": query,
                "documents": [chunk.content for chunk in candidates],
                "top_n": min(self.top_k, len(candidates)),
            },
            service_name="Rerank",
        )
        results = payload.get("results")
        if not isinstance(results, list):
            raise RuntimeError(f"Rerank returned invalid results: {payload}")

        scores: dict[int, float] = {}
        for item in results:
            if not isinstance(item, dict):
                continue
            idx = item.get("index")
            score = _safe_float(item.get("relevance_score"))
            if isinstance(idx, int) and 0 <= idx < len(candidates) and score is not None:
                scores[idx] = score

        ranked_indices = sorted(scores, key=scores.__getitem__, reverse=True)
        return [
            replace(candidates[idx], score=scores[idx])
            for idx in ranked_indices[: self.top_k]
        ]

    def retrieve_context(self, query: str) -> str:
        chunks = _deduplicate_chunks(self.retrieve(query))
        if not chunks:
            logger.info(
                "knowledge_retrieval_empty agent_code=%s query=%s",
                self.agent_code,
                query,
            )
            return ""

        sections = [self.context_prompt.strip()]
        sections.extend(
            chunk.to_prompt_text(
                index,
                self.language_texts,
                self.prompt_layouts,
            )
            for index, chunk in enumerate(chunks, start=1)
        )
        context = "\n\n".join(sections)
        logger.info(
            "knowledge_retrieval_context agent_code=%s query=%s context=%s",
            self.agent_code,
            query,
            context,
        )
        return context

    def _post(self, body: dict[str, Any]) -> dict[str, Any]:
        path = urllib.parse.urlparse(self.api_url).path
        ts_ms = int(time.time() * 1000)
        nonce = _nonce()
        signature = _sign("POST", path, ts_ms, nonce, self.app_secret)
        return self._post_json(
            self.api_url,
            body,
            headers={
                "X-App-Id": self.app_id,
                "X-App-Key": self.app_key,
                "X-Timestamp": str(ts_ms),
                "X-Nonce": nonce,
                "X-Signature": signature,
            },
            service_name="Knowledge-base",
        )

    def _post_json(
        self,
        url: str,
        body: dict[str, Any],
        *,
        headers: dict[str, str] | None = None,
        service_name: str = "Knowledge-base",
    ) -> dict[str, Any]:
        data = json.dumps(body).encode()
        request = urllib.request.Request(url, data=data, method="POST")
        request.add_header("Content-Type", "application/json")
        if headers:
            for key, value in headers.items():
                request.add_header(key, value)

        try:
            with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                raw_body = response.read().decode()
        except urllib.error.HTTPError as exc:
            raw_body = exc.read().decode()
            raise RuntimeError(
                f"{service_name} HTTP {exc.code}: {raw_body}"
            ) from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"{service_name} request failed: {exc}") from exc

        try:
            payload = json.loads(raw_body)
        except json.JSONDecodeError as exc:
            raise RuntimeError(
                f"{service_name} returned invalid JSON: {raw_body}"
            ) from exc

        if not isinstance(payload, dict):
            raise RuntimeError(f"{service_name} returned non-object JSON: {payload}")
        return payload


def _nonce(length: int = 16) -> str:
    return "".join(random.choices(string.ascii_lowercase + string.digits, k=length))


def _sign(method: str, path: str, ts_ms: int, nonce: str, secret: str) -> str:
    payload = f"{method.upper()}\n{path}\n{ts_ms}\n{nonce}"
    return hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()


def _parse_chunk(item: dict[str, Any]) -> KnowledgeChunk | None:
    content = _clean_text(item.get("content"))
    question = _clean_text(item.get("question"))
    answer = _normalize_answer(item.get("answer"))
    content_type = _clean_text(item.get("content_type")) or _metadata_text(
        item,
        "content_type",
    )
    filename = _clean_text(item.get("filename")) or _metadata_text(item, "filename")
    score = _safe_float(item.get("score"))

    if not content and not question and not answer:
        return None

    return KnowledgeChunk(
        content=content or question or answer or "",
        question=question,
        answer=answer,
        content_type=content_type,
        filename=filename,
        score=score,
    )


def _deduplicate_chunks(chunks: list[KnowledgeChunk]) -> list[KnowledgeChunk]:
    unique_chunks: list[KnowledgeChunk] = []
    seen_content: set[tuple[str, str]] = set()
    for chunk in chunks:
        if chunk.answer:
            key = ("answer", chunk.answer.strip())
        else:
            key = ("content", chunk.content.strip())
        if key in seen_content:
            continue
        seen_content.add(key)
        unique_chunks.append(chunk)
    return unique_chunks


def _normalize_answer(value: Any) -> str | None:
    text = _clean_text(value)
    if not text:
        return None

    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return text

    if isinstance(payload, dict):
        behavior_texts = []
        behaviors = payload.get("behaviors")
        if isinstance(behaviors, list):
            for behavior in behaviors:
                if isinstance(behavior, dict):
                    behavior_text = _clean_text(behavior.get("text"))
                    if behavior_text:
                        behavior_texts.append(behavior_text)
        if behavior_texts:
            return "\n".join(behavior_texts)
        return json.dumps(payload, ensure_ascii=False)

    if isinstance(payload, list):
        return json.dumps(payload, ensure_ascii=False)
    return text


def _metadata_text(item: dict[str, Any], key: str) -> str | None:
    metadata = item.get("metadata")
    if not isinstance(metadata, dict):
        return None
    return _clean_text(metadata.get(key))


def _clean_text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


def _safe_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _normalize_local_rag_query(query: str) -> str:
    stripped = query.strip()
    if not stripped:
        return ""
    if not stripped.startswith(_CURRENT_QUESTION_PREFIX):
        return stripped

    lines = stripped.splitlines()
    current_question = lines[0][len(_CURRENT_QUESTION_PREFIX) :].strip()
    if not current_question:
        return stripped

    if len(current_question) <= 6 or _PRONOUN_RE.search(current_question):
        in_recent = False
        user_turns: list[str] = []
        for line in lines[1:]:
            s = line.strip()
            if s == _RECENT_HEADING:
                in_recent = True
                continue
            if in_recent and s.startswith(_USER_TURN_PREFIX):
                turn_text = s[len(_USER_TURN_PREFIX) :].strip()
                if turn_text:
                    user_turns.append(turn_text)
        if user_turns:
            return f"{user_turns[-1]} {current_question}"
    return current_question


def _parse_ragflow_chunk(
    item: dict[str, Any],
    *,
    is_faq: bool,
) -> KnowledgeChunk | None:
    content = _clean_text(item.get("content"))
    if not content:
        return None
    filename = _clean_text(item.get("document_name")) or _clean_text(
        item.get("document_keyword")
    )
    score = _safe_float(item.get("similarity"))

    question, answer = _extract_qa_pair(content)
    if question and answer:
        return KnowledgeChunk(
            content=content,
            question=question,
            answer=answer,
            content_type="qa",
            filename=filename,
            score=score,
        )

    if is_faq and "\t" in content:
        left, right = content.split("\t", 1)
        q_clean = _clean_text(left)
        a_clean = _clean_text(right)
        if q_clean and a_clean:
            return KnowledgeChunk(
                content=content,
                question=q_clean,
                answer=a_clean,
                content_type="qa",
                filename=filename,
                score=score,
            )

    return KnowledgeChunk(
        content=content,
        content_type="chunk",
        filename=filename,
        score=score,
    )


def _extract_qa_pair(content: str) -> tuple[str | None, str | None]:
    for pattern in (_QA_EN_PATTERN, _QA_ZH_PATTERN):
        match = pattern.match(content)
        if match:
            q_text = _clean_text(match.group(1))
            a_text = _clean_text(match.group(2))
            if q_text and a_text:
                return q_text, a_text
    return None, None
