import copy

import pytest

from app.orchestrator.quiz_validation import (
    QuizError,
    format_errors_for_prompt,
    question_key,
    to_frontend_payload,
    validate_quiz,
)


def q(i=0, **over):
    base = {
        "question": f"Câu hỏi số {i} về lịch sử?",
        "options": ["Đáp án một", "Đáp án hai", "Đáp án ba", "Đáp án bốn"],
        "correct": "B",
        "explanation": "Đây là phần giải thích đầy đủ cho đáp án.",
    }
    base.update(over)
    return base


def codes(result):
    return [(e.index, e.code) for e in result.errors]


def test_valid_quiz_passes():
    r = validate_quiz({"questions": [q(0), q(1, correct="D")]}, 2)
    assert r.ok and r.errors == []
    assert len(r.valid_questions) == 2
    assert r.valid_questions[1]["correct"] == "D"
    assert r.received_count == 2


def test_accepts_bare_list():
    assert validate_quiz([q(0)], 1).ok


def test_options_as_dict_abcd():
    item = q(0, options={"A": "Một", "B": "Hai", "C": "Ba", "D": "Bốn"})
    r = validate_quiz([item], 1)
    assert r.ok
    assert r.valid_questions[0]["options"] == ["Một", "Hai", "Ba", "Bốn"]


def test_options_dict_missing_key():
    item = q(0, options={"A": "Một", "B": "Hai", "C": "Ba", "E": "Năm"})
    assert codes(validate_quiz([item], 1)) == [(0, "options_count")]


def test_label_prefix_is_stripped_when_matching_position():
    item = q(0, options=["A. Một", "B) Hai", "C: Ba", "D. Bốn"])
    r = validate_quiz([item], 1)
    assert r.ok
    assert r.valid_questions[0]["options"] == ["Một", "Hai", "Ba", "Bốn"]


def test_label_prefix_not_stripped_when_not_matching_position():
    # "B." in position A is part of the text, not a label
    item = q(0, options=["B. Một", "Hai", "Ba", "Bốn"])
    assert validate_quiz([item], 1).valid_questions[0]["options"][0] == "B. Một"


@pytest.mark.parametrize("n", [0, 1, 2, 3, 5])
def test_wrong_number_of_options(n):
    item = q(0, options=[f"Lựa chọn {i}" for i in range(n)])
    assert codes(validate_quiz([item], 1)) == [(0, "options_count")]


def test_empty_option():
    item = q(0, options=["Một", "  ", "Ba", "Bốn"])
    assert codes(validate_quiz([item], 1)) == [(0, "empty_option")]


def test_option_not_string():
    item = q(0, options=["Một", 2, "Ba", "Bốn"])
    assert codes(validate_quiz([item], 1)) == [(0, "empty_option")]


def test_duplicate_options_case_insensitive():
    item = q(0, options=["Một", "một ", "Ba", "Bốn"])
    assert codes(validate_quiz([item], 1)) == [(0, "duplicate_options")]


@pytest.mark.parametrize("value", [None, "", "   "])
def test_missing_correct(value):
    assert codes(validate_quiz([q(0, correct=value)], 1)) == [(0, "missing_correct")]


@pytest.mark.parametrize("value", [["A", "C"], ("A", "B"), "A, C", "A và B"])
def test_multiple_correct(value):
    assert codes(validate_quiz([q(0, correct=value)], 1)) == [(0, "multiple_correct")]


@pytest.mark.parametrize("value", ["E", "Z", "không biết", 3, {"x": 1}])
def test_invalid_correct(value):
    assert codes(validate_quiz([q(0, correct=value)], 1)) == [(0, "invalid_correct")]


@pytest.mark.parametrize("value,expected", [("a", "A"), ("C.", "C"), ("(D)", "D"), ("Đáp án B", "B"), (" b ", "B")])
def test_correct_letter_variants_normalized(value, expected):
    r = validate_quiz([q(0, correct=value)], 1)
    assert r.ok and r.valid_questions[0]["correct"] == expected


def test_correct_given_as_option_text():
    r = validate_quiz([q(0, correct="đáp án ba")], 1)
    assert r.ok and r.valid_questions[0]["correct"] == "C"


@pytest.mark.parametrize("value", [None, "", "   "])
def test_missing_explanation(value):
    assert codes(validate_quiz([q(0, explanation=value)], 1)) == [(0, "missing_explanation")]


def test_short_explanation():
    assert codes(validate_quiz([q(0, explanation="Vì đúng.")], 1)) == [(0, "short_explanation")]


def test_missing_question_text():
    assert codes(validate_quiz([q(0, question="  ")], 1)) == [(0, "missing_question")]


def test_wrong_count_fewer():
    r = validate_quiz([q(0), q(1)], 5)
    assert not r.ok
    assert codes(r) == [(None, "wrong_count")]
    assert len(r.valid_questions) == 2  # valid questions are still kept


def test_wrong_count_more():
    r = validate_quiz([q(0), q(1), q(2)], 2)
    assert not r.ok and codes(r) == [(None, "wrong_count")]
    assert len(r.valid_questions) == 3


def test_duplicate_question_detected_and_dropped():
    r = validate_quiz([q(0), q(1, question="CÂU HỎI SỐ 0 về lịch sử!!")], 2)
    assert (1, "duplicate_question") in codes(r)
    assert len(r.valid_questions) == 1


def test_only_bad_questions_are_dropped():
    good, bad = q(0), q(1, correct=None, explanation="")
    r = validate_quiz([good, bad, q(2)], 3)
    assert not r.ok
    assert [e.code for e in r.errors if e.index == 1] == ["missing_correct", "missing_explanation"]
    assert [v["question"] for v in r.valid_questions] == [good["question"], q(2)["question"]]


@pytest.mark.parametrize("raw", [None, "chuỗi", 5, {"x": 1}, {"questions": "không phải list"}])
def test_invalid_structure(raw):
    r = validate_quiz(raw, 3)
    assert not r.ok and codes(r) == [(None, "invalid_structure")]
    assert r.valid_questions == []


def test_non_dict_item():
    r = validate_quiz(["chuỗi", q(1)], 2)
    assert (0, "invalid_structure") in codes(r)
    assert len(r.valid_questions) == 1


def test_empty_list_expected_zero_is_ok():
    assert validate_quiz([], 0).ok


def test_does_not_mutate_input():
    data = {"questions": [q(0, options=["A. Một", "B. Hai", "C. Ba", "D. Bốn"])]}
    snapshot = copy.deepcopy(data)
    validate_quiz(data, 1)
    assert data == snapshot


def test_to_dict_is_json_serializable():
    import json

    r = validate_quiz([q(0), q(1, correct=None)], 2)
    d = r.to_dict()
    json.dumps(d)
    assert d["valid_count"] == 1 and d["ok"] is False


def test_to_frontend_payload_maps_answer_index():
    r = validate_quiz([q(0, correct="C"), q(1, correct="A")], 2)
    payload = to_frontend_payload(r.valid_questions)
    assert payload[0] == {
        "q": q(0)["question"],
        "options": q(0)["options"],
        "answer": 2,
        "note": q(0)["explanation"],
    }
    assert payload[1]["answer"] == 0


def test_question_key_normalizes_punctuation_and_case():
    assert question_key("Ngô Quyền, là ai?") == question_key("ngô quyền là AI")


def test_format_errors_for_prompt_limits_lines():
    errors = [QuizError("x", f"lỗi {i}", i) for i in range(12)]
    text = format_errors_for_prompt(errors, limit=3)
    assert text.count("\n") == 3
    assert "Câu 1: lỗi 0" in text and "9 lỗi khác" in text
