"""解析完整消息中的教材引用。只删除正文里的无效编号，保留 Markdown 源码。"""

import re
from collections.abc import Iterator, Sequence
from itertools import accumulate

from markdown_it import MarkdownIt
from markdown_it.rules_inline import StateInline

from app.rag.retriever import Hit

_MD = MarkdownIt("commonmark").disable("inline")
_NUMBER = re.compile(r"\[([0-9]+)\]")
# 裸写的 Python 下标可能连续出现。正文的 [2][1] 仍然是两次引用。
_SUBSCRIPTS = re.compile(r"(?<=[a-zA-Z0-9_])(?:\[[^\[\]\r\n]*\])+")


def _markers(text: str) -> Iterator[tuple[int, int, str]]:
    """先定位正文块，再用 Markdown 的行内规则跳过链接、转义和代码。"""
    env = {}
    blocks = _MD.parse(text, env)
    # 行号来自 Markdown 解析器，字符偏移按原文计算，避免重排换行和缩进。
    lines = re.findall(r"[^\r\n]*(?:\r\n?|\n|$)", text)
    offsets = list(accumulate(map(len, lines), initial=0))
    for block in blocks:
        if block.type != "inline" or not block.map:
            continue
        start, end = (offsets[i] for i in block.map)
        source = text[start:end]
        if "[" not in source:
            continue
        state = StateInline(source, _MD, env, [])
        while state.pos < state.posMax:
            pos = state.pos
            _MD.inline.skipToken(state)
            # 一个完整链接或代码跨度会被一次跳过。普通左括号只前进一位。
            if source[pos] != "[" or state.pos != pos + 1:
                continue
            index = _SUBSCRIPTS.match(source, pos)
            if index:
                state.pos = index.end()
                continue
            marker = _NUMBER.match(source, pos)
            if marker:
                state.pos = marker.end()
                yield start + pos, start + marker.end(), marker[1]


def parse_citations(text: str, hits: Sequence[Hit]) -> tuple[str, list[dict]]:
    """序号以本次检索顺序为准，重复标记保留，映射按首次出现顺序去重。"""
    refs = {}
    pieces = []
    cursor = 0
    for start, end, digits in _markers(text):
        digits = digits.lstrip("0") or "0"
        number = int(digits) if len(digits) <= len(str(len(hits))) else 0
        if not 1 <= number <= len(hits):
            pieces.append(text[cursor:start])
            cursor = end
            continue
        hit = hits[number - 1]
        refs[number] = {
            "number": number,
            "chunk_id": hit.chunk_id,
            "heading_path": hit.heading_path,
        }
    pieces.append(text[cursor:])
    return "".join(pieces), list(refs.values())
