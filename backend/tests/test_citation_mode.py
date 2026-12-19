"""Page citations are off by default (QA_CITE_PAGES=0); the tests env turns them on, these tests flip them off."""
import pytest

import app.observability.evaluations as evaluations
import app.orchestrator.tools as tools
from app.utils import prompts
from app.utils.config import QA_CITE_PAGES

RAW = {
    "qa": "8. @@CITE_RULE@@",
    "docs": "(đủ giai đoạn, @@CITE_SHORT@@, gợi ý)",
    "review": "3. @@REVIEW_CITE_CHECK@@ ... @@REVIEW_CITE_HINT@@Nếu OK",
}


def test_tests_run_with_citations_on_and_slots_are_all_filled():
    assert QA_CITE_PAGES is True
    for text in (prompts.QA_AGENT_SYSTEM_PROMPT, prompts.QA_ANSWER_FROM_DOCS_PROMPT, prompts.REVIEWER_PROMPT):
        assert "@@" not in text
    assert "(Nguồn: SGK, trang X)" in prompts.QA_AGENT_SYSTEM_PROMPT


def test_prompts_forbid_page_citations_when_off():
    off = {k: prompts.apply_citation_mode(v, False) for k, v in RAW.items()}
    assert "KHÔNG TRÍCH DẪN TRANG" in off["qa"] and "trang X" not in off["qa"].split("hay")[0]
    assert "không ghi số trang" in off["docs"]
    assert "không nêu số trang" in off["review"]
    on = {k: prompts.apply_citation_mode(v, True) for k, v in RAW.items()}
    assert "Nguồn: SGK, trang X" in on["qa"] and "nêu số trang nếu có" in on["review"]


def test_tool_results_and_passages_carry_no_pages_when_off(monkeypatch):
    monkeypatch.setattr(tools, "QA_CITE_PAGES", False)
    tool = tools.make_retrieve_tool(lambda q, n: [{"content_text": "Ngô Quyền thắng", "page_ids": [97, 98]}])
    out = tool.func(query="Bạch Đằng")
    assert out["documents"][0]["pages"] == []
    block = tools.format_documents(out["documents"])
    assert "[Tư liệu]: Ngô Quyền thắng" == block and "97" not in block


def test_tool_results_carry_pages_when_on():
    tool = tools.make_retrieve_tool(lambda q, n: [{"content_text": "x", "page_ids": [97]}])
    assert tool.func(query="q")["documents"][0]["pages"] == [97]
    assert tools.format_documents([{"pages": [97], "text": "x"}]).startswith("[Trang 97]")


def test_no_citation_score_or_judge_criterion_when_off(monkeypatch):
    monkeypatch.setattr(evaluations, "QA_CITE_PAGES", False)
    prompt = evaluations._qa_judge_prompt("q", "ctx", "a")
    assert "luôn ghi 1.0" in prompt
    monkeypatch.setattr(evaluations, "QA_CITE_PAGES", True)
    assert "trích dẫn trang SGK có khớp" in evaluations._qa_judge_prompt("q", "ctx", "a")


def test_citation_score_is_not_recorded_when_off(monkeypatch):
    kwargs = dict(intent="QA", latency_ms=10.0, answer="Ngô Quyền thắng trận Bạch Đằng.", docs_count=2, tool_rounds=1)
    names = lambda: {s.name for s in evaluations.compute_deterministic_scores(**kwargs)}  # noqa: E731
    assert "qa_citation_present" in names()
    monkeypatch.setattr(evaluations, "QA_CITE_PAGES", False)
    assert "qa_citation_present" not in names()
    assert "qa_tool_adherence" in names()  # the other QA scores are unaffected
