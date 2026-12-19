"""Agent 2 - Quiz (LangGraph subgraph): retrieve_documents → generate → validate_quiz → regenerate (≤ 3 times).

The generate/validate cycle is driven by LangGraph edges to strictly guarantee two invariants:
  1. at most ``QUIZ_MAX_ATTEMPTS`` generation attempts;
  2. questions that have not passed ``validate_quiz`` are never sent to the frontend.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, AsyncIterator, Callable, Dict, List, Literal, Optional, Tuple

from langgraph.graph import END, START, StateGraph

from app.observability import get_observability
from app.observability.evaluations import (
    record_deterministic_live_eval,
    schedule_llm_judge_live_eval,
)
from app.orchestrator import events
from app.orchestrator.agent_loop import (
    LoopResult,
    ToolCallRecord,
    ToolStart,
    execute_tool,
    run_agent_loop,
)
from app.orchestrator.graph_state import QuizState
from app.orchestrator.llm_types import FunctionCall, ToolSpec, UserMsg
from app.orchestrator.memory import ConversationMemory, MemoryItem
from app.orchestrator.parallel import close_branch, get_writer, scoped
from app.orchestrator.quiz_validation import (
    QuizError,
    QuizSchema,
    format_errors_for_prompt,
    question_key,
    to_frontend_payload,
)
from app.orchestrator.router import Route
from app.orchestrator.tools import (
    RETRIEVE_TOOL_NAME,
    VALIDATE_QUIZ_TOOL_NAME,
    collect_documents,
    format_documents,
    make_retrieve_tool,
    make_validate_quiz_tool,
)
from app.utils.config import (
    MODEL_TOOL_CALL,
    QUIZ_CONTEXT_MAX_CHARS,
    QUIZ_DEFAULT_QUESTIONS,
    QUIZ_MAX_ATTEMPTS,
    QUIZ_MAX_QUESTIONS,
    QUIZ_MIN_QUESTIONS,
)
from app.utils.prompts import (
    QUIZ_GENERATION_PROMPT,
    QUIZ_RETRIEVAL_SYSTEM_PROMPT,
    QUIZ_RETRIEVAL_USER_PROMPT,
)

logger = logging.getLogger(__name__)

QUIZ_REQUEST_PREFIX = "Yêu cầu Quiz: "
QUIZ_BRANCH = "quiz_agent"  # node name in the top-level graph (its branch name in a parallel group)
QUIZ_ERROR_MESSAGE = "Hệ thống đang gặp lỗi khi tạo bài trắc nghiệm, em thử lại sau nhé."


def resolve_question_count(requested: Optional[int]) -> Tuple[int, Optional[str]]:
    """Return (actual question count, notice if it was capped)."""
    if requested is None or requested <= 0:
        return QUIZ_DEFAULT_QUESTIONS, None
    if requested > QUIZ_MAX_QUESTIONS:
        return QUIZ_MAX_QUESTIONS, f"Thầy giới hạn tối đa {QUIZ_MAX_QUESTIONS} câu cho mỗi bộ đề."
    return max(requested, QUIZ_MIN_QUESTIONS), None


def _build_generation_prompt(
    context: str,
    topic: str,
    need: int,
    existing: List[Dict[str, Any]],
    previous_errors: List[QuizError],
) -> str:
    avoid_block = ""
    if existing:
        lines = "\n".join(f"   - {q['question']}" for q in existing)
        avoid_block = f"7. KHÔNG lặp lại các câu đã có:\n{lines}\n"
    feedback_block = ""
    if previous_errors:
        feedback_block = (
            "\nLẦN TRƯỚC CÓ LỖI, hãy tạo lại và sửa đúng các lỗi sau:\n"
            f"{format_errors_for_prompt(previous_errors)}\n"
        )
    return QUIZ_GENERATION_PROMPT.format(
        context=context,
        topic=topic,
        num_questions=need,
        avoid_block=avoid_block,
        feedback_block=feedback_block,
    )


def _errors_from_result(result: Dict[str, Any]) -> List[QuizError]:
    if "error" in result:
        return [QuizError("tool_error", str(result["error"]))]
    return [
        QuizError(code=e.get("code", "unknown"), message=e.get("message", ""), index=e.get("index"))
        for e in result.get("errors", [])
    ]


class QuizAgent:
    def __init__(
        self,
        llm_provider: Callable[[], Any],
        memory: ConversationMemory,
        retrieve_tool: Optional[ToolSpec] = None,
        validate_tool: Optional[ToolSpec] = None,
        max_attempts: int = QUIZ_MAX_ATTEMPTS,
    ) -> None:
        self._llm_provider = llm_provider
        self._memory = memory
        self._retrieve_tool = retrieve_tool or make_retrieve_tool()
        self._validate_tool = validate_tool or make_validate_quiz_tool()
        self._max_attempts = max_attempts
        self.graph = self._build_graph()

    async def _retrieve(self, llm: Any, user_input: str, topic: str, history: str) -> AsyncIterator[Any]:
        """Let the LLM call retrieve_documents; if the LLM fails, retrieve directly by topic."""
        forced_call = FunctionCall(RETRIEVE_TOOL_NAME, {"query": topic, "limit": 8})
        try:
            async for ev in run_agent_loop(
                llm,
                system_instruction=QUIZ_RETRIEVAL_SYSTEM_PROMPT,
                messages=[
                    UserMsg(
                        QUIZ_RETRIEVAL_USER_PROMPT.format(
                            history_str=history or "(chưa có)", user_input=user_input, topic=topic
                        )
                    )
                ],
                tools=[self._retrieve_tool],
                max_tool_rounds=1,
                require_tool_first=True,
                forced_first_call=lambda: forced_call,
                stop_after_tools=True,
                first_turn_model=MODEL_TOOL_CALL,
            ):
                yield ev
            return
        except Exception as e:  # noqa: BLE001
            logger.error("Quiz retrieval loop failed, retrieving directly: %s", e, exc_info=True)

        result = await execute_tool({self._retrieve_tool.name: self._retrieve_tool}, forced_call)
        yield LoopResult("", [ToolCallRecord(forced_call.name, forced_call.args, result, forced=True)], 1, 0, True)

    async def _remember_failure(
        self, session_id: str, user_id: Optional[str], user_input: str, msg: str, *, chained: bool = False
    ) -> None:
        items = [MemoryItem("assistant", msg)]
        if not chained:  # in a QA→quiz chain the QA agent already saved the user message
            items.insert(0, MemoryItem("user", f"{QUIZ_REQUEST_PREFIX}{user_input}"))
        await self._memory.remember(session_id, user_id, items)

    def _build_graph(self):
        tools_by_name = {self._validate_tool.name: self._validate_tool}

        @scoped(QUIZ_BRANCH)
        async def quiz_retrieve(state: QuizState) -> Dict[str, Any]:
            writer = get_writer()
            obs = get_observability()
            user_input = state["user_input"]
            session_id = state["session_id"]
            user_id = state.get("user_id")
            route = state.get("route") or Route(intent="QUIZ")
            trace_id = state.get("trace_id")
            started_at = state.get("started_at") or time.perf_counter()

            try:
                llm = state.get("llm") or self._llm_provider()
                count, clamp_note = resolve_question_count(route.num_questions)
                topic = (route.topic or "").strip() or user_input
                history = state.get("history")
                if history is None:
                    history = await self._memory.history_text(session_id, user_id)

                writer(events.status("🔍 Thầy đang tìm tài liệu cho em..."))
                records: List[ToolCallRecord] = []
                with obs.observation("quiz_agent.retrieve", as_type="agent", input={"topic": topic, "count": count}):
                    async for ev in self._retrieve(llm, user_input, topic, history):
                        if isinstance(ev, ToolStart):
                            writer(events.status("🔎 Thầy đang tra cứu sách giáo khoa..."))
                        elif isinstance(ev, LoopResult):
                            records = ev.records

                docs = collect_documents(records)
                if not docs:
                    msg = "🔍 Thầy không tìm thấy tư liệu cho chủ đề này nên chưa thể ra đề. Em thử nêu cụ thể hơn nhé!"
                    writer(events.text(msg))
                    await self._remember_failure(
                        session_id, user_id, user_input, msg, chained=state.get("step", 0) > 0
                    )
                    record_deterministic_live_eval(
                        obs=obs,
                        trace_id=trace_id,
                        trace_context=obs.current_trace_context(),
                        session_id=session_id,
                        intent="QUIZ",
                        latency_ms=(time.perf_counter() - started_at) * 1000,
                        router_fallback=bool(route.meta.get("fallback")),
                        quiz_requested=count,
                        quiz_generated=0,
                        quiz_attempts=0,
                    )
                    return {
                        "llm": llm,
                        "topic": topic,
                        "requested_count": count,
                        "clamp_note": clamp_note,
                        "docs": [],
                        "docs_count": 0,
                        "final_answer": msg,
                        "done": True,
                    }

                context = format_documents(docs, QUIZ_CONTEXT_MAX_CHARS)
                writer(events.status(f"📝 Thầy đang tạo {count} câu hỏi trắc nghiệm cho em..."))
                return {
                    "llm": llm,
                    "history": history,
                    "topic": topic,
                    "requested_count": count,
                    "clamp_note": clamp_note,
                    "records": records,
                    "docs": docs,
                    "docs_count": len(docs),
                    "context": context,
                    "valid_questions": [],
                    "seen_keys": [],
                    "previous_errors": [],
                    "last_generated": None,
                    "attempts": 0,
                    "done": False,
                    "error": None,
                }
            except Exception as e:  # noqa: BLE001
                logger.error("Quiz agent error: %s", e, exc_info=True)
                writer(events.error(QUIZ_ERROR_MESSAGE))
                return {"error": str(e), "done": True}

        @scoped(QUIZ_BRANCH)
        async def quiz_generate(state: QuizState) -> Dict[str, Any]:
            writer = get_writer()
            obs = get_observability()
            attempt = state.get("attempts", 0) + 1
            valid = list(state.get("valid_questions") or [])
            count = state["requested_count"]
            need = count - len(valid)
            previous_errors = list(state.get("previous_errors") or [])
            prompt = _build_generation_prompt(state["context"], state["topic"], need, valid, previous_errors)

            try:
                with obs.observation(
                    f"quiz_agent.generate_attempt_{attempt}",
                    as_type="agent",
                    input={"attempt": attempt, "need": need},
                ) as span:
                    draft = await asyncio.to_thread(state["llm"].generate_structured, prompt, QuizSchema)
                    questions = draft.model_dump()["questions"]
                    span.update(output={"generated": len(questions)})
                return {"attempts": attempt, "last_generated": questions}
            except Exception as e:  # noqa: BLE001 - counts as a failed attempt
                logger.warning("Quiz generation attempt %s failed: %s", attempt, e)
                errs = [QuizError("generation_error", f"Lần trước không tạo được dữ liệu hợp lệ ({e}).")]
                if attempt < self._max_attempts:
                    writer(events.status(f"🔁 Thầy đang tạo lại bộ câu hỏi (lần {attempt + 1}/{self._max_attempts})..."))
                return {"attempts": attempt, "last_generated": None, "previous_errors": errs}

        @scoped(QUIZ_BRANCH)
        async def quiz_validate(state: QuizState) -> Dict[str, Any]:
            writer = get_writer()
            obs = get_observability()
            valid = list(state.get("valid_questions") or [])
            seen = set(state.get("seen_keys") or [])
            count = state["requested_count"]
            attempt = state["attempts"]
            need = count - len(valid)
            questions = state.get("last_generated") or []

            try:
                writer(events.status("✅ Thầy đang kiểm tra bộ câu hỏi..."))
                with obs.observation(
                    f"quiz_agent.validate_attempt_{attempt}",
                    as_type="evaluator",
                    input={"attempt": attempt, "expected": need, "received": len(questions)},
                ) as eval_span:
                    result = await execute_tool(
                        tools_by_name,
                        FunctionCall(VALIDATE_QUIZ_TOOL_NAME, {"questions": questions, "expected_count": need}),
                    )
                    for q in result.get("valid_questions", []):
                        key = question_key(q["question"])
                        if key in seen:
                            continue
                        seen.add(key)
                        valid.append(q)
                    eval_span.update(output={"valid_accumulated": len(valid), "errors": result.get("errors", [])})

                previous_errors = _errors_from_result(result)
                if len(valid) < count and attempt < self._max_attempts:
                    writer(events.status(f"🔁 Thầy đang tạo lại bộ câu hỏi (lần {attempt + 1}/{self._max_attempts})..."))
                return {
                    "valid_questions": valid,
                    "seen_keys": list(seen),
                    "previous_errors": previous_errors,
                }
            except Exception as e:  # noqa: BLE001
                logger.error("Quiz agent error: %s", e, exc_info=True)
                writer(events.error(QUIZ_ERROR_MESSAGE))
                return {"error": str(e), "done": True}

        @scoped(QUIZ_BRANCH)
        async def quiz_finalize(state: QuizState) -> Dict[str, Any]:
            writer = get_writer()
            obs = get_observability()
            user_input = state["user_input"]
            session_id = state["session_id"]
            user_id = state.get("user_id")
            count = state["requested_count"]
            clamp_note = state.get("clamp_note")
            attempts = state.get("attempts", 0)
            valid = list(state.get("valid_questions") or [])
            final = valid[:count]
            trace_id = state.get("trace_id")
            started_at = state.get("started_at") or time.perf_counter()
            route = state.get("route")

            try:
                logger.info("quiz requested=%s generated=%s attempts=%s", count, len(final), attempts)
                if not final:
                    msg = (
                        f"Xin lỗi em, thầy chưa tạo được bộ câu hỏi hợp lệ sau {self._max_attempts} lần thử. "
                        "Em thử lại hoặc nêu rõ chủ đề hơn nhé!"
                    )
                    writer(events.text(msg))
                    await self._remember_failure(
                        session_id, user_id, user_input, msg, chained=state.get("step", 0) > 0
                    )
                    record_deterministic_live_eval(
                        obs=obs,
                        trace_id=trace_id,
                        trace_context=obs.current_trace_context(),
                        session_id=session_id,
                        intent="QUIZ",
                        latency_ms=(time.perf_counter() - started_at) * 1000,
                        router_fallback=bool(route and route.meta.get("fallback")),
                        quiz_requested=count,
                        quiz_generated=0,
                        quiz_attempts=attempts,
                    )
                    return {"quiz_questions": [], "final_answer": msg, "done": True}

                notices = []
                if clamp_note:
                    notices.append(clamp_note)
                if len(final) < count:
                    notices.append(
                        f"Thầy chỉ tạo được {len(final)}/{count} câu hợp lệ sau {self._max_attempts} lần thử."
                    )
                notice = " ".join(notices) or None

                payload = to_frontend_payload(final)
                writer(events.quiz(payload, requested=count, notice=notice))

                quiz_item = MemoryItem(
                    "assistant",
                    json.dumps({"questions": payload, "notice": notice}, ensure_ascii=False),
                    "quiz",
                )
                chained = state.get("step", 0) > 0  # an earlier agent already saved the user message
                await self._memory.remember(
                    session_id,
                    user_id,
                    [quiz_item] if chained else [MemoryItem("user", f"{QUIZ_REQUEST_PREFIX}{user_input}"), quiz_item],
                )

                record_deterministic_live_eval(
                    obs=obs,
                    trace_id=trace_id,
                    trace_context=obs.current_trace_context(),
                    session_id=session_id,
                    intent="QUIZ",
                    latency_ms=(time.perf_counter() - started_at) * 1000,
                    router_fallback=bool(route and route.meta.get("fallback")),
                    quiz_requested=count,
                    quiz_generated=len(final),
                    quiz_attempts=attempts,
                )
                schedule_llm_judge_live_eval(
                    llm=state["llm"],
                    obs=obs,
                    trace_id=trace_id,
                    intent="QUIZ",
                    user_input=user_input,
                    context=state.get("context", ""),
                    quiz_questions=payload,
                    topic=state.get("topic", user_input),
                    session_id=session_id,
                )
                return {"quiz_questions": payload, "quiz_notice": notice, "done": True}
            except Exception as e:  # noqa: BLE001
                logger.error("Quiz agent error: %s", e, exc_info=True)
                writer(events.error(QUIZ_ERROR_MESSAGE))
                return {"error": str(e), "done": True}

        async def quiz_close(state: QuizState) -> Dict[str, Any]:
            """Last node on every path: in a parallel group, release this agent's output in plan order."""
            await close_branch(state, QUIZ_BRANCH)
            return {}

        def after_retrieve(state: QuizState) -> Literal["generate", "end"]:
            if state.get("error") or state.get("done"):
                return "end"
            return "generate"

        def after_generate(state: QuizState) -> Literal["validate", "retry", "finalize"]:
            if state.get("last_generated") is not None:
                return "validate"
            if state.get("attempts", 0) < self._max_attempts:
                return "retry"
            return "finalize"

        def after_validate(state: QuizState) -> Literal["retry", "finalize", "end"]:
            if state.get("error"):
                return "end"
            if len(state.get("valid_questions") or []) >= state["requested_count"]:
                return "finalize"
            if state.get("attempts", 0) < self._max_attempts:
                return "retry"
            return "finalize"

        builder = StateGraph(QuizState)
        builder.add_node("quiz_retrieve", quiz_retrieve)
        builder.add_node("quiz_generate", quiz_generate)
        builder.add_node("quiz_validate", quiz_validate)
        builder.add_node("quiz_finalize", quiz_finalize)
        builder.add_node("quiz_close", quiz_close)

        builder.add_edge(START, "quiz_retrieve")
        builder.add_conditional_edges("quiz_retrieve", after_retrieve, {"generate": "quiz_generate", "end": "quiz_close"})
        builder.add_conditional_edges(
            "quiz_generate",
            after_generate,
            {"validate": "quiz_validate", "retry": "quiz_generate", "finalize": "quiz_finalize"},
        )
        builder.add_conditional_edges(
            "quiz_validate",
            after_validate,
            {"retry": "quiz_generate", "finalize": "quiz_finalize", "end": "quiz_close"},
        )
        builder.add_edge("quiz_finalize", "quiz_close")
        builder.add_edge("quiz_close", END)
        return builder.compile()

    async def stream(
        self, user_input: str, session_id: str, user_id: Optional[str], route: Route
    ) -> AsyncIterator[str]:
        initial: QuizState = {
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
            logger.error("Quiz agent error: %s", e, exc_info=True)
            yield events.error(QUIZ_ERROR_MESSAGE)
