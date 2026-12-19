from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, Depends, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from ag_ui.core import RunAgentInput
from ag_ui.encoder import EventEncoder
from app.observability import get_observability
from app.observability.evaluations import drain_eval_tasks
from app.orchestrator.agent import agent_system
from app.orchestrator.agui import run_agui
from app.models.auth import UserCreate, UserLogin, Token
from app.models.chat import ChatRequest, FeedbackRequest
from app.models.auth import _get_users_collection, _hash_password, _verify_password, _create_access_token, oauth2_scheme, JWT_SECRET_KEY, JWT_ALGORITHM, get_current_user_optional
from app.databases.database import get_history_from_mongo
from app.utils.config import LANGFUSE_LIVE_EVAL_ENABLED, LANGFUSE_LIVE_EVAL_LLM_JUDGE, require_strong_jwt_secret
from datetime import datetime
import jwt
import os
import re
import logging
from typing import Any, Dict, Optional
from app.utils.logging_config import setup_logging

setup_logging()
require_strong_jwt_secret()

logger = logging.getLogger(__name__)

STREAM_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "X-Content-Type-Options": "nosniff",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}

@asynccontextmanager
async def lifespan(_: FastAPI):
    yield
    await drain_eval_tasks()
    get_observability().shutdown()


app = FastAPI(title="Lịch Sử 10, 11, 12 AI Tutor API", lifespan=lifespan)

def _parse_cors_origins() -> list[str]:
    raw = os.getenv("CORS_ALLOW_ORIGINS", "").strip()
    if not raw:
        return ["*"]
    return [o.strip() for o in raw.split(",") if o.strip()]

app.add_middleware(
    CORSMiddleware,
    allow_origins=_parse_cors_origins(),
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/")
async def root():
    return {"status": "AI Tutor is online"}


@app.post("/register")
def register_user(payload: UserCreate):
    users = _get_users_collection()

    existing = users.find_one({"email": payload.email})
    if existing:
        raise HTTPException(status_code=400, detail="Email đã được đăng ký")

    hashed_pw = _hash_password(payload.password)

    user_doc: Dict[str, Any] = {
        "email": payload.email,
        "full_name": payload.full_name,
        "hashed_password": hashed_pw,
        "created_at": datetime.utcnow(),
    }

    insert_result = users.insert_one(user_doc)

    return {
        "id": str(insert_result.inserted_id),
        "email": payload.email,
        "full_name": payload.full_name,
    }


@app.post("/login", response_model=Token)
def login_user(payload: UserLogin):
    users = _get_users_collection()

    user = users.find_one({"email": payload.email})
    if not user:
        raise HTTPException(status_code=401, detail="Email or password is incorrect")

    if not _verify_password(payload.password, user.get("hashed_password", "")):
        raise HTTPException(status_code=401, detail="Email or password is incorrect")

    token_data = {"sub": str(user.get("_id")), "email": user.get("email")}
    access_token = _create_access_token(token_data)

    return Token(access_token=access_token)


@app.post("/logout")
async def logout_user(token: str = Depends(oauth2_scheme)):
    try:
        jwt.decode(token, JWT_SECRET_KEY, algorithms=[JWT_ALGORITHM])
    except jwt.PyJWTError:
        return {"message": "Logout successfully"}

    return {"message": "Logout successfully"}


@app.get("/chat/history")
def get_chat_history(
    session_id: Optional[str] = None,
    limit: int = Query(100, ge=1, le=200),
    user_id: Optional[str] = Depends(get_current_user_optional)
):
    if not user_id:
        raise HTTPException(status_code=401, detail="Cần đăng nhập để xem lịch sử")
    
    try:
        history = get_history_from_mongo(user_id, session_id, limit)
        
        formatted_history = []
        for msg in history:
            formatted_history.append({
                "session_id": msg.get("session_id"),
                "role": msg.get("role"),
                "content": msg.get("content"),
                "message_type": msg.get("message_type") or "text",
                "timestamp": msg.get("timestamp").isoformat() if msg.get("timestamp") else None
            })
        
        return {
            "user_id": user_id,
            "session_id": session_id,
            "total": len(formatted_history),
            "history": formatted_history
        }
    except Exception as e:
        logger.error(f"Error getting chat history: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Lỗi khi lấy lịch sử hội thoại")

@app.post("/chat")
async def chat(request: ChatRequest, user_id: Optional[str] = Depends(get_current_user_optional)):
    user_msg = request.message
    session_id = request.session_id

    if not user_msg or not user_msg.strip():
        raise HTTPException(status_code=400, detail="Message cannot be empty")

    if len(user_msg) > 5000:
        raise HTTPException(status_code=400, detail="Message too long (max 5000 characters)",)
    
    try:
        route = await agent_system.route(user_msg, session_id, user_id)
        generator = agent_system.stream(route, user_msg, session_id, user_id)

        return StreamingResponse(
            generator,
            media_type="application/x-ndjson; charset=utf-8",
            headers=STREAM_HEADERS,
        )

    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    except Exception:
        logger.error("Chat endpoint error", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail="Internal server error",
        )


@app.post("/agui")
async def agui(
    run_input: RunAgentInput,
    request: Request,
    user_id: Optional[str] = Depends(get_current_user_optional),
):
    """AG-UI endpoint for CopilotKit (called by CopilotRuntime, which forwards Authorization).

    ``thread_id`` is used as the conversation session id. Errors are reported in-stream
    as RUN_ERROR events.
    """
    encoder = EventEncoder(accept=request.headers.get("accept"))

    async def body():
        async for event in run_agui(agent_system, run_input, user_id):
            yield encoder.encode(event)

    return StreamingResponse(body(), media_type=encoder.get_content_type(), headers=STREAM_HEADERS)


@app.post("/feedback")
async def submit_feedback(
    payload: FeedbackRequest,
    user_id: Optional[str] = Depends(get_current_user_optional),
):
    trace_id = (payload.trace_id or "").strip()
    if not re.fullmatch(r"[0-9a-f]{32}", trace_id):  # LangFuse/OTel trace ids; nothing else can match a real trace
        raise HTTPException(status_code=400, detail="trace_id không hợp lệ")
    obs = get_observability()
    obs.record_score(
        trace_id=trace_id,
        name="user_feedback",
        value=float(payload.value),
        data_type="BOOLEAN",
        comment=(payload.comment or "").strip()[:500] or None,
        session_id=payload.session_id,
        metadata={"user_id": user_id} if user_id else None,
    )
    return {"status": "ok", "recorded": obs.enabled}


@app.get("/observability/info")
async def observability_info():
    obs = get_observability()
    return {
        "orchestrator": "langgraph",
        "langfuse_enabled": obs.enabled,
        "live_eval_enabled": LANGFUSE_LIVE_EVAL_ENABLED,
        "llm_judge_enabled": LANGFUSE_LIVE_EVAL_LLM_JUDGE,
        "graph_mermaid": agent_system.get_mermaid_diagram(xray=True),
    }
