import asyncio
import contextvars
import time

import pytest

from app.orchestrator.agent_loop import (
    LoopResult,
    TextDelta,
    ToolEnd,
    ToolStart,
    aiter_sync,
    execute_tool,
    run_agent_loop,
)
from app.orchestrator.llm_types import FunctionCall, ModelMsg, ToolMsg, ToolSpec, UserMsg
from tests.fakes import FakeLLM, call, turn


def echo_tool(name="echo", func=None):
    return ToolSpec(
        name=name,
        description="d",
        parameters={"type": "object", "properties": {"q": {"type": "string"}}, "required": ["q"]},
        func=func or (lambda q="": {"echo": q}),
    )


async def run(llm, tools, **kw):
    kw.setdefault("system_instruction", "SYS")
    kw.setdefault("messages", [UserMsg("hi")])
    return [ev async for ev in run_agent_loop(llm, tools=tools, **kw)]


def kinds(evs):
    return [type(e).__name__ for e in evs]


async def test_aiter_sync_keeps_generator_context_across_items():
    active = contextvars.ContextVar("active", default=None)

    def stream():
        token = active.set("stream")
        try:
            yield "first"
            assert active.get() == "stream"
            yield "second"
        finally:
            active.reset(token)

    assert [item async for item in aiter_sync(stream())] == ["first", "second"]
    assert active.get() is None


async def test_tool_call_then_answer_streams_text():
    llm = FakeLLM(tool_turns=[turn(calls=[call("echo", q="x")]), turn("Xin ", "chào")])
    evs = await run(llm, [echo_tool()])
    assert kinds(evs) == ["ToolStart", "ToolEnd", "TextDelta", "TextDelta", "LoopResult"]
    assert [e.text for e in evs if isinstance(e, TextDelta)] == ["Xin ", "chào"]
    res = evs[-1]
    assert res.text == "Xin chào" and res.rounds == 1 and res.model_turns == 2 and not res.forced
    assert res.records[0].result == {"echo": "x"}


async def test_tool_result_is_sent_back_to_model_in_order():
    llm = FakeLLM(tool_turns=[turn(calls=[call("echo", q="a"), call("echo", q="b")]), turn("ok")])
    await run(llm, [echo_tool()])
    second = llm.tool_log[1]["messages"]
    assert isinstance(second[1], ModelMsg) and isinstance(second[2], ToolMsg)
    assert second[2].results == [("echo", {"echo": "a"}), ("echo", {"echo": "b"})]


async def test_no_tool_needed_when_not_required():
    llm = FakeLLM(tool_turns=[turn("Trả lời ngay")])
    evs = await run(llm, [echo_tool()])
    assert kinds(evs) == ["TextDelta", "LoopResult"] and evs[-1].rounds == 0


async def test_require_tool_first_forces_call_and_drops_ungrounded_text():
    llm = FakeLLM(tool_turns=[turn("Bịa ra không tra cứu"), turn("Có tư liệu rồi")])
    evs = await run(
        llm,
        [echo_tool()],
        require_tool_first=True,
        forced_first_call=lambda: FunctionCall("echo", {"q": "câu hỏi"}),
    )
    texts = [e.text for e in evs if isinstance(e, TextDelta)]
    assert texts == ["Có tư liệu rồi"]  # the answer given before retrieval is dropped
    res = evs[-1]
    assert res.forced and res.records[0].forced and res.records[0].args == {"q": "câu hỏi"}
    # model see the forced call and the tool result in order
    msgs = llm.tool_log[1]["messages"]
    assert isinstance(msgs[1], ModelMsg) and msgs[1].turn.function_calls[0].name == "echo"
    assert isinstance(msgs[2], ToolMsg)


async def test_require_tool_first_without_forced_call_flushes_buffered_text():
    llm = FakeLLM(tool_turns=[turn("Chào ", "em")])
    evs = await run(llm, [echo_tool()], require_tool_first=True)
    assert [e.text for e in evs if isinstance(e, TextDelta)] == ["Chào ", "em"]
    assert evs[-1].text == "Chào em"


async def test_preamble_before_first_tool_call_is_dropped():
    llm = FakeLLM(tool_turns=[turn("Để thầy tra cứu...", calls=[call("echo", q="x")]), turn("Đáp án")])
    evs = await run(llm, [echo_tool()], require_tool_first=True, forced_first_call=lambda: call("echo", q="f"))
    assert [e.text for e in evs if isinstance(e, TextDelta)] == ["Đáp án"]
    assert not evs[-1].forced


async def test_text_after_first_turn_is_not_buffered():
    # turn 2 stream text immediately, no buffering
    llm = FakeLLM(tool_turns=[turn(calls=[call("echo", q="x")]), turn("a", "b", "c")])
    evs = await run(llm, [echo_tool()], require_tool_first=True)
    assert kinds(evs)[-4:] == ["TextDelta", "TextDelta", "TextDelta", "LoopResult"]


async def test_max_tool_rounds_forces_final_answer_without_tools():
    always_call = [turn(calls=[call("echo", q=str(i))]) for i in range(3)]
    llm = FakeLLM(tool_turns=always_call + [turn("Kết luận")])
    evs = await run(llm, [echo_tool()], max_tool_rounds=3)
    assert evs[-1].rounds == 3 and evs[-1].text == "Kết luận"
    assert [log["tools"] for log in llm.tool_log] == [["echo"], ["echo"], ["echo"], []]  # the final turn has no tools


async def test_loop_always_terminates_even_if_model_keeps_requesting_tools():
    class Stubborn(FakeLLM):
        def stream_with_tools(self, messages, tools, system_instruction=None, temperature=0.5):
            self.tool_log.append({"tools": [t.name for t in tools]})
            from app.orchestrator.llm_types import LLMTurn

            yield "turn", LLMTurn(text="", function_calls=[call("echo", q="x")])

    llm = Stubborn()
    evs = await run(llm, [echo_tool()], max_tool_rounds=2)
    assert isinstance(evs[-1], LoopResult) and evs[-1].rounds == 2
    assert len(llm.tool_log) == 3  # 2 rounds + 1 forced final turn


async def test_stop_after_tools_ends_without_second_model_turn():
    llm = FakeLLM(tool_turns=[turn(calls=[call("echo", q="x")])])
    evs = await run(llm, [echo_tool()], stop_after_tools=True)
    assert kinds(evs) == ["ToolStart", "ToolEnd", "LoopResult"] and len(llm.tool_log) == 1


async def test_stop_after_tools_with_forced_call():
    llm = FakeLLM(tool_turns=[turn("lan man")])
    evs = await run(
        llm, [echo_tool()], stop_after_tools=True, require_tool_first=True, forced_first_call=lambda: call("echo", q="f")
    )
    assert kinds(evs) == ["ToolStart", "ToolEnd", "LoopResult"]
    assert evs[-1].forced and len(llm.tool_log) == 1


async def test_unknown_tool_returns_error_to_model_and_continues():
    llm = FakeLLM(tool_turns=[turn(calls=[call("nope", q="x")]), turn("xong")])
    evs = await run(llm, [echo_tool()])
    end = next(e for e in evs if isinstance(e, ToolEnd))
    assert "không tồn tại" in end.result["error"] and evs[-1].text == "xong"


async def test_tool_exception_becomes_error_result():
    def boom(q=""):
        raise RuntimeError("hỏng rồi")

    llm = FakeLLM(tool_turns=[turn(calls=[call("echo", q="x")]), turn("tiếp tục")])
    evs = await run(llm, [echo_tool(func=boom)])
    end = next(e for e in evs if isinstance(e, ToolEnd))
    assert "hỏng rồi" in end.result["error"] and evs[-1].text == "tiếp tục"


async def test_bad_arguments_become_error_result():
    llm = FakeLLM(tool_turns=[turn(calls=[call("echo", wrong_arg=1)]), turn("ok")])
    evs = await run(llm, [echo_tool()])
    assert "error" in next(e for e in evs if isinstance(e, ToolEnd)).result


async def test_tool_timeout():
    def slow(q=""):
        time.sleep(0.5)
        return {"echo": q}

    llm = FakeLLM(tool_turns=[turn(calls=[call("echo", q="x")]), turn("ok")])
    evs = await run(llm, [echo_tool(func=slow)], tool_timeout=0.05)
    assert "quá thời gian" in next(e for e in evs if isinstance(e, ToolEnd)).result["error"]


async def test_non_dict_tool_result_is_wrapped():
    res = await execute_tool({"t": echo_tool("t", lambda q="": [1, 2])}, FunctionCall("t", {"q": "x"}))
    assert res == {"result": [1, 2]}


async def test_llm_error_propagates():
    llm = FakeLLM(tool_turns=[RuntimeError("API down")])
    with pytest.raises(RuntimeError, match="API down"):
        await run(llm, [echo_tool()])


async def test_loop_does_not_block_event_loop_while_llm_streams():
    class SlowLLM(FakeLLM):
        def stream_with_tools(self, messages, tools, system_instruction=None, temperature=0.5):
            from app.orchestrator.llm_types import LLMTurn

            time.sleep(0.2)
            yield "text", "x"
            yield "turn", LLMTurn(text="x")

    ticks = 0

    async def ticker():
        nonlocal ticks
        while True:
            await asyncio.sleep(0.01)
            ticks += 1

    t = asyncio.create_task(ticker())
    await run(SlowLLM(), [echo_tool()])
    t.cancel()
    assert ticks >= 5


async def test_first_turn_model_only_applies_to_the_buffered_first_turn():
    from app.orchestrator.agent_loop import run_agent_loop
    from app.orchestrator.llm_types import UserMsg
    from tests.fakes import FakeLLM, call, fake_retrieve_tool, turn

    tool, _ = fake_retrieve_tool()
    llm = FakeLLM(tool_turns=[turn(calls=[call("retrieve_documents", query="q")]), turn("Đáp án")])
    events = [
        ev
        async for ev in run_agent_loop(
            llm,
            system_instruction="sys",
            messages=[UserMsg("hỏi")],
            tools=[tool],
            require_tool_first=True,
            first_turn_model="lite-model",
        )
    ]
    assert [log["model"] for log in llm.tool_log] == ["lite-model", None]
    assert events[-1].text == "Đáp án"



# ---------------------------------------------------------------- public tool summaries (sent to the client)
def test_public_tool_args_drop_lists_and_objects():
    from app.orchestrator.agent_loop import public_tool_args

    args = {"questions": [{"question": "bí mật?"}], "expected_count": 3, "query": "x" * 500}
    out = public_tool_args(args)
    assert "questions" not in out and out["expected_count"] == 3 and len(out["query"]) == 300


def test_public_tool_result_summarizes_without_document_text():
    from app.orchestrator.agent_loop import public_tool_result

    result = {
        "query": "Bạch Đằng",
        "count": 2,
        "documents": [{"pages": [10], "text": "NỘI DUNG SGK"}, {"pages": [11, 10], "text": "KHÁC"}],
    }
    out = public_tool_result("retrieve_documents", result)
    assert out == {"query": "Bạch Đằng", "count": 2, "documents_count": 2, "pages": [10, 11]}
    assert "NỘI DUNG" not in str(out)
