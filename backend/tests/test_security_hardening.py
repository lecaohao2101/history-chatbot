import logging

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.utils.config import require_strong_jwt_secret


@pytest.mark.parametrize("weak", ["", "   ", "CHANGE_ME_PLEASE", "short", "a" * 15])
def test_weak_jwt_secret_is_refused(weak):
    with pytest.raises(RuntimeError, match="JWT_SECRET_KEY"):
        require_strong_jwt_secret(weak)


def test_strong_jwt_secret_is_accepted_and_the_test_env_one_is_strong():
    require_strong_jwt_secret("x" * 16)
    require_strong_jwt_secret()  # the value the app actually loaded (pinned by conftest)


def test_session_id_must_not_contain_control_characters_or_be_huge():
    client = TestClient(main.app)
    for bad in ("s\nINFO forged log line", "s" * 129, "a\x00b"):
        assert client.post("/chat", json={"message": "chào", "session_id": bad}).status_code == 422
    assert client.post("/chat", json={"message": "   ", "session_id": "session_1797654490638_s2vhildwr"}).status_code == 400


def test_fallback_search_does_not_log_the_query_terms_at_info(caplog, monkeypatch):
    from app.orchestrator import retriever

    class Cursor(list):
        def limit(self, *_):
            return self

    class Col:  # no documents anywhere: the search walks through every fallback and logs as it goes
        def find(self, *_a, **_k):
            return Cursor()

    def boom():
        raise RuntimeError("embedding down")  # forces the text/regex fallback path

    monkeypatch.setattr(retriever, "_get_embedder", boom)
    with caplog.at_level(logging.INFO, logger="app.orchestrator.retriever"):
        assert retriever._search_dense_only("Quang Trung đại phá quân Thanh", 3, 50, Col()) == []
    assert "phrase-regex fallback" in caplog.text  # the fallback really ran and logged
    assert "Quang Trung" not in caplog.text and "quang trung" not in caplog.text

    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger="app.orchestrator.retriever"):
        retriever._search_dense_only("Quang Trung đại phá quân Thanh", 3, 50, Col())
    assert "quang trung" in caplog.text.lower()  # still available when debugging


# ------------------------------------------------------------------ robustness fixes found in the full review
def test_failed_first_mongo_connect_is_retried_not_poisoned(monkeypatch):
    from app.databases import database

    monkeypatch.setattr(database, "_client", None)
    monkeypatch.setattr(database, "_db", None)
    monkeypatch.setattr(database, "_collection", None)
    state = {"up": False}

    class Client:
        def __init__(self, *_a, **_k):
            self.admin = self
            self.db = {}

        def command(self, _name):
            if not state["up"]:
                raise RuntimeError("unreachable")

        def __getitem__(self, name):  # client[db] and db[collection]
            return self

    monkeypatch.setattr(database, "MongoClient", Client)
    monkeypatch.setenv("MONGO_URI", "mongodb://example.invalid")
    with pytest.raises(RuntimeError):
        database.connect()
    assert database._client is None  # nothing half-initialised is kept
    state["up"] = True
    assert database.connect() is not None and database._db is not None  # the next call really connects


def test_gemini_client_has_a_request_timeout():
    from app.services.key_manager_gemini import GeminiKeyManager
    from app.utils.config import GEMINI_TIMEOUT_SECONDS

    manager = GeminiKeyManager(api_key="k")
    assert manager.client._api_client._http_options.timeout == int(GEMINI_TIMEOUT_SECONDS * 1000) > 0


async def test_history_write_failure_does_not_turn_the_answer_into_an_error():
    from app.orchestrator.memory import ConversationMemory, MemoryItem

    def broken_save(*_a, **_k):
        raise RuntimeError("mongo down")

    memory = ConversationMemory(history_fn=lambda *_a, **_k: [], save_fn=broken_save)
    await memory.remember("s", "user-1", [MemoryItem("assistant", "đã trả lời xong")])  # must not raise


def test_blank_session_id_means_the_default_session():
    from app.models.chat import ChatRequest

    assert ChatRequest(message="x", session_id=None).session_id == "default_user"
    assert ChatRequest(message="x", session_id="  ").session_id == "default_user"
    assert ChatRequest(message="x").session_id == "default_user"
    assert ChatRequest(message="x", session_id="abc-1").session_id == "abc-1"


def test_history_limit_is_bounded_and_login_is_required():
    client = TestClient(main.app)
    assert client.get("/chat/history?limit=1000000").status_code == 422
    assert client.get("/chat/history?limit=0").status_code == 422
    assert client.get("/chat/history?limit=50").status_code == 401  # anonymous


def test_tool_errors_reach_the_client_as_a_fixed_marker():
    from app.orchestrator.agent_loop import public_tool_result

    leaked = "Tool 'retrieve_documents' gặp lỗi: ServerSelectionTimeoutError shard-00-00.abc.mongodb.net:27017"
    out = public_tool_result("retrieve_documents", {"error": leaked, "count": 0})
    assert out == {"error": "tool_failed", "count": 0}
