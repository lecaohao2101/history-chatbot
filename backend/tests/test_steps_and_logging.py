"""Step events (what the graph is really doing), their AG-UI form, and the logs of a turn."""
import json
import logging

from app.orchestrator import events
from app.orchestrator.agui import NdjsonTranslator
from app.orchestrator.steps import StepTracker
from app.utils.logging_config import setup_logging
from tests.fakes import FakeLLM, call, make_quiz, parse_events, turn
from tests.test_chat_api import build, post, route, token_for
from tests.test_parallel_plan import QA_TURNS, QUIZ_RETRIEVAL, SlowLLM, system


def steps_of(evs):
    return [(e["type"], e["name"]) for e in evs if e["type"].startswith("step_")]


def chat(client, message, **kw):
    return parse_events(post(client, message, **kw).text.splitlines())


# ---------------------------------------------------------------- StepTracker
def test_tracker_reports_agents_and_their_inner_nodes_but_hides_plumbing():
    t = StepTracker()
    start = lambda ns, name, i: t.handle(ns, {"id": i, "name": name, "input": {}, "triggers": []})
    end = lambda ns, name, i, err=None: t.handle(ns, {"id": i, "name": name, "error": err, "result": [], "interrupts": []})

    assert json.loads(start((), "qa_agent", "1"))["name"] == "qa_agent"
    assert json.loads(start(("qa_agent:9",), "qa_tools", "2"))["name"] == "qa_agent/qa_tools"  # a node inside the agent
    assert start((), "advance", "3") is None and end((), "advance", "3") is None  # plumbing is hidden
    assert start(("qa_agent:9", "deeper:1"), "x", "4") is None  # nothing deeper than the agents' own nodes
    done = json.loads(end(("qa_agent:9",), "qa_tools", "2"))
    assert done["type"] == "step_end" and done["ok"] is True and done["ms"] >= 0


def test_tracker_marks_a_failed_node_and_closes_dangling_steps():
    t = StepTracker()
    t.handle((), {"id": "a", "name": "image_agent", "input": {}, "triggers": []})
    t.handle((), {"id": "b", "name": "quiz_agent", "input": {}, "triggers": []})
    failed = json.loads(t.handle((), {"id": "a", "name": "image_agent", "error": "boom", "result": None, "interrupts": []}))
    assert failed["ok"] is False
    leftovers = [json.loads(line) for line in t.close_open()]
    assert [(e["name"], e["ok"]) for e in leftovers] == [("quiz_agent", False)]
    assert t.close_open() == []


# ---------------------------------------------------------------- real runs
def test_qa_turn_reports_the_real_nodes_in_order(monkeypatch):
    llm = FakeLLM(structured=[route("QA")], tool_turns=list(QA_TURNS))
    client, _, _ = build(monkeypatch, llm)
    steps = steps_of(chat(client, "Ai thắng ở Bạch Đằng?"))
    names = [n for kind, n in steps if kind == "step_start"]
    assert names[:2] == ["router", "qa_agent"]
    assert "qa_agent/qa_reason" in names and "qa_agent/qa_tools" in names  # the ReAct loop, as it happened
    # every step that starts also ends
    assert sorted(n for k, n in steps if k == "step_start") == sorted(n for k, n in steps if k == "step_end")


def test_parallel_stage_shows_all_branches_started_before_any_ends(monkeypatch):
    llm = SlowLLM(
        structured=[route("QA", "Bạch Đằng", 2, next_steps=["QUIZ", "IMAGE"])],
        tool_turns=[*QA_TURNS, QUIZ_RETRIEVAL],
        delays={"review": 0.3, "quiz": 0.3, "image": 0.3},
        quiz=make_quiz(2),
    )
    client, _, _ = system(monkeypatch, llm)
    steps = steps_of(chat(client, "giải thích Bạch Đằng, tạo quiz rồi vẽ hình", token=token_for()))
    top = [(k, n) for k, n in steps if "/" not in n and n in ("reviewer_agent", "quiz_agent", "image_agent")]
    kinds = [k for k, _ in top]
    assert kinds[:3] == ["step_start"] * 3  # the three agents were running at the same time
    assert set(n for _, n in top[:3]) == {"reviewer_agent", "quiz_agent", "image_agent"}


# ---------------------------------------------------------------- AG-UI form
def test_steps_become_step_started_and_finished_events():
    t = NdjsonTranslator()
    out = t.feed(events.step_start("qa_agent/qa_tools") + events.step_end("qa_agent/qa_tools", ok=True, ms=12))
    assert [(e.type.value, e.step_name) for e in out] == [
        ("STEP_STARTED", "qa_agent/qa_tools"),
        ("STEP_FINISHED", "qa_agent/qa_tools"),
    ]


# ---------------------------------------------------------------- logs
def test_a_turn_leaves_a_readable_log(monkeypatch, caplog):
    llm = FakeLLM(structured=[route("QA")], tool_turns=list(QA_TURNS))
    client, _, _ = build(monkeypatch, llm)
    with caplog.at_level(logging.INFO, logger="app"):
        chat(client, "Ai thắng ở Bạch Đằng?")
    text = caplog.text
    for expected in ("router plan=['QA']", "turn start", "step start  qa_agent", "tool retrieve_documents ok", "turn done"):
        assert expected in text, expected
    assert "Ai thắng" not in text and "Bạch Đằng" not in text  # the student's words (and queries) are not logged at INFO


def test_debug_level_adds_the_retrieval_query(monkeypatch, caplog):
    llm = FakeLLM(structured=[route("QA")], tool_turns=list(QA_TURNS))
    client, _, _ = build(monkeypatch, llm)
    with caplog.at_level(logging.DEBUG, logger="app"):
        chat(client, "Ai thắng ở Bạch Đằng?")
    assert "Bạch Đằng" in caplog.text


def test_parallel_stage_is_logged(monkeypatch, caplog):
    llm = SlowLLM(
        structured=[route("QA", "Bạch Đằng", 2, next_steps=["QUIZ", "IMAGE"])],
        tool_turns=[*QA_TURNS, QUIZ_RETRIEVAL],
    )
    client, _, _ = system(monkeypatch, llm)
    with caplog.at_level(logging.INFO, logger="app"):
        chat(client, "giải thích Bạch Đằng, tạo quiz rồi vẽ hình", token=token_for())
    assert "in PARALLEL" in caplog.text


def test_setup_logging_makes_app_info_visible_and_honours_log_level(monkeypatch):
    app_logger = logging.getLogger("app")
    before = app_logger.level
    try:
        monkeypatch.setenv("LOG_LEVEL", "debug")
        setup_logging()
        assert app_logger.level == logging.DEBUG
        monkeypatch.setenv("LOG_LEVEL", "nonsense")
        setup_logging()
        assert app_logger.level == logging.INFO
    finally:
        app_logger.setLevel(before)
