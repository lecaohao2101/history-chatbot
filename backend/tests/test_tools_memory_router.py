import json
from types import SimpleNamespace

import pytest

from app.orchestrator.agent_loop import ToolCallRecord
from app.orchestrator.memory import ConversationMemory, MemoryItem, render_history
from app.orchestrator.router import (
    CHITCHAT,
    QA,
    QUIZ,
    RouteSchema,
    extract_question_count,
    normalize_intent,
    route_request,
)
from app.orchestrator.tools import (
    collect_documents,
    format_documents,
    make_retrieve_tool,
    make_validate_quiz_tool,
)
from app.utils.config import RETRIEVE_DOC_MAX_CHARS, RETRIEVE_MAX_LIMIT
from tests.fakes import FakeLLM, FakeStore, fake_retrieve_tool, sample_docs


# ------------------------------------------------------------------ tools
def test_retrieve_normalizes_documents():
    tool, calls = fake_retrieve_tool()
    out = tool.func(query="  Bạch Đằng  ", limit=3)
    assert calls == [("Bạch Đằng", 3)]
    assert out["count"] == 3 and out["query"] == "Bạch Đằng"
    assert out["documents"][0]["pages"] == [10]
    assert out["documents"][0]["chapter"] == "Chương 2"
    assert "message" not in out


def test_retrieve_uses_page_id_when_page_ids_missing():
    tool, _ = fake_retrieve_tool([{"content_text": "abc", "page_id": 7}])
    assert tool.func(query="x")["documents"][0]["pages"] == [7]


def test_retrieve_truncates_long_text_and_skips_empty():
    tool, _ = fake_retrieve_tool(
        [{"content_text": "x" * (RETRIEVE_DOC_MAX_CHARS + 500), "page_id": 1}, {"content_text": "  ", "page_id": 2}]
    )
    out = tool.func(query="x")
    assert out["count"] == 1 and len(out["documents"][0]["text"]) == RETRIEVE_DOC_MAX_CHARS


@pytest.mark.parametrize("given,expected", [(0, 1), (-5, 1), (999, RETRIEVE_MAX_LIMIT), ("7", 7), ("abc", 8), (None, 8)])
def test_retrieve_clamps_limit(given, expected):
    tool, calls = fake_retrieve_tool()
    tool.func(query="x", limit=given)
    assert calls[-1][1] == expected


def test_retrieve_empty_query_is_error_not_exception():
    tool, calls = fake_retrieve_tool()
    out = tool.func(query="   ")
    assert out["count"] == 0 and "error" in out and calls == []


def test_retrieve_no_results_has_message():
    tool, _ = fake_retrieve_tool([])
    out = tool.func(query="x")
    assert out["count"] == 0 and "message" in out


def test_retrieve_tool_declares_required_query():
    tool, _ = fake_retrieve_tool()
    assert tool.name == "retrieve_documents"
    assert tool.parameters["required"] == ["query"]


def test_collect_documents_dedupes_across_records():
    tool, _ = fake_retrieve_tool(sample_docs(2))
    r1 = tool.func(query="a")
    r2 = tool.func(query="b")
    records = [
        ToolCallRecord("retrieve_documents", {}, r1),
        ToolCallRecord("retrieve_documents", {}, r2),
        ToolCallRecord("other", {}, {"documents": [{"text": "zzz"}]}),
    ]
    assert len(collect_documents(records)) == 2


def test_format_documents_respects_max_chars_but_keeps_first():
    docs = [{"pages": [1], "text": "a" * 100}, {"pages": [2, 3], "text": "b" * 100}]
    assert format_documents(docs).count("[Trang") == 2
    assert "[Trang 2, 3]" in format_documents(docs)
    assert format_documents(docs, max_chars=10).count("[Trang") == 1  # always keeps at least 1 chunk


def test_validate_quiz_tool_wraps_validator():
    tool = make_validate_quiz_tool()
    out = tool.func(questions=[{"question": "x"}], expected_count="2")
    assert out["ok"] is False and out["expected_count"] == 2
    assert tool.func(questions=None, expected_count="oops")["expected_count"] == 0
    json.dumps(out)


# ------------------------------------------------------------------ router
@pytest.mark.parametrize(
    "raw,expected",
    [("QA", QA), ("LEARN", QA), ("quiz", QUIZ), ("QUIZ.", QUIZ), ("CHITCHAT", CHITCHAT), ("chat", CHITCHAT), ("???", QA), (None, QA), ("", QA)],
)
def test_normalize_intent(raw, expected):
    assert normalize_intent(raw) == expected


@pytest.mark.parametrize("text,expected", [("tạo 7 câu trắc nghiệm", 7), ("cho em 12 Câu", 12), ("tạo quiz", None), ("3câu", 3)])
def test_extract_question_count(text, expected):
    assert extract_question_count(text) == expected


async def test_router_quiz_with_params():
    llm = FakeLLM(structured=[RouteSchema(intent="QUIZ", topic="Trận Bạch Đằng", num_questions=7, next_steps=[])])
    r = await route_request(llm, "tạo 7 câu về Bạch Đằng", "")
    assert (r.intent, r.topic, r.num_questions) == (QUIZ, "Trận Bạch Đằng", 7)
    assert llm.structured_log[0]["schema"] is RouteSchema
    assert "tạo 7 câu về Bạch Đằng" in llm.structured_log[0]["prompt"]


async def test_router_quiz_count_regex_fallback():
    llm = FakeLLM(structured=[RouteSchema(intent="QUIZ", topic="", num_questions=0, next_steps=[])])
    r = await route_request(llm, "ra cho em 4 câu trắc nghiệm", "")
    assert r.num_questions == 4


async def test_router_quiz_without_count():
    llm = FakeLLM(structured=[RouteSchema(intent="QUIZ", topic="X", num_questions=0, next_steps=[])])
    assert (await route_request(llm, "tạo quiz", "")).num_questions is None


async def test_router_non_quiz_drops_params():
    llm = FakeLLM(structured=[RouteSchema(intent="QA", topic="bỏ qua", num_questions=5, next_steps=[])])
    r = await route_request(llm, "Ai là Ngô Quyền?", "")
    assert (r.intent, r.topic, r.num_questions) == (QA, "", None)


async def test_router_chitchat():
    llm = FakeLLM(structured=[RouteSchema(intent="CHITCHAT", topic="", num_questions=0, next_steps=[])])
    assert (await route_request(llm, "chào thầy", "")).intent == CHITCHAT


async def test_router_failure_falls_back_to_qa():
    llm = FakeLLM(structured=[RuntimeError("API down")])
    assert (await route_request(llm, "bất kỳ", "")).intent == QA


async def test_router_unknown_intent_defaults_to_qa():
    llm = FakeLLM(structured=[RouteSchema(intent="WHATEVER", topic="", num_questions=0, next_steps=[])])
    assert (await route_request(llm, "x", "")).intent == QA


async def test_router_passes_history():
    llm = FakeLLM(structured=[RouteSchema(intent="QA", topic="", num_questions=0, next_steps=[])])
    await route_request(llm, "có", "Giáo viên: Em muốn học thêm không?")
    assert "Em muốn học thêm không?" in llm.structured_log[0]["prompt"]


# ------------------------------------------------------------------ memory
async def test_anonymous_memory_roundtrip_and_window():
    mem = ConversationMemory(window=4)
    assert await mem.history_text("s1", None) == ""
    for i in range(5):
        await mem.remember("s1", None, [MemoryItem("user", f"hỏi {i}"), MemoryItem("assistant", f"đáp {i}")])
    text = await mem.history_text("s1", None)
    assert text.splitlines() == ["Học sinh: hỏi 3", "Giáo viên: đáp 3", "Học sinh: hỏi 4", "Giáo viên: đáp 4"]


async def test_anonymous_sessions_are_isolated_and_capped():
    mem = ConversationMemory(max_anon_sessions=2)
    await mem.remember("a", None, [MemoryItem("user", "A")])
    await mem.remember("b", None, [MemoryItem("user", "B")])
    await mem.history_text("a", None)  # makes "a" more recent than "b"
    await mem.remember("c", None, [MemoryItem("user", "C")])
    assert await mem.history_text("b", None) == ""  # b is evicted
    assert "A" in await mem.history_text("a", None)
    assert "C" in await mem.history_text("c", None)


async def test_user_memory_uses_store(store: FakeStore):
    mem = store.memory()
    await mem.remember("s1", "u1", [MemoryItem("user", "hi"), MemoryItem("assistant", "yo")])
    await mem.remember("s2", "u1", [MemoryItem("user", "khác phiên")])
    assert [r["content"] for r in store.rows] == ["hi", "yo", "khác phiên"]
    assert await mem.history_text("s1", "u1") == "Học sinh: hi\nGiáo viên: yo"
    # anonymous users neither read from nor write to the store
    await mem.remember("s1", None, [MemoryItem("user", "anon")])
    assert len(store.rows) == 3


async def test_history_filters_images_and_summarizes_quiz(store: FakeStore):
    mem = store.memory()
    quiz_json = json.dumps({"questions": [{"q": "Ai là Ngô Quyền?"}, {"q": "Năm nào?"}]}, ensure_ascii=False)
    await mem.remember(
        "s",
        "u",
        [
            MemoryItem("user", "Yêu cầu Quiz: tạo quiz"),
            MemoryItem("assistant", quiz_json, "quiz"),
            MemoryItem("assistant", '<img src="data:image/png;base64,AAA"/>', "image", {"data": "AAA"}),
        ],
    )
    text = await mem.history_text("s", "u")
    assert "base64" not in text and "<img" not in text
    assert "[Đã tạo bộ quiz 2 câu]" in text and "1. Ai là Ngô Quyền?" in text


def test_render_history_survives_broken_quiz_content():
    out = render_history([{"role": "assistant", "content": "không phải json", "message_type": "quiz"}])
    assert "không phải json" in out


async def test_history_load_error_returns_empty():
    def boom(*a, **k):
        raise RuntimeError("mongo down")

    mem = ConversationMemory(history_fn=boom)
    assert await mem.history_text("s", "u") == ""


def test_retrieve_tool_reports_how_the_documents_were_found(caplog):
    import logging

    def search_with(mode):
        return lambda query, limit: [{"content_text": "Ngô Quyền", "page_ids": [97], "retrieval_mode": mode}]

    vector = make_retrieve_tool(search_with("vector")).func(query="Bạch Đằng")
    assert vector["retrieval"] == "vector"
    with caplog.at_level(logging.WARNING, logger="app.orchestrator.tools"):
        fallback = make_retrieve_tool(search_with("keyword-fallback")).func(query="Bạch Đằng")
    assert fallback["retrieval"] == "keyword-fallback"
    assert "not by vector search" in caplog.text  # a missing Atlas index becomes visible instead of silent
    assert make_retrieve_tool(lambda q, n: []).func(query="x")["retrieval"] == "none"
