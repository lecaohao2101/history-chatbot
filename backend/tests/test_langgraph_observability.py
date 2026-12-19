"""Tests for LangGraph orchestration, LangFuse OTEL traces, token usage, live evals, and /feedback."""
from __future__ import annotations

import asyncio
import json
import uuid
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from google import genai
from google.genai import types
from langfuse import Langfuse
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

import app.main as main
from app.observability import ObservabilityService, get_observability, set_observability
from app.observability.evaluations import (
    QALiveJudgeSchema,
    QuizLiveJudgeSchema,
    compute_deterministic_scores,
    run_llm_judge_live_eval,
)
from app.orchestrator.agent import AgentSystem
from app.orchestrator.llm_types import UserMsg
from app.orchestrator.router import Route, RouteSchema
from app.services.key_manager_gemini import GeminiKeyManager
from tests.fakes import FakeLLM, FakeStore, call, collect, fake_retrieve_tool, make_quiz, parse_events, turn, without_steps


class RecordingObservability(ObservabilityService):
    """Real LangFuse 5.x OTEL client backed by InMemorySpanExporter + score log."""

    def __init__(self) -> None:
        self.exporter = InMemorySpanExporter()
        provider = TracerProvider()
        client = Langfuse(
            public_key=f"pk-test-{uuid.uuid4().hex[:12]}",
            secret_key="sk-test",
            tracer_provider=provider,
            span_exporter=self.exporter,
        )
        super().__init__(client=client, enabled=True)
        self.scores: list[dict] = []

    def record_score(self, **kwargs) -> None:
        self.scores.append(kwargs)


def test_record_score_targets_trace_without_session_id():
    class ScoreClient:
        def __init__(self):
            self.score_kwargs = None

        def create_score(self, **kwargs):
            self.score_kwargs = kwargs

    client = ScoreClient()
    obs = ObservabilityService(client=client, enabled=True)
    obs.record_score(
        trace_id="a" * 32,
        observation_id="b" * 16,
        session_id="session-1",
        name="response_latency_ms",
        value=12.0,
    )

    assert client.score_kwargs["trace_id"] == "a" * 32
    assert client.score_kwargs["observation_id"] == "b" * 16
    assert "session_id" not in client.score_kwargs


@pytest.fixture
def langfuse_obs():
    prev = get_observability()
    obs = RecordingObservability()
    set_observability(obs)
    try:
        yield obs
    finally:
        obs.shutdown()
        set_observability(prev)


# ---------------------------------------------------------------- LangGraph topology & end-to-end
def test_langgraph_mermaid_contains_all_agents_and_react_nodes():
    system = AgentSystem(lambda: FakeLLM(), memory=FakeStore().memory(), retrieve_tool=fake_retrieve_tool()[0])
    mermaid = system.get_mermaid_diagram(xray=True)
    for expected in ("router", "qa_agent", "qa_reason", "qa_tools", "quiz_agent", "quiz_retrieve", "quiz_generate", "quiz_validate", "chitchat_agent"):
        assert expected in mermaid


async def test_langgraph_end_to_end_auto_route_without_pre_route():
    llm = FakeLLM(
        structured=[RouteSchema(intent="QA", topic="", num_questions=0, next_steps=[])],
        tool_turns=[turn(calls=[call("retrieve_documents", query="Bạch Đằng")]), turn("Ngô Quyền đại thắng (Nguồn: SGK, trang 10).")],
    )
    system = AgentSystem(lambda: llm, memory=FakeStore().memory(), retrieve_tool=fake_retrieve_tool()[0])
    evs = await collect(system.stream(None, "Ai thắng trận Bạch Đằng?", "s-auto", "u1"))
    assert "".join(e["content"] for e in evs if e["type"] == "text") == "Ngô Quyền đại thắng (Nguồn: SGK, trang 10)."
    assert len(llm.structured_log) == 1


# ---------------------------------------------------------------- LangFuse traces + deterministic evals
async def test_qa_turn_emits_langfuse_spans_meta_and_live_scores(langfuse_obs: RecordingObservability):
    llm = FakeLLM(
        structured=[RouteSchema(intent="QA", topic="", num_questions=0, next_steps=[])],
        tool_turns=[
            turn(calls=[call("retrieve_documents", query="Bạch Đằng 938")]),
            turn("Ngô Quyền đánh bại quân Nam Hán năm 938 (Nguồn: SGK, trang 10)."),
        ],
    )
    system = AgentSystem(lambda: llm, memory=FakeStore().memory(), retrieve_tool=fake_retrieve_tool()[0])
    route = await system.route("Trận Bạch Đằng năm 938?", "sess-1", "user-42")
    evs = await collect(system.stream(route, "Trận Bạch Đằng năm 938?", "sess-1", "user-42"))
    langfuse_obs.flush()

    meta_events = [e for e in evs if e["type"] == "meta"]
    assert len(meta_events) == 1
    trace_id = meta_events[0]["trace_id"]
    content = without_steps(evs)
    assert content[0]["type"] == "status"
    assert content[-1]["type"] == "text"

    spans = {s.name: s for s in langfuse_obs.exporter.get_finished_spans()}
    assert "history_tutor_turn" in spans
    assert "router_classify" in spans
    assert "qa_agent.react_reason_1" in spans
    assert "tool.retrieve_documents" in spans
    assert "qa_agent.react_reason_2" in spans
    assert "live_eval_deterministic" in spans

    root_attrs = dict(spans["history_tutor_turn"].attributes)
    assert root_attrs["user.id"] == "user-42"
    assert root_attrs["session.id"] == "sess-1"
    assert "langgraph" in root_attrs["langfuse.trace.tags"]
    assert dict(spans["tool.retrieve_documents"].attributes)["langfuse.observation.type"] == "retriever"

    score_map = {s["name"]: s["value"] for s in langfuse_obs.scores if s["trace_id"] == trace_id}
    assert score_map["router_success"] == 1.0
    assert score_map["qa_non_empty"] == 1.0
    assert score_map["qa_grounding_docs_found"] == 1.0
    assert score_map["qa_tool_adherence"] == 1.0
    assert score_map["qa_citation_present"] == 1.0
    assert score_map["response_latency_ms"] >= 0.0


async def test_stream_can_be_closed_from_another_task_context(langfuse_obs: RecordingObservability):
    system = AgentSystem(lambda: FakeLLM(), memory=FakeStore().memory(), retrieve_tool=fake_retrieve_tool()[0])
    stream = system.stream(Route(intent="CHITCHAT"), "Xin chào", "sess-close", None)

    first_event = await anext(stream)
    assert json.loads(first_event)["type"] == "step_start"  # the router task starts first

    await asyncio.create_task(stream.aclose())
    langfuse_obs.flush()


async def test_quiz_turn_records_quiz_live_eval_scores(langfuse_obs: RecordingObservability):
    llm = FakeLLM(
        structured=[RouteSchema(intent="QUIZ", topic="Bạch Đằng", num_questions=2, next_steps=[]), make_quiz(2)],
        tool_turns=[turn(calls=[call("retrieve_documents", query="Bạch Đằng")])],
    )
    system = AgentSystem(lambda: llm, memory=FakeStore().memory(), retrieve_tool=fake_retrieve_tool()[0])
    route = await system.route("Cho 2 câu quiz về Bạch Đằng", "sess-q", None)
    evs = await collect(system.stream(route, "Cho 2 câu quiz về Bạch Đằng", "sess-q", None))
    langfuse_obs.flush()

    trace_id = next(e["trace_id"] for e in evs if e["type"] == "meta")
    assert without_steps(evs)[-1]["type"] == "quiz"
    score_map = {s["name"]: s["value"] for s in langfuse_obs.scores if s["trace_id"] == trace_id}
    assert score_map["quiz_validation_pass_rate"] == 1.0
    assert score_map["quiz_first_attempt_success"] == 1.0
    assert score_map["quiz_attempts_used"] == 1.0


# ---------------------------------------------------------------- Gemini token usage instrumentation
def test_gemini_client_records_usage_and_generation_spans(langfuse_obs: RecordingObservability):
    sse_payload = "".join(
        f"data: {json.dumps(c)}\r\n\r\n"
        for c in [
            {"candidates": [{"content": {"role": "model", "parts": [{"text": "Xin chào"}]}}]},
            {
                "candidates": [{"content": {"role": "model", "parts": []}, "finishReason": "STOP"}],
                "usageMetadata": {
                    "promptTokenCount": 120,
                    "candidatesTokenCount": 35,
                    "totalTokenCount": 165,
                    "thoughtsTokenCount": 10,
                },
            },
        ]
    ).encode()

    def transport(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=sse_payload, headers={"content-type": "text/event-stream"})

    client = genai.Client(
        api_key="fake",
        http_options=types.HttpOptions(httpx_client=httpx.Client(transport=httpx.MockTransport(transport))),
    )
    mgr = GeminiKeyManager(model_name="gemini-3.8-flash", client=client)

    root = langfuse_obs.start_root_trace("test_turn", user_id="u1", session_id="s1")
    with langfuse_obs.bind_trace_context(root.trace_context):
        out = list(mgr.stream_with_tools([UserMsg("hi")], [], "SYS"))
    root.end()
    langfuse_obs.flush()

    final_turn = out[-1][1]
    assert final_turn.usage == {"input": 120, "output": 35, "total": 165, "thoughts": 10}
    spans = {s.name: s for s in langfuse_obs.exporter.get_finished_spans()}
    gen_attrs = dict(spans["gemini.stream_with_tools"].attributes)
    assert gen_attrs["langfuse.observation.type"] == "generation"
    assert gen_attrs["langfuse.observation.model.name"] == "gemini-3.8-flash"
    assert json.loads(gen_attrs["langfuse.observation.usage_details"]) == {
        "input": 120,
        "output": 35,
        "total": 165,
        "thoughts": 10,
    }


# ---------------------------------------------------------------- LLM-as-a-Judge & deterministic unit checks
def test_deterministic_scores_flag_forced_retrieval_and_missing_citation():
    scores = {
        s.name: s.value
        for s in compute_deterministic_scores(
            intent="QA",
            latency_ms=420.5,
            router_fallback=True,
            answer="Ngô Quyền thắng trận Bạch Đằng.",
            docs_count=2,
            forced_retrieval=True,
            tool_rounds=1,
        )
    }
    assert scores["router_success"] == 0.0
    assert scores["qa_tool_adherence"] == 0.0
    assert scores["qa_citation_present"] == 0.0


async def test_llm_judge_publishes_qa_and_quiz_scores(langfuse_obs: RecordingObservability):
    llm = FakeLLM(
        structured=[
            QALiveJudgeSchema(faithfulness=0.95, answer_relevance=0.9, citation_accuracy=1.0, reasoning="Bám sát SGK trang 10"),
            QuizLiveJudgeSchema(context_alignment=0.88, question_clarity=0.92, reasoning="Câu hỏi rõ ràng"),
        ]
    )
    qa_scores = await run_llm_judge_live_eval(
        llm=llm,
        obs=langfuse_obs,
        trace_id=uuid.uuid4().hex,
        intent="QA",
        user_input="Bạch Đằng?",
        context="[Trang 10]: Ngô Quyền thắng năm 938.",
        answer="Ngô Quyền thắng năm 938 [Trang 10].",
        session_id="s1",
    )
    quiz_scores = await run_llm_judge_live_eval(
        llm=llm,
        obs=langfuse_obs,
        trace_id=uuid.uuid4().hex,
        intent="QUIZ",
        user_input="quiz Bạch Đằng",
        context="[Trang 10]: Ngô Quyền thắng năm 938.",
        quiz_questions=[{"q": "Năm nào?", "options": ["938", "939", "940", "941"], "answer": 0, "note": "SGK"}],
        topic="Bạch Đằng",
        session_id="s2",
    )
    assert qa_scores == {"judge_faithfulness": 0.95, "judge_answer_relevance": 0.9, "judge_citation_accuracy": 1.0}
    assert quiz_scores == {"judge_quiz_context_alignment": 0.88, "judge_quiz_clarity": 0.92}
    assert any(s["name"] == "judge_faithfulness" and s["comment"] == "Bám sát SGK trang 10" for s in langfuse_obs.scores)


# ---------------------------------------------------------------- FastAPI /feedback & /observability/info
def test_feedback_endpoint_and_observability_info(langfuse_obs: RecordingObservability, monkeypatch):
    system = AgentSystem(lambda: FakeLLM(), memory=FakeStore().memory(), retrieve_tool=fake_retrieve_tool()[0])
    monkeypatch.setattr(main, "agent_system", system)
    client = TestClient(main.app)

    info = client.get("/observability/info")
    assert info.status_code == 200
    body = info.json()
    assert body["orchestrator"] == "langgraph"
    assert body["langfuse_enabled"] is True
    assert "qa_agent" in body["graph_mermaid"]

    ok = client.post("/feedback", json={"trace_id": "a1b2c3d4" * 4, "value": 1, "comment": "Rất hay", "session_id": "s1"})
    assert ok.status_code == 200 and ok.json() == {"status": "ok", "recorded": True}
    assert langfuse_obs.scores[-1]["name"] == "user_feedback"
    assert langfuse_obs.scores[-1]["value"] == 1.0
    assert langfuse_obs.scores[-1]["trace_id"] == "a1b2c3d4" * 4

    assert client.post("/feedback", json={"trace_id": "   ", "value": 1}).status_code == 400
    assert client.post("/feedback", json={"trace_id": "a1b2c3d4" * 4, "value": 2}).status_code == 422


async def test_multi_agent_turn_is_traced_with_plan_agent_spans_and_scores(langfuse_obs: RecordingObservability):
    from app.orchestrator.reviewer_agent import ReviewSchema

    llm = FakeLLM(
        structured=[
            RouteSchema(intent="QA", topic="Bạch Đằng", num_questions=2, next_steps=["QUIZ"]),
            ReviewSchema(verdict="OK", issues=[], correction=""),
            make_quiz(2),
        ],
        tool_turns=[
            turn(calls=[call("retrieve_documents", query="Bạch Đằng 938")]),
            turn("Ngô Quyền đánh bại quân Nam Hán năm 938 (Nguồn: SGK, trang 10)."),
            turn(calls=[call("retrieve_documents", query="Bạch Đằng")]),
        ],
    )
    system = AgentSystem(
        lambda: llm,
        memory=FakeStore().memory(),
        retrieve_tool=fake_retrieve_tool()[0],
        reviewer_enabled=lambda: True,
    )
    route = await system.route("Giải thích Bạch Đằng rồi tạo 2 câu quiz", "sess-2", "user-7")
    evs = await collect(system.stream(route, "Giải thích Bạch Đằng rồi tạo 2 câu quiz", "sess-2", "user-7"))
    langfuse_obs.flush()

    trace_id = next(e["trace_id"] for e in evs if e["type"] == "meta")
    spans = {s.name: s for s in langfuse_obs.exporter.get_finished_spans()}
    assert {"reviewer_agent", "quiz_agent.retrieve", "qa_agent.react_reason_1"} <= set(spans)

    root_attrs = dict(spans["history_tutor_turn"].attributes)
    assert root_attrs["langfuse.trace.name"] == "history_tutor.qa_quiz"
    assert {"qa", "quiz", "chain"} <= set(root_attrs["langfuse.trace.tags"])

    score_map = {s["name"]: s["value"] for s in langfuse_obs.scores if s["trace_id"] == trace_id}
    assert score_map["reviewer_answer_ok"] == 1.0
    assert score_map["qa_citation_present"] == 1.0 and "quiz_validation_pass_rate" in score_map


async def test_router_runs_inside_the_turn_trace(langfuse_obs: RecordingObservability):
    """route() runs before stream() opens the root span; both must still end up in ONE trace (no orphan router trace)."""
    llm = FakeLLM(
        structured=[RouteSchema(intent="QA", topic="", num_questions=0, next_steps=[])],
        tool_turns=[
            turn(calls=[call("retrieve_documents", query="Bạch Đằng 938")]),
            turn("Ngô Quyền đánh bại quân Nam Hán năm 938 (Nguồn: SGK, trang 10)."),
        ],
    )
    system = AgentSystem(lambda: llm, memory=FakeStore().memory(), retrieve_tool=fake_retrieve_tool()[0])
    route = await system.route("Trận Bạch Đằng năm 938?", "sess-tr", "user-42")
    assert route.trace_id
    evs = await collect(system.stream(route, "Trận Bạch Đằng năm 938?", "sess-tr", "user-42"))
    langfuse_obs.flush()

    meta = next(e for e in evs if e["type"] == "meta")
    assert meta["trace_id"] == route.trace_id
    spans = langfuse_obs.exporter.get_finished_spans()
    trace_ids = {format(s.context.trace_id, "032x") for s in spans if not s.name.startswith("live_eval")}
    assert trace_ids == {route.trace_id}, "every observation of the turn must share one trace"
    assert [s.name for s in spans].count("router_classify") == 1  # not duplicated by the graph's router node
    assert "history_tutor_turn" in {s.name for s in spans}


def test_feedback_rejects_trace_ids_that_are_not_real_trace_ids(langfuse_obs: RecordingObservability):
    client = TestClient(main.app)
    for bad in ("tr-123", "A" * 32, "a" * 33, "../etc", "a" * 31):
        assert client.post("/feedback", json={"trace_id": bad, "value": 1}).status_code == 400, bad
    assert client.post("/feedback", json={"trace_id": "0123456789abcdef" * 2, "value": 1}).status_code == 200
