"""Agent 3 - Chitchat (LangGraph node): friendly non-RAG persona conversation."""
from __future__ import annotations

import logging
import time
from typing import Any, AsyncIterator, Callable, Dict, Optional

from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph

from app.observability import get_observability
from app.observability.evaluations import record_deterministic_live_eval
from app.orchestrator import events
from app.orchestrator.agent_loop import aiter_sync
from app.orchestrator.graph_state import TutorState
from app.orchestrator.memory import ConversationMemory, MemoryItem
from app.orchestrator.router import Route
from app.utils.prompts import GENERAL_CHAT_PROMPT

logger = logging.getLogger(__name__)

CHITCHAT_ERROR_MESSAGE = "Hệ thống đang gặp lỗi, em thử lại sau nhé."


class ChitchatAgent:
    def __init__(self, llm_provider: Callable[[], Any], memory: ConversationMemory) -> None:
        self._llm_provider = llm_provider
        self._memory = memory
        self.graph = self._build_graph()

    async def run_node(self, state: TutorState) -> Dict[str, Any]:
        writer = get_stream_writer()
        obs = get_observability()
        user_input = state["user_input"]
        session_id = state["session_id"]
        user_id = state.get("user_id")
        route = state.get("route")
        trace_id = state.get("trace_id")
        started_at = state.get("started_at") or time.perf_counter()

        try:
            llm = self._llm_provider()
            writer(events.status("💬 Thầy đang trả lời em..."))
            prompt = GENERAL_CHAT_PROMPT.format(user_input=user_input)
            parts = []
            with obs.observation("chitchat_agent", as_type="agent", input={"user_input": user_input}) as span:
                async for chunk in aiter_sync(iter(llm.stream_content(prompt, use_stream_config=True))):
                    if chunk:
                        parts.append(chunk)
                        writer(events.text(chunk))
                answer = "".join(parts)
                span.update(output={"chars": len(answer)})

            await self._memory.remember(
                session_id, user_id, [MemoryItem("user", user_input), MemoryItem("assistant", answer)]
            )
            record_deterministic_live_eval(
                obs=obs,
                trace_id=trace_id,
                trace_context=obs.current_trace_context(),
                session_id=session_id,
                intent="CHITCHAT",
                latency_ms=(time.perf_counter() - started_at) * 1000,
                router_fallback=bool(route and route.meta.get("fallback")),
                answer=answer,
            )
            return {"final_answer": answer}
        except Exception as e:  # noqa: BLE001
            logger.error("Chitchat agent error: %s", e, exc_info=True)
            writer(events.error(CHITCHAT_ERROR_MESSAGE))
            return {"error": str(e)}

    def _build_graph(self):
        builder = StateGraph(TutorState)
        builder.add_node("chitchat_reply", self.run_node)
        builder.add_edge(START, "chitchat_reply")
        builder.add_edge("chitchat_reply", END)
        return builder.compile()

    async def stream(
        self, user_input: str, session_id: str, user_id: Optional[str], route: Optional[Route] = None
    ) -> AsyncIterator[str]:
        initial: TutorState = {
            "user_input": user_input,
            "session_id": session_id,
            "user_id": user_id,
            "route": route,
            "started_at": time.perf_counter(),
        }
        try:
            async for chunk in self.graph.astream(initial, stream_mode="custom"):
                yield chunk
        except Exception as e:  # noqa: BLE001
            logger.error("Chitchat agent error: %s", e, exc_info=True)
            yield events.error(CHITCHAT_ERROR_MESSAGE)
