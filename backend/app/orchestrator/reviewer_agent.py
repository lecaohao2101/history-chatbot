"""Agent 5 - Reviewer (LangGraph node): cross-checks the QA answer against the textbook passages it was based on.

The graph inserts it right after a QA step that found documents (see ``AgentSystem``). The answer has already been
streamed to the student, so the Reviewer never rewrites it: when it finds a real discrepancy it appends a short
"Thầy đính chính" (teacher's correction) note. A failing Reviewer is invisible to the student: the answer stays as it was.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any, Callable, Dict, List

from pydantic import BaseModel

from app.observability import get_observability
from app.orchestrator import events
from app.orchestrator.graph_state import TutorState
from app.orchestrator.memory import ConversationMemory, MemoryItem
from app.orchestrator.parallel import get_writer
from app.orchestrator.tools import format_documents
from app.utils.config import MODEL_EVAL, REVIEWER_MAX_CONTEXT_CHARS
from app.utils.prompts import REVIEWER_PROMPT

logger = logging.getLogger(__name__)

OK = "OK"
REVISE = "REVISE"
CORRECTION_HEADER = "\n\n---\n**📝 Thầy đính chính:** "


class ReviewSchema(BaseModel):
    verdict: str
    issues: List[str]
    correction: str


def reviewer_enabled() -> bool:
    return os.getenv("ENABLE_REVIEWER", "1") != "0"


def normalize_verdict(raw: Any) -> str:
    return REVISE if "REVISE" in str(raw or "").upper() else OK


class ReviewerAgent:
    def __init__(
        self,
        llm_provider: Callable[[], Any],
        memory: ConversationMemory,
        enabled: Callable[[], bool] = reviewer_enabled,
    ) -> None:
        self._llm_provider = llm_provider
        self._memory = memory
        self.enabled = enabled

    async def run_node(self, state: TutorState) -> Dict[str, Any]:
        obs = get_observability()
        answer = (state.get("final_answer") or "").strip()
        docs = state.get("docs") or []
        if not answer or not docs:
            return {}

        writer = get_writer()
        trace_id = state.get("trace_id")
        session_id = state["session_id"]
        started = time.perf_counter()
        try:
            writer(events.status("🔍 Thầy đang kiểm tra lại câu trả lời với sách giáo khoa..."))
            prompt = REVIEWER_PROMPT.format(
                question=state["user_input"],
                context=format_documents(docs, REVIEWER_MAX_CONTEXT_CHARS),
                answer=answer,
            )
            with obs.observation(
                "reviewer_agent", as_type="agent", input={"answer_chars": len(answer), "docs": len(docs)}
            ) as span:
                llm = self._llm_provider()
                decision = await asyncio.to_thread(llm.generate_structured, prompt, ReviewSchema, model=MODEL_EVAL)
                verdict = normalize_verdict(getattr(decision, "verdict", ""))
                issues = [str(i).strip() for i in (getattr(decision, "issues", None) or []) if str(i).strip()]
                correction = (getattr(decision, "correction", "") or "").strip()
                span.update(output={"verdict": verdict, "issues": issues})

            # A REVISE without a correction text gives the student nothing to read, so it counts as OK.
            if verdict == REVISE and not correction:
                verdict = OK
            if verdict == REVISE:
                note = f"{CORRECTION_HEADER}{correction}"
                writer(events.text(note))
                await self._memory.remember(
                    session_id,
                    state.get("user_id"),
                    [MemoryItem("assistant", f"📝 Thầy đính chính: {correction}")],
                )

            obs.record_score(
                trace_id=trace_id,
                name="reviewer_answer_ok",
                value=1.0 if verdict == OK else 0.0,
                data_type="BOOLEAN",
                session_id=session_id,
                metadata={"issues": issues, "latency_ms": round((time.perf_counter() - started) * 1000, 1)},
            )
            return {"review_verdict": verdict, "review_issues": issues}
        except Exception as e:  # noqa: BLE001 - the answer was already delivered; never turn a review failure into an error
            logger.error("Reviewer agent error: %s", e, exc_info=True)
            return {}
