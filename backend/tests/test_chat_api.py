"""Test end-to-end at HTTP: /chat (NDJSON) and /chat/history, using LLM fake."""
import json

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.models.auth import _create_access_token
from app.orchestrator.agent import AgentSystem
from app.orchestrator.quiz_validation import QuizQuestionSchema, QuizSchema
from app.orchestrator.router import RouteSchema
from tests.fakes import FakeLLM, FakeStore, call, fake_retrieve_tool, make_quiz, parse_events, turn, without_steps


def build(monkeypatch, llm, store=None, docs=None, **system_kwargs):
    store = store or FakeStore()
    tool, retrieve_calls = fake_retrieve_tool(docs)
    system = AgentSystem(lambda: llm, memory=store.memory(), retrieve_tool=tool, **system_kwargs)
    monkeypatch.setattr(main, "agent_system", system)
    return TestClient(main.app), store, retrieve_calls


def post(client, message, session_id="s1", token=None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    body = {"message": message}
    if session_id:
        body["session_id"] = session_id
    return client.post("/chat", json=body, headers=headers)


def route(intent, topic="", n=0, next_steps=()):
    return RouteSchema(intent=intent, topic=topic, num_questions=n, next_steps=list(next_steps))


def token_for(user_id="u1"):
    return _create_access_token({"sub": user_id, "email": "a@b.c"})


def test_health_root():
    assert TestClient(main.app).get("/").json() == {"status": "AI Tutor is online"}


def test_qa_flow_streams_ndjson(monkeypatch):
    llm = FakeLLM(
        structured=[route("QA")],
        tool_turns=[turn(calls=[call("retrieve_documents", query="Bạch Đằng")]), turn("Ngô Quyền ", "thắng.")],
    )
    client, store, retrieve_calls = build(monkeypatch, llm)
    r = post(client, "Ai thắng ở Bạch Đằng?")

    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/x-ndjson")
    assert r.headers["x-accel-buffering"] == "no"
    evs = without_steps(parse_events(r.text.splitlines()))
    assert evs[0]["type"] == "status"
    assert "".join(e["content"] for e in evs if e["type"] == "text") == "Ngô Quyền thắng."
    assert retrieve_calls and store.rows == []  # anonymous: nothing written to Mongo


def test_quiz_flow_emits_single_quiz_event(monkeypatch):
    llm = FakeLLM(
        structured=[route("QUIZ", "Bạch Đằng", 3), make_quiz(3)],
        tool_turns=[turn(calls=[call("retrieve_documents", query="Bạch Đằng")])],
    )
    client, _, _ = build(monkeypatch, llm)
    evs = parse_events(post(client, "tạo 3 câu trắc nghiệm về Bạch Đằng").text.splitlines())

    quizzes = [e for e in evs if e["type"] == "quiz"]
    assert len(quizzes) == 1 and len(quizzes[0]["questions"]) == 3
    assert all(0 <= q["answer"] < 4 and len(q["options"]) == 4 and q["note"] for q in quizzes[0]["questions"])
    assert not [e for e in evs if e["type"] == "text"]  # no '>>' '||' strings leaking into the text


def test_quiz_retry_is_visible_to_client(monkeypatch):
    bad = QuizSchema(questions=[QuizQuestionSchema(question="x?", options=["a", "b"], correct="A", explanation="")])
    llm = FakeLLM(
        structured=[route("QUIZ", "X", 1), bad, make_quiz(1)],
        tool_turns=[turn(calls=[call("retrieve_documents", query="X")])],
    )
    client, _, _ = build(monkeypatch, llm)
    evs = parse_events(post(client, "quiz 1 câu").text.splitlines())
    assert any("lần 2/3" in e.get("message", "") for e in evs)
    assert [e for e in evs if e["type"] == "quiz"]


def test_chitchat_flow(monkeypatch):
    llm = FakeLLM(structured=[route("CHITCHAT")], chat_chunks=["Chào ", "em"])
    client, _, _ = build(monkeypatch, llm)
    evs = parse_events(post(client, "chào thầy").text.splitlines())
    assert "".join(e["content"] for e in evs if e["type"] == "text") == "Chào em"


def test_router_failure_still_answers_via_qa(monkeypatch):
    llm = FakeLLM(
        structured=[RuntimeError("router down")],
        tool_turns=[turn(calls=[call("retrieve_documents", query="q")]), turn("Vẫn trả lời được")],
    )
    client, _, _ = build(monkeypatch, llm)
    evs = parse_events(post(client, "hỏi gì đó").text.splitlines())
    assert "".join(e["content"] for e in evs if e["type"] == "text") == "Vẫn trả lời được"


def test_logged_in_user_history_is_persisted_and_returned(monkeypatch):
    llm = FakeLLM(
        structured=[route("QA"), route("QUIZ", "X", 2)],
        tool_turns=[
            turn(calls=[call("retrieve_documents", query="q")]), turn("Trả lời một."),
            turn(calls=[call("retrieve_documents", query="X")]),
        ],
    )
    llm.structured.append(make_quiz(2))
    client, store, _ = build(monkeypatch, llm)
    monkeypatch.setattr(main, "get_history_from_mongo", store.history)
    token = token_for("u1")

    post(client, "Câu hỏi một", session_id="sess", token=token)
    post(client, "tạo 2 câu quiz", session_id="sess", token=token)

    r = client.get("/chat/history", params={"session_id": "sess"}, headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 4
    assert [m["message_type"] for m in body["history"]] == ["text", "text", "text", "quiz"]
    quiz_msg = body["history"][-1]
    stored = json.loads(quiz_msg["content"])
    assert len(stored["questions"]) == 2 and quiz_msg["timestamp"]
    assert body["history"][2]["content"].startswith("Yêu cầu Quiz:")


def test_history_requires_login():
    assert TestClient(main.app).get("/chat/history").status_code == 401


def test_history_is_scoped_to_the_token_user(monkeypatch):
    store = FakeStore()
    store.save("u1", "s", "user", "của u1")
    store.save("u2", "s", "user", "của u2")
    monkeypatch.setattr(main, "get_history_from_mongo", store.history)
    r = TestClient(main.app).get("/chat/history", headers={"Authorization": f"Bearer {token_for('u2')}"})
    assert [m["content"] for m in r.json()["history"]] == ["của u2"]


def test_follow_up_uses_history_for_router_and_agent(monkeypatch):
    llm = FakeLLM(
        structured=[route("QA"), route("QA")],
        tool_turns=[
            turn(calls=[call("retrieve_documents", query="q1")]), turn("Đáp án 1"),
            turn(calls=[call("retrieve_documents", query="q2")]), turn("Đáp án 2"),
        ],
    )
    client, _, _ = build(monkeypatch, llm)
    post(client, "Bạch Đằng là gì?", session_id="anon-1")
    post(client, "nó diễn ra thế nào?", session_id="anon-1")
    assert "Bạch Đằng là gì?" in llm.structured_log[1]["prompt"]  # the router sees the history
    assert "Đáp án 1" in llm.tool_log[2]["messages"][0].text  # the agent sees the history


def test_anonymous_sessions_do_not_leak(monkeypatch):
    llm = FakeLLM(
        structured=[route("QA"), route("QA")],
        tool_turns=[
            turn(calls=[call("retrieve_documents", query="q")]), turn("A"),
            turn(calls=[call("retrieve_documents", query="q")]), turn("B"),
        ],
    )
    client, _, _ = build(monkeypatch, llm)
    post(client, "bí mật của phiên một", session_id="one")
    post(client, "câu hỏi phiên hai", session_id="two")
    assert "bí mật của phiên một" not in llm.tool_log[2]["messages"][0].text


@pytest.mark.parametrize("message,status", [("", 400), ("   ", 400), ("x" * 5001, 400)])
def test_input_validation(monkeypatch, message, status):
    client, _, _ = build(monkeypatch, FakeLLM())
    assert post(client, message).status_code == status


def test_max_length_message_is_accepted(monkeypatch):
    llm = FakeLLM(structured=[route("CHITCHAT")])
    client, _, _ = build(monkeypatch, llm)
    assert post(client, "x" * 5000).status_code == 200


def test_missing_api_key_returns_500_not_crash(monkeypatch):
    def no_key():
        raise RuntimeError("GOOGLE_API_KEY chưa được cấu hình")

    monkeypatch.setattr(main, "agent_system", AgentSystem(no_key, memory=FakeStore().memory()))
    r = post(TestClient(main.app), "xin chào")
    assert r.status_code == 500 and r.json()["detail"] == "Internal server error"


def test_agent_error_mid_stream_is_reported_as_event(monkeypatch):
    llm = FakeLLM(structured=[route("QA")], tool_turns=[RuntimeError("API down")])
    client, _, _ = build(monkeypatch, llm)
    r = post(client, "câu hỏi")
    assert r.status_code == 200
    assert without_steps(parse_events(r.text.splitlines()))[-1]["type"] == "error"


# ---------------------------------------------------------------- compound request: QA agent → quiz agent
def _compound_llm(next_steps=("QUIZ",)):
    return FakeLLM(
        structured=[route("QA", "CMT8 và CMT10", 3, next_steps=next_steps), make_quiz(3)],
        tool_turns=[
            turn(calls=[call("retrieve_documents", query="So sánh CMT8 và CMT10")]),
            turn("Hai cuộc ", "cách mạng khác nhau."),
            turn(calls=[call("retrieve_documents", query="CMT8 và CMT10")]),
        ],
    )


def test_compound_request_runs_qa_then_quiz(monkeypatch):
    client, store, retrieve_calls = build(monkeypatch, _compound_llm())
    r = post(client, "so sánh CMT8 và CMT10 sau đó tạo 3 câu quiz nhé", token=token_for())
    evs = parse_events(r.text.splitlines())
    kinds = [e["type"] for e in evs]

    answer = "".join(e["content"] for e in evs if e["type"] == "text")
    quizzes = [e for e in evs if e["type"] == "quiz"]
    assert answer == "Hai cuộc cách mạng khác nhau."          # agent 1 (QA) answered
    assert len(quizzes) == 1 and len(quizzes[0]["questions"]) == 3  # agent 2 (quiz) produced the quiz
    assert kinds.index("quiz") > max(i for i, k in enumerate(kinds) if k == "text")  # in that order
    assert len(retrieve_calls) == 2  # each agent retrieved on its own
    # memory: the user message is saved once, then the answer, then the quiz
    assert [(row["role"], row["message_type"]) for row in store.rows] == [
        ("user", "text"),
        ("assistant", "text"),
        ("assistant", "quiz"),
    ]


def test_qa_without_then_quiz_does_not_start_quiz_agent(monkeypatch):
    client, _, retrieve_calls = build(monkeypatch, _compound_llm(next_steps=()))
    evs = parse_events(post(client, "so sánh CMT8 và CMT10").text.splitlines())
    assert not [e for e in evs if e["type"] == "quiz"]
    assert len(retrieve_calls) == 1


def test_compound_request_skips_quiz_when_no_textbook_material(monkeypatch):
    llm = FakeLLM(
        structured=[route("QA", "CMT8", 3, next_steps=["QUIZ"])],
        tool_turns=[turn(calls=[call("retrieve_documents", query="CMT8")]), turn("Không có tư liệu.")],
    )
    client, _, _ = build(monkeypatch, llm, docs=[])
    evs = parse_events(post(client, "so sánh CMT8 và CMT10 rồi tạo quiz").text.splitlines())
    assert not [e for e in evs if e["type"] == "quiz"]
    assert not [e for e in evs if e["type"] == "error"]
