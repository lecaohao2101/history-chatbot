"""Shared agent loop: model calls a tool → run the tool → return the result to the model.

An async generator that emits events (ToolStart/ToolEnd/TextDelta) and finishes with a
``LoopResult``. The LLM is injected (``stream_with_tools``), so it can be tested with a fake LLM.
"""
from __future__ import annotations

import asyncio
import contextvars
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Callable, Dict, Iterator, List, Optional, Tuple


from app.observability import get_observability
from app.orchestrator import events
from app.orchestrator.parallel import get_writer
from app.orchestrator.llm_types import (
    FunctionCall,
    LLMTurn,
    Message,
    ModelMsg,
    ToolMsg,
    ToolSpec,
)
from app.utils.config import TOOL_TIMEOUT_SECONDS

logger = logging.getLogger(__name__)


@dataclass
class ToolCallRecord:
    name: str
    args: Dict[str, Any]
    result: Dict[str, Any]
    forced: bool = False


@dataclass
class ToolStart:
    name: str
    args: Dict[str, Any]


@dataclass
class ToolEnd:
    name: str
    args: Dict[str, Any]
    result: Dict[str, Any]


@dataclass
class TextDelta:
    text: str


@dataclass
class LoopResult:
    text: str
    records: List[ToolCallRecord] = field(default_factory=list)
    rounds: int = 0          # number of tool rounds executed
    model_turns: int = 0     # number of model calls
    forced: bool = False     # True if a tool call had to be forced on the first turn


LoopEvent = Any  # ToolStart | ToolEnd | TextDelta | LoopResult

_SENTINEL = object()


async def aiter_sync(gen: Iterator[Any]) -> AsyncIterator[Any]:
    """Run a synchronous generator in a thread without changing its context between items."""
    context = contextvars.copy_context()
    while True:
        item = await asyncio.to_thread(context.run, next, gen, _SENTINEL)
        if item is _SENTINEL:
            return
        yield item


def _json_safe_args(args: Any) -> Dict[str, Any]:
    return dict(args) if isinstance(args, dict) else {}


_MAX_PUBLIC_STR = 300


def public_tool_args(args: Any) -> Dict[str, Any]:
    """Args that are safe to show the client: scalars only.

    Lists/objects are dropped on purpose: ``validate_quiz`` receives the not-yet-validated
    questions, which must never reach the client.
    """
    out: Dict[str, Any] = {}
    for key, value in _json_safe_args(args).items():
        if isinstance(value, str):
            out[key] = value[:_MAX_PUBLIC_STR]
        elif isinstance(value, (bool, int, float)) or value is None:
            out[key] = value
    return out


def public_tool_result(name: str, result: Dict[str, Any]) -> Dict[str, Any]:
    """Short summary of a tool result for the client: scalars and counts, never document/question text."""
    out: Dict[str, Any] = {}
    for key, value in (result or {}).items():
        if key == "error":
            out[key] = "tool_failed"  # the model sees the real text; exception details (hosts, queries) never reach the browser
        elif isinstance(value, str):
            out[key] = value[:_MAX_PUBLIC_STR]
        elif isinstance(value, (bool, int, float)) or value is None:
            out[key] = value
        elif isinstance(value, (list, dict)):
            out[f"{key}_count"] = len(value)
    docs = (result or {}).get("documents")
    if name == "retrieve_documents" and isinstance(docs, list):
        pages = {p for d in docs if isinstance(d, dict) for p in (d.get("pages") or [])}
        out["pages"] = sorted(pages, key=str)
    return out


def _emit(line: str) -> None:
    """Write a custom stream event; a no-op outside a LangGraph run (unit tests, scripts)."""
    try:
        get_writer()(line)
    except Exception:  # noqa: BLE001 - no stream writer available, nothing to report to
        pass


async def execute_tool(
    tools_by_name: Dict[str, ToolSpec],
    call: FunctionCall,
    timeout: float = TOOL_TIMEOUT_SECONDS,
) -> Dict[str, Any]:
    """Run one tool and report it to the client (tool_start / tool_result events)."""
    call_id = f"call_{uuid.uuid4().hex[:12]}"
    public_args = public_tool_args(call.args)
    _emit(events.tool_start(call_id, call.name, public_args))
    started = time.perf_counter()
    result = await _run_tool(tools_by_name, call, timeout)
    public_result = public_tool_result(call.name, result)
    ms = round((time.perf_counter() - started) * 1000)
    if "error" in (result or {}):
        logger.warning("tool %s FAILED %dms: %s", call.name, ms, result.get("error"))
    else:
        summary = {k: v for k, v in public_result.items() if k != "query"}  # the query is student-derived: DEBUG only
        logger.info("tool %s ok %dms result=%s", call.name, ms, summary)
    logger.debug("tool %s args=%s", call.name, public_args)  # may carry student-derived text: DEBUG only
    _emit(events.tool_result(call_id, call.name, public_result))
    return result


async def _run_tool(
    tools_by_name: Dict[str, ToolSpec],
    call: FunctionCall,
    timeout: float,
) -> Dict[str, Any]:
    """Run one tool; errors/timeouts are returned as {"error": ...} for the model to handle."""
    obs = get_observability()
    obs_type = "retriever" if call.name == "retrieve_documents" else "tool"
    safe_args = _json_safe_args(call.args)
    with obs.observation(
        f"tool.{call.name}",
        as_type=obs_type,
        input=safe_args,
    ) as span:
        tool = tools_by_name.get(call.name)
        if tool is None:
            out = {"error": f"Tool '{call.name}' không tồn tại."}
            span.update(output=out, level="WARNING", status_message="Unknown tool")
            return out
        try:
            result = await asyncio.wait_for(asyncio.to_thread(tool.func, **safe_args), timeout)
        except asyncio.TimeoutError:
            logger.warning("Tool %s timed out after %ss", call.name, timeout)
            out = {"error": f"Tool '{call.name}' quá thời gian ({timeout}s)."}
            span.update(output=out, level="ERROR", status_message="Timeout")
            return out
        except TypeError as e:
            logger.warning("Tool %s called with bad arguments (keys=%s): %s", call.name, sorted(call.args or {}), e)
            logger.debug("bad arguments of %s: %r", call.name, call.args)
            out = {"error": f"Tham số không hợp lệ cho tool '{call.name}': {e}"}
            span.update(output=out, level="WARNING", status_message="Invalid arguments")
            return out
        except Exception as e:  # noqa: BLE001 - a failing tool must not crash the loop
            logger.error("Tool %s failed: %s", call.name, e, exc_info=True)
            out = {"error": f"Tool '{call.name}' gặp lỗi: {e}"}
            span.update(output=out, level="ERROR", status_message=str(e))
            return out
        normalized = result if isinstance(result, dict) else {"result": result}
        span.update(output=normalized)
        return normalized


async def run_agent_loop(
    llm: Any,
    *,
    system_instruction: str,
    messages: List[Message],
    tools: List[ToolSpec],
    max_tool_rounds: int = 3,
    require_tool_first: bool = False,
    forced_first_call: Optional[Callable[[], FunctionCall]] = None,
    stop_after_tools: bool = False,
    tool_timeout: float = TOOL_TIMEOUT_SECONDS,
    first_turn_model: Optional[str] = None,
) -> AsyncIterator[LoopEvent]:
    """Run the agent loop.

    - ``max_tool_rounds``: maximum number of tool rounds. Once exhausted, the model is
      forced to answer (the final turn declares no tools), so the loop always stops.
    - ``require_tool_first``: the first turn must call a tool. If the model answers
      directly, that text is dropped and ``forced_first_call`` is run instead.
    - ``stop_after_tools``: stop right after the first tool round (no further model calls).
    - ``first_turn_model``: model for the buffered first turn (it only writes the tool call, so a
      faster model can do it); later turns, including the streamed answer, use the default model.
    """
    messages = list(messages)
    tools_by_name = {t.name: t for t in tools}
    records: List[ToolCallRecord] = []
    rounds = 0
    model_turns = 0
    forced = False

    async def run_calls(calls: List[FunctionCall], *, was_forced: bool) -> AsyncIterator[LoopEvent]:
        results: List[tuple[str, Dict[str, Any]]] = []
        for call in calls:
            args = _json_safe_args(call.args)
            yield ToolStart(call.name, args)
            result = await execute_tool(tools_by_name, call, tool_timeout)
            records.append(ToolCallRecord(call.name, args, result, forced=was_forced))
            yield ToolEnd(call.name, args, result)
            results.append((call.name, result))
        messages.append(ToolMsg(results))

    while True:
        tools_now = tools if rounds < max_tool_rounds else []
        buffering = require_tool_first and rounds == 0 and bool(tools_now)

        model_turns += 1
        buffered: List[str] = []
        all_text: List[str] = []
        turn: Optional[LLMTurn] = None
        if buffering and first_turn_model:
            stream = llm.stream_with_tools(messages, tools_now, system_instruction, model=first_turn_model)
        else:
            stream = llm.stream_with_tools(messages, tools_now, system_instruction)
        async for kind, value in aiter_sync(stream):
            if kind == "text":
                all_text.append(value)
                if buffering:
                    buffered.append(value)
                else:
                    yield TextDelta(value)
            elif kind == "turn":
                turn = value
        if turn is None:
            # The LLM did not emit a final "turn": rebuild it from the received text chunks.
            turn = LLMTurn(text="".join(all_text))

        calls = list(turn.function_calls) if tools_now else []

        if calls:
            # Any preamble before the tool call is dropped while the first turn is buffered.
            messages.append(ModelMsg(turn))
            async for ev in run_calls(calls, was_forced=False):
                yield ev
            rounds += 1
            if stop_after_tools:
                yield LoopResult("", records, rounds, model_turns, forced)
                return
            continue

        if buffering:
            if forced_first_call is not None:
                # The model answered without retrieving → force a tool call, then let the model continue.
                call = forced_first_call()
                forced = True
                messages.append(ModelMsg(LLMTurn(text="", function_calls=[call])))
                async for ev in run_calls([call], was_forced=True):
                    yield ev
                rounds += 1
                if stop_after_tools:
                    yield LoopResult("", records, rounds, model_turns, forced)
                    return
                continue
            # No way to force a call: accept the buffered answer.
            for piece in buffered:
                yield TextDelta(piece)

        if stop_after_tools:
            # The model called no tool and there is no forced call: finish empty.
            yield LoopResult("", records, rounds, model_turns, forced)
            return

        yield LoopResult(turn.text, records, rounds, model_turns, forced)
        return
