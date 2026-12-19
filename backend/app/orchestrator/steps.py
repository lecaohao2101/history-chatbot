"""Step events: what the graph is really doing, taken from LangGraph's own task events (not hand-written text).

``AgentSystem.stream`` asks LangGraph for the ``tasks`` stream next to ``custom``. Every node of the top-level graph
(router, qa_agent, reviewer_agent, ...) and every node inside the QA / Quiz subgraphs reports when it starts and
when it ends, with the real duration and whether it failed. ``StepTracker`` turns those into ``step_start`` /
``step_end`` events (AG-UI STEP_STARTED / STEP_FINISHED) and into log lines. Steps of a parallel stage start together.
A step name is a path: ``qa_agent`` for an agent, ``qa_agent/qa_tools`` for a node inside it.
"""
from __future__ import annotations

import logging
import time
from typing import Any, Dict, Optional, Sequence, Tuple

from app.orchestrator import events

logger = logging.getLogger(__name__)

# Plumbing nodes the student has no use for seeing.
HIDDEN_NODES = frozenset({"advance", "quiz_close", "__start__", "__end__"})
MAX_DEPTH = 1  # top-level graph + one subgraph level (the agents' own nodes)


class StepTracker:
    def __init__(self) -> None:
        self._open: Dict[str, Tuple[str, float]] = {}

    @staticmethod
    def _path(namespace: Sequence[str], name: str) -> str:
        parent = namespace[0].split(":")[0] if namespace else ""
        return f"{parent}/{name}" if parent else name

    def handle(self, namespace: Sequence[str], payload: Dict[str, Any]) -> Optional[str]:
        """The NDJSON line for one LangGraph task event, or None when it is not worth showing."""
        name = payload.get("name")
        task_id = payload.get("id")
        if not name or not task_id or name in HIDDEN_NODES or len(namespace) > MAX_DEPTH:
            return None
        if "result" not in payload and "error" not in payload:  # task start
            path = self._path(namespace, name)
            self._open[task_id] = (path, time.perf_counter())
            logger.info("step start  %s", path)
            return events.step_start(path)
        started = self._open.pop(task_id, None)
        if started is None:
            return None
        path, t0 = started
        ms = round((time.perf_counter() - t0) * 1000)
        ok = not payload.get("error")
        if ok:
            logger.info("step end    %s %dms", path, ms)
        else:
            logger.error("step FAILED %s %dms: %s", path, ms, payload.get("error"))
        return events.step_end(path, ok=ok, ms=ms)

    def close_open(self) -> list[str]:
        """End every step still open (the turn stopped or failed) so a client never shows a step as running forever."""
        lines = []
        for path, t0 in self._open.values():
            lines.append(events.step_end(path, ok=False, ms=round((time.perf_counter() - t0) * 1000)))
        self._open.clear()
        return lines
