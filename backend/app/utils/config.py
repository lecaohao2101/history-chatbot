import os
from dotenv import load_dotenv
from google.genai import types

# Path Configuration
def get_project_root() -> str:
    current_file_dir = os.path.dirname(os.path.abspath(__file__))
    app_dir = os.path.dirname(current_file_dir) 
    project_root = os.path.dirname(app_dir) 
    return project_root


# Project root directory (calculated once)
PROJECT_ROOT = get_project_root()

# Environment file path
ENV_FILE = os.path.join(PROJECT_ROOT, ".env")
# Load it here, before any os.getenv below (JWT_SECRET_KEY, GEMINI_*): other modules call
# load_dotenv only after importing this file. Existing environment variables still win.
load_dotenv(ENV_FILE)

# Directory containing raw textbook PDFs (moved from 'data' -> 'resources')
DATA_DIR = os.path.join(PROJECT_ROOT, "app", "resources")

# Extract data directory (where history_ultimate_db.json is stored)
EXTRACT_DATA_DIR = os.path.join(PROJECT_ROOT, "app", "extract_data")

# Output JSON file path extract data
OUTPUT_JSON_DATA = os.path.join(EXTRACT_DATA_DIR, "history_ultimate_db.json")

# Output JSON file path chunk embedding
OUTPUT_JSON_CHUNK_EMBEDDING_GEMINI = os.path.join(EXTRACT_DATA_DIR, "merge_content_gemini.json")

# model name
MODEL_EXTRACT = "gemini-2.5-flash" 
MODEL_GEN_IMAGE = "gemini-2.5-flash-image"
# text-embedding-004 was retired by Google. gemini-embedding-001 is truncated to 768 dims so it
# matches the Atlas `vector_index` (cosine similarity, so the vectors need no normalization).
# Changing either value requires re-embedding: python -m app.chunk_embedding.reembed
MODEL_EMBEDDING = "gemini-embedding-001"
EMBEDDING_DIM = 768
# gemini-2.0-flash was retired by Google (404 NOT_FOUND); override with GEMINI_MODEL_ANSWER if needed.
MODEL_ANSWER = os.getenv("GEMINI_MODEL_ANSWER") or "gemini-3.8-flash"
# Intent router: a lite model is as accurate on the router benchmark (16/16) and ~3x faster
# (median 0.69s vs 2.01s), which shortens the wait before every answer.
MODEL_ROUTER = os.getenv("GEMINI_MODEL_ROUTER") or "gemini-3.5-flash-lite"
# First agent turn (writes the retrieve_documents query only): ~0.5s instead of ~1.5-2.3s.
# The answer itself is still written by MODEL_ANSWER.
MODEL_TOOL_CALL = os.getenv("GEMINI_MODEL_TOOL_CALL") or "gemini-3.5-flash-lite"
MODEL_EVAL = os.getenv("GEMINI_MODEL_EVAL") or "gemini-3.5-flash-lite"
PREFERRED_MODEL = MODEL_ANSWER 

# Maximum number of pages to process per PDF file
MAX_PAGES_PER_PDF = -1

# Delay between API calls to respect rate limits
RATE_LIMIT_DELAY = 2  # seconds

# Delay when retrying after rate limit error
RATE_LIMIT_RETRY_DELAY = 10  # seconds

# Zoom matrix for PDF page rendering
PDF_ZOOM_MATRIX = 2.5

# Batch save configuration (save every N pages to reduce I/O)
SAVE_BATCH_SIZE = 10  # Save to file every N pages

# Thinking level for MODEL_ANSWER (Gemini 3.x: "low" | "high"). The model default thinks long:
# measured ~9s to the first token vs ~1.5s with "low". Set GEMINI_THINKING_LEVEL= (empty) for
# models that do not support thinking_level (e.g. gemini-2.5-*, which use thinking_budget).
GEMINI_THINKING_LEVEL = os.getenv("GEMINI_THINKING_LEVEL", "low").strip()
THINKING_CONFIG = types.ThinkingConfig(thinking_level=GEMINI_THINKING_LEVEL) if GEMINI_THINKING_LEVEL else None

# Generation configuration for streaming (plain text response)
TEXT_GENERATION_CONFIG_STREAM = types.GenerateContentConfig(
    temperature=0.5,
    thinking_config=THINKING_CONFIG,
    automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True)
)

TEXT_GENERATION_CONFIG = types.GenerateContentConfig(
    temperature=0.5,
    response_mime_type="application/json",
    thinking_config=THINKING_CONFIG,
    automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True)
)

GENERATION_CONFIG = {
    "temperature": 0.5,
    "response_mime_type": "application/json",
    "automatic_function_calling": types.AutomaticFunctionCallingConfig(disable=True)
}

# Generation config for extract
EXTRACT_GENERATION_CONFIG = {
    "temperature": 0.1,  
    "response_mime_type": "application/json",
    "max_output_tokens": 8192,  
    "automatic_function_calling": types.AutomaticFunctionCallingConfig(disable=True)
}

# Vector search defaults
VECTOR_TOP_K = 5
VECTOR_NUM_CANDIDATES = 50
VECTOR_SCORE_THRESHOLD: float | None = None
USE_EMBEDDING_MODEL_FILTER = True 

# MongoDB Configuration
MONGO_DB_NAME = "history_tutor_db"
MONGO_COLLECTION_NAME = "knowledge_base"
MONGO_HISTORY_COLLECTION = "chat_history"
MONGO_VECTOR_COLLECTION_GEMINI = "knowledge_vectors_gemini"
MONGO_USER_COLLECTION = "users"
MONGO_CHAT_HISTORY_COLLECTION = "chat_history"

MONGO_ATLAS_VECTOR_INDEX_NAME = "vector_index"
MONGO_ATLAS_VECTOR_PATH = "embedding_vector"

# Chunking configuration
CHUNK_SIZE = 1024
CHUNK_OVERLAP = 200
EMBED_BATCH_SIZE = 96
MONGO_BULK_WRITE_BATCH_SIZE = 500

# Embedding mode configuration
USE_SPARSE_EMBEDDING = True  # Enable sparse vectors (lexical matching, BM25-like)
USE_COLBERT_EMBEDDING = False  # Disable ColBERT (RAM intensive, slower)

# Hybrid search weights
HYBRID_SEARCH_DENSE_WEIGHT = 0.7  # Weight for dense vector search (0-1)
HYBRID_SEARCH_SPARSE_WEIGHT = 0.3  # Weight for sparse/lexical search (0-1)

LIMIT_WORD_COUNT_GENERATE_IMAGE = 70

# Agent configuration
GEMINI_TIMEOUT_SECONDS = float(os.getenv("GEMINI_TIMEOUT_SECONDS", "60") or 60)  # per HTTP request; a stalled call used to hang a turn forever
QA_MAX_TOOL_ROUNDS = 3          # max tool rounds for the RAG QA agent
# Textbook page citations ('(Nguồn: SGK, trang X)') are OFF for now: stored page numbers were only lesson-level until
# `fix_chunk_pages --apply` is run. Set QA_CITE_PAGES=1 to cite pages again.
QA_CITE_PAGES = os.getenv("QA_CITE_PAGES", "0").strip() in {"1", "true", "True", "yes"}
TOOL_TIMEOUT_SECONDS = 30       # timeout per tool run
RETRIEVE_DEFAULT_LIMIT = 8      # default number of chunks per retrieval
RETRIEVE_MAX_LIMIT = 15
RETRIEVE_DOC_MAX_CHARS = 1500   # truncate each chunk returned to the model

# Quiz agent
QUIZ_MAX_ATTEMPTS = 3           # at most 3 quiz generation attempts
QUIZ_DEFAULT_QUESTIONS = 5
QUIZ_MIN_QUESTIONS = 1
QUIZ_MAX_QUESTIONS = 10
QUIZ_CONTEXT_MAX_CHARS = 12000  # cap on source material in the quiz generation prompt

JWT_SECRET_KEY: str = os.getenv("JWT_SECRET_KEY", "CHANGE_ME_PLEASE")
INSECURE_JWT_SECRETS = {"", "CHANGE_ME_PLEASE"}
MIN_JWT_SECRET_LENGTH = 16


def require_strong_jwt_secret(secret: str | None = None) -> None:
    """Refuse to start with a forgeable token key. An empty value is easy to hit: `.env_example` ships `JWT_SECRET_KEY=`,
    which sets the variable to "" so the placeholder default never applies, and PyJWT happily signs with an empty key."""
    value = JWT_SECRET_KEY if secret is None else secret
    if value.strip() in INSECURE_JWT_SECRETS or len(value) < MIN_JWT_SECRET_LENGTH:
        raise RuntimeError(
            "JWT_SECRET_KEY is empty, the placeholder, or shorter than %d characters: anyone could forge login tokens. "
            "Set a long random value in backend/.env (e.g. `python -c \"import secrets; print(secrets.token_urlsafe(48))\"`)."
            % MIN_JWT_SECRET_LENGTH
        )
JWT_ALGORITHM: str = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24 * 7  # 7 days

# Observability (LangFuse) & Live Evaluations
LANGFUSE_ENABLED: bool = os.getenv("LANGFUSE_ENABLED", "1").strip() not in {"0", "false", "False", "no"}
LANGFUSE_PUBLIC_KEY: str = os.getenv("LANGFUSE_PUBLIC_KEY", "").strip()
LANGFUSE_SECRET_KEY: str = os.getenv("LANGFUSE_SECRET_KEY", "").strip()
LANGFUSE_BASE_URL: str = (os.getenv("LANGFUSE_BASE_URL") or os.getenv("LANGFUSE_HOST") or "https://cloud.langfuse.com").strip()
LANGFUSE_ENVIRONMENT: str = os.getenv("LANGFUSE_ENVIRONMENT", "production").strip()
LANGFUSE_RELEASE: str = os.getenv("LANGFUSE_RELEASE", "").strip()
LANGFUSE_SAMPLE_RATE: float = float(os.getenv("LANGFUSE_SAMPLE_RATE", "1.0") or 1.0)
LANGFUSE_LIVE_EVAL_ENABLED: bool = os.getenv("LANGFUSE_LIVE_EVAL_ENABLED", "1").strip() not in {"0", "false", "False", "no"}
LANGFUSE_LIVE_EVAL_LLM_JUDGE: bool = os.getenv("LANGFUSE_LIVE_EVAL_LLM_JUDGE", "0").strip() in {"1", "true", "True", "yes"}

# Reviewer agent: after a QA answer, cross-checks it against the retrieved textbook passages (1 extra flash-lite call).
# On by default; set ENABLE_REVIEWER=0 to turn it off. Read at call time by reviewer_enabled().
REVIEWER_MAX_CONTEXT_CHARS = 6000
