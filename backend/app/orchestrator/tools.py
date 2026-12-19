"""Tools the agents can call: ``retrieve_documents`` and ``validate_quiz``."""
from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List

from app.orchestrator.llm_types import ToolSpec
from app.orchestrator.quiz_validation import validate_quiz
from app.utils.config import (
    QA_CITE_PAGES,
    RETRIEVE_DEFAULT_LIMIT,
    RETRIEVE_DOC_MAX_CHARS,
    RETRIEVE_MAX_LIMIT,
)

logger = logging.getLogger(__name__)

RETRIEVE_TOOL_NAME = "retrieve_documents"
VALIDATE_QUIZ_TOOL_NAME = "validate_quiz"


def _pages_of(doc: Dict[str, Any]) -> List[Any]:
    if not QA_CITE_PAGES:  # pages are not shown to the model, so it cannot cite them
        return []
    pages = doc.get("page_ids")
    if isinstance(pages, list) and pages:
        return pages
    page = doc.get("page_id")
    return [page] if page is not None else []


def _default_search(query: str, limit: int) -> List[Dict[str, Any]]:
    # Lazy import so tests that supply their own search_fn need no Mongo/Gemini.
    from app.orchestrator.retriever import search_knowledge

    return search_knowledge(query, limit=limit, use_hybrid=True)


def make_retrieve_tool(search_fn: Callable[[str, int], List[Dict[str, Any]]] | None = None) -> ToolSpec:
    """Build the ``retrieve_documents`` tool wrapping the existing retriever."""
    search = search_fn or _default_search

    def retrieve_documents(query: str = "", limit: int = RETRIEVE_DEFAULT_LIMIT) -> Dict[str, Any]:
        query = (query or "").strip()
        if not query:
            return {"error": "Thiếu tham số 'query'.", "count": 0, "documents": []}
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            limit = RETRIEVE_DEFAULT_LIMIT
        limit = max(1, min(limit, RETRIEVE_MAX_LIMIT))

        results = search(query, limit) or []
        documents = []
        for doc in results:
            text = str(doc.get("content_text") or "").strip()
            if not text:
                continue
            documents.append(
                {
                    "pages": _pages_of(doc),
                    "chapter": doc.get("chapter"),
                    "topic": doc.get("topic"),
                    "text": text[:RETRIEVE_DOC_MAX_CHARS],
                }
            )
        modes = {d.get("retrieval_mode") for d in results if d.get("retrieval_mode")}
        mode = modes.pop() if len(modes) == 1 else ("none" if not modes else "mixed")
        if mode not in ("vector", "none"):
            logger.warning("retrieve_documents answered by %s, not by vector search", mode)
        response: Dict[str, Any] = {"query": query, "count": len(documents), "documents": documents, "retrieval": mode}
        if not documents:
            response["message"] = "Không tìm thấy tư liệu phù hợp trong sách giáo khoa."
        return response

    return ToolSpec(
        name=RETRIEVE_TOOL_NAME,
        description=(
            "Tra cứu sách giáo khoa Lịch sử Việt Nam theo ngữ nghĩa. Trả về các đoạn tài liệu "
            "(kèm số trang). Truyền một truy vấn đầy đủ, độc lập, bằng tiếng Việt chuẩn "
            "(đã sửa lỗi gõ/viết tắt, thay đại từ bằng tên sự kiện/nhân vật cụ thể)."
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": (
                        "Truy vấn tìm kiếm độc lập, viết tiếng Việt CÓ DẤU, ví dụ: "
                        "'Diễn biến trận Bạch Đằng năm 938 do Ngô Quyền chỉ huy'."
                    ),
                },
                "limit": {
                    "type": "integer",
                    "description": f"Số đoạn tối đa (1-{RETRIEVE_MAX_LIMIT}), mặc định {RETRIEVE_DEFAULT_LIMIT}.",
                },
            },
            "required": ["query"],
        },
        func=retrieve_documents,
    )


def make_validate_quiz_tool() -> ToolSpec:
    """Build the ``validate_quiz`` tool wrapping ``quiz_validation.validate_quiz``."""

    def validate_quiz_tool(questions: Any = None, expected_count: int = 0) -> Dict[str, Any]:
        try:
            expected = int(expected_count)
        except (TypeError, ValueError):
            expected = 0
        return validate_quiz(questions, expected).to_dict()

    return ToolSpec(
        name=VALIDATE_QUIZ_TOOL_NAME,
        description=(
            "Kiểm tra cấu trúc bộ câu hỏi trắc nghiệm: đủ số câu, mỗi câu đúng 4 lựa chọn A-D, "
            "đúng một đáp án, có giải thích, không trùng câu. Trả về danh sách lỗi theo từng câu."
        ),
        parameters={
            "type": "object",
            "properties": {
                "questions": {
                    "type": "array",
                    "description": "Danh sách câu hỏi: {question, options[4], correct, explanation}.",
                    "items": {"type": "object"},
                },
                "expected_count": {"type": "integer", "description": "Số câu yêu cầu."},
            },
            "required": ["questions", "expected_count"],
        },
        func=validate_quiz_tool,
    )


def collect_documents(records: List[Any]) -> List[Dict[str, Any]]:
    """Collect the (deduplicated) document chunks from the results of retrieve_documents calls."""
    seen: set[str] = set()
    docs: List[Dict[str, Any]] = []
    for rec in records:
        if getattr(rec, "name", None) != RETRIEVE_TOOL_NAME:
            continue
        for doc in (rec.result or {}).get("documents", []) or []:
            key = (str(doc.get("pages")) + "|" + str(doc.get("text", ""))[:120])
            if key in seen:
                continue
            seen.add(key)
            docs.append(doc)
    return docs


def format_documents(docs: List[Dict[str, Any]], max_chars: int | None = None) -> str:
    """Format document chunks as text for the prompt."""
    parts: List[str] = []
    total = 0
    for doc in docs:
        pages = doc.get("pages") or []
        label = ", ".join(str(p) for p in pages) if pages else "?"
        block = f"[Trang {label}]: {doc.get('text', '')}" if QA_CITE_PAGES else f"[Tư liệu]: {doc.get('text', '')}"
        if max_chars is not None and total + len(block) > max_chars and parts:
            break
        parts.append(block)
        total += len(block)
    return "\n---\n".join(parts)
