"""Plan-based multi-agent flow: router plan → QA / Quiz / Image / Reviewer agents, using the fake LLM."""
import json

import pytest

from app.orchestrator.agui import NdjsonTranslator
from app.orchestrator import events
from app.orchestrator.image_agent import DISABLED_MESSAGE, FAILED_MESSAGE, NO_DOCS_MESSAGE
from app.orchestrator.reviewer_agent import ReviewSchema
from app.orchestrator.router import IMAGE, QA, QUIZ, RouteSchema, normalize_next_steps, route_request
from tests.fakes import FakeLLM, call, make_quiz, parse_events, turn
from tests.test_chat_api import build, post, route, token_for

QA_TURNS = [turn(calls=[call("retrieve_documents", query="Bạch Đằng")]), turn("Ngô Quyền ", "thắng năm 938.")]


def chat(client, message, **kwargs):
    return parse_events(post(client, message, **kwargs).text.splitlines())


def kinds(evs):
    return [e["type"] for e in evs]


def answer_of(evs):
    return "".join(e["content"] for e in evs if e["type"] == "text")


def review(verdict="OK", issues=(), correction=""):
    return ReviewSchema(verdict=verdict, issues=list(issues), correction=correction)


# ---------------------------------------------------------------- router plan
async def test_router_plans_follow_up_steps_and_keeps_topic_for_quiz_and_image():
    llm = FakeLLM(structured=[RouteSchema(intent="QA", topic="CMT8 và CMT10", num_questions=4, next_steps=["QUIZ", "IMAGE"])])
    r = await route_request(llm, "so sánh CMT8 và CMT10, tạo quiz rồi vẽ hình", "")
    assert r.steps == [QA, QUIZ, IMAGE] and r.topic == "CMT8 và CMT10" and r.num_questions == 4


@pytest.mark.parametrize(
    "raw, intent, expected",
    [
        (["quiz", "QUIZ", "IMAGE"], "QA", ["QUIZ", "IMAGE"]),  # case-insensitive, no repeats
        (["QUIZ", "IMAGE", "QA"], "QA", ["QUIZ", "IMAGE"]),  # QA is already planned; at most two follow-ups
        (["QUIZ", "IMAGE", "CHITCHAT"], "QUIZ", ["IMAGE"]),
        (["abc", "", None, "REVIEW"], "QA", []),  # unknown steps are dropped, REVIEW is internal
        (["QUIZ"], "CHITCHAT", []),  # chitchat is always a single step
        ("QUIZ", "QA", []),  # not a list
        (None, "QA", []),
    ],
)
def test_normalize_next_steps(raw, intent, expected):
    assert normalize_next_steps(raw, intent) == expected


async def test_router_image_intent_keeps_topic_and_drops_question_count():
    llm = FakeLLM(structured=[RouteSchema(intent="vẽ ảnh", topic="Trận Bạch Đằng", num_questions=0, next_steps=[])])
    r = await route_request(llm, "vẽ hình trận Bạch Đằng", "")
    assert (r.intent, r.topic, r.num_questions, r.next_steps) == (IMAGE, "Trận Bạch Đằng", None, [])


# ---------------------------------------------------------------- order of the plan
def test_quiz_then_qa_runs_in_the_order_the_student_asked(monkeypatch):
    llm = FakeLLM(
        structured=[route("QUIZ", "Bạch Đằng", 2, next_steps=["QA"]), make_quiz(2)],
        tool_turns=[turn(calls=[call("retrieve_documents", query="Bạch Đằng")]), *QA_TURNS],
    )
    client, store, _ = build(monkeypatch, llm)
    evs = chat(client, "tạo 2 câu quiz về Bạch Đằng rồi giải thích", token=token_for())
    k = kinds(evs)
    assert k.index("quiz") < k.index("text")
    assert answer_of(evs) == "Ngô Quyền thắng năm 938."
    assert [row["role"] for row in store.rows].count("user") == 1  # the first agent saves the student's message once
    assert [row["message_type"] for row in store.rows] == ["text", "quiz", "text"]


# ---------------------------------------------------------------- Image agent
def image_system(monkeypatch, llm, **kwargs):
    return build(monkeypatch, llm, image_enabled=lambda: True, **kwargs)


def test_qa_then_image_reuses_the_documents_found_by_qa(monkeypatch):
    llm = FakeLLM(structured=[route("QA", "Bạch Đằng", 0, next_steps=["IMAGE"])], tool_turns=list(QA_TURNS))
    client, store, retrieve_calls = image_system(monkeypatch, llm)
    evs = chat(client, "giải thích trận Bạch Đằng rồi vẽ hình", token=token_for())
    k = kinds(evs)
    assert k.index("text") < k.index("image")
    assert len(retrieve_calls) == 1  # handoff: the Image agent did not search again
    assert [(r["role"], r["message_type"]) for r in store.rows] == [("user", "text"), ("assistant", "text"), ("assistant", "image")]
    assert store.rows[-1]["image"] == {"mime_type": "image/png", "data": "QUJD"}


def test_image_only_request_retrieves_its_own_documents(monkeypatch):
    llm = FakeLLM(structured=[route("IMAGE", "Bạch Đằng")])
    client, store, retrieve_calls = image_system(monkeypatch, llm)
    evs = chat(client, "vẽ hình trận Bạch Đằng", token=token_for())
    assert [e for e in evs if e["type"] == "image"] and not [e for e in evs if e["type"] in ("error", "quiz")]
    assert [q for q, _ in retrieve_calls] == ["Bạch Đằng"]
    assert [(r["role"], r["message_type"]) for r in store.rows] == [("user", "text"), ("assistant", "image")]


def test_image_request_says_so_when_image_generation_is_off(monkeypatch):
    client, store, retrieve_calls = build(monkeypatch, FakeLLM(structured=[route("IMAGE", "Bạch Đằng")]))
    evs = chat(client, "vẽ hình trận Bạch Đằng", token=token_for())
    assert answer_of(evs) == DISABLED_MESSAGE and "image" not in kinds(evs) and not retrieve_calls
    assert [r["role"] for r in store.rows] == ["user", "assistant"]


def test_image_request_without_textbook_material_explains_why(monkeypatch):
    client, _, _ = image_system(monkeypatch, FakeLLM(structured=[route("IMAGE", "xyz")]), docs=[])
    assert answer_of(chat(client, "vẽ hình xyz")) == NO_DOCS_MESSAGE


def test_explicit_image_failure_is_reported_but_auto_illustration_failure_is_silent(monkeypatch):
    llm = FakeLLM(structured=[route("IMAGE", "Bạch Đằng")], image=None)
    client, _, _ = image_system(monkeypatch, llm)
    assert answer_of(chat(client, "vẽ hình trận Bạch Đằng")) == FAILED_MESSAGE

    llm = FakeLLM(structured=[route("QA")], tool_turns=list(QA_TURNS), image=None)
    client, _, _ = image_system(monkeypatch, llm)
    evs = chat(client, "Diễn biến trận Bạch Đằng")  # battle keyword → auto illustration, which fails
    assert answer_of(evs) == "Ngô Quyền thắng năm 938." and "image" not in kinds(evs) and "error" not in kinds(evs)


def test_auto_illustration_follows_a_battle_question_only_when_enabled(monkeypatch):
    client, _, _ = image_system(monkeypatch, FakeLLM(structured=[route("QA")], tool_turns=list(QA_TURNS)))
    assert "image" in kinds(chat(client, "Diễn biến trận Bạch Đằng"))

    client, _, _ = image_system(monkeypatch, FakeLLM(structured=[route("QA")], tool_turns=list(QA_TURNS)))
    assert "image" not in kinds(chat(client, "Ai là Ngô Quyền?"))  # short answer, no battle keyword

    client, _, _ = build(monkeypatch, FakeLLM(structured=[route("QA")], tool_turns=list(QA_TURNS)))
    assert "image" not in kinds(chat(client, "Diễn biến trận Bạch Đằng"))  # image generation is off by default


def test_no_auto_illustration_when_qa_found_nothing(monkeypatch):
    llm = FakeLLM(structured=[route("QA")], tool_turns=[turn(calls=[call("retrieve_documents", query="q")]), turn("Không có.")])
    client, _, _ = image_system(monkeypatch, llm, docs=[])
    assert "image" not in kinds(chat(client, "Diễn biến trận Bạch Đằng"))


# ---------------------------------------------------------------- Reviewer agent
def reviewer_system(monkeypatch, llm, **kwargs):
    return build(monkeypatch, llm, reviewer_enabled=lambda: True, **kwargs)


def test_reviewer_ok_adds_nothing_to_the_answer_but_sees_answer_and_textbook(monkeypatch):
    llm = FakeLLM(structured=[route("QA"), review("OK")], tool_turns=list(QA_TURNS))
    client, _, _ = reviewer_system(monkeypatch, llm)
    evs = chat(client, "Ai thắng ở Bạch Đằng?")
    assert answer_of(evs) == "Ngô Quyền thắng năm 938."
    prompt = llm.structured_log[1]["prompt"]
    assert "Ngô Quyền thắng năm 938." in prompt and "Nội dung SGK đoạn" in prompt and "Ai thắng ở Bạch Đằng?" in prompt


def test_reviewer_revise_appends_a_correction_after_the_answer_and_remembers_it(monkeypatch):
    llm = FakeLLM(
        structured=[route("QA"), review("REVISE", ["Sai năm"], "Trận Bạch Đằng diễn ra năm 938 (trang 10).")],
        tool_turns=list(QA_TURNS),
    )
    client, store, _ = reviewer_system(monkeypatch, llm)
    evs = chat(client, "Ai thắng ở Bạch Đằng?", token=token_for())
    text = answer_of(evs)
    assert text.startswith("Ngô Quyền thắng năm 938.") and "Thầy đính chính" in text and "năm 938 (trang 10)" in text
    assert [r["role"] for r in store.rows] == ["user", "assistant", "assistant"]
    assert "đính chính" in store.rows[-1]["content"]


def test_reviewer_without_a_correction_text_stays_silent(monkeypatch):
    llm = FakeLLM(structured=[route("QA"), review("REVISE", ["x"], "  ")], tool_turns=list(QA_TURNS))
    client, _, _ = reviewer_system(monkeypatch, llm)
    assert answer_of(chat(client, "Ai thắng?")) == "Ngô Quyền thắng năm 938."


def test_reviewer_failure_never_breaks_the_answer(monkeypatch):
    llm = FakeLLM(structured=[route("QA"), RuntimeError("boom")], tool_turns=list(QA_TURNS))
    client, _, _ = reviewer_system(monkeypatch, llm)
    evs = chat(client, "Ai thắng?")
    assert answer_of(evs) == "Ngô Quyền thắng năm 938." and "error" not in kinds(evs)


def test_reviewer_is_skipped_when_disabled_or_nothing_was_retrieved(monkeypatch):
    llm = FakeLLM(structured=[route("QA")], tool_turns=list(QA_TURNS))
    client, _, _ = build(monkeypatch, llm)  # disabled (conftest pins ENABLE_REVIEWER=0)
    chat(client, "Ai thắng?")
    assert len(llm.structured_log) == 1

    llm = FakeLLM(structured=[route("QA")], tool_turns=[turn(calls=[call("retrieve_documents", query="q")]), turn("Không có.")])
    client, _, _ = reviewer_system(monkeypatch, llm, docs=[])
    chat(client, "Ai thắng?")
    assert len(llm.structured_log) == 1


def test_reviewer_runs_between_qa_and_the_next_planned_agent(monkeypatch):
    llm = FakeLLM(
        structured=[route("QA", "Bạch Đằng", 2, next_steps=["QUIZ"]), review("REVISE", ["x"], "Đính chính: năm 938."), make_quiz(2)],
        tool_turns=[*QA_TURNS, turn(calls=[call("retrieve_documents", query="Bạch Đằng")])],
    )
    client, _, _ = reviewer_system(monkeypatch, llm)
    evs = chat(client, "giải thích Bạch Đằng rồi tạo 2 câu quiz")
    k = kinds(evs)
    assert "Đính chính: năm 938." in answer_of(evs)
    last_text = max(i for i, kind in enumerate(k) if kind == "text")
    assert last_text < k.index("quiz")


# ---------------------------------------------------------------- AG-UI: text after an image/quiz gets a new message id
def test_translator_uses_a_new_message_id_when_text_restarts_after_an_image():
    t = NdjsonTranslator(message_id="m1")
    out = [e.model_dump(by_alias=True, exclude_none=True) for e in (
        t.feed(events.text("a")) + t.feed(events.image("image/png", "QUJD")) + t.feed(events.text("b")) + t.close()
    )]
    starts = [e["messageId"] for e in out if e["type"] == "TEXT_MESSAGE_START"]
    assert starts[0] == "m1" and len(starts) == 2 and starts[1] != "m1"
    ends = [e["messageId"] for e in out if e["type"] == "TEXT_MESSAGE_END"]
    assert ends == starts
