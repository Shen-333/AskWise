"""将本次检索编号绑定到当前版本的教材分块，正式卷与预置卷分开校验。"""

from dataclasses import dataclass
from uuid import uuid5

from app.classroom.schemas import QuizOutput, QuizQuestion
from app.llm.client import OutputError
from app.rag.ingest import Material
from app.rag.retriever import Hit


class QuizUnavailable(ValueError):
    """没有足够的已核实题目，不能进入答题阶段。"""


class ScopeError(OutputError):
    """题目涉及未讲知识点。"""


class SourceError(OutputError):
    """出处无效或与题目不匹配。"""


@dataclass(frozen=True)
class Source:
    code: str
    chunk_id: str
    content: str


def source_catalog(data: Material, taught: set[str]) -> dict[str, Source]:
    points = {p.name: p.id for p in data.course.knowledge_points if p.id in taught}
    if not taught or set(points.values()) != taught:
        raise ScopeError("已讲范围为空或含未知知识点")
    sources = {}
    for block in data.chunks:
        if block.heading in points:
            key = str(uuid5(data.version_id, str(block.seq)))
            sources[key] = Source(points[block.heading], key, block.content)
    return sources


def resolve_hits(
    data: Material, catalog: dict[str, Source], hits: list[Hit]
) -> list[Source]:
    """保留原命中顺序，拒绝跨版本、越界和索引内容过期。"""
    sources = []
    for hit in hits:
        src = catalog.get(hit.chunk_id)
        if src is None or src.content != hit.content:
            raise SourceError("检索分块不存在或内容不符")
        key = str(uuid5(data.course_id, "kp/" + src.code))
        if hit.kp_id not in (key, src.code):
            raise SourceError("分块知识点不匹配")
        sources.append(src)
    return sources


def validate_quiz(
    quiz: QuizOutput, taught: set[str], sources: list[Source]
) -> list[dict]:
    """QuizOutput 已检查结构、题量、选项和唯一答案。另核对范围与出处。"""
    draft = []
    for question in quiz.root:
        if question.kp_id not in taught:
            raise ScopeError("题目涉及未讲知识点")
        if not 1 <= question.source_ref <= len(sources):
            raise SourceError("引用编号超出本次检索范围")
        source = sources[question.source_ref - 1]
        if source.code != question.kp_id:
            raise SourceError("题目与引用的知识点不符")
        draft.append(dict(question.model_dump(), chunk_id=source.chunk_id))
    return draft


def preset_quiz(
    data: Material, taught: set[str], catalog: dict[str, Source]
) -> list[dict]:
    """预置题的 source_ref 只指向该题自带的原文，不使用模型的检索顺序。"""
    rows = []
    for item in data.presets.questions:
        if item.kp_id not in taught:
            continue
        try:
            question = QuizQuestion.model_validate(item.model_dump())
            block, _ = data.source(item)
        except (ValueError, IndexError):
            continue
        key = str(uuid5(data.version_id, str(block.seq)))
        source = catalog.get(key)
        if source is not None and source.code == question.kp_id:
            rows.append(dict(question.model_dump(), chunk_id=key))
    if len(rows) < min(3, len(taught)) or not rows:
        raise QuizUnavailable("当前范围内没有足够的有效预置题，请重试")
    return rows[:5]


def public_questions(draft: list[dict]) -> list[dict]:
    """只投影已分配 ID 的公开题面，选项也按字段白名单组装。"""
    return [
        dict(
            id=q["id"],
            seq=i,
            type=q["type"],
            stem=q["stem"],
            kp_id=q["kp_id"],
            options=[dict(id=o["id"], text=o["text"]) for o in q["options"]],
        )
        for i, q in enumerate(draft, 1)
    ]
