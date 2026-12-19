"""Hybrid execution: the first agent runs alone, the independent follow-ups (Reviewer, Quiz, Image) run in parallel.

Concurrency is proven structurally (how many LLM calls were in flight at once), not with wall-clock thresholds.
"""
import asyncio
import threading
import time

import pytest

from app.orchestrator import events
from app.orchestrator.agent import group_steps
from app.orchestrator.parallel import OrderedEmitter, scoped
from app.orchestrator.reviewer_agent import ReviewSchema
from app.orchestrator.router import IMAGE, QA, QUIZ, REVIEW
from app.orchestrator.quiz_validation import QuizSchema
from tests.fakes import FakeLLM, call, make_quiz, parse_events, turn
from tests.test_chat_api import build, post, route, token_for

QA_TURNS = [turn(calls=[call("retrieve_documents", query="Bạch Đằng")]), turn("Ngô Quyền ", "thắng năm 938.")]
QUIZ_RETRIEVAL = turn(calls=[call("retrieve_documents", query="Bạch Đằng")])
CORRECTION = "Trận Bạch Đằng diễn ra năm 938, không phải năm 939."


class SlowLLM(FakeLLM):
    """FakeLLM whose Reviewer / Quiz / Image calls take configurable time and are counted while in flight."""

    def __init__(self, *, delays=None, review=None, quiz=None, **kwargs):
        super().__init__(**kwargs)
        self.delays = delays or {}
        self.review = review if review is not None else ReviewSchema(verdict="OK", issues=[], correction="")
        self.quiz = quiz if quiz is not None else make_quiz(2)
        self._lock = threading.Lock()
        self._active = 0
        self.max_active = 0

    def _work(self, kind):
        with self._lock:
            self._active += 1
            self.max_active = max(self.max_active, self._active)
        try:
            time.sleep(self.delays.get(kind, 0.05))
        finally:
            with self._lock:
                self._active -= 1

    def generate_structured(self, prompt, schema, **kwargs):
        if schema is ReviewSchema:
            self._work("review")
            if isinstance(self.review, Exception):
                raise self.review
            return self.review
        if schema is QuizSchema:
            self._work("quiz")
            return self.quiz
        return super().generate_structured(prompt, schema, **kwargs)

    def generate_image(self, prompt):
        self._work("image")
        return self.image


def chat(client, message, **kwargs):
    return parse_events(post(client, message, **kwargs).text.splitlines())


def system(monkeypatch, llm, **kwargs):
    return build(monkeypatch, llm, image_enabled=lambda: True, reviewer_enabled=lambda: True, **kwargs)


def full_plan_llm(**kwargs):
    return SlowLLM(
        structured=[route("QA", "Bạch Đằng", 2, next_steps=["QUIZ", "IMAGE"])],
        tool_turns=[*QA_TURNS, QUIZ_RETRIEVAL],
        **kwargs,
    )


def content(evs):
    """What the student sees besides progress lines, in order: answer / correction / quiz / image."""
    out = []
    for e in evs:
        if e["type"] == "text":
            kind = "correction" if "đính chính" in e["content"] else "answer"
            if not (kind == "answer" and out and out[-1] == "answer"):  # the answer streams in several chunks
                out.append(kind)
        elif e["type"] in ("quiz", "image"):
            out.append(e["type"])
    return out


# ---------------------------------------------------------------- stages of a plan
@pytest.mark.parametrize(
    "plan, step, expected",
    [
        ([QA, REVIEW, QUIZ, IMAGE], 0, [QA]),  # the producer runs alone
        ([QA, REVIEW, QUIZ, IMAGE], 1, [REVIEW, QUIZ, IMAGE]),  # then the independent follow-ups together
        ([QA, IMAGE], 1, [IMAGE]),
        ([QUIZ, IMAGE], 0, [QUIZ]),  # quiz first: Image waits so it can reuse the quiz's documents
        ([QUIZ, IMAGE], 1, [IMAGE]),
        ([QUIZ, QA, REVIEW, IMAGE], 1, [QA]),  # QA is never parallel
        ([QUIZ, QA, REVIEW, IMAGE], 2, [REVIEW, IMAGE]),
        ([QA, QUIZ], 2, []),  # finished
    ],
)
def test_group_steps(plan, step, expected):
    assert group_steps(plan, step) == expected


# ---------------------------------------------------------------- the graph
def test_post_qa_agents_run_concurrently(monkeypatch):
    llm = full_plan_llm(delays={"review": 0.3, "quiz": 0.3, "image": 0.3})
    client, _, _ = system(monkeypatch, llm)
    evs = chat(client, "giải thích Bạch Đằng, tạo quiz rồi vẽ hình", token=token_for())
    assert {"text", "quiz", "image"} <= {e["type"] for e in evs}
    assert llm.max_active >= 2  # Reviewer, Quiz and Image were in flight together


def slow_reviewer_llm(**kwargs):
    return full_plan_llm(
        delays={"review": 0.4, "quiz": 0.0, "image": 0.0},
        review=ReviewSchema(verdict="REVISE", issues=["năm"], correction=CORRECTION),
        **kwargs,
    )


def test_output_keeps_plan_order_when_the_first_branch_is_the_slowest(monkeypatch):
    client, store, _ = system(monkeypatch, slow_reviewer_llm())
    evs = chat(client, "giải thích Bạch Đằng, tạo quiz rồi vẽ hình", token=token_for())
    # Quiz and Image finished long before the Reviewer, yet they appear after its correction
    assert content(evs) == ["answer", "correction", "quiz", "image"]
    # the saved history has the same order as the screen
    assert [(r["role"], r["message_type"]) for r in store.rows] == [
        ("user", "text"),
        ("assistant", "text"),  # the answer
        ("assistant", "text"),  # the correction
        ("assistant", "quiz"),
        ("assistant", "image"),
    ]
    assert "đính chính" in store.rows[2]["content"] and CORRECTION in store.rows[2]["content"]


def test_progress_lines_are_not_held_back_by_a_slow_branch(monkeypatch):
    client, _, _ = system(monkeypatch, slow_reviewer_llm())
    evs = chat(client, "giải thích Bạch Đằng, tạo quiz rồi vẽ hình", token=token_for())
    correction_at = next(i for i, e in enumerate(evs) if e["type"] == "text" and "đính chính" in e["content"])
    before = " ".join(e["message"] for e in evs[:correction_at] if e["type"] == "status")
    assert "tạo" in before and "vẽ hình" in before  # quiz and image were visibly working while the review ran


def test_a_failing_branch_does_not_stop_the_others(monkeypatch):
    llm = full_plan_llm(review=RuntimeError("reviewer down"), image=None)
    client, store, _ = system(monkeypatch, llm)
    evs = chat(client, "giải thích Bạch Đằng, tạo quiz rồi vẽ hình", token=token_for())
    # the Reviewer failed (invisible) and the explicitly planned image failed (reported); the quiz still arrived
    assert content(evs) == ["answer", "quiz", "answer"]
    assert not [e for e in evs if e["type"] == "error"]
    assert [r["message_type"] for r in store.rows] == ["text", "text", "quiz", "text"]


def test_quiz_then_image_stays_sequential_and_shares_documents(monkeypatch):
    llm = SlowLLM(
        structured=[route("QUIZ", "Bạch Đằng", 2, next_steps=["IMAGE"])],
        tool_turns=[QUIZ_RETRIEVAL],
    )
    client, store, retrieve_calls = system(monkeypatch, llm)
    evs = chat(client, "tạo quiz Bạch Đằng rồi vẽ hình", token=token_for())
    assert content(evs) == ["quiz", "image"]
    assert len(retrieve_calls) == 1  # Image reused the quiz's documents: it was not run in parallel with it
    assert llm.max_active == 1


async def test_parallel_stage_records_its_time_saving_as_a_score(monkeypatch):
    from app.orchestrator.agent import AgentSystem
    from tests.fakes import FakeStore, collect, fake_retrieve_tool

    recorded = []

    from app.observability import get_observability

    monkeypatch.setattr(get_observability(), "record_score", lambda **kw: recorded.append(kw))
    llm = full_plan_llm(delays={"review": 0.2, "quiz": 0.2, "image": 0.2})
    sys_ = AgentSystem(
        lambda: llm,
        memory=FakeStore().memory(),
        retrieve_tool=fake_retrieve_tool()[0],
        image_enabled=lambda: True,
        reviewer_enabled=lambda: True,
    )
    r = await sys_.route("giải thích Bạch Đằng, tạo quiz rồi vẽ hình", "s", "u")
    await collect(sys_.stream(r, "giải thích Bạch Đằng, tạo quiz rồi vẽ hình", "s", "u"))
    saved = [kw for kw in recorded if kw["name"] == "parallel_speedup_ms"]
    assert len(saved) == 1
    assert saved[0]["metadata"]["branches"] == ["reviewer_agent", "quiz_agent", "image_agent"]
    assert saved[0]["value"] > 100  # three 0.2 s branches overlapped: well over 100 ms saved


# ---------------------------------------------------------------- OrderedEmitter on its own
def run(coro):
    return asyncio.run(coro)


def test_emitter_forwards_progress_at_once_and_releases_content_in_plan_order():
    async def driver():
        sent = []
        emitter = OrderedEmitter(["a", "b", "c"])
        for name in "abc":
            emitter.join(name, sent.append)
        emitter.write("c", events.text("c1"))
        emitter.write("b", events.text("b1"))
        emitter.write("c", events.status("c working"))
        assert sent == [events.status("c working")]  # content waits for its turn, progress does not
        emitter.write("a", events.text("a1"))  # the first unfinished branch writes straight through
        assert sent[-1] == events.text("a1")

        tasks = [asyncio.create_task(emitter.finish(n)) for n in ("c", "b")]
        await asyncio.sleep(0.01)
        assert events.text("b1") not in sent and not any(t.done() for t in tasks)  # still waiting for "a"
        await emitter.finish("a")
        await asyncio.gather(*tasks)
        return sent

    assert run(driver()) == [events.status("c working"), events.text("a1"), events.text("b1"), events.text("c1")]


def test_emitter_runs_memory_writes_in_plan_order():
    async def driver():
        done = []
        emitter = OrderedEmitter(["a", "b"])
        for name in "ab":
            emitter.join(name, lambda chunk: None)

        def factory(label):
            async def f():
                done.append(label)

            return f

        emitter.defer("b", factory("b"))
        emitter.defer("a", factory("a"))
        await asyncio.gather(emitter.finish("b"), emitter.finish("a"))
        return done

    assert run(driver()) == ["a", "b"]


def test_scoped_node_is_a_plain_call_alone_and_strips_handover_keys_inside_a_group(monkeypatch):
    import app.orchestrator.parallel as parallel

    monkeypatch.setattr(parallel, "get_stream_writer", lambda: (lambda chunk: None))

    @scoped("x", finish=True, strip=("docs",))
    async def node(state):
        return {"docs": [1], "review_verdict": "OK"}

    async def driver():
        alone = await node({})
        grouped = await node({"emitter": OrderedEmitter(["x"])})
        return alone, grouped

    alone, grouped = run(driver())
    assert alone == {"docs": [1], "review_verdict": "OK"}  # not in a group: untouched
    assert grouped == {"review_verdict": "OK"}  # in a group: the hand-over key is left to the producer
