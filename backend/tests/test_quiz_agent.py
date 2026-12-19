import json

import pytest

from app.orchestrator.quiz_agent import QuizAgent, resolve_question_count
from app.orchestrator.quiz_validation import QuizQuestionSchema, QuizSchema, validate_quiz
from app.orchestrator.router import Route
from app.utils.config import QUIZ_DEFAULT_QUESTIONS, QUIZ_MAX_ATTEMPTS, QUIZ_MAX_QUESTIONS
from tests.fakes import (
    FakeLLM,
    FakeStore,
    bad_question,
    call,
    collect,
    fake_retrieve_tool,
    good_question,
    make_quiz,
    turn,
    types_of,
)

RETRIEVE_TURN = lambda: turn(calls=[call("retrieve_documents", query="Bạch Đằng")])  # noqa: E731


def make_agent(llm, store=None, docs=None):
    store = store or FakeStore()
    tool, calls = fake_retrieve_tool(docs)
    agent = QuizAgent(lambda: llm, store.memory(), retrieve_tool=tool)
    return agent, store, calls


def quiz_event(evs):
    found = [e for e in evs if e["type"] == "quiz"]
    return found[0] if found else None


def route(n=None, topic="Trận Bạch Đằng"):
    return Route(intent="QUIZ", topic=topic, num_questions=n)


# ---------------------------------------------------------------- resolve_question_count
@pytest.mark.parametrize(
    "requested,expected_n,has_note",
    [(None, QUIZ_DEFAULT_QUESTIONS, False), (0, QUIZ_DEFAULT_QUESTIONS, False), (-3, QUIZ_DEFAULT_QUESTIONS, False),
     (1, 1, False), (7, 7, False), (QUIZ_MAX_QUESTIONS, QUIZ_MAX_QUESTIONS, False), (50, QUIZ_MAX_QUESTIONS, True)],
)
def test_resolve_question_count(requested, expected_n, has_note):
    n, note = resolve_question_count(requested)
    assert n == expected_n and (note is not None) == has_note


# ---------------------------------------------------------------- happy path
async def test_happy_path_first_attempt():
    llm = FakeLLM(tool_turns=[RETRIEVE_TURN()], structured=[make_quiz(5)])
    agent, store, retrieve_calls = make_agent(llm)
    evs = await collect(agent.stream("tạo quiz bạch đằng", "s1", "u1", route(5)))

    q = quiz_event(evs)
    assert q is not None and q["requested"] == 5 and q["notice"] is None
    assert len(q["questions"]) == 5
    assert types_of(evs)[-1] == "quiz"
    assert len(llm.structured_log) == 1  # generated only once
    assert retrieve_calls == [("Bạch Đằng", 8)]  # the model calls retrieve_documents itself
    assert len(llm.tool_log) == 1  # stop_after_tools: no extra model turn

    first = q["questions"][0]
    assert set(first) == {"q", "options", "answer", "note"} and len(first["options"]) == 4
    assert first["answer"] == 0  # make_quiz sets the first answer to "A"


async def test_status_events_describe_progress_in_order():
    llm = FakeLLM(tool_turns=[RETRIEVE_TURN()], structured=[make_quiz(3)])
    agent, _, _ = make_agent(llm)
    evs = await collect(agent.stream("quiz", "s", None, route(3)))
    statuses = [e["message"] for e in evs if e["type"] == "status"]
    assert statuses[0].startswith("🔍") and any("tra cứu" in s for s in statuses)
    assert any("3 câu hỏi" in s for s in statuses) and any("kiểm tra" in s for s in statuses)


async def test_prompt_contains_context_topic_and_count():
    llm = FakeLLM(tool_turns=[RETRIEVE_TURN()], structured=[make_quiz(4)])
    agent, _, _ = make_agent(llm)
    await collect(agent.stream("quiz", "s", None, route(4, topic="Chiến thắng Bạch Đằng")))
    prompt = llm.structured_log[0]["prompt"]
    assert "Ngô Quyền đại thắng" in prompt and "[Trang 10]" in prompt
    assert "Chiến thắng Bạch Đằng" in prompt and "đúng 4 câu hỏi" in prompt
    assert llm.structured_log[0]["schema"] is QuizSchema


async def test_default_count_when_not_requested():
    llm = FakeLLM(tool_turns=[RETRIEVE_TURN()], structured=[make_quiz(QUIZ_DEFAULT_QUESTIONS)])
    agent, _, _ = make_agent(llm)
    evs = await collect(agent.stream("quiz", "s", None, route(None)))
    assert len(quiz_event(evs)["questions"]) == QUIZ_DEFAULT_QUESTIONS


async def test_over_limit_is_clamped_with_notice():
    llm = FakeLLM(tool_turns=[RETRIEVE_TURN()], structured=[make_quiz(QUIZ_MAX_QUESTIONS)])
    agent, _, _ = make_agent(llm)
    q = quiz_event(await collect(agent.stream("quiz 50 câu", "s", None, route(50))))
    assert len(q["questions"]) == QUIZ_MAX_QUESTIONS and f"tối đa {QUIZ_MAX_QUESTIONS}" in q["notice"]


async def test_topic_falls_back_to_user_input():
    llm = FakeLLM(tool_turns=[RETRIEVE_TURN()], structured=[make_quiz(2)])
    agent, _, _ = make_agent(llm)
    await collect(agent.stream("Hiệp định Giơ-ne-vơ", "s", None, route(2, topic="")))
    assert "Hiệp định Giơ-ne-vơ" in llm.structured_log[0]["prompt"]


# ---------------------------------------------------------------- retry & validate_quiz
async def test_invalid_first_draft_is_regenerated_with_error_feedback():
    broken = QuizSchema(questions=[good_question(0), bad_question(1, missing_expl=True), good_question(2)])
    llm = FakeLLM(tool_turns=[RETRIEVE_TURN()], structured=[broken, make_quiz(1, start=50)])
    agent, _, _ = make_agent(llm)
    evs = await collect(agent.stream("quiz", "s", None, route(3)))

    assert len(llm.structured_log) == 2
    retry_prompt = llm.structured_log[1]["prompt"]
    assert "đúng 1 câu hỏi" in retry_prompt  # only the missing part is regenerated
    assert "Thiếu phần giải thích" in retry_prompt and "Câu 2" in retry_prompt  # specific errors are included
    assert good_question(0).question in retry_prompt  # existing questions are listed to avoid repeats
    q = quiz_event(evs)
    assert len(q["questions"]) == 3 and q["notice"] is None
    assert any("lần 2/3" in e["message"] for e in evs if e["type"] == "status")


async def test_attempts_never_exceed_three_and_partial_result_is_returned():
    # every attempt yields only 1 good question, the rest invalid → 3/5 after 3 attempts
    drafts = [
        QuizSchema(questions=[good_question(10 * k + j) if j == 0 else bad_question(j, three_options=True) for j in range(5 - k)])
        for k in range(3)
    ]
    llm = FakeLLM(tool_turns=[RETRIEVE_TURN()], structured=list(drafts))
    agent, store, _ = make_agent(llm)
    evs = await collect(agent.stream("quiz", "s", None, route(5)))

    assert len(llm.structured_log) == QUIZ_MAX_ATTEMPTS == 3
    q = quiz_event(evs)
    assert len(q["questions"]) == 3
    assert "3/5" in q["notice"] and "3 lần" in q["notice"]


async def test_all_attempts_invalid_returns_friendly_text_and_no_quiz():
    junk = QuizSchema(questions=[bad_question(1, three_options=True)])
    llm = FakeLLM(tool_turns=[RETRIEVE_TURN()], structured=[junk, junk, junk])
    agent, store, _ = make_agent(llm)
    evs = await collect(agent.stream("quiz", "s", "u", route(1)))

    assert len(llm.structured_log) == 3
    assert quiz_event(evs) is None
    assert evs[-1]["type"] == "text" and "chưa tạo được" in evs[-1]["content"]
    assert [r["message_type"] for r in store.rows] == ["text", "text"]  # saved so the history stays consistent


async def test_generation_exception_counts_as_an_attempt_and_recovers():
    llm = FakeLLM(tool_turns=[RETRIEVE_TURN()], structured=[RuntimeError("503"), make_quiz(2)])
    agent, _, _ = make_agent(llm)
    evs = await collect(agent.stream("quiz", "s", None, route(2)))
    assert len(quiz_event(evs)["questions"]) == 2 and len(llm.structured_log) == 2
    assert "Lần trước không tạo được" in llm.structured_log[1]["prompt"]


async def test_generation_exceptions_stop_at_three_attempts():
    llm = FakeLLM(tool_turns=[RETRIEVE_TURN()], structured=[RuntimeError("a"), RuntimeError("b"), RuntimeError("c")])
    agent, _, _ = make_agent(llm)
    evs = await collect(agent.stream("quiz", "s", None, route(2)))
    assert len(llm.structured_log) == 3 and quiz_event(evs) is None
    assert evs[-1]["type"] == "text"


async def test_duplicates_across_attempts_are_not_double_counted():
    first = QuizSchema(questions=[good_question(0), good_question(1)])
    second = QuizSchema(questions=[good_question(1), good_question(2)])  # question 1 duplicates an existing one
    third = make_quiz(1, start=30)
    llm = FakeLLM(tool_turns=[RETRIEVE_TURN()], structured=[first, second, third])
    agent, _, _ = make_agent(llm)
    q = quiz_event(await collect(agent.stream("quiz", "s", None, route(4))))
    texts = [x["q"] for x in q["questions"]]
    assert len(texts) == 4 and len(set(texts)) == 4


async def test_extra_valid_questions_are_truncated_to_requested():
    llm = FakeLLM(tool_turns=[RETRIEVE_TURN()], structured=[make_quiz(7)])
    agent, _, _ = make_agent(llm)
    q = quiz_event(await collect(agent.stream("quiz", "s", None, route(5))))
    assert len(q["questions"]) == 5 and q["notice"] is None


async def test_quiz_sent_to_frontend_always_passes_validate_quiz():
    mixed = QuizSchema(
        questions=[
            good_question(0),
            QuizQuestionSchema(question="Hai đáp án đúng?", options=["a1", "b2", "c3", "d4"], correct="A, C", explanation="Giải thích đủ dài để hợp lệ."),
            good_question(2),
            QuizQuestionSchema(question="Thiếu giải thích", options=["a1", "b2", "c3", "d4"], correct="A", explanation=""),
            good_question(4),
        ]
    )
    llm = FakeLLM(tool_turns=[RETRIEVE_TURN()], structured=[mixed, mixed, mixed])
    agent, _, _ = make_agent(llm)
    q = quiz_event(await collect(agent.stream("quiz", "s", None, route(5))))
    # convert back to the validation format to check the "never send unvalidated questions" invariant
    raw = [
        {"question": x["q"], "options": x["options"], "correct": "ABCD"[x["answer"]], "explanation": x["note"]}
        for x in q["questions"]
    ]
    assert validate_quiz(raw, len(raw)).ok and len(raw) == 3


# ---------------------------------------------------------------- retrieval
async def test_model_not_calling_tool_is_forced_to_retrieve():
    llm = FakeLLM(tool_turns=[turn("Mình sẽ ra đề luôn")], structured=[make_quiz(2)])
    agent, _, retrieve_calls = make_agent(llm)
    evs = await collect(agent.stream("quiz", "s", None, route(2, topic="Điện Biên Phủ")))
    assert retrieve_calls == [("Điện Biên Phủ", 8)] and quiz_event(evs) is not None


async def test_retrieval_llm_failure_degrades_to_direct_retrieval():
    llm = FakeLLM(tool_turns=[RuntimeError("API down")], structured=[make_quiz(2)])
    agent, _, retrieve_calls = make_agent(llm)
    evs = await collect(agent.stream("quiz", "s", None, route(2, topic="Điện Biên Phủ")))
    assert retrieve_calls == [("Điện Biên Phủ", 8)] and quiz_event(evs) is not None


async def test_no_documents_means_no_generation_attempt():
    llm = FakeLLM(tool_turns=[RETRIEVE_TURN()], structured=[])
    agent, store, _ = make_agent(llm, docs=[])
    evs = await collect(agent.stream("quiz", "s", "u", route(3)))
    assert llm.structured_log == [] and quiz_event(evs) is None
    assert "không tìm thấy tư liệu" in evs[-1]["content"]
    assert len(store.rows) == 2


async def test_unexpected_error_yields_error_event():
    def boom():
        raise RuntimeError("GOOGLE_API_KEY chưa được cấu hình")

    store = FakeStore()
    agent = QuizAgent(boom, store.memory(), retrieve_tool=fake_retrieve_tool()[0])
    evs = await collect(agent.stream("quiz", "s", None, route(2)))
    assert types_of(evs) == ["error"]


# ---------------------------------------------------------------- persistence
async def test_quiz_is_persisted_as_json_for_logged_in_user():
    llm = FakeLLM(tool_turns=[RETRIEVE_TURN()], structured=[make_quiz(2)])
    agent, store, _ = make_agent(llm)
    evs = await collect(agent.stream("tạo quiz bạch đằng", "s1", "u1", route(2)))
    user_row, quiz_row = store.rows
    assert user_row["role"] == "user" and user_row["content"] == "Yêu cầu Quiz: tạo quiz bạch đằng"
    assert quiz_row["role"] == "assistant" and quiz_row["message_type"] == "quiz"
    stored = json.loads(quiz_row["content"])
    assert stored["questions"] == quiz_event(evs)["questions"] and stored["notice"] is None


async def test_anonymous_quiz_goes_to_memory_only():
    llm = FakeLLM(tool_turns=[RETRIEVE_TURN()], structured=[make_quiz(2)])
    agent, store, _ = make_agent(llm)
    await collect(agent.stream("quiz", "anon", None, route(2)))
    assert store.rows == []
    assert "[Đã tạo bộ quiz 2 câu]" in await agent._memory.history_text("anon", None)
