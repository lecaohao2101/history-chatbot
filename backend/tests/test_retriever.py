"""Retriever fallbacks: an embedding failure must still reach the keyword search."""
import re

from app.orchestrator import retriever


class FakeCursor(list):
    def limit(self, n):
        return FakeCursor(self[:n])


class FakeCollection:
    def __init__(self, docs):
        self.docs = docs

    def find(self, query):
        regex = query.get("content_text", {}).get("$regex")
        if regex is None:
            return FakeCursor([])
        pattern = re.compile(regex, re.IGNORECASE)
        return FakeCursor([dict(d) for d in self.docs if pattern.search(d["content_text"])])


class BrokenEmbedder:
    def embed_query(self, query):
        raise RuntimeError("404 NOT_FOUND: models/text-embedding-004 is not found")


def test_embedding_failure_falls_back_to_keyword_search(monkeypatch):
    monkeypatch.setattr(retriever, "_get_embedder", lambda: BrokenEmbedder())
    collection = FakeCollection(
        [
            {"content_text": "Năm 938, Ngô Quyền đánh tan quân Nam Hán trên sông Bạch Đằng."},
            {"content_text": "Nhà Lý dời đô về Thăng Long năm 1010."},
        ]
    )

    results = retriever._search_dense_only("Ngô Quyền là ai", top_k=5, candidates=50, collection=collection)

    assert [r["content_text"] for r in results] == [
        "Năm 938, Ngô Quyền đánh tan quân Nam Hán trên sông Bạch Đằng."
    ]


def test_vector_results_are_kept_and_phrase_matches_ranked_first(monkeypatch):
    class Embedder:
        def embed_query(self, query):
            return [0.1] * 768

    vector_hits = [
        {"content_text": "Năm 938, quân Nam Hán bị đánh tan trên sông.", "score": 0.9},
        {"content_text": "Ngô Quyền xưng vương, đóng đô ở Cổ Loa.", "score": 0.85},
    ]
    monkeypatch.setattr(retriever, "_get_embedder", lambda: Embedder())
    monkeypatch.setattr(retriever, "aggregate_vector_search_with_optional_filter", lambda **kw: list(vector_hits))

    results = retriever._search_dense_only("ngo quyen xung vuong", top_k=5, candidates=50, collection=FakeCollection([]))
    assert len(results) == 2  # unaccented query: nothing is thrown away

    results = retriever._search_dense_only("Ngô Quyền xưng vương", top_k=5, candidates=50, collection=FakeCollection([]))
    assert results[0]["content_text"].startswith("Ngô Quyền xưng vương")

