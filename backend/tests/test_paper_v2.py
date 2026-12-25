import pytest

from app.classroom.grading import grade_answers
from app.classroom.quiz_validation import ScopeError, check_code, paper_types, public_questions
from app.classroom.schemas import QuizQuestion
from app.llm.client import OutputError


@pytest.mark.parametrize(
    "n,size,judgments", [(1, 3, 1), (2, 4, 1), (3, 5, 2), (4, 5, 2), (5, 5, 2)]
)
def test_distribution(n, size, judgments):
    types = paper_types(n)
    assert len(types) == size and types.count("true_false") == judgments


def test_empty():
    with pytest.raises(ScopeError):
        paper_types(0)


@pytest.mark.parametrize(
    "code",
    [
        "第二次打印什么？\nitems=[]\nprint(items)",
        "示例\n```python\nprint(items)\n```",
        "示例\n```python\nprint(\n```",
    ],
)
def test_bad_examples(code):
    with pytest.raises(OutputError):
        check_code(code)
    check_code("第二次打印什么？\nitems=[]\nprint(items)\nprint(items)")


def blank():
    q = QuizQuestion(
        type="fill_blank",
        stem='学号 "___"',
        answer="002",
        options=[],
        explanation="保留零",
        kp_id="kp3",
        source_ref=1,
    )
    return dict(q.model_dump(), id="q")


@pytest.mark.parametrize(
    "value,score",
    [
        ("002", 1),
        (" 002 ", 1),
        ("2", 0),
        ('"002"', 0),
        (" ", 0),
        ("00 2", 0),
        ("print(1)", 0),
    ],
)
def test_blank(value, score):
    q = blank()
    assert grade_answers([q], {"q": value})["score"] == score
    assert "answer" not in public_questions([q])[0]
    assert paper_types(2).count("fill_blank") == 1
    assert "fill_blank" not in paper_types(2, blank=False)


def test_invalid():
    for value in ["x" * 65, "x\ny"]:
        with pytest.raises(ValueError):
            grade_answers([blank()], {"q": value})
    for stem in ("缺失", "___和___", "____"):
        with pytest.raises(ValueError):
            QuizQuestion.model_validate(dict(blank(), stem=stem))


@pytest.mark.parametrize(
    "text",
    [
        "items.insert(1)",
        "items.app('橙')",
        "items=[]; if items: print(items[0])",
        "输出什么？\n```python\nitems=[]\n```",
    ],
)
def test_trial_regressions(text):
    with pytest.raises(OutputError):
        check_code(text)
    check_code('items.insert(1, "桃")')


@pytest.mark.parametrize("n", range(1, 6))
def test_shared_quiz(n):
    from collections import Counter
    from app.classroom.mock_scenario import teaching_quiz

    taught = frozenset(f"kp{i}" for i in range(1, n + 1))
    questions = teaching_quiz(taught)
    assert {q["kp_id"] for q in questions} == taught
    assert Counter(q["type"] for q in questions) == Counter(paper_types(n))
    assert all(
        "answer" not in q and "explanation" not in q
        for q in public_questions(questions)
    )
    assert grade_answers(questions, {q["id"]: q["answer"] for q in questions})[
        "score"
    ] == len(questions)
    assert grade_answers(questions, {})["score"] == 0
    with pytest.raises(ValueError):
        teaching_quiz(frozenset({"kp2"}))


@pytest.mark.parametrize("parts", [
    {"before": "___", "after": "测试"},
    {"before": "空_", "after": "值"},
    {"before": "", "after": " "},
    {"before": 1, "after": "]"},
    {"before": "题目", "after": "", "answer": "私有"},
])
def test_invalid_blank_parts(parts):
    with pytest.raises(ValueError):
        QuizQuestion.model_validate(dict(blank(), stem=parts))


def test_split_blank_preserves_leading_zero_and_string_contract():
    q = QuizQuestion.model_validate(dict(blank(), stem={"before": '学号 "', "after": '"'}))
    assert q.model_dump()["stem"] == '学号 "___"'
    assert q.answer == "002"
    with pytest.raises(ValueError):
        QuizQuestion.model_validate(dict(blank(), type="single_choice",
                                         stem={"before": "问题", "after": ""}))
