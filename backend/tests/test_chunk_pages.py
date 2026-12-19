"""Chunks must carry the textbook pages they really come from, not every page of the lesson."""
from app.chunk_embedding.chunking import chunk_spans, chunk_text, pages_for_span
from app.chunk_embedding.preprocessing import _build_merged_text, build_page_spans
from app.utils.config import CHUNK_OVERLAP, CHUNK_SIZE


def page(page_id, *texts):
    return {"page_id": page_id, "data": {"content_segments": [{"text": t} for t in texts]}}


def lesson():
    # three pages of different lengths, text of page N made of the letter "abc"[N-1] so chunks are easy to attribute
    return [page(10, "a" * 1500), page(11, "b" * 1500, "bb " * 100), page(13, "c" * 1500)]


def test_chunk_spans_keep_chunk_text_behaviour():
    text = " ".join(["từ"] * 3000)
    assert [c for c, _, _ in chunk_spans(text)] == chunk_text(text)
    spans = chunk_spans(text)
    normalized = " ".join(text.split())
    assert all(normalized[s:e] == c for c, s, e in spans)
    assert spans[1][1] == spans[0][2] - CHUNK_OVERLAP  # overlap between neighbours
    assert chunk_text("") == [""] and chunk_spans("short") == [("short", 0, 5)]


def test_page_spans_cover_the_whole_normalized_text_in_order():
    records = lesson()
    merged, _, _ = _build_merged_text(records)
    spans = build_page_spans(records)
    assert [s[0] for s in spans] == [10, 11, 13]
    assert spans[0][1] == 0 and spans[-1][2] == len(" ".join(merged.split()))
    assert all(a[2] < b[1] or a[2] + 1 == b[1] for a, b in zip(spans, spans[1:]))  # only the joining space between


def test_each_chunk_gets_only_its_own_pages():
    records = lesson()
    merged, _, _ = _build_merged_text(records)
    spans = build_page_spans(records)
    per_chunk = [(c, pages_for_span(spans, s, e)) for c, s, e in chunk_spans(merged)]
    assert per_chunk[0][1] == [10]                       # starts and ends inside page 10
    assert per_chunk[-1][1] == [13]                      # last chunk is only page 13
    assert any(pages == [10, 11] for _, pages in per_chunk)   # a chunk straddling the page break lists both
    assert all(len(pages) <= 3 for _, pages in per_chunk)     # never the whole lesson by default
    for chunk, pages in per_chunk:                       # letters in the chunk agree with the pages reported
        letters = {"a": 10, "b": 11, "c": 13}
        assert {letters[ch] for ch in set(chunk) & set(letters)} <= set(pages)


def test_blocks_of_the_same_page_form_one_span_and_empty_blocks_are_skipped():
    records = [page(5, "alpha", "   ", "beta"), page(6, "gamma")]
    assert len(" ".join(_build_merged_text(records)[0].split())) == len("alpha beta gamma")
    spans = build_page_spans(records)
    assert spans == [[5, 0, len("alpha beta")], [6, len("alpha beta") + 1, len("alpha beta gamma")]]


def test_chunk_size_assumption():
    assert CHUNK_SIZE > CHUNK_OVERLAP > 0
