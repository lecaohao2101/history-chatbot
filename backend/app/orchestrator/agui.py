"""AG-UI adapter: exposes the existing agents over the AG-UI protocol.

The agents keep emitting the internal NDJSON events from ``events.py``; this module
translates them into AG-UI events so CopilotKit (through CopilotRuntime) can consume
them. The legacy ``/chat`` endpoint is untouched.

  status → CUSTOM "status"   (value: str)
  text   → TEXT_MESSAGE_START / TEXT_MESSAGE_CONTENT / TEXT_MESSAGE_END
  image  → CUSTOM "image"    (value: {mime_type, data})
  quiz   → CUSTOM "quiz"     (value: {questions, requested, notice})
  step_start / step_end → STEP_STARTED / STEP_FINISHED   (step_name: "qa_agent" or "qa_agent/qa_tools")
  tool_start  → TOOL_CALL_START / TOOL_CALL_ARGS / TOOL_CALL_END   (args: scalars only)
  tool_result → TOOL_CALL_RESULT (content: JSON summary, never document or question text)
  error  → RUN_ERROR         (the run ends; no RUN_FINISHED follows)

Conversation memory stays on the server (``ConversationMemory``): only the last user
message of ``RunAgentInput.messages`` is used. The session id is ``forwarded_props.session_id``
when the frontend sends one (CopilotKit Intelligence needs UUID thread ids, while the app's
session ids are not UUIDs), otherwise ``thread_id``.
"""
from __future__ import annotations

import json
import logging
import uuid
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple

from ag_ui.core import (
    BaseEvent,
    CustomEvent,
    RunAgentInput,
    RunErrorEvent,
    RunFinishedEvent,
    RunStartedEvent,
    StepFinishedEvent,
    StepStartedEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    ToolCallArgsEvent,
    ToolCallEndEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
)

logger = logging.getLogger(__name__)

STATUS_EVENT = "status"
META_EVENT = "meta"
IMAGE_EVENT = "image"
QUIZ_EVENT = "quiz"

MAX_MESSAGE_CHARS = 5000
MAX_SESSION_ID_CHARS = 128
INTERNAL_ERROR_MESSAGE = "Lỗi máy chủ, em thử lại sau nhé."


class AguiInputError(ValueError):
    """Invalid run input; reported to the client as RUN_ERROR with code "bad_request"."""


def last_user_text(run_input: RunAgentInput) -> str:
    """Text of the last user message (string content or the text parts of multimodal content)."""
    for message in reversed(run_input.messages):
        if getattr(message, "role", None) != "user":
            continue
        content = message.content
        if isinstance(content, str):
            return content.strip()
        parts = [getattr(part, "text", "") for part in content or [] if getattr(part, "type", "") == "text"]
        return "\n".join(p for p in parts if p).strip()
    return ""


def session_id_of(run_input: RunAgentInput) -> str:
    """Conversation session id: ``forwarded_props.session_id`` if present, else ``thread_id``."""
    props = run_input.forwarded_props if isinstance(run_input.forwarded_props, dict) else {}
    session_id = props.get("session_id")
    if session_id is None:
        return run_input.thread_id
    if not isinstance(session_id, str):
        raise AguiInputError("session_id không hợp lệ")
    return session_id


def validate_input(run_input: RunAgentInput) -> Tuple[str, str]:
    """Return (session id, user text), or raise ``AguiInputError`` (same limits as ``/chat``)."""
    session_id = session_id_of(run_input)
    if not session_id or len(session_id) > MAX_SESSION_ID_CHARS or any(ord(c) < 32 or ord(c) == 127 for c in session_id):
        raise AguiInputError("session_id không hợp lệ")
    text = last_user_text(run_input)
    if not text:
        raise AguiInputError("Message cannot be empty")
    if len(text) > MAX_MESSAGE_CHARS:
        raise AguiInputError(f"Message too long (max {MAX_MESSAGE_CHARS} characters)")
    return session_id, text


class NdjsonTranslator:
    """Stateful translation of internal NDJSON events into AG-UI events."""

    def __init__(self, message_id: Optional[str] = None) -> None:
        self.message_id = message_id or str(uuid.uuid4())
        self.failed = False
        self._text_open = False
        self._text_started = False
        self._buffer = ""

    def feed(self, chunk: str) -> List[BaseEvent]:
        """Accept a raw NDJSON chunk (may hold several or partial lines)."""
        self._buffer += chunk
        *lines, self._buffer = self._buffer.split("\n")
        out: List[BaseEvent] = []
        for line in lines:
            out.extend(self._line(line))
        return out

    def close(self) -> List[BaseEvent]:
        """Flush the remaining buffer and close an open text message."""
        out = self._line(self._buffer)
        self._buffer = ""
        return out + self._end_text()

    # ------------------------------------------------------------------ internals
    def _line(self, line: str) -> List[BaseEvent]:
        line = line.strip()
        if not line or self.failed:
            return []
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            logger.warning("Skipping invalid NDJSON line: %.80s", line)
            return []
        return self.convert(payload)

    def convert(self, payload: Dict[str, Any]) -> List[BaseEvent]:
        kind = payload.get("type")
        if kind == "text":
            content = payload.get("content") or ""
            if not content:
                return []
            out = self._start_text()
            out.append(TextMessageContentEvent(message_id=self.message_id, delta=content))
            return out
        if kind == "status":
            return [CustomEvent(name=STATUS_EVENT, value=payload.get("message") or "")]
        if kind == "meta":
            trace_id = payload.get("trace_id")
            return [CustomEvent(name=META_EVENT, value={"trace_id": trace_id})] if trace_id else []
        if kind == "image":
            value = {"mime_type": payload.get("mime_type"), "data": payload.get("data")}
            return self._end_text() + [CustomEvent(name=IMAGE_EVENT, value=value)]
        if kind == "quiz":
            value = {
                "questions": payload.get("questions") or [],
                "requested": payload.get("requested"),
                "notice": payload.get("notice"),
            }
            return self._end_text() + [CustomEvent(name=QUIZ_EVENT, value=value)]
        if kind == "tool_start":
            call_id, name = payload.get("id"), payload.get("name")
            if not call_id or not name:
                return []
            args = json.dumps(payload.get("args") or {}, ensure_ascii=False)
            return self._end_text() + [
                ToolCallStartEvent(tool_call_id=call_id, tool_call_name=name),
                ToolCallArgsEvent(tool_call_id=call_id, delta=args),
                ToolCallEndEvent(tool_call_id=call_id),
            ]
        if kind == "tool_result":
            call_id = payload.get("id")
            if not call_id:
                return []
            content = json.dumps(payload.get("result") or {}, ensure_ascii=False)
            return [
                ToolCallResultEvent(
                    message_id=str(uuid.uuid4()), tool_call_id=call_id, content=content, role="tool"
                )
            ]
        if kind in ("step_start", "step_end"):
            name = payload.get("name")
            if not name:
                return []
            step = StepStartedEvent if kind == "step_start" else StepFinishedEvent
            return [step(step_name=name)]
        if kind == "error":
            self.failed = True
            message = payload.get("message") or INTERNAL_ERROR_MESSAGE
            return self._end_text() + [RunErrorEvent(message=message, code="agent_error")]
        logger.warning("Unknown NDJSON event type: %r", kind)
        return []

    def _start_text(self) -> List[BaseEvent]:
        if self._text_open:
            return []
        if self._text_started:
            # A later agent writes again after an image/quiz closed the previous message: AG-UI needs a new id.
            self.message_id = str(uuid.uuid4())
        self._text_started = True
        self._text_open = True
        return [TextMessageStartEvent(message_id=self.message_id, role="assistant")]

    def _end_text(self) -> List[BaseEvent]:
        if not self._text_open:
            return []
        self._text_open = False
        return [TextMessageEndEvent(message_id=self.message_id)]


async def run_agui(agent_system: Any, run_input: RunAgentInput, user_id: Optional[str]) -> AsyncIterator[BaseEvent]:
    """Run one AG-UI turn: RUN_STARTED → agent events → RUN_FINISHED (or RUN_ERROR)."""
    thread_id, run_id = run_input.thread_id, run_input.run_id
    yield RunStartedEvent(thread_id=thread_id, run_id=run_id)

    translator = NdjsonTranslator()
    try:
        session_id, text = validate_input(run_input)
        route = await agent_system.route(text, session_id, user_id)
        async for chunk in agent_system.stream(route, text, session_id, user_id):
            for event in translator.feed(chunk):
                yield event
            if translator.failed:
                return
        for event in translator.close():
            yield event
        if translator.failed:
            return
    except AguiInputError as e:
        yield RunErrorEvent(message=str(e), code="bad_request")
        return
    except Exception:  # noqa: BLE001 - any failure must end the run with RUN_ERROR
        logger.error("AG-UI run failed", exc_info=True)
        yield RunErrorEvent(message=INTERNAL_ERROR_MESSAGE, code="internal_error")
        return

    yield RunFinishedEvent(thread_id=thread_id, run_id=run_id)
