"""Parallel fan-out support: independent agents run at the same time, their output is delivered in plan order.

After a QA answer the Reviewer, the Quiz and the Image agent do not depend on each other, so the graph runs them in
one superstep. Without care the student would see their output (and the saved history would list it) in whatever
order the LLM calls happen to finish. ``OrderedEmitter`` removes that non-determinism:

- progress lines (``status``) are forwarded immediately, so the student sees all branches working;
- every other event (text, image, quiz, tool events) of a branch is buffered until all branches before it in the
  plan have finished, then flushed in order (the first unfinished branch writes straight through);
- memory writes of a branch are deferred and run in plan order once it is its turn.

The result is the same stream a sequential run would produce, in less time. Agents stay unaware of this: they call
``get_writer()`` (instead of LangGraph's ``get_stream_writer``) and ``ConversationMemory.remember``, both of which
consult the active branch. Outside a parallel group they behave exactly as before.
"""
from __future__ import annotations

import asyncio
import contextvars
import functools
import logging
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple

from langgraph.config import get_stream_writer

from app.orchestrator import events

logger = logging.getLogger(__name__)

Writer = Callable[[Any], None]

# (emitter, branch name) of the agent code currently running inside a parallel group
_ACTIVE: contextvars.ContextVar[Optional[Tuple["OrderedEmitter", str]]] = contextvars.ContextVar(
    "parallel_branch", default=None
)


class _Branch:
    __slots__ = ("name", "index", "writer", "buffer", "memory", "turn", "started", "ended")

    def __init__(self, name: str, index: int) -> None:
        self.name = name
        self.index = index
        self.writer: Optional[Writer] = None
        self.buffer: List[Any] = []
        self.memory: List[Callable[[], Awaitable[None]]] = []
        self.turn = asyncio.Event()
        self.started: Optional[float] = None
        self.ended: Optional[float] = None


class OrderedEmitter:
    """Collects the output of the branches of one parallel group and releases it in ``order``."""

    def __init__(self, order: Sequence[str]) -> None:
        self.order: List[str] = list(order)
        self._branches: Dict[str, _Branch] = {name: _Branch(name, i) for i, name in enumerate(self.order)}
        self._head = 0
        if self.order:
            self._branches[self.order[0]].turn.set()

    def has(self, name: str) -> bool:
        return name in self._branches

    def join(self, name: str, writer: Writer) -> None:
        branch = self._branches[name]
        branch.writer = writer
        if branch.started is None:
            branch.started = time.perf_counter()

    def write(self, name: str, chunk: Any) -> None:
        branch = self._branches[name]
        if branch.writer is None:
            return
        if events.is_status(chunk) or branch.index == self._head:
            branch.writer(chunk)
        else:
            branch.buffer.append(chunk)

    def defer(self, name: str, factory: Callable[[], Awaitable[None]]) -> None:
        self._branches[name].memory.append(factory)

    @staticmethod
    def _flush(branch: _Branch) -> None:
        if branch.writer is not None:
            for chunk in branch.buffer:
                branch.writer(chunk)
            branch.buffer.clear()

    async def finish(self, name: str) -> None:
        """The branch has computed everything: wait for its turn, then release its memory writes and move on."""
        branch = self._branches[name]
        branch.ended = time.perf_counter()
        await branch.turn.wait()
        self._flush(branch)
        for factory in branch.memory:
            try:
                await factory()
            except Exception as e:  # noqa: BLE001 - saving history must never break the turn
                logger.error("Deferred memory write failed (%s): %s", name, e, exc_info=True)
        branch.memory.clear()
        self._head = branch.index + 1
        if self._head < len(self.order):
            nxt = self._branches[self.order[self._head]]
            self._flush(nxt)
            nxt.turn.set()

    def summary(self) -> Dict[str, Any]:
        """Timing of the group: how much time running the branches together saved."""
        spans = [(b.started, b.ended) for b in self._branches.values() if b.started and b.ended]
        if not spans:
            return {"branches": self.order, "busy_ms": 0.0, "wall_ms": 0.0, "saved_ms": 0.0}
        busy = sum(end - start for start, end in spans)
        wall = max(end for _, end in spans) - min(start for start, _ in spans)
        return {
            "branches": self.order,
            "busy_ms": round(busy * 1000, 1),
            "wall_ms": round(wall * 1000, 1),
            "saved_ms": round(max(0.0, busy - wall) * 1000, 1),
        }


def get_writer() -> Writer:
    """The stream writer of the current agent code: order-aware inside a parallel group, LangGraph's otherwise."""
    active = _ACTIVE.get()
    if active is None:
        return get_stream_writer()
    emitter, name = active
    return functools.partial(emitter.write, name)


def defer_active(factory: Callable[[], Awaitable[None]]) -> bool:
    """Postpone ``factory`` until the active branch's turn. False (nothing done) when not in a parallel branch."""
    active = _ACTIVE.get()
    if active is None:
        return False
    emitter, name = active
    emitter.defer(name, factory)
    return True


def scoped(branch: str, *, finish: bool = False, strip: Sequence[str] = ()) -> Callable[[Callable], Callable]:
    """Decorate a graph node so that, inside a parallel group, it runs as ``branch`` of the group's emitter.

    ``finish=True`` marks the whole branch as done when the node returns (single-node agents); multi-node agents
    leave it False and end with a node that calls ``close_branch``. ``strip`` lists state keys the branch must not
    write while running in parallel (they are hand-over keys that several branches would write at once).
    """

    def decorate(fn: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
        @functools.wraps(fn)
        async def node(state: Any, *args: Any, **kwargs: Any) -> Any:
            emitter = state.get("emitter") if hasattr(state, "get") else None
            if emitter is None or not emitter.has(branch):
                return await fn(state, *args, **kwargs)
            emitter.join(branch, get_stream_writer())
            token = _ACTIVE.set((emitter, branch))
            try:
                result = await fn(state, *args, **kwargs)
            finally:
                _ACTIVE.reset(token)
                if finish:
                    await emitter.finish(branch)
            if strip and isinstance(result, dict):
                result = {k: v for k, v in result.items() if k not in strip}
            return result

        return node

    return decorate


async def close_branch(state: Any, branch: str) -> None:
    """Last node of a multi-node agent: release the branch's output and memory writes in plan order."""
    emitter = state.get("emitter")
    if emitter is not None and emitter.has(branch):
        await emitter.finish(branch)
