"""按教材二级标题分节。围栏代码块视作不可拆分的段落。"""

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Chunk:
    seq: int
    heading: str
    content: str


def split_materials(text: str, headings: list[str], limit: int = 400) -> list[Chunk]:
    sections = []
    paragraph = []
    fence = ""

    def flush():
        if paragraph:
            sections[-1][1].append("\n".join(paragraph))
            paragraph.clear()

    for line in text.splitlines():
        if fence:
            paragraph.append(line)
            if re.fullmatch(re.escape(fence[0]) + "{%d,}" % len(fence), line.strip()):
                fence = ""
                flush()
        elif line.startswith("## "):
            flush()
            sections.append((line[3:].strip(), []))
        elif not sections:
            if line.strip() and not line.startswith("# "):
                raise ValueError("materials.md 首节前有未归属的正文")
        elif match := re.match(r"^ {0,3}(`{3,}|~{3,})", line):
            flush()
            fence = match[1]
            paragraph.append(line)
        elif not line.strip():
            flush()
        else:
            paragraph.append(line)
    if fence:
        raise ValueError(f"materials.md {sections[-1][0]} 代码围栏未闭合")
    flush()
    actual = [name for name, _ in sections]
    if actual != headings or len(set(actual)) != len(actual):
        raise ValueError(f"materials.md 标题或顺序不符：实际 {actual}，要求 {headings}")

    result = []
    for heading, paragraphs in sections:
        blocks = []
        for part in paragraphs:
            if len(part) > limit:
                raise ValueError(
                    f"materials.md {heading} 单段超过 {limit} 字：{part[:24]}"
                )
            if blocks and len(blocks[-1]) + 2 + len(part) <= limit:
                blocks[-1] += "\n\n" + part
            else:
                blocks.append(part)
        if not blocks:
            raise ValueError(f"materials.md {heading} 没有正文")
        for block in blocks:
            result.append(Chunk(len(result) + 1, heading, block))
    return result
