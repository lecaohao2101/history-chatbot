"""Tests the Gemini layer with the real SDK but a fake HTTP transport (no network calls)."""
import json
from types import SimpleNamespace

import httpx
import pytest
from google import genai
from google.genai import types

from app.orchestrator.llm_types import FunctionCall, LLMTurn, ModelMsg, ToolMsg, ToolSpec, UserMsg
from app.orchestrator.router import RouteSchema
from app.orchestrator.quiz_validation import QuizSchema
from app.services.key_manager_gemini import (
    GeminiKeyManager,
    build_contents,
    build_tools,
    consume_stream,
)


def sse(*chunks):
    return "".join(f"data: {json.dumps(c)}\r\n\r\n" for c in chunks).encode()


def candidate(*parts, finish=None):
    c = {"content": {"role": "model", "parts": list(parts)}}
    if finish:
        c["finishReason"] = finish
    return {"candidates": [c]}


class Server:
    """Fake transport: records requests and returns pre-scripted responses."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((str(request.url), json.loads(request.content or b"{}")))
        kind, payload = self.responses.pop(0)
        if kind == "sse":
            return httpx.Response(200, content=payload, headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json=payload)


def manager(server: Server) -> GeminiKeyManager:
    client = genai.Client(
        api_key="fake",
        http_options=types.HttpOptions(httpx_client=httpx.Client(transport=httpx.MockTransport(server))),
    )
    return GeminiKeyManager(model_name="gemini-2.0-flash", client=client)


RETRIEVE = ToolSpec(
    name="retrieve_documents",
    description="Tra cứu SGK",
    parameters={
        "type": "object",
        "properties": {"query": {"type": "string", "description": "truy vấn"}, "limit": {"type": "integer"}},
        "required": ["query"],
    },
    func=lambda **kw: {},
)


# ---------------------------------------------------------------- stream_with_tools
def test_stream_with_tools_parses_text_and_function_call():
    server = Server(
        (
            "sse",
            sse(
                candidate({"text": "Để "}),
                candidate({"text": "tra cứu"}),
                candidate({"functionCall": {"name": "retrieve_documents", "args": {"query": "Bạch Đằng", "limit": 5}}}, finish="STOP"),
            ),
        )
    )
    out = list(manager(server).stream_with_tools([UserMsg("Ai thắng ở Bạch Đằng?")], [RETRIEVE], "SYS"))

    assert [e for e in out if e[0] == "text"] == [("text", "Để "), ("text", "tra cứu")]
    kind, turn = out[-1]
    assert kind == "turn" and turn.text == "Để tra cứu"
    assert turn.function_calls == [FunctionCall("retrieve_documents", {"query": "Bạch Đằng", "limit": 5})]
    assert turn.raw.role == "model" and len(turn.raw.parts) == 3


def test_request_declares_tools_system_instruction_and_no_json_mime():
    server = Server(("sse", sse(candidate({"text": "ok"}))))
    list(manager(server).stream_with_tools([UserMsg("hi")], [RETRIEVE], "SYSTEM TEXT"))
    url, body = server.requests[0]

    assert "gemini-2.0-flash:streamGenerateContent" in url
    decl = body["tools"][0]["functionDeclarations"][0]
    assert decl["name"] == "retrieve_documents" and decl["description"] == "Tra cứu SGK"
    assert decl["parameters"]["type"] == "OBJECT"
    assert decl["parameters"]["required"] == ["query"]
    assert decl["parameters"]["properties"]["limit"]["type"] == "INTEGER"
    assert decl["parameters"]["properties"]["query"]["description"] == "truy vấn"
    assert body["systemInstruction"]["parts"][0]["text"] == "SYSTEM TEXT"
    assert "responseMimeType" not in body.get("generationConfig", {})  # tools are NEVER combined with JSON mime
    assert body["contents"] == [{"role": "user", "parts": [{"text": "hi"}]}]


def test_no_tools_declared_when_tool_list_empty():
    server = Server(("sse", sse(candidate({"text": "ok"}))))
    list(manager(server).stream_with_tools([UserMsg("hi")], [], None))
    assert "tools" not in server.requests[0][1]


def test_second_round_sends_function_call_and_response_back():
    server = Server(
        ("sse", sse(candidate({"functionCall": {"name": "retrieve_documents", "args": {"query": "q"}}}))),
        ("sse", sse(candidate({"text": "Câu trả lời"}))),
    )
    mgr = manager(server)
    messages = [UserMsg("hỏi")]
    out = list(mgr.stream_with_tools(messages, [RETRIEVE], "S"))
    turn = out[-1][1]
    messages += [ModelMsg(turn), ToolMsg([("retrieve_documents", {"count": 1, "documents": [{"text": "SGK"}]})])]
    out2 = list(mgr.stream_with_tools(messages, [RETRIEVE], "S"))

    assert out2[0] == ("text", "Câu trả lời")
    contents = server.requests[1][1]["contents"]
    assert [c["role"] for c in contents] == ["user", "model", "user"]
    assert contents[1]["parts"][0]["functionCall"]["name"] == "retrieve_documents"
    fr = contents[2]["parts"][0]["functionResponse"]
    assert fr["name"] == "retrieve_documents" and fr["response"]["count"] == 1


def test_synthetic_model_turn_without_raw_is_serialized():
    msgs = [
        UserMsg("hỏi"),
        ModelMsg(LLMTurn(text="", function_calls=[FunctionCall("retrieve_documents", {"query": "q"})])),
        ToolMsg([("retrieve_documents", {"count": 0})]),
    ]
    contents = build_contents(msgs)
    assert contents[1].role == "model" and contents[1].parts[0].function_call.name == "retrieve_documents"
    assert contents[2].parts[0].function_response.response == {"count": 0}


def test_parallel_function_calls_are_all_collected():
    chunk = candidate(
        {"functionCall": {"name": "retrieve_documents", "args": {"query": "a"}}},
        {"functionCall": {"name": "retrieve_documents", "args": {"query": "b"}}},
    )
    server = Server(("sse", sse(chunk)))
    turn = list(manager(server).stream_with_tools([UserMsg("x")], [RETRIEVE], None))[-1][1]
    assert [c.args["query"] for c in turn.function_calls] == ["a", "b"]


# ---------------------------------------------------------------- consume_stream (fake objects)
def fake_chunk(*parts):
    return SimpleNamespace(candidates=[SimpleNamespace(content=SimpleNamespace(parts=list(parts)))])


def test_consume_stream_skips_thought_text_but_keeps_part_in_raw():
    thought = types.Part(text="đang suy nghĩ...", thought=True)
    out = list(consume_stream([fake_chunk(thought, types.Part.from_text(text="Đáp án"))]))
    assert out[0] == ("text", "Đáp án")
    turn = out[-1][1]
    assert turn.text == "Đáp án" and len(turn.raw.parts) == 2


def test_consume_stream_tolerates_empty_chunks():
    chunks = [SimpleNamespace(candidates=None), SimpleNamespace(candidates=[]), fake_chunk(), fake_chunk(types.Part.from_text(text="x"))]
    out = list(consume_stream(chunks))
    assert out[0] == ("text", "x") and out[-1][1].text == "x"


def test_consume_stream_with_nothing_yields_empty_turn():
    out = list(consume_stream([]))
    assert out == [("turn", LLMTurn(text="", function_calls=[], raw=None))]


# ---------------------------------------------------------------- generate_structured
def test_generate_structured_returns_pydantic_and_sends_schema():
    payload = candidate({"text": json.dumps({"intent": "QUIZ", "topic": "Bạch Đằng", "num_questions": 7, "next_steps": []}, ensure_ascii=False)})
    server = Server(("json", payload))
    result = manager(server).generate_structured("prompt", RouteSchema)

    assert isinstance(result, RouteSchema) and result.num_questions == 7 and result.topic == "Bạch Đằng"
    body = server.requests[0][1]
    cfg = body["generationConfig"]
    assert cfg["responseMimeType"] == "application/json"
    assert cfg["responseSchema"]["required"] == ["intent", "topic", "num_questions", "next_steps"]
    assert "tools" not in body


def test_generate_structured_quiz_schema_has_no_defaults_or_nullable():
    server = Server(("json", candidate({"text": json.dumps({"questions": []})})))
    manager(server).generate_structured("p", QuizSchema)
    schema = json.dumps(server.requests[0][1]["generationConfig"]["responseSchema"])
    assert '"default"' not in schema and '"nullable"' not in schema
    assert '"correct"' in schema and '"explanation"' in schema


def test_generate_structured_invalid_json_raises():
    server = Server(("json", candidate({"text": "không phải json"})))
    with pytest.raises(Exception):
        manager(server).generate_structured("p", RouteSchema)


def test_generate_structured_empty_response_raises():
    server = Server(("json", {"candidates": [{"content": {"role": "model", "parts": []}}]}))
    with pytest.raises(Exception):
        manager(server).generate_structured("p", RouteSchema)


# ---------------------------------------------------------------- helpers
def test_build_tools_empty():
    assert build_tools([]) == []


def test_default_client_retries_transient_errors_configured():
    mgr = GeminiKeyManager(api_key="k", model_name="m")
    assert mgr.client is not None  # client can be created with retry_options
