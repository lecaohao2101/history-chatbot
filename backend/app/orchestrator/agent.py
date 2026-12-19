"""LangGraph Multi-Agent Orchestrator (supervisor + hybrid plan: sequential stages, parallel fan-out).

The router turns the request into a plan of agent steps (e.g. ["QA", "QUIZ", "IMAGE"]). The graph runs it in stages:

    router → <first agent> → advance → <next stage> → advance → ... → END

The first agent runs alone: it produces what the rest builds on (the QA answer and its textbook passages). The steps
that follow are independent of each other (Reviewer, Quiz, Image), so a run of them is one *parallel stage*: the
graph fans out to all of them in the same LangGraph superstep and ``advance`` is the fan-in. ``parallel.py`` makes
the output (events and saved history) come out in plan order, exactly as a sequential run would.

Agents: QA (ReAct subgraph), Quiz (generate/validate subgraph), Image, Chitchat, and Reviewer. The system itself adds
the Reviewer after a QA answer that found documents, and an Image step after a long or battle-like answer.
They hand work over through the shared ``TutorState`` (final_answer, retrieved docs).
"""
from __future__ import annotations

import logging
import time
from typing import Any, AsyncIterator, Callable, Dict, List, Optional, Union

from langgraph.graph import END, START, StateGraph

from app.observability import get_observability
from app.orchestrator import events
from app.orchestrator.chat_agent import ChitchatAgent
from app.orchestrator.graph_state import TutorState
from app.orchestrator.image_agent import ImageAgent, should_auto_illustrate
from app.orchestrator.llm_types import ToolSpec
from app.orchestrator.memory import ConversationMemory
from app.orchestrator.parallel import OrderedEmitter, scoped
from app.orchestrator.qa_agent import QAAgent
from app.orchestrator.quiz_agent import QuizAgent
from app.orchestrator.reviewer_agent import ReviewerAgent
from app.orchestrator.steps import StepTracker
from app.orchestrator.router import CHITCHAT, IMAGE, QA, QUIZ, REVIEW, Route, route_request

# plan step -> graph node
NODE_FOR_STEP = {
    QA: "qa_agent",
    QUIZ: "quiz_agent",
    IMAGE: "image_agent",
    CHITCHAT: "chitchat_agent",
    REVIEW: "reviewer_agent",
}

# Steps that only need what the first agent produced and do not depend on each other: they can run side by side.
PARALLEL_STEPS = (REVIEW, QUIZ, IMAGE)
# Hand-over keys that several parallel branches would write at once: a branch in a parallel group leaves them alone.
HANDOVER_KEYS = ("docs", "docs_count", "final_answer")

logger = logging.getLogger(__name__)


def group_steps(plan: List[str], step: int) -> List[str]:
    """The steps that run together from ``step``: the first step runs alone, then a run of independent steps."""
    if step >= len(plan):
        return []
    if step == 0 or plan[step] not in PARALLEL_STEPS:
        return [plan[step]]
    end = step
    while end < len(plan) and plan[end] in PARALLEL_STEPS:
        end += 1
    return plan[step:end]


def default_llm() -> Any:
    from app.services import key_manager_gemini

    if key_manager_gemini.key_manager is None:
        raise RuntimeError("GOOGLE_API_KEY chưa được cấu hình")
    return key_manager_gemini.key_manager


class AgentSystem:
    def __init__(
        self,
        llm_provider: Callable[[], Any] = default_llm,
        memory: Optional[ConversationMemory] = None,
        retrieve_tool: Optional[ToolSpec] = None,
        image_enabled: Optional[Callable[[], bool]] = None,
        reviewer_enabled: Optional[Callable[[], bool]] = None,
    ) -> None:
        self._llm_provider = llm_provider
        self.memory = memory or ConversationMemory()
        self.qa_agent = QAAgent(llm_provider, self.memory, retrieve_tool=retrieve_tool)
        self.quiz_agent = QuizAgent(llm_provider, self.memory, retrieve_tool=retrieve_tool)
        self.chitchat_agent = ChitchatAgent(llm_provider, self.memory)
        image_kwargs = {"enabled": image_enabled} if image_enabled else {}
        self.image_agent = ImageAgent(llm_provider, self.memory, retrieve_tool=retrieve_tool, **image_kwargs)
        reviewer_kwargs = {"enabled": reviewer_enabled} if reviewer_enabled else {}
        self.reviewer_agent = ReviewerAgent(llm_provider, self.memory, **reviewer_kwargs)
        self.graph = self._build_graph()

    def _build_graph(self):
        async def router_node(state: TutorState) -> Dict[str, Any]:
            obs = get_observability()
            user_input = state["user_input"]
            session_id = state["session_id"]
            user_id = state.get("user_id")
            history = state.get("history")
            if history is None:
                history = await self.memory.history_text(session_id, user_id)

            route = state.get("route")
            if route is not None and route.trace_id:
                # route() already ran the router (span + LLM call) inside this turn's trace: nothing to duplicate.
                return {"history": history, "route": route, "plan": route.steps, "step": 0}
            if route is not None:
                with obs.observation(
                    "router_classify",
                    as_type="span",
                    input={"user_input": user_input, "has_history": bool(history)},
                    output={
                        "intent": route.intent,
                        "topic": route.topic,
                        "num_questions": route.num_questions,
                        "next_steps": route.next_steps,
                    },
                    metadata=route.meta or None,
                ):
                    return {"history": history, "route": route, "plan": route.steps, "step": 0}

            llm = self._llm_provider()
            route = await route_request(llm, user_input, history)
            return {"history": history, "route": route, "plan": route.steps, "step": 0}

        def dispatch(state: TutorState) -> Union[str, List[str]]:
            """Node(s) of the next stage (several = run in parallel), or "end" (done, an agent failed, or no material)."""
            plan = state.get("plan") or []
            step = state.get("step", 0)
            group = group_steps(plan, step)
            if not group:
                return "end"
            if step > 0:
                if state.get("error"):
                    return "end"
                # QA found no textbook material: reviewing, a quiz or an image would have nothing to stand on.
                if plan[step - 1] == QA and group[0] in PARALLEL_STEPS and not state.get("docs_count"):
                    return "end"
            nodes = [NODE_FOR_STEP[name] for name in group if name in NODE_FOR_STEP]
            if not nodes:
                return "end"
            return nodes[0] if len(nodes) == 1 else nodes

        async def advance(state: TutorState) -> Dict[str, Any]:
            """Fan-in: finish the stage; the system may add steps after a good QA answer, then prepare the next stage."""
            obs = get_observability()
            plan = list(state.get("plan") or [])
            step = state.get("step", 0)
            finished = group_steps(plan, step)

            previous = state.get("emitter")
            if previous is not None:  # the stage just finished ran in parallel: report what that saved
                summary = previous.summary()
                obs.record_score(
                    trace_id=state.get("trace_id"),
                    name="parallel_speedup_ms",
                    value=summary["saved_ms"],
                    session_id=state.get("session_id"),
                    metadata=summary,
                )

            update: Dict[str, Any] = {"step": step + max(1, len(finished)), "emitter": None}
            if finished == [QA] and not state.get("error") and state.get("docs_count"):
                if self.reviewer_agent.enabled() and REVIEW not in plan:
                    plan.insert(step + 1, REVIEW)
                if (
                    IMAGE not in plan
                    and self.image_agent.enabled()
                    and should_auto_illustrate(state.get("user_input", ""), state.get("final_answer", ""))
                ):
                    plan.append(IMAGE)
                    update["auto_image"] = True
                update["plan"] = plan

            upcoming = dispatch({**state, **update})
            if isinstance(upcoming, list):  # several agents will run at once: they share one ordered emitter
                update["emitter"] = OrderedEmitter(upcoming)
                logger.info("next stage: %s in PARALLEL (output released in this order)", upcoming)
            else:
                logger.info("next stage: %s", upcoming)
            return update

        builder = StateGraph(TutorState)
        builder.add_node("router", router_node)
        builder.add_node("qa_agent", self.qa_agent.graph)
        builder.add_node("quiz_agent", self.quiz_agent.graph)  # its nodes are @scoped and end in quiz_close
        builder.add_node("chitchat_agent", self.chitchat_agent.run_node)
        builder.add_node("image_agent", scoped("image_agent", finish=True, strip=HANDOVER_KEYS)(self.image_agent.run_node))
        builder.add_node(
            "reviewer_agent", scoped("reviewer_agent", finish=True, strip=HANDOVER_KEYS)(self.reviewer_agent.run_node)
        )
        builder.add_node("advance", advance)

        targets = {**{node: node for node in NODE_FOR_STEP.values()}, "end": END}
        builder.add_edge(START, "router")
        builder.add_conditional_edges("router", dispatch, targets)
        for node in NODE_FOR_STEP.values():
            builder.add_edge(node, "advance")
        builder.add_conditional_edges("advance", dispatch, targets)
        return builder.compile()

    def get_mermaid_diagram(self, *, xray: bool = True) -> str:
        return self.graph.get_graph(xray=xray).draw_mermaid()

    async def route(self, user_input: str, session_id: str, user_id: Optional[str] = None) -> Route:
        llm = self._llm_provider()
        history = await self.memory.history_text(session_id, user_id)
        # The turn's root span does not exist yet (its name and tags come from this plan), so reserve the trace id now:
        # the router span and its LLM call join the same trace instead of becoming a separate one.
        obs = get_observability()
        trace_id = obs.new_trace_id()
        with obs.bind_trace_id(trace_id):
            route = await route_request(llm, user_input, history)
        route.trace_id = trace_id
        logger.info(
            "router plan=%s topic_set=%s quiz_questions=%s fallback=%s",
            route.steps, bool(route.topic), route.num_questions, bool(route.meta.get("fallback")),
        )
        return route

    async def stream(
        self, route: Optional[Route], user_input: str, session_id: str, user_id: Optional[str] = None
    ) -> AsyncIterator[str]:
        obs = get_observability()
        steps = route.steps if route else []
        intent_label = (route.intent if route else "auto").lower()
        chained = len(steps) > 1
        trace_user = user_id or f"anon:{session_id}"
        trace_handle = obs.start_root_trace(
            "history_tutor_turn",
            trace_id=route.trace_id if route else None,
            user_id=trace_user,
            session_id=session_id,
            input={"user_input": user_input, "intent": route.intent if route else None, "plan": steps},
            tags=[intent_label, "langgraph"] + ([s.lower() for s in steps[1:]] + ["chain"] if chained else []),
            trace_name="history_tutor." + "_".join(s.lower() for s in steps) if steps else f"history_tutor.{intent_label}",
            metadata={"authenticated": bool(user_id)},
        )

        initial: TutorState = {
            "user_input": user_input,
            "session_id": session_id,
            "user_id": user_id,
            "route": route,
            "trace_id": trace_handle.trace_id,
            "started_at": time.perf_counter(),
        }
        meta_sent = False
        # "custom" carries what the agents write (text, quiz, ...); "tasks" is LangGraph's own record of which node
        # started / ended, which becomes the step events (see steps.py): real execution, not hand-written messages.
        graph_stream = self.graph.astream(initial, stream_mode=["custom", "tasks"], subgraphs=True)
        tracker = StepTracker()
        turn_started = time.perf_counter()
        sent: Dict[str, int] = {}
        logger.info(
            "turn start session=%s authenticated=%s plan=%s trace=%s",
            session_id, bool(user_id), steps or "auto", trace_handle.trace_id,
        )
        try:
            while True:
                try:
                    with obs.bind_trace_context(trace_handle.trace_context):
                        namespace, mode, payload = await anext(graph_stream)
                except StopAsyncIteration:
                    break
                if mode == "tasks":
                    line = tracker.handle(namespace, payload)
                    if line is not None:
                        yield line
                    continue
                kind = events.type_of(payload)
                sent[kind] = sent.get(kind, 0) + 1
                yield payload
                if trace_handle.trace_id and not meta_sent:
                    meta_sent = True
                    yield events.meta(trace_handle.trace_id)
            trace_handle.update(output={"completed": True})
            logger.info(
                "turn done  session=%s %dms events=%s", session_id, round((time.perf_counter() - turn_started) * 1000), sent
            )
        except Exception as e:  # noqa: BLE001
            logger.error("LangGraph execution error: %s", e, exc_info=True)
            trace_handle.update(output={"error": str(e)}, level="ERROR", status_message=str(e))
            for line in tracker.close_open():  # no step may stay "running" on the client after a failure
                yield line
            yield events.error("Hệ thống đang gặp lỗi, em thử lại sau nhé.")
        finally:
            trace_handle.end()


agent_system = AgentSystem()
