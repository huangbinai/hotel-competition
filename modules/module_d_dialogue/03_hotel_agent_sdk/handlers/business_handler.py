from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable

from app_config import ReplyRouteConfig
from base_handler import BaseHandler, HandlerContext
from controlled_policy import (
    build_controlled_system_appendix,
    build_language_lock_directive,
    fallback_reply_for_policies,
    has_emergency_policy,
    match_controlled_policies,
)
from hotel_extensions import iter_smooth_tts_chunks
from llm_client import LlmClient


logger = logging.getLogger(__name__)


class BusinessHandler(BaseHandler):
    """Hotel business reply handler backed by pure-cloud CAG (inline_context)."""

    def __init__(
        self,
        config: ReplyRouteConfig,
        llm: LlmClient | None = None,
        inline_knowledge_text: str | None = None,
    ) -> None:
        super().__init__(config, llm)
        self._inline_knowledge_text: str = ""
        if inline_knowledge_text is not None:
            text = inline_knowledge_text.strip()
            if not text:
                raise ValueError("Inline hotel knowledge text must not be empty")
            self._inline_knowledge_text = text
            return
        kb_cfg = config.knowledge_base
        if kb_cfg.enabled:
            raw_path = getattr(kb_cfg, "inline_knowledge_path", None) or "config/hotel_knowledge_full.md"
            kb_path = Path(raw_path)
            if not kb_path.is_absolute():
                kb_path = Path(__file__).resolve().parents[1] / kb_path
            text = kb_path.read_text(encoding="utf-8").strip()
            if not text:
                raise ValueError(f"Inline hotel knowledge file is empty: {kb_path}")
            self._inline_knowledge_text = text
            logger.info("inline_knowledge_loaded chars=%d path=%s", len(text), kb_path)

    def _inline_system_content(self, base_system: str) -> str:
        return (
            f"{base_system}\n\n"
            "<hotel_knowledge>\n"
            f"{self._inline_knowledge_text}\n"
            "</hotel_knowledge>"
        )

    def build_warmup_messages(self) -> list[dict[str, Any]] | None:
        if not getattr(self, "_inline_knowledge_text", ""):
            return None
        messages = self.llm.build_messages("hi")
        if messages and messages[0].get("role") == "system":
            messages[0] = {
                **messages[0],
                "content": self._inline_system_content(str(messages[0]["content"])),
            }
        return messages

    def handle(self, context: HandlerContext) -> str:
        text = context.user_text.strip()
        matched_policies = match_controlled_policies(text)
        sent_chunks: list[str] = []

        def send_content(content: str) -> None:
            context.response.on_vlm_item_delta(
                context.event_id,
                context.item_id,
                content,
            )
            sent_chunks.append(content)

        try:
            messages = self.llm.build_messages(text, history=context.history)
            dynamic_additions = [build_language_lock_directive(text)]
            if matched_policies:
                dynamic_additions.append(build_controlled_system_appendix(matched_policies))
            if context.guide_ack and not has_emergency_policy(matched_policies):
                # This optional wording comes from D's POI catalog, never from a guest or a knowledge file.
                dynamic_additions.append(
                    "仅当本轮可以为客人申请带路时，完整回复以下原句，不加其他正文。"
                    "这只表示尝试申请，不代表机器人已接受。拒绝或不确定时请正常说明，不要使用原句。\n"
                    + context.guide_ack
                )

            if getattr(self, "_inline_knowledge_text", ""):
                # Keep messages[0] byte-identical across all turns and languages for Prefix Cache hits.
                if messages and messages[0].get("role") == "system":
                    messages[0] = {
                        **messages[0],
                        "content": self._inline_system_content(str(messages[0]["content"])),
                    }
                if messages and messages[-1].get("role") == "user":
                    messages[-1] = {
                        **messages[-1],
                        "content": "\n".join(dynamic_additions) + "\n\n" + str(messages[-1].get("content", "")),
                    }
            elif messages and messages[0].get("role") == "system":
                messages[0] = {
                    **messages[0],
                    "content": messages[0]["content"] + "\n" + "\n".join(dynamic_additions),
                }

            reply_text = self._send_model_reply(
                context,
                messages,
                send_content,
            )

            context.response.on_vlm_item_done(context.event_id, context.item_id)
            context.response.on_vlm_done(context.event_id)
            return reply_text.strip()
        except TimeoutError as exc:
            if context.on_reply_failure:
                context.on_reply_failure()
            logger.exception(
                "business_handler_timeout session_id=%s event_id=%s error=%s",
                context.session_id,
                context.event_id,
                exc,
            )
            fallback_text = fallback_reply_for_policies(matched_policies, text) or self.config.timeout_reply_text
            send_content(fallback_text)
            context.response.on_vlm_item_done(context.event_id, context.item_id)
            context.response.on_vlm_done(context.event_id)
            return "".join(sent_chunks).strip()
        except Exception as exc:  # noqa: BLE001 - sample handler uses one fallback.
            if context.on_reply_failure:
                context.on_reply_failure()
            logger.exception(
                "business_handler_failed session_id=%s event_id=%s error=%s",
                context.session_id,
                context.event_id,
                exc,
            )
            if not sent_chunks:
                fallback_text = fallback_reply_for_policies(matched_policies, text) or self.config.timeout_reply_text
                send_content(fallback_text)
            context.response.on_vlm_item_done(context.event_id, context.item_id)
            context.response.on_vlm_done(context.event_id)
            return "".join(sent_chunks).strip()

    def _send_model_reply(
        self,
        context: HandlerContext,
        messages: list[dict[str, Any]],
        send_content: Callable[[str], None],
    ) -> str:
        del context
        if self.llm.stream_enabled:
            reply_text = "".join(
                iter_smooth_tts_chunks(self.llm.stream_messages(messages))
            ).strip()
        else:
            reply_text = _message_content(self.llm.complete_message(messages))
        if not reply_text:
            raise RuntimeError("business handler returned empty reply")
        send_content(reply_text)
        return reply_text


def _message_content(message: dict[str, Any]) -> str:
    content = message.get("content")
    if not isinstance(content, str) or not content.strip():
        raise RuntimeError("business model returned empty content")
    return content.strip()
