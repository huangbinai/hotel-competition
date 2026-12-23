from __future__ import annotations

import logging

from base_handler import BaseHandler, HandlerContext
from controlled_policy import build_language_lock_directive
from hotel_extensions import iter_smooth_tts_chunks


logger = logging.getLogger(__name__)


class GeneralChatHandler(BaseHandler):
    """General-chat reply handler."""

    def handle(self, context: HandlerContext) -> str:
        text = context.user_text.strip()
        sent_chunks: list[str] = []

        def send_content(content: str) -> None:
            context.response.on_vlm_item_delta(
                context.event_id,
                context.item_id,
                content,
            )
            sent_chunks.append(content)

        try:
            lang_lock = build_language_lock_directive(text)
            has_build_messages = callable(getattr(self.llm, "build_messages", None))
            messages = self.llm.build_messages(text, history=context.history) if has_build_messages else None
            if messages and messages[0].get("role") == "system":
                messages[0] = {
                    **messages[0],
                    "content": f"{messages[0]['content']}\n{lang_lock}",
                }
            if self.llm.stream_enabled:
                chunks: list[str] = []
                stream_iter = (
                    self.llm.stream_messages(messages)
                    if messages is not None and callable(getattr(self.llm, "stream_messages", None))
                    else self.llm.stream(text, history=context.history)
                )
                for chunk in iter_smooth_tts_chunks(stream_iter):
                    if not chunk or not chunk.strip():
                        continue
                    send_content(chunk)
                    chunks.append(chunk)
                reply_text = "".join(chunks).strip()
                if not reply_text:
                    raise RuntimeError("general chat handler returned empty reply")
            else:
                if messages is not None and callable(getattr(self.llm, "complete_message", None)):
                    message = self.llm.complete_message(messages)
                    content = message.get("content") if isinstance(message, dict) else ""
                    reply_text = content if isinstance(content, str) else ""
                else:
                    reply_text = self.llm(text, history=context.history)
                if not reply_text.strip():
                    raise RuntimeError("general chat handler returned empty reply")
                reply_text = reply_text.strip()
                send_content(reply_text)

            context.response.on_vlm_item_done(context.event_id, context.item_id)
            context.response.on_vlm_done(context.event_id)
            return reply_text.strip()
        except TimeoutError as exc:
            if context.on_reply_failure:
                context.on_reply_failure()
            logger.exception(
                "general_chat_handler_timeout session_id=%s event_id=%s error=%s",
                context.session_id,
                context.event_id,
                exc,
            )
            send_content(self.config.timeout_reply_text)
            context.response.on_vlm_item_done(context.event_id, context.item_id)
            context.response.on_vlm_done(context.event_id)
            return "".join(sent_chunks).strip()
        except Exception as exc:  # noqa: BLE001 - sample handler returns unified fallback.
            if context.on_reply_failure:
                context.on_reply_failure()
            logger.exception(
                "general_chat_handler_failed session_id=%s event_id=%s error=%s",
                context.session_id,
                context.event_id,
                exc,
            )
            if not sent_chunks:
                send_content(self.config.timeout_reply_text)
            context.response.on_vlm_item_done(context.event_id, context.item_id)
            context.response.on_vlm_done(context.event_id)
            return "".join(sent_chunks).strip()
