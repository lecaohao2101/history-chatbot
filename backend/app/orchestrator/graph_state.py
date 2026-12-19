"""LangGraph state definitions for the multi-agent History Tutor graph."""
from __future__ import annotations

from typing import Any, Dict, List, Optional, TypedDict

from app.orchestrator.agent_loop import ToolCallRecord
from app.orchestrator.llm_types import FunctionCall, Message
from app.orchestrator.router import Route


class QAState(TypedDict, total=False):
    user_input: str
    session_id: str
    user_id: Optional[str]
    history: str
    route: Optional[Route]
    trace_id: Optional[str]
    started_at: float
    llm: Any
    step: int  # position in the plan; > 0 means an earlier agent already saved the user message

    messages: List[Message]
    records: List[ToolCallRecord]
    pending_calls: List[FunctionCall]
    pending_forced: bool
    rounds: int
    model_turns: int
    forced: bool
    answer_parts: List[str]
    final_answer: str
    docs: List[Dict[str, Any]]
    docs_count: int
    done: bool
    error: Optional[str]


class QuizState(TypedDict, total=False):
    user_input: str
    session_id: str
    user_id: Optional[str]
    history: str
    route: Optional[Route]
    trace_id: Optional[str]
    started_at: float
    llm: Any
    step: int
    emitter: Any  # OrderedEmitter of the parallel group this agent runs in (None when it runs alone)

    topic: str
    requested_count: int
    clamp_note: Optional[str]
    records: List[ToolCallRecord]
    docs: List[Dict[str, Any]]
    docs_count: int
    context: str

    valid_questions: List[Dict[str, Any]]
    seen_keys: List[str]
    previous_errors: List[Any]
    last_generated: List[Dict[str, Any]]
    attempts: int
    quiz_questions: List[Dict[str, Any]]
    quiz_notice: Optional[str]
    final_answer: str
    done: bool
    error: Optional[str]


class TutorState(TypedDict, total=False):
    user_input: str
    session_id: str
    user_id: Optional[str]
    history: str
    route: Optional[Route]
    trace_id: Optional[str]
    started_at: float

    # Plan of agents for this turn (router) and the index of the next one to run.
    plan: List[str]
    step: int
    auto_image: bool  # the IMAGE step was added by the system (not asked by the student)
    emitter: Any  # OrderedEmitter for the parallel group about to run (None when the next step runs alone)

    final_answer: str
    docs: List[Dict[str, Any]]  # textbook chunks found by the last agent: handed over to Reviewer / Image
    docs_count: int
    review_verdict: Optional[str]
    review_issues: List[str]
    quiz_questions: List[Dict[str, Any]]
    quiz_notice: Optional[str]
    error: Optional[str]
