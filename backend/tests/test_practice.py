import pytest

from app.classroom.practice import split_lecture


@pytest.mark.parametrize("marker", ["思考：", "思考题：", "**思考题**：", "### 想一想\n", "💡 **随堂思考：** "])
def test_split(marker):
    assert split_lecture("正文\n\n" + marker + "怎样改名？") == ("正文", "怎样改名？")


def test_code_is_preserved():
    lesson = "```python\n思考题：文本\n```"
    assert split_lecture(lesson)[0] == lesson
