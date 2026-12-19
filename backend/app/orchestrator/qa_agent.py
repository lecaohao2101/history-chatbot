"""Agent 1 - RAG QA (LangGraph ReAct subgraph): Thought/Action/Observation loop with ``retrieve_documents``."""
from __future__ import annotations

import logging
import time
from typing import Any, AsyncIterator, Callable, Dict, List, Literal, Optional

from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph

from app.observability import get_observability
from app.observability.evaluations import (
    record_deterministic_live_eval,
    schedule_llm_judge_live_eval,
)
from app.orchestrator import events
from app.orchestrator.agent_loop import ToolCallRecord, aiter_sync, execute_tool
from app.orchestrator.graph_state import QAState
from app.orchestrator.llm_types import FunctionCall, LLMTurn, ModelMsg, ToolMsg, ToolSpec, UserMsg
from app.orchestrator.memory import ConversationMemory, MemoryItem
from app.orchestrator.router import Route
from app.orchestrator.tools import (
    RETRIEVE_TOOL_NAME,
    collect_documents,
    format_documents,
    make_retrieve_tool,
)
from app.utils.config import MODEL_TOOL_CALL, QA_MAX_TOOL_ROUNDS
from app.utils.prompts import (
    QA_AGENT_SYSTEM_PROMPT,
    QA_ANSWER_FROM_DOCS_PROMPT,
    QA_FINAL_ROUND_NOTE,
    QA_USER_PROMPT,
)

logger = logging.getLogger(__name__)

NO_ANSWER_MESSAGE = "🔍 Thầy chưa tìm được câu trả lời cho câu hỏi này. Em hỏi cụ thể hơn giúp thầy nhé!"
QA_ERROR_MESSAGE = "Hệ thống đang gặp lỗi, em thử lại sau nhé."
MIN_NEW_CHUNKS_TO_REQUERY = 2  # a repeated search must add at least this many unseen chunks to justify another round


def _json_safe_args(args: Any) -> Dict[str, Any]:
    return dict(args) if isinstance(args, dict) else {}


class QAAgent:
    def __init__(
        self,
        llm_provider: Callable[[], Any],
        memory: ConversationMemory,
        retrieve_tool: Optional[ToolSpec] = None,
        max_tool_rounds: int = QA_MAX_TOOL_ROUNDS,
    ) -> None:
        self._llm_provider = llm_provider
        self._memory = memory
        self._retrieve_tool = retrieve_tool or make_retrieve_tool()
        self._max_tool_rounds = max_tool_rounds
        self.graph = self._build_graph()

    def _build_graph(self):
        tools_by_name = {self._retrieve_tool.name: self._retrieve_tool}

        async def qa_prepare(state: QAState) -> Dict[str, Any]:
            writer = get_stream_writer()
            try:
                llm = state.get("llm") or self._llm_provider()
                history = state.get("history")
                if history is None:
                    history = await self._memory.history_text(state["session_id"], state.get("user_id"))
                writer(events.status("🔍 Thầy đang tìm tài liệu cho em..."))
                prompt = QA_USER_PROMPT.format(history_str=history or "(chưa có)", user_input=state["user_input"])
                return {
                    "llm": llm,
                    "history": history,
                    "messages": [UserMsg(prompt)],
                    "records": [],
                    "pending_calls": [],
                    "pending_forced": False,
                    "rounds": 0,
                    "model_turns": 0,
                    "forced": False,
                    "answer_parts": [],
                    "done": False,
                    "error": None,
                }
            except Exception as e:  # noqa: BLE001
                logger.error("QA agent error: %s", e, exc_info=True)
                writer(events.error(QA_ERROR_MESSAGE))
                return {"error": str(e), "done": True}

        async def qa_reason(state: QAState) -> Dict[str, Any]:
            writer = get_stream_writer()
            obs = get_observability()
            llm = state["llm"]
            rounds = state.get("rounds", 0)
            model_turns = state.get("model_turns", 0) + 1
            messages = list(state.get("messages") or [])
            answer_parts = list(state.get("answer_parts") or [])

            tools_now = [self._retrieve_tool] if rounds < self._max_tool_rounds else []
            buffering = rounds == 0 and bool(tools_now)
            # Tool budget spent: the model has to answer now. Without this note Gemini keeps trying to call the
            # (no longer declared) tool and returns no text at all, which used to end in the "no answer" message.
            system_prompt = QA_AGENT_SYSTEM_PROMPT if tools_now else QA_AGENT_SYSTEM_PROMPT + QA_FINAL_ROUND_NOTE

            try:
                with obs.observation(
                    f"qa_agent.react_reason_{model_turns}",
                    as_type="agent",
                    input={"round": rounds, "tools_available": [t.name for t in tools_now]},
                ) as span:
                    all_text: List[str] = []
                    turn: Optional[LLMTurn] = None
                    if buffering and MODEL_TOOL_CALL:
                        stream = llm.stream_with_tools(messages, tools_now, system_prompt, model=MODEL_TOOL_CALL)
                    else:
                        stream = llm.stream_with_tools(messages, tools_now, system_prompt)

                    async for kind, value in aiter_sync(stream):
                        if kind == "text":
                            all_text.append(value)
                            if not buffering:
                                answer_parts.append(value)
                                writer(events.text(value))
                        elif kind == "turn":
                            turn = value

                    docs_so_far = collect_documents(state.get("records") or [])
                    if not tools_now and not "".join(all_text).strip() and docs_so_far:
                        # Still no text (the model asked for the tool anyway): answer from the retrieved passages in a
                        # fresh, self-contained prompt that has no function-call history to imitate.
                        logger.warning(
                            "qa final turn returned no text (ignored_calls=%d); answering from %d retrieved passages",
                            len(turn.function_calls) if turn else 0, len(docs_so_far),
                        )
                        retry_prompt = QA_ANSWER_FROM_DOCS_PROMPT.format(
                            history_str=state.get("history") or "(chưa có)",
                            user_input=state["user_input"],
                            context=format_documents(docs_so_far, 12000),
                        )
                        async for kind, value in aiter_sync(
                            llm.stream_with_tools([UserMsg(retry_prompt)], [], system_prompt)
                        ):
                            if kind == "text":
                                all_text.append(value)
                                answer_parts.append(value)
                                writer(events.text(value))
                            elif kind == "turn":
                                turn = value
                        span.update(metadata={"final_turn_retry": True})

                    if turn is None:
                        turn = LLMTurn(text="".join(all_text))

                    calls = list(turn.function_calls) if tools_now else []
                    if calls:
                        messages.append(ModelMsg(turn))
                        span.update(output={"action": "tool_calls", "calls": [c.name for c in calls]})
                        return {
                            "messages": messages,
                            "model_turns": model_turns,
                            "pending_calls": calls,
                            "pending_forced": False,
                            "answer_parts": answer_parts,
                            "done": False,
                        }

                    if buffering:
                        forced_call = FunctionCall(RETRIEVE_TOOL_NAME, {"query": state["user_input"]})
                        messages.append(ModelMsg(LLMTurn(text="", function_calls=[forced_call])))
                        span.update(output={"action": "forced_retrieval", "query": state["user_input"]})
                        return {
                            "messages": messages,
                            "model_turns": model_turns,
                            "pending_calls": [forced_call],
                            "pending_forced": True,
                            "forced": True,
                            "answer_parts": answer_parts,
                            "done": False,
                        }

                    span.update(output={"action": "final_answer", "chars": len("".join(answer_parts))})
                    return {
                        "messages": messages,
                        "model_turns": model_turns,
                        "pending_calls": [],
                        "pending_forced": False,
                        "answer_parts": answer_parts,
                        "done": True,
                    }
            except Exception as e:  # noqa: BLE001
                logger.error("QA agent error: %s", e, exc_info=True)
                writer(events.error(QA_ERROR_MESSAGE))
                return {"error": str(e), "done": True}

        async def qa_tools(state: QAState) -> Dict[str, Any]:
            writer = get_stream_writer()
            messages = list(state.get("messages") or [])
            records = list(state.get("records") or [])
            calls = list(state.get("pending_calls") or [])
            was_forced = bool(state.get("pending_forced"))
            results: List[tuple[str, Dict[str, Any]]] = []
            known_before = len(collect_documents(records))

            try:
                for call in calls:
                    writer(events.status("🔎 Thầy đang tra cứu sách giáo khoa..."))
                    result = await execute_tool(tools_by_name, call)
                    records.append(ToolCallRecord(call.name, _json_safe_args(call.args), result, forced=was_forced))
                    results.append((call.name, result))
                messages.append(ToolMsg(results))
                rounds = state.get("rounds", 0) + 1
                new_chunks = len(collect_documents(records)) - known_before
                if rounds > 1 and new_chunks < MIN_NEW_CHUNKS_TO_REQUERY:
                    # A repeated search that brings (almost) nothing new only costs a model turn: answer now.
                    logger.info("qa re-query added %d new chunk(s): tool budget closed", new_chunks)
                    rounds = max(rounds, self._max_tool_rounds)
                return {
                    "messages": messages,
                    "records": records,
                    "pending_calls": [],
                    "pending_forced": False,
                    "rounds": rounds,
                }
            except Exception as e:  # noqa: BLE001
                logger.error("QA agent error: %s", e, exc_info=True)
                writer(events.error(QA_ERROR_MESSAGE))
                return {"error": str(e), "done": True}

        async def qa_finalize(state: QAState) -> Dict[str, Any]:
            writer = get_stream_writer()
            obs = get_observability()
            user_input = state["user_input"]
            session_id = state["session_id"]
            user_id = state.get("user_id")
            llm = state["llm"]
            records = state.get("records") or []
            docs = collect_documents(records)
            answer = "".join(state.get("answer_parts") or [])
            trace_id = state.get("trace_id")
            started_at = state.get("started_at") or time.perf_counter()
            # Only the first agent of the plan saves the student's message.
            user_items = [MemoryItem("user", user_input)] if state.get("step", 0) == 0 else []

            try:
                if not answer.strip():
                    writer(events.text(NO_ANSWER_MESSAGE))
                    await self._memory.remember(
                        session_id,
                        user_id,
                        [*user_items, MemoryItem("assistant", NO_ANSWER_MESSAGE)],
                    )
                    latency_ms = (time.perf_counter() - started_at) * 1000
                    route = state.get("route")
                    record_deterministic_live_eval(
                        obs=obs,
                        trace_id=trace_id,
                        trace_context=obs.current_trace_context(),
                        session_id=session_id,
                        intent="QA",
                        latency_ms=latency_ms,
                        router_fallback=bool(route and route.meta.get("fallback")),
                        answer=NO_ANSWER_MESSAGE,
                        no_answer_fallback=True,
                        docs_count=len(docs),
                        forced_retrieval=bool(state.get("forced")),
                        tool_rounds=state.get("rounds", 0),
                    )
                    return {"final_answer": NO_ANSWER_MESSAGE, "docs": docs, "docs_count": len(docs)}

                logger.info(
                    "qa rounds=%s model_turns=%s forced=%s docs=%s",
                    state.get("rounds", 0),
                    state.get("model_turns", 0),
                    state.get("forced", False),
                    len(docs),
                )

                items = [*user_items, MemoryItem("assistant", answer)]
                await self._memory.remember(session_id, user_id, items)

                latency_ms = (time.perf_counter() - started_at) * 1000
                route = state.get("route")
                record_deterministic_live_eval(
                    obs=obs,
                    trace_id=trace_id,
                    trace_context=obs.current_trace_context(),
                    session_id=session_id,
                    intent="QA",
                    latency_ms=latency_ms,
                    router_fallback=bool(route and route.meta.get("fallback")),
                    answer=answer,
                    no_answer_fallback=False,
                    docs_count=len(docs),
                    forced_retrieval=bool(state.get("forced")),
                    tool_rounds=state.get("rounds", 0),
                )
                if docs:
                    schedule_llm_judge_live_eval(
                        llm=llm,
                        obs=obs,
                        trace_id=trace_id,
                        intent="QA",
                        user_input=user_input,
                        context=format_documents(docs, 6000),
                        answer=answer,
                        session_id=session_id,
                    )
                return {"final_answer": answer, "docs": docs, "docs_count": len(docs)}
            except Exception as e:  # noqa: BLE001
                logger.error("QA agent error: %s", e, exc_info=True)
                writer(events.error(QA_ERROR_MESSAGE))
                return {"error": str(e), "done": True}

        def after_prepare(state: QAState) -> Literal["reason", "end"]:
            return "end" if state.get("error") else "reason"

        def after_reason(state: QAState) -> Literal["tools", "finalize", "end"]:
            if state.get("error"):
                return "end"
            if state.get("pending_calls"):
                return "tools"
            return "finalize"

        def after_tools(state: QAState) -> Literal["reason", "end"]:
            return "end" if state.get("error") else "reason"

        builder = StateGraph(QAState)
        builder.add_node("qa_prepare", qa_prepare)
        builder.add_node("qa_reason", qa_reason)
        builder.add_node("qa_tools", qa_tools)
        builder.add_node("qa_finalize", qa_finalize)

        builder.add_edge(START, "qa_prepare")
        builder.add_conditional_edges("qa_prepare", after_prepare, {"reason": "qa_reason", "end": END})
        builder.add_conditional_edges(
            "qa_reason",
            after_reason,
            {"tools": "qa_tools", "finalize": "qa_finalize", "end": END},
        )
        builder.add_conditional_edges("qa_tools", after_tools, {"reason": "qa_reason", "end": END})
        builder.add_edge("qa_finalize", END)
        return builder.compile()

    async def stream(
        self, user_input: str, session_id: str, user_id: Optional[str], route: Optional[Route] = None
    ) -> AsyncIterator[str]:
        initial: QAState = {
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
            logger.error("QA agent error: %s", e, exc_info=True)
            yield events.error(QA_ERROR_MESSAGE)
