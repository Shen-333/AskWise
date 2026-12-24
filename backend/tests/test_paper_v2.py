import pytest

from app.classroom.quiz_validation import ScopeError, check_code, paper_types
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


from app.classroom.grading import grade_answers
from app.classroom.quiz_validation import public_questions
from app.classroom.schemas import QuizQuestion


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
