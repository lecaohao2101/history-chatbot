"""Router (supervisor): turn the request into a plan of agent steps (QA / QUIZ / IMAGE / CHITCHAT) via structured output."""
from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from pydantic import BaseModel

from app.observability import get_observability
from app.utils.config import MODEL_ROUTER
from app.utils.prompts import ROUTER_PROMPT

logger = logging.getLogger(__name__)

QA = "QA"
QUIZ = "QUIZ"
CHITCHAT = "CHITCHAT"
IMAGE = "IMAGE"
REVIEW = "REVIEW"  # internal step: inserted by the graph after QA, never chosen by the router

# Steps the router may plan after the first one (CHITCHAT is always a single-step plan).
FOLLOW_UP_STEPS = (QA, QUIZ, IMAGE)
MAX_FOLLOW_UPS = 2

_COUNT_RE = re.compile(r"(\d{1,3})\s*câu", re.IGNORECASE)


class RouteSchema(BaseModel):
    intent: str
    topic: str
    num_questions: int
    next_steps: List[str]  # agents to run after `intent`, in order (no defaults in schemas sent to Gemini)


@dataclass
class Route:
    intent: str = QA
    topic: str = ""
    num_questions: Optional[int] = None  # raw value, not yet capped; None = not specified
    # Compound request ("explain X, then make a quiz"): agents to run after `intent`, in order.
    next_steps: List[str] = field(default_factory=list)

    @property
    def steps(self) -> List[str]:
        """The full plan: the first agent followed by the follow-up agents."""
        return [self.intent, *self.next_steps]
    meta: Dict[str, Any] = field(default_factory=dict, repr=False, compare=False)
    # LangFuse trace the router already ran in; stream() opens the turn's root span in the same trace.
    trace_id: Optional[str] = field(default=None, repr=False, compare=False)


def normalize_intent(raw: Any) -> str:
    value = str(raw or "").strip().upper()
    if "QUIZ" in value:
        return QUIZ
    if "IMAGE" in value or "ẢNH" in value or "HÌNH" in value:
        return IMAGE
    if "CHAT" in value:  # CHITCHAT, CHAT, SMALLTALK-like
        return CHITCHAT
    return QA  # QA, LEARN or unrecognized → default to QA


def normalize_next_steps(raw: Any, intent: str) -> List[str]:
    """Clean the follow-up steps: known agents only, no repeats, at most MAX_FOLLOW_UPS, none after CHITCHAT."""
    if intent == CHITCHAT or not isinstance(raw, (list, tuple)):
        return []
    planned = [intent]
    for item in raw:
        value = str(item or "").strip().upper()
        if not value or "CHAT" in value:
            continue  # unknown/empty/chitchat steps are dropped (normalize_intent would turn them into QA)
        step = normalize_intent(value)
        if step in FOLLOW_UP_STEPS and step not in planned and (step != QA or "QA" in value):
            planned.append(step)
    return planned[1 : 1 + MAX_FOLLOW_UPS]


def extract_question_count(text: str) -> Optional[int]:
    m = _COUNT_RE.search(text or "")
    return int(m.group(1)) if m else None


async def route_request(llm: Any, user_input: str, history_str: str) -> Route:
    """Call the router. Any error falls back to QA so the request does not fail."""
    prompt = ROUTER_PROMPT.format(history_str=history_str or "(chưa có)", user_input=user_input)
    started = time.perf_counter()
    obs = get_observability()
    try:
        with obs.observation(
            "router_classify",
            as_type="span",
            input={"user_input": user_input, "has_history": bool(history_str)},
            metadata={"model": MODEL_ROUTER},
        ) as span:
            decision = await asyncio.to_thread(llm.generate_structured, prompt, RouteSchema, model=MODEL_ROUTER)
            latency_ms = round((time.perf_counter() - started) * 1000, 2)
            intent = normalize_intent(getattr(decision, "intent", ""))
            topic = (getattr(decision, "topic", "") or "").strip()
            num = getattr(decision, "num_questions", 0)
            num = num if isinstance(num, int) and num > 0 else None
            next_steps = normalize_next_steps(getattr(decision, "next_steps", []), intent)
            meta = {"latency_ms": latency_ms, "fallback": False, "model": MODEL_ROUTER, "raw_intent": getattr(decision, "intent", "")}
            span.update(
                output={"intent": intent, "topic": topic, "num_questions": num, "next_steps": next_steps},
                metadata=meta,
            )
    except Exception as e:  # noqa: BLE001
        latency_ms = round((time.perf_counter() - started) * 1000, 2)
        logger.error("Router failed, falling back to QA: %s", e, exc_info=True)
        return Route(
            intent=QA,
            meta={"latency_ms": latency_ms, "fallback": True, "error": str(e), "model": MODEL_ROUTER},
        )

    steps = [intent, *next_steps]
    if QUIZ not in steps and IMAGE not in steps:
        return Route(intent=intent, next_steps=next_steps, meta=meta)  # topic / count only matter for those agents

    if QUIZ in steps and num is None:
        num = extract_question_count(user_input)
    logger.info("route steps=%s num_questions=%s", steps, num)
    logger.debug("route topic=%r", topic)  # student-derived text: DEBUG only
    return Route(intent=intent, topic=topic, num_questions=num, next_steps=next_steps, meta=meta)
