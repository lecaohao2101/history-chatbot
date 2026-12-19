import os

# Block all real connections before importing the app (database.connect() runs at import
# time, and load_dotenv does not override environment variables that are already set).
os.environ["MONGO_URI"] = "mongodb://127.0.0.1:1/?serverSelectionTimeoutMS=100"
os.environ["GOOGLE_API_KEY"] = "test-key-not-used"
# app.utils.config loads backend/.env without overriding existing variables, so pin every
# variable the app reads to keep tests independent of the developer's .env.
os.environ["ENABLE_IMAGE_GENERATION"] = "0"
os.environ["QA_CITE_PAGES"] = "1"  # the app default is off; tests keep the citation code paths covered
os.environ["ENABLE_REVIEWER"] = "0"  # the reviewer makes an extra structured LLM call; tests turn it on explicitly
os.environ["JWT_SECRET_KEY"] = "test-jwt-secret-only-for-pytest"
os.environ["GEMINI_THINKING_LEVEL"] = "low"
os.environ["GEMINI_MODEL_ANSWER"] = ""  # empty = config default
os.environ["CORS_ALLOW_ORIGINS"] = ""
os.environ["LANGFUSE_ENABLED"] = "0"
os.environ["LANGFUSE_PUBLIC_KEY"] = ""
os.environ["LANGFUSE_SECRET_KEY"] = ""
os.environ["LANGFUSE_LIVE_EVAL_LLM_JUDGE"] = "0"

import pytest  # noqa: E402

from tests.fakes import FakeStore  # noqa: E402


@pytest.fixture
def store():
    return FakeStore()
