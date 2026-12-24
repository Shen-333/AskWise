import pytest

from app.classroom.citations import parse_citations
from app.rag.retriever import Hit

HITS = [Hit(name, "kp1", "列表", "原文", 0.2) for name in ("a", "b")]


def test_order_duplicates_and_bounds():
    text, refs = parse_citations("结论。[2][1][2][0][3]", HITS)
    assert text == "结论。[2][1][2]"
    assert [r["chunk_id"] for r in refs] == ["b", "a"]


def test_protected_content():
    text = "items[1] 和 `items[99]` [1](url)\n```python\nprint(items[0])\n```"
    assert parse_citations(text, HITS) == (text, [])


def test_plain_text():
    assert parse_citations("普通正文", []) == ("普通正文", [])


@pytest.mark.parametrize(
    "protected",
    [
        "matrix[0][1] 与 items[1][99]",
        "~~~py\n[1]\n~~~~",
        "```python\r\n[9]\r\n```\r\n",
        "    [1]",
        "[示例 [1]](https://example.org)",
        "![图 [9]](image.png)",
        "[参考][1]\n\n[1]: https://example.org",
        r"\[9] 和 ``代码 `[1]` 示例``",
        "> ~~~\n> [1]\n> ~~~",
    ],
)
def test_markdown_regions_do_not_count(protected):
    assert parse_citations(protected, HITS) == (protected, [])


def test_preserve_crlf_and_original_numbering():
    text = "例子。[2]\r\n\r\n```py\r\n[8]\r\n```\r\n\r\n说明。[3][2]"
    cleaned, refs = parse_citations(text, HITS)
    assert cleaned == text.replace("[3]", "")
    assert refs == [{"number": 2, "chunk_id": "b", "heading_path": "列表"}]


def test_empty_context_no_invented_source():
    assert parse_citations("见 [1] 及 items[1]。", []) == ("见  及 items[1]。", [])


def test_stream_split_and_repeat():
    parts = ["取第二项。", "[", "1", "]", "解释。[1]"]
    text, refs = parse_citations("".join(parts), HITS)
    assert text == "取第二项。[1]解释。[1]"
    assert len(refs) == 1 and refs[0]["chunk_id"] == "a"


def test_unfinished_fence_and_no_false_source():
    text = "说明\n\n~~~python\n[1]"
    assert parse_citations(text, HITS) == (text, [])


def test_link_followed_by_citation():
    text = "[原文](url)[1]"
    assert parse_citations(text, HITS) == (
        text,
        [{"number": 1, "chunk_id": "a", "heading_path": "列表"}],
    )
