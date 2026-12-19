"""Structural validation of a multiple-choice quiz (``validate_quiz``).

Pure Python, no LLM calls. Takes raw data (dicts/lists parsed from the model's
JSON), so malformed data yields a list of errors instead of raising an
exception.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from pydantic import BaseModel

LABELS = ("A", "B", "C", "D")
MIN_EXPLANATION_CHARS = 15


# ---- Schemas sent to Gemini (response_schema). No default/Optional, because
# the Gemini API does not support those keywords reliably. ----
class QuizQuestionSchema(BaseModel):
    question: str
    options: List[str]
    correct: str
    explanation: str


class QuizSchema(BaseModel):
    questions: List[QuizQuestionSchema]


# ---- Validation result ----
@dataclass
class QuizError:
    code: str
    message: str
    index: Optional[int] = None  # question index (0-based); None = quiz-level error

    def to_dict(self) -> Dict[str, Any]:
        return {"index": self.index, "code": self.code, "message": self.message}


@dataclass
class ValidationResult:
    ok: bool
    expected_count: int
    received_count: int
    errors: List[QuizError] = field(default_factory=list)
    # Questions that passed validation, normalized:
    # {"question", "options": [4 strings], "correct": "A".."D", "explanation"}
    valid_questions: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "expected_count": self.expected_count,
            "received_count": self.received_count,
            "valid_count": len(self.valid_questions),
            "errors": [e.to_dict() for e in self.errors],
            "valid_questions": self.valid_questions,
        }


_LABEL_PREFIX = re.compile(r"^\s*\(?([A-Da-d])\s*[\.\):]\s+")
_CORRECT_LETTER = re.compile(r"^\s*(?:đáp\s*án\s*)?\(?([A-Da-d])\)?\s*[\.\):]?\s*$", re.IGNORECASE)


def _norm_space(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def question_key(text: str) -> str:
    """Normalized key used to detect duplicate questions."""
    return re.sub(r"[^\w]+", " ", (text or "").lower()).strip()


def _strip_label(option: str, position: int) -> str:
    """Strip an "A."/"B)" prefix if it matches the option's position."""
    m = _LABEL_PREFIX.match(option)
    if m and m.group(1).upper() == LABELS[position]:
        return option[m.end():]
    return option


def _extract_options(raw_options: Any) -> tuple[Optional[List[str]], Optional[QuizError]]:
    """Return (4 options in A-D order, errors). Accepts a list or an A-D dict."""
    if isinstance(raw_options, dict):
        keys = {str(k).strip().upper(): v for k, v in raw_options.items()}
        missing = [lb for lb in LABELS if lb not in keys]
        if missing or len(keys) != 4:
            return None, QuizError(
                "options_count",
                f"Cần đúng 4 lựa chọn A, B, C, D (thiếu/thừa: {missing or sorted(set(keys) - set(LABELS))}).",
            )
        values: List[Any] = [keys[lb] for lb in LABELS]
    elif isinstance(raw_options, list):
        if len(raw_options) != 4:
            return None, QuizError(
                "options_count",
                f"Có {len(raw_options)} lựa chọn, cần đúng 4 (A, B, C, D).",
            )
        values = raw_options
    else:
        return None, QuizError("options_count", "Thiếu danh sách 4 lựa chọn A, B, C, D.")

    cleaned: List[str] = []
    for i, v in enumerate(values):
        if not isinstance(v, str):
            return None, QuizError("empty_option", f"Lựa chọn {LABELS[i]} không phải là văn bản.")
        text = _norm_space(_strip_label(_norm_space(v), i))
        cleaned.append(text)

    for i, text in enumerate(cleaned):
        if not text:
            return None, QuizError("empty_option", f"Lựa chọn {LABELS[i]} đang trống.")

    lowered = [t.lower() for t in cleaned]
    if len(set(lowered)) != 4:
        return None, QuizError("duplicate_options", "Các lựa chọn không được trùng nhau.")
    return cleaned, None


def _extract_correct(raw_correct: Any, options: List[str]) -> tuple[Optional[str], Optional[QuizError]]:
    if raw_correct is None or (isinstance(raw_correct, str) and not raw_correct.strip()):
        return None, QuizError("missing_correct", "Chưa đánh dấu đáp án đúng.")
    if isinstance(raw_correct, (list, tuple, set)):
        return None, QuizError(
            "multiple_correct" if len(raw_correct) != 1 else "invalid_correct",
            "Phải có đúng MỘT đáp án đúng (một chữ cái A, B, C hoặc D).",
        )
    if not isinstance(raw_correct, str):
        return None, QuizError("invalid_correct", "Đáp án đúng phải là một chữ cái A, B, C hoặc D.")

    m = _CORRECT_LETTER.match(raw_correct)
    if m:
        return m.group(1).upper(), None

    # Allow the model to repeat the answer option's text verbatim (as the legacy format did).
    target = _norm_space(raw_correct).lower()
    matches = [LABELS[i] for i, o in enumerate(options) if o.lower() == target]
    if len(matches) == 1:
        return matches[0], None

    # Multiple letters, e.g. "A, C" or "A và B" (Vietnamese for "A and B").
    letters = re.findall(r"\b([A-Da-d])\b", raw_correct)
    if len(set(x.upper() for x in letters)) > 1:
        return None, QuizError("multiple_correct", "Phải có đúng MỘT đáp án đúng, không phải nhiều đáp án.")
    return None, QuizError(
        "invalid_correct", f"Đáp án đúng '{raw_correct.strip()[:40]}' không phải là A, B, C hoặc D."
    )


def validate_quiz(raw: Any, expected_count: int) -> ValidationResult:
    """Validate a quiz.

    Rules (per question): has text; exactly 4 non-empty, distinct options A-D;
    exactly one answer pointing to an option; a sufficiently long explanation; not
    a duplicate of another question. Whole quiz: exactly ``expected_count`` questions.
    ``ok`` is True only when there are no errors.
    """
    if isinstance(raw, dict):
        questions = raw.get("questions")
    else:
        questions = raw

    if not isinstance(questions, list):
        return ValidationResult(
            ok=False,
            expected_count=expected_count,
            received_count=0,
            errors=[QuizError("invalid_structure", "Dữ liệu phải có danh sách 'questions'.")],
        )

    errors: List[QuizError] = []
    valid: List[Dict[str, Any]] = []
    seen: set[str] = set()

    for idx, item in enumerate(questions):
        if not isinstance(item, dict):
            errors.append(QuizError("invalid_structure", "Câu hỏi phải là một đối tượng.", idx))
            continue

        q_errors: List[QuizError] = []

        q_text = item.get("question")
        q_text = _norm_space(q_text) if isinstance(q_text, str) else ""
        if not q_text:
            q_errors.append(QuizError("missing_question", "Thiếu nội dung câu hỏi.", idx))

        options, opt_err = _extract_options(item.get("options"))
        if opt_err:
            opt_err.index = idx
            q_errors.append(opt_err)

        correct: Optional[str] = None
        if options is not None:
            correct, corr_err = _extract_correct(item.get("correct"), options)
            if corr_err:
                corr_err.index = idx
                q_errors.append(corr_err)
        else:
            # Still report a missing answer if there is none at all.
            if item.get("correct") in (None, ""):
                q_errors.append(QuizError("missing_correct", "Chưa đánh dấu đáp án đúng.", idx))

        explanation = item.get("explanation")
        explanation = _norm_space(explanation) if isinstance(explanation, str) else ""
        if not explanation:
            q_errors.append(QuizError("missing_explanation", "Thiếu phần giải thích đáp án.", idx))
        elif len(explanation) < MIN_EXPLANATION_CHARS:
            q_errors.append(
                QuizError(
                    "short_explanation",
                    f"Giải thích quá ngắn (tối thiểu {MIN_EXPLANATION_CHARS} ký tự).",
                    idx,
                )
            )

        key = question_key(q_text)
        if q_text and key in seen:
            q_errors.append(QuizError("duplicate_question", "Câu hỏi bị trùng với câu trước.", idx))

        if q_errors:
            errors.extend(q_errors)
            continue

        seen.add(key)
        valid.append(
            {
                "question": q_text,
                "options": options,
                "correct": correct,
                "explanation": explanation,
            }
        )

    if len(questions) != expected_count:
        errors.append(
            QuizError(
                "wrong_count",
                f"Cần đúng {expected_count} câu hỏi nhưng nhận được {len(questions)}.",
            )
        )

    return ValidationResult(
        ok=not errors,
        expected_count=expected_count,
        received_count=len(questions),
        errors=errors,
        valid_questions=valid,
    )


def to_frontend_payload(valid_questions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Convert to the format ``QuizModal`` uses: {q, options, answer, note}."""
    payload = []
    for q in valid_questions:
        payload.append(
            {
                "q": q["question"],
                "options": list(q["options"]),
                "answer": LABELS.index(q["correct"]),
                "note": q["explanation"],
            }
        )
    return payload


def format_errors_for_prompt(errors: List[QuizError], limit: int = 8) -> str:
    """Condense errors into short lines for the regeneration prompt."""
    lines = []
    for e in errors[:limit]:
        where = f"Câu {e.index + 1}: " if e.index is not None else ""
        lines.append(f"- {where}{e.message}")
    if len(errors) > limit:
        lines.append(f"- … và {len(errors) - limit} lỗi khác.")
    return "\n".join(lines)
