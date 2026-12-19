"""NDJSON events sent to the frontend (one JSON object per line).

type: status | meta | text | image | quiz | error | tool_start | tool_result | step_start | step_end

tool_start / tool_result describe a tool call (public, already-sanitized args/summary only).
The legacy /chat client ignores them; the AG-UI adapter turns them into TOOL_CALL_* events.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional


def _line(payload: Dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False) + "\n"


def type_of(line: Any) -> str:
    """The ``type`` of an NDJSON line (for logging); "?" if it cannot be read."""
    try:
        return str(json.loads(line).get("type", "?"))
    except Exception:  # noqa: BLE001
        return "?"


def status(message: str) -> str:
    return _line({"type": "status", "message": message})


def meta(trace_id: str) -> str:
    return _line({"type": "meta", "trace_id": trace_id})


def text(content: str) -> str:
    return _line({"type": "text", "content": content})


def image(mime_type: str, data: str) -> str:
    return _line({"type": "image", "mime_type": mime_type, "data": data})


def quiz(questions: List[Dict[str, Any]], *, requested: int, notice: Optional[str] = None) -> str:
    return _line({"type": "quiz", "questions": questions, "requested": requested, "notice": notice})


def error(message: str) -> str:
    return _line({"type": "error", "message": message})


def step_start(name: str) -> str:
    """A graph node (agent or a node inside an agent) started; ``name`` is a path like "qa_agent/qa_tools"."""
    return _line({"type": "step_start", "name": name})


def step_end(name: str, *, ok: bool, ms: int) -> str:
    return _line({"type": "step_end", "name": name, "ok": ok, "ms": ms})


def tool_start(call_id: str, name: str, args: Dict[str, Any]) -> str:
    return _line({"type": "tool_start", "id": call_id, "name": name, "args": args})


def tool_result(call_id: str, name: str, result: Dict[str, Any]) -> str:
    return _line({"type": "tool_result", "id": call_id, "name": name, "result": result})


def is_status(line: Any) -> bool:
    """True for a progress ("status") line: those are shown at once even while other output waits its turn."""
    return isinstance(line, str) and line.startswith('{"type": "status"')
