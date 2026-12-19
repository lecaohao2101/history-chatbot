"""Live Evaluations for production turns (deterministic checks + async LLM-as-a-Judge).

Deterministic scores run inline at turn completion with zero extra LLM cost and record
directly onto the active LangFuse trace. When ``LANGFUSE_LIVE_EVAL_LLM_JUDGE=1``, an
async background evaluator task also scores faithfulness, relevance, and citation accuracy.
"""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Literal, Optional, Set

from langfuse.types import TraceContext
from pydantic import BaseModel

from app.observability.langfuse_client import ObservabilityService, get_observability
from app.utils.config import (
    QA_CITE_PAGES,
    LANGFUSE_LIVE_EVAL_ENABLED,
    LANGFUSE_LIVE_EVAL_LLM_JUDGE,
    MODEL_EVAL,
)

logger = logging.getLogger(__name__)

_CITATION_RE = re.compile(r"(\[?\s*trang\s+\d+|nguồn\s*:.*sgk)", re.IGNORECASE)
_REFUSAL_RE = re.compile(r"(không tìm thấy tư liệu|ngoài phạm vi|hỏi cụ thể hơn)", re.IGNORECASE)

_background_eval_tasks: Set[asyncio.Task[Any]] = set()


class QALiveJudgeSchema(BaseModel):
    faithfulness: float
    answer_relevance: float
    citation_accuracy: float
    reasoning: str


class QuizLiveJudgeSchema(BaseModel):
    context_alignment: float
    question_clarity: float
    reasoning: str


@dataclass
class LiveScore:
    name: str
    value: float
    data_type: Literal["NUMERIC", "BOOLEAN"] = "NUMERIC"
    comment: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


def _clamp01(value: Any) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(1.0, round(v, 4)))


def has_textbook_citation(answer: str) -> bool:
    return bool(_CITATION_RE.search(answer or ""))


def is_grounded_refusal(answer: str) -> bool:
    return bool(_REFUSAL_RE.search(answer or ""))


def compute_deterministic_scores(
    *,
    intent: str,
    latency_ms: float,
    router_fallback: bool = False,
    answer: str = "",
    no_answer_fallback: bool = False,
    docs_count: int = 0,
    forced_retrieval: bool = False,
    tool_rounds: int = 0,
    quiz_requested: int = 0,
    quiz_generated: int = 0,
    quiz_attempts: int = 0,
) -> List[LiveScore]:
    """Compute zero-cost production quality & guardrail scores for one turn."""
    scores: List[LiveScore] = [
        LiveScore("response_latency_ms", round(max(0.0, latency_ms), 2), "NUMERIC"),
        LiveScore(
            "router_success",
            0.0 if router_fallback else 1.0,
            "BOOLEAN",
            comment="Router fallback to QA" if router_fallback else "Clean structured route",
        ),
    ]

    if intent == "QA":
        non_empty = bool(answer.strip()) and not no_answer_fallback
        scores.append(LiveScore("qa_non_empty", 1.0 if non_empty else 0.0, "BOOLEAN"))
        scores.append(LiveScore("qa_grounding_docs_found", 1.0 if docs_count > 0 else 0.0, "BOOLEAN"))
        scores.append(
            LiveScore(
                "qa_tool_adherence",
                0.0 if forced_retrieval else 1.0,
                "BOOLEAN",
                comment="Model skipped retrieve_documents; forced by guard" if forced_retrieval else "Model invoked retrieve_documents",
                metadata={"tool_rounds": tool_rounds},
            )
        )
        if docs_count > 0 and not QA_CITE_PAGES:
            pass  # page citations are switched off (QA_CITE_PAGES=0): not citing is correct, so there is nothing to score
        elif docs_count > 0:
            cited = has_textbook_citation(answer)
            scores.append(
                LiveScore(
                    "qa_citation_present",
                    1.0 if cited else 0.0,
                    "BOOLEAN",
                    comment="Citation found" if cited else "Missing textbook page citation",
                )
            )
        elif non_empty:
            refusal_ok = is_grounded_refusal(answer)
            scores.append(
                LiveScore(
                    "qa_no_docs_refusal",
                    1.0 if refusal_ok else 0.0,
                    "BOOLEAN",
                    comment="Grounded refusal when no textbook chunks found" if refusal_ok else "Answered without textbook docs",
                )
            )

    elif intent == "QUIZ":
        pass_rate = _clamp01(quiz_generated / quiz_requested) if quiz_requested > 0 else 0.0
        first_try = 1.0 if (quiz_attempts == 1 and quiz_requested > 0 and quiz_generated >= quiz_requested) else 0.0
        scores.append(
            LiveScore(
                "quiz_validation_pass_rate",
                pass_rate,
                "NUMERIC",
                comment=f"{quiz_generated}/{quiz_requested} valid questions",
            )
        )
        scores.append(LiveScore("quiz_first_attempt_success", first_try, "BOOLEAN"))
        scores.append(LiveScore("quiz_attempts_used", float(quiz_attempts), "NUMERIC"))

    elif intent == "CHITCHAT":
        scores.append(LiveScore("chitchat_non_empty", 1.0 if bool(answer.strip()) else 0.0, "BOOLEAN"))

    return scores


def record_deterministic_live_eval(
    *,
    obs: Optional[ObservabilityService] = None,
    trace_id: Optional[str],
    trace_context: Optional[TraceContext] = None,
    session_id: Optional[str] = None,
    **kwargs: Any,
) -> List[LiveScore]:
    """Compute and emit deterministic live evaluation scores to LangFuse."""
    if not LANGFUSE_LIVE_EVAL_ENABLED:
        return []
    scores = compute_deterministic_scores(**kwargs)
    service = obs or get_observability()
    if not service.enabled or not trace_id:
        return scores

    with service.observation(
        "live_eval_deterministic",
        as_type="evaluator",
        trace_context=trace_context,
        input={"intent": kwargs.get("intent")},
        output={s.name: s.value for s in scores},
    ) as eval_span:
        obs_id = getattr(eval_span, "id", None)
        for s in scores:
            service.record_score(
                trace_id=trace_id,
                observation_id=obs_id,
                session_id=session_id,
                name=s.name,
                value=s.value,
                data_type=s.data_type,
                comment=s.comment,
                metadata=s.metadata or None,
            )
    return scores


def _qa_judge_prompt(question: str, context: str, answer: str) -> str:
    return (
        "Bạn là giám khảo đánh giá chất lượng câu trả lời Gia sư Lịch sử dựa trên SGK.\n"
        "Chấm 3 tiêu chí từ 0.0 đến 1.0:\n"
        "- faithfulness: mức độ trung thực với tư liệu SGK (không bịa sự kiện/ngày tháng ngoài tư liệu).\n"
        "- answer_relevance: mức độ trả lời đúng trọng tâm và đầy đủ câu hỏi.\n"
        + (
            "- citation_accuracy: trích dẫn trang SGK có khớp với các đoạn tư liệu hay không.\n\n"
            if QA_CITE_PAGES
            else "- citation_accuracy: hệ thống không yêu cầu trích dẫn trang, luôn ghi 1.0.\n\n"
        )
        + f"CÂU HỎI: {question}\n\n"
        f"TƯ LIỆU SGK:\n{context[:6000]}\n\n"
        f"CÂU TRẢ LỜI:\n{answer[:3000]}"
    )


def _quiz_judge_prompt(topic: str, context: str, questions: List[Dict[str, Any]]) -> str:
    return (
        "Bạn là giám khảo đánh giá bộ câu hỏi trắc nghiệm Lịch sử THPT.\n"
        "Chấm 2 tiêu chí từ 0.0 đến 1.0:\n"
        "- context_alignment: câu hỏi, đáp án đúng và giải thích có bám sát tư liệu SGK không.\n"
        "- question_clarity: câu hỏi rõ ràng, nhiễu hợp lý, không mơ hồ.\n\n"
        f"CHỦ ĐỀ: {topic}\n\n"
        f"TƯ LIỆU SGK:\n{context[:6000]}\n\n"
        f"BỘ CÂU HỎI:\n{questions}"
    )


_HEX32_RE = re.compile(r"^[0-9a-f]{32}$")


def _safe_trace_context(trace_id: Optional[str]) -> Optional[TraceContext]:
    if not trace_id or not _HEX32_RE.match(trace_id):
        return None
    return TraceContext(trace_id=trace_id)


async def run_llm_judge_live_eval(
    *,
    llm: Any,
    obs: ObservabilityService,
    trace_id: Optional[str],
    intent: str,
    user_input: str,
    context: str,
    answer: str = "",
    quiz_questions: Optional[List[Dict[str, Any]]] = None,
    topic: str = "",
    session_id: Optional[str] = None,
) -> Dict[str, float]:
    """Run async LLM-as-a-Judge evaluation and publish scores onto ``trace_id``."""
    if not obs.enabled or not trace_id:
        return {}
    if intent not in {"QA", "QUIZ"} or not context.strip():
        return {}

    trace_ctx = _safe_trace_context(trace_id)
    published: Dict[str, float] = {}
    try:
        with obs.observation(
            "live_eval_llm_judge",
            as_type="evaluator",
            trace_context=trace_ctx,
            input={"intent": intent, "user_input": user_input[:500]},
            metadata={"judge_model": MODEL_EVAL},
        ) as eval_span:
            obs_id = getattr(eval_span, "id", None)
            if intent == "QA" and answer.strip():
                prompt = _qa_judge_prompt(user_input, context, answer)
                verdict = await asyncio.to_thread(
                    llm.generate_structured,
                    prompt,
                    QALiveJudgeSchema,
                    temperature=0.0,
                    model=MODEL_EVAL,
                )
                published = {
                    "judge_faithfulness": _clamp01(verdict.faithfulness),
                    "judge_answer_relevance": _clamp01(verdict.answer_relevance),
                }
                if QA_CITE_PAGES:
                    published["judge_citation_accuracy"] = _clamp01(verdict.citation_accuracy)
                reasoning = (verdict.reasoning or "").strip()
            elif intent == "QUIZ" and quiz_questions:
                prompt = _quiz_judge_prompt(topic or user_input, context, quiz_questions)
                verdict = await asyncio.to_thread(
                    llm.generate_structured,
                    prompt,
                    QuizLiveJudgeSchema,
                    temperature=0.0,
                    model=MODEL_EVAL,
                )
                published = {
                    "judge_quiz_context_alignment": _clamp01(verdict.context_alignment),
                    "judge_quiz_clarity": _clamp01(verdict.question_clarity),
                }
                reasoning = (verdict.reasoning or "").strip()
            else:
                return {}

            eval_span.update(output={**published, "reasoning": reasoning})
            for score_name, score_val in published.items():
                obs.record_score(
                    trace_id=trace_id,
                    observation_id=obs_id,
                    session_id=session_id,
                    name=score_name,
                    value=score_val,
                    data_type="NUMERIC",
                    comment=reasoning[:500] or None,
                    metadata={"judge_model": MODEL_EVAL},
                )
    except Exception as e:  # noqa: BLE001 - live eval failures must never impact production traffic
        logger.warning("LLM-as-a-Judge live eval failed for trace %s: %s", trace_id, e)
    return published


def schedule_llm_judge_live_eval(**kwargs: Any) -> Optional[asyncio.Task[Any]]:
    """Schedule LLM-as-a-Judge in background when enabled, keeping a tracked task ref."""
    if not (LANGFUSE_LIVE_EVAL_ENABLED and LANGFUSE_LIVE_EVAL_LLM_JUDGE):
        return None
    obs: Optional[ObservabilityService] = kwargs.get("obs")
    trace_id: Optional[str] = kwargs.get("trace_id")
    if not obs or not obs.enabled or not trace_id:
        return None
    try:
        task = asyncio.create_task(run_llm_judge_live_eval(**kwargs))
    except RuntimeError:
        return None
    _background_eval_tasks.add(task)
    task.add_done_callback(_background_eval_tasks.discard)
    return task


async def drain_eval_tasks() -> None:
    """Await any pending background live evaluation tasks (used on shutdown/tests)."""
    if not _background_eval_tasks:
        return
    await asyncio.gather(*list(_background_eval_tasks), return_exceptions=True)
