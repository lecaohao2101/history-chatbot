"""Agent 4 - Image (LangGraph node): draws a historical illustration grounded in the textbook.

It can run alone ("vẽ hình trận Bạch Đằng" = "draw the Battle of Bach Dang"), after another agent (plan ["QA", "IMAGE"]) or be added automatically
after a long QA answer. When a previous agent already retrieved textbook passages it reuses them (shared state),
otherwise it retrieves its own. Needs ENABLE_IMAGE_GENERATION=1; otherwise it says so politely.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any, Callable, Dict, List, Optional


from app.observability import get_observability
from app.orchestrator import events
from app.orchestrator.agent_loop import execute_tool
from app.orchestrator.graph_state import TutorState
from app.orchestrator.llm_types import FunctionCall, ToolSpec
from app.orchestrator.memory import ConversationMemory, MemoryItem
from app.orchestrator.parallel import get_writer
from app.orchestrator.tools import RETRIEVE_TOOL_NAME, format_documents, make_retrieve_tool
from app.utils.config import LIMIT_WORD_COUNT_GENERATE_IMAGE
from app.utils.prompts import IMAGE_GENERATION_PROMPT

logger = logging.getLogger(__name__)

IMAGE_KEYWORDS = ["trận chiến", "diễn biến", "cuộc chiến", "diễn ra", "chiến dịch", "khởi nghĩa", "trận đánh"]
IMAGE_CONTEXT_CHARS = 1500

DISABLED_MESSAGE = "🖼️ Tính năng vẽ hình minh họa đang tắt trên hệ thống này, em thử hỏi thầy bằng chữ nhé!"
NO_DOCS_MESSAGE = "🖼️ Thầy không tìm thấy tư liệu trong sách giáo khoa để vẽ hình này. Em nêu cụ thể sự kiện giúp thầy nhé!"
FAILED_MESSAGE = "🖼️ Thầy chưa vẽ được hình lúc này, em thử lại sau nhé!"


def image_enabled() -> bool:
    return os.getenv("ENABLE_IMAGE_GENERATION") == "1"


def should_auto_illustrate(user_input: str, answer: str) -> bool:
    """Long or 'battle-like' answers get an illustration without the student asking for it."""
    force = any(k in (user_input or "").lower() for k in IMAGE_KEYWORDS)
    return force or len((answer or "").split()) > LIMIT_WORD_COUNT_GENERATE_IMAGE


class ImageAgent:
    def __init__(
        self,
        llm_provider: Callable[[], Any],
        memory: ConversationMemory,
        retrieve_tool: Optional[ToolSpec] = None,
        enabled: Callable[[], bool] = image_enabled,
    ) -> None:
        self._llm_provider = llm_provider
        self._memory = memory
        self._retrieve_tool = retrieve_tool or make_retrieve_tool()
        self.enabled = enabled

    async def _generate(self, llm: Any, user_input: str, context: str) -> Optional[tuple[str, str]]:
        try:
            prompt_resp = await asyncio.to_thread(
                llm.generate_content,
                IMAGE_GENERATION_PROMPT.format(user_input=user_input, context=context[:IMAGE_CONTEXT_CHARS]),
            )
            image_prompt = (prompt_resp.text or "").strip()
            return await asyncio.to_thread(llm.generate_image, image_prompt)
        except Exception as e:  # noqa: BLE001
            logger.error("Image task error: %s", e)
            return None

    async def _documents(self, state: TutorState, query: str) -> List[Dict[str, Any]]:
        """Reuse the passages found by the previous agent, or retrieve our own."""
        shared = state.get("docs")
        if state.get("step", 0) > 0 and shared:
            return list(shared)
        writer = get_writer()
        writer(events.status("🔎 Thầy đang tra cứu sách giáo khoa..."))
        call = FunctionCall(RETRIEVE_TOOL_NAME, {"query": query, "limit": 6})
        result = await execute_tool({self._retrieve_tool.name: self._retrieve_tool}, call)
        return list(result.get("documents") or [])

    async def run_node(self, state: TutorState) -> Dict[str, Any]:
        writer = get_writer()
        obs = get_observability()
        user_input = state["user_input"]
        session_id = state["session_id"]
        user_id = state.get("user_id")
        trace_id = state.get("trace_id")
        route = state.get("route")
        first = state.get("step", 0) == 0
        auto = bool(state.get("auto_image"))
        started = time.perf_counter()
        user_item = [MemoryItem("user", user_input)] if first else []  # earlier agents saved it otherwise

        async def say(message: str) -> Dict[str, Any]:
            writer(events.text(message))
            await self._memory.remember(session_id, user_id, [*user_item, MemoryItem("assistant", message)])
            return {"final_answer": message}

        try:
            if not self.enabled():
                return await say(DISABLED_MESSAGE)

            llm = self._llm_provider()
            topic = ((route.topic if route else "") or "").strip() or user_input
            writer(events.status("🖼️ Thầy đang chuẩn bị hình minh họa cho em..."))
            with obs.observation("image_agent", as_type="agent", input={"topic": topic, "auto": auto}) as span:
                docs = await self._documents(state, topic)
                if not docs:
                    span.update(output={"generated": False, "reason": "no_docs"})
                    return {} if auto else await say(NO_DOCS_MESSAGE)

                writer(events.status("🎨 Thầy đang vẽ hình, em đợi một chút nhé..."))
                # After another agent, describe the topic plus the start of its answer, not the whole compound request.
                subject = user_input if first else f"{topic}. {state.get('final_answer') or ''}"[:600]
                image = await self._generate(llm, subject, format_documents(docs, IMAGE_CONTEXT_CHARS))
                generated = image is not None
                span.update(output={"generated": generated, "docs": len(docs)})

            obs.record_score(
                trace_id=trace_id,
                name="image_generated",
                value=1.0 if generated else 0.0,
                data_type="BOOLEAN",
                session_id=session_id,
                metadata={"latency_ms": round((time.perf_counter() - started) * 1000, 1), "auto": auto},
            )
            if image is None:
                return {} if auto else await say(FAILED_MESSAGE)

            mime_type, data = image
            writer(events.image(mime_type, data))
            await self._memory.remember(
                session_id,
                user_id,
                [
                    *user_item,
                    MemoryItem(
                        "assistant",
                        f'<img src="data:{mime_type};base64,{data}" class="chat-image"/>',
                        "image",
                        {"mime_type": mime_type, "data": data},
                    ),
                ],
            )
            return {}
        except Exception as e:  # noqa: BLE001 - an illustration must never break the turn
            logger.error("Image agent error: %s", e, exc_info=True)
            if not auto:
                writer(events.text(FAILED_MESSAGE))
            return {}
