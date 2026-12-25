"""校验本地课程并同步 PostgreSQL 和 Chroma。"""

from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import yaml
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.classroom.schemas import NonEmptyStr, QuizQuestion
from app.core.logging import log_context
from app.db.models import (
    Course,
    CourseVersion,
    DocumentChunk,
    KnowledgePoint,
    PresetNote,
    PresetQuestion,
)
from app.rag.embeddings import embed_batches as embed_batches
from app.rag.splitter import Chunk, split_materials


class Point(BaseModel):
    id: NonEmptyStr
    name: NonEmptyStr
    points: list[NonEmptyStr] = Field(min_length=1)


class Manifest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    id: NonEmptyStr
    name: NonEmptyStr
    version: NonEmptyStr
    description: NonEmptyStr
    objectives: list[NonEmptyStr] = Field(min_length=1)
    duration_minutes: int = Field(gt=0)
    knowledge_points: list[Point] = Field(min_length=1)


class Source(BaseModel):
    title: NonEmptyStr
    quote: NonEmptyStr


class Note(BaseModel):
    expected_output: NonEmptyStr | None = None
    kp_id: NonEmptyStr
    text: NonEmptyStr
    sources: list[Source]
    source_ref: int = Field(default=1, ge=1)


class Question(QuizQuestion):
    sources: list[Source]


class Presets(BaseModel):
    lectures: list[Note]
    questions: list[Question]


@dataclass
class Material:
    course: Manifest
    chunks: list[Chunk]
    presets: Presets
    path: str

    @property
    def course_id(self):
        return uuid5(NAMESPACE_URL, "askwise/course/" + self.course.id)

    @property
    def version_id(self):
        return uuid5(self.course_id, "version/" + self.course.version)

    def source(self, item):
        if item.source_ref <= len(item.sources):
            src = item.sources[item.source_ref - 1]
            matches = [
                c
                for c in self.chunks
                if c.heading == src.title and src.quote in c.content
            ]
            if len(matches) == 1 and any(
                p.id == item.kp_id and p.name == src.title
                for p in self.course.knowledge_points
            ):
                return matches[0], src.quote
        raise ValueError(
            f"preset.yaml {item.kp_id} 无法唯一定位原文，请检查章节、序号和引文"
        )


def load_course(folder: Path) -> Material:
    def read(name):
        return (folder / name).read_text(encoding="utf-8-sig")

    course = Manifest.model_validate(yaml.safe_load(read("course.yaml")))
    points = course.knowledge_points
    codes = {p.id for p in points}
    if len(codes) != len(points):
        raise ValueError("course.yaml 知识点 ID 重复")
    chunks = split_materials(read("materials.md"), [p.name for p in points])
    counts = Counter(c.heading for c in chunks)
    for point in points:
        if counts[point.name] < 2:
            raise ValueError(f"materials.md {point.name} 不足两个分块")
    presets = Presets.model_validate(yaml.safe_load(read("preset.yaml")))
    data = Material(course, chunks, presets, f"{folder.name}/materials.md")
    for group in (presets.lectures, presets.questions):
        if {x.kp_id for x in group} != codes:
            raise ValueError("preset.yaml 知识点覆盖不完整或包含未知 ID")
        for item in group:
            data.source(item)
    return data


def _save_course(db, data):
    course = data.course
    cid, vid = data.course_id, data.version_id
    db.merge(
        Course(
            id=cid,
            slug=course.id,
            title=course.name,
            description=course.description,
            goal=course.objectives,
            estimated_minutes=course.duration_minutes,
        )
    )
    db.flush()
    db.merge(
        CourseVersion(
            id=vid, course_id=cid, version_no=course.version, source_path=data.path
        )
    )
    for seq, point in enumerate(course.knowledge_points, 1):
        db.merge(
            KnowledgePoint(
                id=uuid5(cid, "kp/" + point.id),
                course_id=cid,
                code=point.id,
                seq=seq,
                name=point.name,
                teaching_points=point.points,
            )
        )
    db.flush()
    for model in (PresetNote, PresetQuestion):
        db.execute(delete(model).where(model.version_id == vid))

    by_title = {p.name: p.id for p in course.knowledge_points}
    rows = []
    for chunk in data.chunks:
        code = by_title[chunk.heading]
        row = DocumentChunk(
            id=uuid5(vid, str(chunk.seq)),
            version_id=vid,
            kp_id=uuid5(cid, "kp/" + code),
            seq=chunk.seq,
            heading_path=chunk.heading,
            content=chunk.content,
        )
        rows.append(db.merge(row))
    db.flush()
    db.execute(
        delete(DocumentChunk).where(
            DocumentChunk.version_id == vid, DocumentChunk.seq > len(rows)
        )
    )
    for model, group in (
        (PresetNote, data.presets.lectures),
        (PresetQuestion, data.presets.questions),
    ):
        for i, item in enumerate(group):
            chunk, quote = data.source(item)
            row = rows[chunk.seq - 1]
            content = (
                item.text
                if isinstance(item, Note)
                else item.model_dump(exclude={"sources"})
            )
            db.add(
                model(
                    id=uuid5(vid, f"{model.__tablename__}/{i}"),
                    version_id=vid,
                    kp_id=row.kp_id,
                    chunk_id=row.id,
                    quote=quote,
                    content=content,
                )
            )
    db.flush()


def ingest(data: Material, engine, collection, embed):
    """先取得完整向量。跨库中断时用同一版本重跑，覆盖缺失或过期记录。"""
    with log_context(
        scope="ingest",
        node="ingest",
        course_id=str(data.course_id),
        version_id=str(data.version_id),
    ):
        vectors = embed_batches([c.content for c in data.chunks], embed)
    vid = data.version_id
    scope = {"$and": [{"course_id": str(data.course_id)}, {"version_id": str(vid)}]}
    with Session(engine) as db, db.begin():
        _save_course(db, data)
        rows = db.scalars(
            select(DocumentChunk)
            .where(DocumentChunk.version_id == vid)
            .order_by(DocumentChunk.seq)
        ).all()
        ids = [f"{vid}:{r.seq}" for r in rows]
        docs = [r.content for r in rows]
        meta = [
            dict(
                course_id=str(data.course_id),
                version_id=str(vid),
                kp_id=str(r.kp_id),
                seq=r.seq,
                heading_path=r.heading_path,
                chunk_id=str(r.id),
            )
            for r in rows
        ]
        old = collection.get(where=scope, include=[])["ids"]
        collection.upsert(ids=ids, documents=docs, embeddings=vectors, metadatas=meta)
        stale = set(old) - set(ids)
        if stale:
            collection.delete(ids=list(stale))
        saved = collection.get(where=scope, include=["documents", "metadatas"])
        actual = dict(zip(saved["ids"], zip(saved["documents"], saved["metadatas"])))
        if actual != dict(zip(ids, zip(docs, meta))):
            raise RuntimeError(f"版本 {vid} 的向量索引校验失败，请修复后重跑")
    return ids
