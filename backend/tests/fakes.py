"""Shared test fakes: fake LLM, fake retrieve tool, fake history store."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional

from app.orchestrator.llm_types import FunctionCall, LLMTurn, ToolSpec
from app.orchestrator.memory import ConversationMemory
from app.orchestrator.quiz_validation import QuizQuestionSchema, QuizSchema


# ---------------------------------------------------------------- fake LLM
@dataclass
class ScriptedTurn:
    chunks: List[str] = field(default_factory=list)
    calls: List[FunctionCall] = field(default_factory=list)


def turn(*chunks: str, calls: Optional[List[FunctionCall]] = None) -> ScriptedTurn:
    return ScriptedTurn(list(chunks), list(calls or []))


def call(name: str, **args: Any) -> FunctionCall:
    return FunctionCall(name, args)


class FakeLLM:
    """Fake LLM: each call pops a pre-scripted item from the corresponding queue."""

    def __init__(
        self,
        tool_turns: Optional[list] = None,
        structured: Optional[list] = None,
        chat_chunks: Optional[List[str]] = None,
        generate_text: str = "an image prompt",
        image: Optional[tuple] = ("image/png", "QUJD"),
    ) -> None:
        self.tool_turns = list(tool_turns or [])
        self.structured = list(structured or [])
        self.chat_chunks = chat_chunks if chat_chunks is not None else ["Chào em!"]
        self.generate_text = generate_text
        self.image = image
        self.tool_log: List[Dict[str, Any]] = []
        self.structured_log: List[Dict[str, Any]] = []

    # --- agent loop
    def stream_with_tools(self, messages, tools, system_instruction=None, temperature=0.5, model=None):
        self.tool_log.append(
            {"messages": list(messages), "tools": [t.name for t in tools], "system": system_instruction, "model": model}
        )
        if not self.tool_turns:
            raise AssertionError("Unexpected stream_with_tools call (script exhausted)")
        item = self.tool_turns.pop(0)
        if isinstance(item, Exception):
            raise item
        for c in item.chunks:
            yield "text", c
        yield "turn", LLMTurn(text="".join(item.chunks), function_calls=list(item.calls))

    # --- router / quiz
    def generate_structured(self, prompt, schema, **kwargs):
        self.structured_log.append({"prompt": prompt, "schema": schema})
        if not self.structured:
            raise AssertionError("Unexpected generate_structured call (script exhausted)")
        item = self.structured.pop(0)
        if isinstance(item, Exception):
            raise item
        if callable(item):
            return item(prompt)
        return item

    # --- chitchat
    def stream_content(self, prompt, use_stream_config=True, **kwargs):
        for c in self.chat_chunks:
            yield c

    # --- image
    def generate_content(self, prompt, **kwargs):
        return SimpleNamespace(text=self.generate_text)

    def generate_image(self, prompt):
        return self.image


# ---------------------------------------------------------------- quiz data
def good_question(i: int = 0, correct: str = "B") -> QuizQuestionSchema:
    return QuizQuestionSchema(
        question=f"Câu hỏi số {i} về trận Bạch Đằng là gì?",
        options=[f"Phương án {i}-1", f"Phương án {i}-2", f"Phương án {i}-3", f"Phương án {i}-4"],
        correct=correct,
        explanation=f"Giải thích chi tiết cho câu số {i} dựa trên sách giáo khoa.",
    )


def make_quiz(n: int, start: int = 0) -> QuizSchema:
    return QuizSchema(questions=[good_question(start + i, "ABCD"[(start + i) % 4]) for i in range(n)])


def bad_question(i: int = 99, *, missing_expl: bool = False, three_options: bool = False) -> QuizQuestionSchema:
    q = good_question(i)
    if missing_expl:
        q.explanation = ""
    if three_options:
        q.options = q.options[:3]
    return q


# ---------------------------------------------------------------- fake retrieve tool
def sample_docs(n: int = 3) -> List[Dict[str, Any]]:
    return [
        {
            "content_text": f"Nội dung SGK đoạn {i}: Ngô Quyền đại thắng quân Nam Hán năm 938.",
            "page_id": 10 + i,
            "page_ids": [10 + i],
            "chapter": "Chương 2",
            "topic": "Bài 5",
        }
        for i in range(n)
    ]


def fake_retrieve_tool(docs: Optional[List[Dict[str, Any]]] = None):
    """Return (ToolSpec, list of calls) for a fake retrieve_documents tool."""
    from app.orchestrator.tools import make_retrieve_tool

    calls: List[tuple] = []
    data = sample_docs() if docs is None else docs

    def search(query: str, limit: int):
        calls.append((query, limit))
        return list(data)

    return make_retrieve_tool(search), calls


# ---------------------------------------------------------------- fake history store
class FakeStore:
    """Stands in for MongoDB: stores messages by (user_id, session_id)."""

    def __init__(self) -> None:
        self.rows: List[Dict[str, Any]] = []

    def save(self, user_id, session_id, role, content, image=None, message_type="text"):
        self.rows.append(
            {
                "timestamp": datetime.now(),
                "user_id": user_id,
                "session_id": session_id,
                "role": role,
                "content": content,
                "image": image,
                "message_type": message_type,
            }
        )

    def history(self, user_id, session_id=None, limit=50):
        rows = [r for r in self.rows if r["user_id"] == user_id and (session_id is None or r["session_id"] == session_id)]
        return rows[-limit:]

    def memory(self, **kwargs) -> ConversationMemory:
        return ConversationMemory(history_fn=self.history, save_fn=self.save, **kwargs)


# ---------------------------------------------------------------- NDJSON reading helpers
def parse_events(lines: List[str]) -> List[Dict[str, Any]]:
    return [json.loads(line) for line in lines if line.strip()]


def without_steps(evs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The events minus step_start / step_end (which report what the graph is doing, not content)."""
    return [e for e in evs if not e["type"].startswith("step_")]


async def collect(agen) -> List[Dict[str, Any]]:
    out = []
    async for line in agen:
        out.append(line)
    return parse_events(out)


def types_of(evs: List[Dict[str, Any]]) -> List[str]:
    return [e["type"] for e in evs]
