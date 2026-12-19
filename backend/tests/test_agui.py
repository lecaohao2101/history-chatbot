"""AG-UI endpoint (/agui) and the NDJSON → AG-UI translator, using the fake LLM."""
import json

from fastapi.testclient import TestClient

import app.main as main
from app.orchestrator import events
from app.orchestrator.agui import NdjsonTranslator, last_user_text
from ag_ui.core import RunAgentInput
from tests.fakes import FakeLLM, call, make_quiz, turn
from tests.test_chat_api import build, route, token_for


def run_body(text, thread_id="thread-1", history=(), forwarded_props=None):
    messages = [{"id": f"h{i}", "role": role, "content": content} for i, (role, content) in enumerate(history)]
    if text is not None:
        messages.append({"id": "m-last", "role": "user", "content": text})
    return {
        "threadId": thread_id,
        "runId": "run-1",
        "state": {},
        "messages": messages,
        "tools": [],
        "context": [],
        "forwardedProps": forwarded_props if forwarded_props is not None else {},
    }


def post_agui(client, text, thread_id="thread-1", token=None, history=(), forwarded_props=None):
    headers = {"Accept": "text/event-stream"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return client.post("/agui", json=run_body(text, thread_id, history, forwarded_props), headers=headers)


def sse_events(body: str):
    return [json.loads(line[len("data: "):]) for line in body.splitlines() if line.startswith("data: ")]


def types_of(evs):
    return [e["type"] for e in evs]


def text_of(evs):
    return "".join(e["delta"] for e in evs if e["type"] == "TEXT_MESSAGE_CONTENT")


# ---------------------------------------------------------------- translator
def dump(evs):
    return [e.model_dump(by_alias=True, exclude_none=True) for e in evs]


def test_translator_maps_text_status_and_closes_message():
    t = NdjsonTranslator(message_id="m1")
    out = dump(t.feed(events.status("Đang tra cứu...") + events.text("Ngô ") + events.text("Quyền")) + t.close())
    assert types_of(out) == [
        "CUSTOM", "TEXT_MESSAGE_START", "TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_END",
    ]
    assert out[0] == {"type": "CUSTOM", "name": "status", "value": "Đang tra cứu..."}
    assert out[1]["role"] == "assistant" and all(e.get("messageId") == "m1" for e in out[1:])


def test_translator_handles_lines_split_across_chunks():
    t = NdjsonTranslator()
    line = events.text("Bạch Đằng")
    assert t.feed(line[:7]) == []
    out = dump(t.feed(line[7:]) + t.close())
    assert text_of(out) == "Bạch Đằng"


def test_translator_quiz_and_image_close_open_text_first():
    t = NdjsonTranslator()
    quiz_line = events.quiz([{"q": "?", "options": ["a", "b", "c", "d"], "answer": 1, "note": "n"}], requested=1)
    out = dump(t.feed(events.text("x") + events.image("image/png", "AAA") + quiz_line) + t.close())
    assert types_of(out) == ["TEXT_MESSAGE_START", "TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_END", "CUSTOM", "CUSTOM"]
    assert out[3] == {"type": "CUSTOM", "name": "image", "value": {"mime_type": "image/png", "data": "AAA"}}
    assert out[4]["name"] == "quiz" and out[4]["value"]["requested"] == 1 and out[4]["value"]["notice"] is None


def test_translator_error_ends_run_and_ignores_the_rest():
    t = NdjsonTranslator()
    out = dump(t.feed(events.text("a") + events.error("hỏng") + events.text("b")) + t.close())
    assert types_of(out) == ["TEXT_MESSAGE_START", "TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_END", "RUN_ERROR"]
    assert t.failed and out[-1]["message"] == "hỏng"


def test_last_user_text_reads_string_and_multimodal_content():
    body = run_body(None, history=[("user", "cũ"), ("assistant", "đáp")])
    body["messages"].append({"id": "u2", "role": "user", "content": [{"type": "text", "text": "mới"}]})
    assert last_user_text(RunAgentInput.model_validate(body)) == "mới"
    assert last_user_text(RunAgentInput.model_validate(run_body(None))) == ""


# ---------------------------------------------------------------- HTTP endpoint
def test_agui_qa_flow_streams_sse(monkeypatch):
    llm = FakeLLM(
        structured=[route("QA")],
        tool_turns=[turn(calls=[call("retrieve_documents", query="Bạch Đằng")]), turn("Ngô Quyền ", "thắng.")],
    )
    client, store, retrieve_calls = build(monkeypatch, llm)
    r = post_agui(client, "Ai thắng ở Bạch Đằng?")

    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    assert r.headers["x-accel-buffering"] == "no"
    evs = sse_events(r.text)
    assert evs[0] == {"type": "RUN_STARTED", "threadId": "thread-1", "runId": "run-1"}
    assert evs[-1]["type"] == "RUN_FINISHED"
    assert any(e["type"] == "CUSTOM" and e["name"] == "status" for e in evs)
    assert text_of(evs) == "Ngô Quyền thắng."
    assert retrieve_calls and store.rows == []


def test_agui_quiz_flow_emits_quiz_custom_event(monkeypatch):
    llm = FakeLLM(
        structured=[route("QUIZ", "Bạch Đằng", 3), make_quiz(3)],
        tool_turns=[turn(calls=[call("retrieve_documents", query="Bạch Đằng")])],
    )
    client, _, _ = build(monkeypatch, llm)
    evs = sse_events(post_agui(client, "tạo 3 câu trắc nghiệm về Bạch Đằng").text)

    quizzes = [e for e in evs if e["type"] == "CUSTOM" and e["name"] == "quiz"]
    assert len(quizzes) == 1 and len(quizzes[0]["value"]["questions"]) == 3
    assert not [e for e in evs if e["type"].startswith("TEXT_MESSAGE")]
    assert evs[-1]["type"] == "RUN_FINISHED"


def test_agui_uses_thread_id_as_session_and_only_the_last_user_message(monkeypatch):
    llm = FakeLLM(
        structured=[route("QA")],
        tool_turns=[turn(calls=[call("retrieve_documents", query="q")]), turn("Trả lời.")],
    )
    client, store, _ = build(monkeypatch, llm)
    history = [("user", "câu cũ client gửi kèm"), ("assistant", "đáp cũ")]
    post_agui(client, "Câu hỏi mới", thread_id="sess-42", token=token_for("u1"), history=history)

    assert [(r["user_id"], r["session_id"], r["content"]) for r in store.rows][0] == ("u1", "sess-42", "Câu hỏi mới")
    assert "câu cũ client gửi kèm" not in llm.structured_log[0]["prompt"]


def test_agui_empty_message_is_a_run_error(monkeypatch):
    client, _, _ = build(monkeypatch, FakeLLM())
    evs = sse_events(post_agui(client, "   ").text)
    assert types_of(evs) == ["RUN_STARTED", "RUN_ERROR"]
    assert evs[1]["code"] == "bad_request"


def test_agui_too_long_message_is_a_run_error(monkeypatch):
    client, _, _ = build(monkeypatch, FakeLLM())
    evs = sse_events(post_agui(client, "a" * 5001).text)
    assert types_of(evs) == ["RUN_STARTED", "RUN_ERROR"]


def test_agui_unexpected_failure_hides_details(monkeypatch):
    class Broken:
        async def route(self, *args):
            raise RuntimeError("secret internal detail")

    monkeypatch.setattr(main, "agent_system", Broken())
    evs = sse_events(post_agui(TestClient(main.app), "hỏi").text)
    assert types_of(evs) == ["RUN_STARTED", "RUN_ERROR"]
    assert evs[1]["code"] == "internal_error" and "secret" not in evs[1]["message"]


def test_agui_prefers_forwarded_session_id_over_thread_id(monkeypatch):
    llm = FakeLLM(
        structured=[route("QA")],
        tool_turns=[turn(calls=[call("retrieve_documents", query="q")]), turn("Trả lời.")],
    )
    client, store, _ = build(monkeypatch, llm)
    evs = sse_events(
        post_agui(
            client,
            "Câu hỏi",
            thread_id="760ecd7a-37e8-4895-8210-a7b891abe195",
            token=token_for("u1"),
            forwarded_props={"session_id": "session_1797479384379_oxe3il2cg"},
        ).text
    )
    assert evs[0]["threadId"] == "760ecd7a-37e8-4895-8210-a7b891abe195"
    assert store.rows[0]["session_id"] == "session_1797479384379_oxe3il2cg"


def test_agui_rejects_invalid_forwarded_session_id(monkeypatch):
    client, _, _ = build(monkeypatch, FakeLLM())
    for bad in [123, "", "x" * 129]:
        evs = sse_events(post_agui(client, "hỏi", forwarded_props={"session_id": bad}).text)
        assert types_of(evs) == ["RUN_STARTED", "RUN_ERROR"] and evs[1]["code"] == "bad_request"


# ---------------------------------------------------------------- tool calls (TOOL_CALL_*)
def test_translator_maps_tool_events_to_tool_call_events():
    t = NdjsonTranslator()
    out = dump(
        t.feed(events.text("Đang nghĩ"))
        + t.feed(events.tool_start("call_1", "retrieve_documents", {"query": "Bạch Đằng"}))
        + t.feed(events.tool_result("call_1", "retrieve_documents", {"count": 2, "pages": [10, 11]}))
    )
    assert [e["type"] for e in out] == [
        "TEXT_MESSAGE_START",
        "TEXT_MESSAGE_CONTENT",
        "TEXT_MESSAGE_END",  # an open text message is closed before the tool call starts
        "TOOL_CALL_START",
        "TOOL_CALL_ARGS",
        "TOOL_CALL_END",
        "TOOL_CALL_RESULT",
    ]
    assert out[3]["toolCallId"] == "call_1" and out[3]["toolCallName"] == "retrieve_documents"
    assert json.loads(out[4]["delta"]) == {"query": "Bạch Đằng"}
    assert out[6]["toolCallId"] == "call_1" and json.loads(out[6]["content"]) == {"count": 2, "pages": [10, 11]}


def test_translator_ignores_tool_events_without_id():
    t = NdjsonTranslator()
    assert t.feed(events.tool_start("", "retrieve_documents", {})) == []
    assert t.feed(events.tool_result("", "retrieve_documents", {})) == []


def test_agui_qa_flow_reports_retrieve_documents_as_tool_call(monkeypatch):
    llm = FakeLLM(
        structured=[route("QA")],
        tool_turns=[turn(calls=[call("retrieve_documents", query="Bạch Đằng")]), turn("Ngô Quyền ", "thắng.")],
    )
    client, _, _ = build(monkeypatch, llm)
    evs = sse_events(post_agui(client, "Ai thắng ở Bạch Đằng?").text)
    types = types_of(evs)

    start = next(e for e in evs if e["type"] == "TOOL_CALL_START")
    result = next(e for e in evs if e["type"] == "TOOL_CALL_RESULT")
    args = next(e for e in evs if e["type"] == "TOOL_CALL_ARGS")
    assert start["toolCallName"] == "retrieve_documents"
    assert json.loads(args["delta"])["query"] == "Bạch Đằng"
    assert result["toolCallId"] == start["toolCallId"]
    summary = json.loads(result["content"])
    assert "count" in summary and "documents" not in summary and "text" not in result["content"]
    # the call is reported before the answer text starts, and the run still finishes normally
    assert types.index("TOOL_CALL_START") < types.index("TOOL_CALL_RESULT") < types.index("TEXT_MESSAGE_START")
    assert evs[-1]["type"] == "RUN_FINISHED"


def test_agui_quiz_flow_never_leaks_unvalidated_questions_through_tool_events(monkeypatch):
    llm = FakeLLM(
        structured=[route("QUIZ", "Bạch Đằng", 3), make_quiz(3)],
        tool_turns=[turn(calls=[call("retrieve_documents", query="Bạch Đằng")])],
    )
    client, _, _ = build(monkeypatch, llm)
    evs = sse_events(post_agui(client, "tạo 3 câu trắc nghiệm về Bạch Đằng").text)

    names = [e["toolCallName"] for e in evs if e["type"] == "TOOL_CALL_START"]
    assert names == ["retrieve_documents", "validate_quiz"]
    tool_payloads = [e.get("delta") or e.get("content") or "" for e in evs if e["type"] in ("TOOL_CALL_ARGS", "TOOL_CALL_RESULT")]
    question_text = make_quiz(3).questions[0].question
    assert question_text and not any(question_text in payload for payload in tool_payloads)
    assert not any('"options"' in payload or '"valid_questions"' in payload for payload in tool_payloads)
    validate_result = [e for e in evs if e["type"] == "TOOL_CALL_RESULT"][-1]
    assert json.loads(validate_result["content"])["valid_count"] == 3
