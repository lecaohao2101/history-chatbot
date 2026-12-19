import pytest

from app.orchestrator.chat_agent import ChitchatAgent
from app.orchestrator.qa_agent import NO_ANSWER_MESSAGE, QAAgent
from app.orchestrator.router import Route
from tests.fakes import FakeLLM, FakeStore, call, collect, fake_retrieve_tool, turn, types_of


def make_agent(llm, store=None, docs=None):
    store = store or FakeStore()
    tool, calls = fake_retrieve_tool(docs)
    agent = QAAgent(lambda: llm, store.memory(), retrieve_tool=tool)
    return agent, store, calls


def texts(evs):
    return "".join(e["content"] for e in evs if e["type"] == "text")


async def test_answer_after_retrieval_streams_text():
    llm = FakeLLM(tool_turns=[turn(calls=[call("retrieve_documents", query="Ngô Quyền Bạch Đằng 938")]), turn("Ngô Quyền ", "đánh bại quân Nam Hán.")])
    agent, store, retrieve_calls = make_agent(llm)
    evs = await collect(agent.stream("Ai thắng ở Bạch Đằng?", "s1", "u1", Route()))

    assert types_of(evs)[0] == "status"
    assert any(e["type"] == "status" and "tra cứu" in e["message"] for e in evs)
    assert [e["content"] for e in evs if e["type"] == "text"] == ["Ngô Quyền ", "đánh bại quân Nam Hán."]
    assert retrieve_calls == [("Ngô Quyền Bạch Đằng 938", 8)]
    assert [(r["role"], r["content"]) for r in store.rows] == [
        ("user", "Ai thắng ở Bạch Đằng?"),
        ("assistant", "Ngô Quyền đánh bại quân Nam Hán."),
    ]


async def test_system_prompt_and_tools_given_to_model():
    llm = FakeLLM(tool_turns=[turn(calls=[call("retrieve_documents", query="q")]), turn("ok")])
    agent, _, _ = make_agent(llm)
    await collect(agent.stream("câu hỏi", "s", None, Route()))
    assert llm.tool_log[0]["tools"] == ["retrieve_documents"]
    assert "retrieve_documents" in llm.tool_log[0]["system"] and "Nguồn: SGK" in llm.tool_log[0]["system"]
    # on turn 2 the model sees the retrieved documents
    tool_msg = llm.tool_log[1]["messages"][-1]
    assert tool_msg.results[0][0] == "retrieve_documents" and tool_msg.results[0][1]["count"] == 3


async def test_history_is_included_in_user_prompt(store):
    mem = store.memory()
    from app.orchestrator.memory import MemoryItem

    await mem.remember("s", "u", [MemoryItem("user", "Trận Bạch Đằng là gì?"), MemoryItem("assistant", "Là trận thủy chiến năm 938.")])
    llm = FakeLLM(tool_turns=[turn(calls=[call("retrieve_documents", query="q")]), turn("ok")])
    tool, _ = fake_retrieve_tool()
    agent = QAAgent(lambda: llm, mem, retrieve_tool=tool)
    await collect(agent.stream("nó diễn ra thế nào?", "s", "u", Route()))
    first_user = llm.tool_log[0]["messages"][0].text
    assert "Trận Bạch Đằng là gì?" in first_user and "nó diễn ra thế nào?" in first_user


async def test_forced_retrieval_when_model_answers_without_tool():
    llm = FakeLLM(tool_turns=[turn("Tôi bịa luôn"), turn("Câu trả lời có căn cứ")])
    agent, store, retrieve_calls = make_agent(llm)
    evs = await collect(agent.stream("Ai là Ngô Quyền?", "s", None, Route()))
    assert texts(evs) == "Câu trả lời có căn cứ"  # text produced before retrieval is dropped
    assert retrieve_calls == [("Ai là Ngô Quyền?", 8)]


async def test_model_can_retrieve_multiple_times_up_to_limit():
    llm = FakeLLM(
        tool_turns=[
            turn(calls=[call("retrieve_documents", query="vế 1")]),
            turn(calls=[call("retrieve_documents", query="vế 2")]),
            turn("So sánh xong"),
        ]
    )
    agent, _, retrieve_calls = make_agent(llm)
    evs = await collect(agent.stream("so sánh A và B", "s", None, Route()))
    assert [c[0] for c in retrieve_calls] == ["vế 1", "vế 2"] and texts(evs) == "So sánh xong"


async def test_empty_model_answer_gives_fallback_message():
    llm = FakeLLM(tool_turns=[turn(calls=[call("retrieve_documents", query="q")]), turn("")])
    agent, store, _ = make_agent(llm)
    evs = await collect(agent.stream("???", "s", "u", Route()))
    assert texts(evs) == NO_ANSWER_MESSAGE
    assert store.rows[-1]["content"] == NO_ANSWER_MESSAGE


async def test_error_during_llm_yields_error_event_not_exception():
    llm = FakeLLM(tool_turns=[RuntimeError("API down")])
    agent, _, _ = make_agent(llm)
    evs = await collect(agent.stream("câu hỏi", "s", None, Route()))
    assert types_of(evs)[-1] == "error"


async def test_missing_api_key_yields_error_event():
    def no_key():
        raise RuntimeError("GOOGLE_API_KEY chưa được cấu hình")

    agent = QAAgent(no_key, FakeStore().memory(), retrieve_tool=fake_retrieve_tool()[0])
    assert types_of(await collect(agent.stream("x", "s", None, Route()))) == ["error"]


def _spent_budget_turns(final_turns):
    """One tool round (the budget of `make_budget_agent`), then the scripted turns for the tool-less final call(s)."""
    return [turn(calls=[call("retrieve_documents", query="vế 1")])] + list(final_turns)


def make_budget_agent(llm):
    store = FakeStore()
    tool, calls = fake_retrieve_tool()
    return QAAgent(lambda: llm, store.memory(), retrieve_tool=tool, max_tool_rounds=1), store, calls


async def test_last_round_tells_the_model_to_answer_without_tools():
    llm = FakeLLM(tool_turns=_spent_budget_turns([turn("Đã đủ tư liệu, đây là câu trả lời.")]))
    agent, _, _ = make_budget_agent(llm)
    evs = await collect(agent.stream("diễn biến Điện Biên Phủ", "s", None, Route()))
    assert texts(evs) == "Đã đủ tư liệu, đây là câu trả lời."
    final = llm.tool_log[-1]
    assert final["tools"] == [] and "LƯỢT TRA CỨU ĐÃ HẾT" in final["system"]
    assert all("LƯỢT TRA CỨU ĐÃ HẾT" not in c["system"] for c in llm.tool_log[:-1])


async def test_model_still_calling_tool_after_budget_answers_from_retrieved_docs():
    # Real Gemini behaviour: with the tool removed it still emits a function_call and no text.
    llm = FakeLLM(
        tool_turns=_spent_budget_turns(
            [turn(calls=[call("retrieve_documents", query="nữa")]), turn("Trả lời từ tư liệu đã tra cứu.")]
        )
    )
    agent, store, _ = make_budget_agent(llm)
    evs = await collect(agent.stream("diễn biến Điện Biên Phủ", "s", "u", Route()))
    assert texts(evs) == "Trả lời từ tư liệu đã tra cứu."  # not NO_ANSWER_MESSAGE
    retry = llm.tool_log[-1]
    assert retry["tools"] == [] and len(retry["messages"]) == 1  # fresh prompt: no function-call history
    assert "TƯ LIỆU SÁCH GIÁO KHOA ĐÃ TRA CỨU" in retry["messages"][0].text
    assert store.rows[-1]["content"] == "Trả lời từ tư liệu đã tra cứu."


async def test_requery_with_nothing_new_closes_the_tool_budget():
    # fake_retrieve_tool returns the same documents every time: the 2nd search adds nothing, so no 3rd search is offered.
    llm = FakeLLM(
        tool_turns=[
            turn(calls=[call("retrieve_documents", query="lần 1")]),
            turn(calls=[call("retrieve_documents", query="lần 2 gần giống")]),
            turn("Trả lời luôn."),
        ]
    )
    agent, _, retrieve_calls = make_agent(llm)
    evs = await collect(agent.stream("diễn biến Điện Biên Phủ", "s", None, Route()))
    assert texts(evs) == "Trả lời luôn."
    assert len(retrieve_calls) == 2
    assert llm.tool_log[-1]["tools"] == [] and "LƯỢT TRA CỨU ĐÃ HẾT" in llm.tool_log[-1]["system"]
