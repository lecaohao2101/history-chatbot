"""Conversation memory shared by all agents.

- Logged-in users: stored in / read from MongoDB (``chat_history``).
- Anonymous users: in-process deque per ``session_id`` (capped number of sessions).
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections import OrderedDict, deque
from dataclasses import dataclass
from typing import Any, Callable, Deque, Dict, List, Optional

from app.databases.database import get_history_from_mongo, save_message_to_mongo
from app.orchestrator.parallel import defer_active

logger = logging.getLogger(__name__)

HISTORY_WINDOW = 8
MAX_ANON_SESSIONS = 500
QUIZ_SUMMARY_MAX_QUESTIONS = 10


@dataclass
class MemoryItem:
    role: str  # "user" | "assistant"
    content: str
    message_type: str = "text"  # "text" | "image" | "quiz"
    image: Optional[Dict[str, Any]] = None


def _is_image_item(item: Dict[str, Any]) -> bool:
    if item.get("message_type") == "image":
        return True
    if item.get("image") is not None:
        return True
    return "<img" in str(item.get("content") or "").lower()


def _summarize_quiz(content: str) -> str:
    """Turn quiz JSON into a short summary for the LLM context."""
    try:
        data = json.loads(content)
        questions = data.get("questions") or []
        lines = [f"{i + 1}. {q.get('q', '')}" for i, q in enumerate(questions[:QUIZ_SUMMARY_MAX_QUESTIONS])]
        return f"[Đã tạo bộ quiz {len(questions)} câu]\n" + "\n".join(lines)
    except Exception:  # noqa: BLE001 - legacy or corrupt quiz content: use it verbatim
        return str(content)


def render_history(items: List[Dict[str, Any]]) -> str:
    lines = []
    for item in items:
        if _is_image_item(item) and item.get("message_type") != "quiz":
            continue
        role = "Học sinh" if item.get("role") == "user" else "Giáo viên"
        content = item.get("content", "")
        if item.get("message_type") == "quiz":
            content = _summarize_quiz(content)
        lines.append(f"{role}: {content}")
    return "\n".join(lines)


class ConversationMemory:
    def __init__(
        self,
        history_fn: Callable[..., List[Dict[str, Any]]] = get_history_from_mongo,
        save_fn: Callable[..., None] = save_message_to_mongo,
        window: int = HISTORY_WINDOW,
        max_anon_sessions: int = MAX_ANON_SESSIONS,
    ) -> None:
        self._history_fn = history_fn
        self._save_fn = save_fn
        self._window = window
        self._max_anon_sessions = max_anon_sessions
        self._anon: "OrderedDict[str, Deque[Dict[str, Any]]]" = OrderedDict()

    def _anon_memory(self, session_id: str) -> Deque[Dict[str, Any]]:
        if session_id in self._anon:
            self._anon.move_to_end(session_id)
        else:
            self._anon[session_id] = deque(maxlen=self._window)
            while len(self._anon) > self._max_anon_sessions:
                self._anon.popitem(last=False)
        return self._anon[session_id]

    async def history_text(self, session_id: str, user_id: Optional[str]) -> str:
        """Recent history as text (images dropped, quizzes summarized). Empty if there is none."""
        try:
            if user_id:
                items = await asyncio.to_thread(self._history_fn, user_id, session_id, self._window)
                return render_history(items or [])
            existing = self._anon.get(session_id)
            if existing is None:
                return ""  # reading an unknown session must not allocate it (avoids evicting other sessions from the cache)
            self._anon.move_to_end(session_id)
            return render_history(list(existing))
        except Exception as e:  # noqa: BLE001 - a history fetch error should not break the answer
            logger.error("Failed to load history: %s", e, exc_info=True)
            return ""

    async def remember(self, session_id: str, user_id: Optional[str], items: List[MemoryItem]) -> None:
        """Save the messages of one conversation turn.

        Inside a parallel branch the write waits for the branch's turn, so history keeps the plan order.
        """
        if defer_active(lambda: self._store(session_id, user_id, items)):
            return
        try:
            await self._store(session_id, user_id, items)
        except Exception as e:  # noqa: BLE001 - the answer was already streamed: losing one history row beats a RUN_ERROR
            logger.error("Failed to save conversation turn: %s", e, exc_info=True)

    async def _store(self, session_id: str, user_id: Optional[str], items: List[MemoryItem]) -> None:
        if user_id:
            for it in items:
                await asyncio.to_thread(
                    self._save_fn, user_id, session_id, it.role, it.content, it.image, it.message_type
                )
            return
        mem = self._anon_memory(session_id)
        for it in items:
            mem.append(
                {
                    "role": it.role,
                    "content": it.content,
                    "message_type": it.message_type,
                    "image": it.image,
                }
            )
