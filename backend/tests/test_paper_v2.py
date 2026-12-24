import pytest
from app.classroom.quiz_validation import check_code, paper_types, ScopeError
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
