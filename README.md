# History Chatbot: an AI tutor for high-school History (grades 10, 11, 12)

A question-answering and quiz-generation chatbot for Vietnamese high-school History, grounded in the textbooks (RAG). It uses **LangGraph** (multi-agent + ReAct), Google Gemini, MongoDB Atlas (vector search), **LangFuse** (traces, dashboards, live evaluations) and CopilotKit (AG-UI protocol).

> The tutor talks to students in Vietnamese: prompts, UI text and error messages are intentionally left in Vietnamese.

```
Frontend (React/Vite) ──► runtime/ (CopilotKit, Node, :8200) ──► backend /agui (FastAPI + Gemini, :8000)
        │                         └──► CopilotKit Intelligence (threads + analytics, optional)
        └──► backend /chat (legacy NDJSON transport) — used when CopilotKit is disabled
```

| Folder | Contents |
|---|---|
| `backend/` | FastAPI app: LangGraph multi-agent system (a `router` builds a plan → QA ReAct / Quiz / Image / Chitchat agents, plus a Reviewer agent that cross-checks answers; hybrid execution: the first agent runs sequentially, then Reviewer ∥ Quiz ∥ Image run in parallel and their output is flushed in plan order), retrieval, JWT auth, LangFuse observability and live evals. Endpoints: `/`, `/register`, `/login`, `/logout`, `/chat`, `/chat/history`, `/agui`, `/feedback`, `/observability/info` |
| `runtime/` | CopilotKit runtime: forwards requests to `/agui` and connects to CopilotKit Intelligence |
| `frontend/web_chatbot/` | React 19 + Vite 7 + Tailwind 4 web app |

## Requirements

- Python 3.11 or newer (Docker uses 3.11)
- Node.js 20 or newer (required by the runtime and Vite 7)
- A MongoDB Atlas cluster with the embedded textbook data and a `vector_index` (created automatically, see [Data pipeline](#5-data-pipeline-offline))
- A Google Gemini API key
- (Optional) CopilotKit Intelligence API key
- (Optional) Docker + Docker Compose

## 1. Environment variables

| File | Created from | Key variables |
|---|---|---|
| `backend/.env` | `backend/.env_example` | `GOOGLE_API_KEY`, `MONGO_URI`, `JWT_SECRET_KEY`, `CORS_ALLOW_ORIGINS`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_BASE_URL`, `LANGFUSE_LIVE_EVAL_ENABLED`, `LANGFUSE_LIVE_EVAL_LLM_JUDGE` |
| `runtime/.env` | `runtime/.env_example` | `JWT_SECRET_KEY` (**must match the backend**), `CPK_INTELLIGENCE_API_KEY`, `CORS_ALLOW_ORIGINS` |
| `frontend/web_chatbot/.env.development.local` | create it yourself (git-ignored) | `VITE_API_URL`, `VITE_COPILOT_RUNTIME_URL` |

```powershell
copy backend\.env_example backend\.env
copy runtime\.env_example runtime\.env
```

Contents of `frontend/web_chatbot/.env.development.local` for local development:

```
VITE_API_URL=http://localhost:8000
VITE_COPILOT_RUNTIME_URL=http://localhost:8200/api/copilotkit
```

- Leave `VITE_COPILOT_RUNTIME_URL` **empty** to make the frontend use `/chat` (legacy transport). Set it to go through CopilotKit.
- The committed `.env.development` points at remote servers; the `.local` file above overrides it for local runs.
- `CORS_ALLOW_ORIGINS` (backend and runtime) must contain the exact address the frontend is served from, e.g. `http://localhost:3000,http://localhost:3001`.
- Gemini model names live in `backend/app/utils/config.py`. In `backend/.env` you can change the answering model with `GEMINI_MODEL_ANSWER` and the thinking level with `GEMINI_THINKING_LEVEL` (default `low`, much faster than the model's own default).
- In `runtime/.env`, use `AGENT_URL=http://127.0.0.1:8000/agui` instead of `localhost`: on Windows, `localhost` tries IPv6 first, which adds about 2 seconds to every request.

> Never commit `.env` files, and never paste keys into chats or issues.

### What is CopilotKit, and do I need `CPK_INTELLIGENCE_API_KEY`?

- **CopilotKit is the relay between the web UI and the backend.** The browser talks to `runtime/` (Node), the runtime forwards to `backend /agui`, and answers come back over the AG-UI protocol. All reasoning (LangGraph + Gemini) stays in the backend.
- **CopilotKit Intelligence is a cloud service that stores the conversation (thread) list.** It is **optional**. Without a key, chat works fully; threads just live in the runtime's memory and are lost when it restarts. Note that enabling Intelligence adds about 3.5 seconds to every reply (see [Troubleshooting](#6-troubleshooting)).

To get a `CPK_INTELLIGENCE_API_KEY` (following the CopilotKit docs; run inside `runtime/`):

```powershell
cd runtime
npx copilotkit@latest login            # opens the browser to sign up / sign in to CopilotKit
npx copilotkit@latest project select   # pick or create a project; the CLI writes the key to runtime\.env
```

- Complete the organization onboarding in the browser if asked, then return to the terminal to choose a project.
- `project select` **does not print the key**; open `runtime\.env` to find the `CPK_INTELLIGENCE_API_KEY=cpk-...` line.
- Every `project select` run creates a new key for the same project; deleting a key on the dashboard stops every app that uses it.
- Keep the key on the server only (`runtime/.env`). Never put it in a `VITE_*` variable and never commit it.
- After adding the key, restart the runtime. Its log should show `[Intelligence]` instead of `[in-memory …]`.

## 2. Run locally (3 terminals)

**Terminal 1: Backend** (port 8000)

```powershell
cd backend
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
```

Check: open http://localhost:8000 and expect `{"status":"AI Tutor is online"}`.

**Terminal 2: CopilotKit runtime** (port 8200; skip if you use the legacy transport)

```powershell
cd runtime
npm install
npm run dev        # needs runtime/.env; restarts automatically when server.mjs changes
```

Check: http://localhost:8200/health returns `ok`. The last log line shows the mode: `[Intelligence]` or `[in-memory …]`.

**Terminal 3: Frontend** (port 3001, set in `vite.config.js`)

```powershell
cd frontend\web_chatbot
npm install
npm run dev
```

> After editing any `.env` file, **restart** the matching process (uvicorn's `--reload` does not watch `.env`).

## 3. Run with Docker

```powershell
docker compose up --build
```

| Service | Port |
|---|---|
| backend | 8001 (host) → 8000 (container) |
| runtime | 8200 |
| frontend (nginx) | 3001 (host) → 80 (container) |

- `VITE_*` variables are **baked in at build time**: locally use `VITE_API_URL=http://localhost:8001`. For other environments, change the `VITE_API_URL` and `VITE_COPILOT_RUNTIME_URL` build args of the `frontend` service in `docker-compose.yml` and rebuild.
- Inside Docker the runtime reaches the backend through `AGENT_URL=http://backend:8000/agui` (already set in the compose file).
- `runtime/.env` is optional in compose. Without it the runtime runs without Intelligence and treats every request as anonymous.

## 4. Tests and lint

```powershell
# Backend (needs no network, MongoDB or API key: it uses a fake LLM)
cd backend
pip install -r requirements.txt pytest
python -m pytest
python -m pytest tests/test_agui.py -k session     # one file or one group of tests

# Frontend
cd frontend\web_chatbot
npm test                                         # vitest
npx vitest run src/utils/aguiStream.test.js      # one file
npm run lint
npm run build
```

> On Windows, run vitest from PowerShell or the VS Code terminal. Running it through Git Bash with `/d/...` paths can report "failed to find the current suite" even though the code is fine.

## 5. Data pipeline (offline)

Run from `backend/`; requires `backend/.env` and a reachable MongoDB.

```powershell
python -m app.extract_data.extract_pdf        # textbook PDFs (app/resources, not committed) → JSON via Gemini vision
python -m app.chunk_embedding.processor       # merge lessons → chunk → embed → store in MongoDB
python -m app.databases.setup_indexes         # create regular indexes + the Atlas Vector Search index (automatic)
python -m app.chunk_embedding.reembed         # re-embed the merged data with the current model + ensure the vector index
python -m app.chunk_embedding.fix_chunk_pages  # (dry run) fix page numbers of stored chunks without re-embedding; add --apply to write
```

- Embedding: `gemini-embedding-001`, 768 dimensions (`MODEL_EMBEDDING` and `EMBEDDING_DIM` in `config.py`). If you change either value, run `reembed` again.
- The Atlas Vector Search index `vector_index` (cosine on `embedding_vector`, filtered by `embedding_model`) is created or updated automatically by `setup_indexes` / `reembed`.

## 6. Troubleshooting

| Symptom | Cause / fix |
|---|---|
| Messages hang forever and the Network tab shows requests to a remote IP | `.env.development.local` is missing, so the frontend uses the remote URL. Create the file as described in section 1 and restart Vite |
| CORS errors in the console | Add the frontend origin (e.g. `http://localhost:3001`) to `CORS_ALLOW_ORIGINS` of the backend **and** the runtime, then restart both |
| The bot replies "❌ Hệ thống đang gặp lỗi…" ("the system hit an error") | Check the backend log. Most often the Gemini model was retired (404 `NOT_FOUND`) → change `GEMINI_MODEL_ANSWER` or the model name in `config.py` |
| Log shows `Vector search failed …` or `Dense search returned 0 results` | The vector index is missing, or the data was embedded with a model other than `MODEL_EMBEDDING` → run `python -m app.chunk_embedding.reembed` |
| Runtime reports `Failed to initialize thread` / `VALIDATION_ERROR` | Intelligence only accepts UUID thread ids; the frontend converts session ids to UUIDs, so make sure the frontend runs the latest code |
| Logged in, but the runtime still treats you as anonymous (`anon:`) | `JWT_SECRET_KEY` in `runtime/.env` differs from `backend/.env` |
| Very slow replies (long wait before the first word) | Check `GEMINI_THINKING_LEVEL=low`, and that the runtime's `AGENT_URL` uses `127.0.0.1` instead of `localhost`. CopilotKit Intelligence adds about 3.5 s per reply (it goes through the cloud); leave `CPK_INTELLIGENCE_API_KEY` empty for maximum speed |
| After updating the code, a logged-in user suddenly becomes Guest/anonymous | Previously, when run locally, the backend signed tokens with a default secret (ignoring `.env`); that bug is fixed, so old tokens are no longer valid. Log in again |
| `EADDRINUSE :8200` when starting the runtime | An old runtime process is still running: find its PID with `Get-NetTCPConnection -LocalPort 8200` and stop it |
