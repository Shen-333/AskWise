from pathlib import Path
import os
import shutil
import uuid

import pytest
from sqlalchemy import create_engine, func, select

from app.db.models import (
    Course,
    CourseVersion,
    DocumentChunk,
    KnowledgePoint,
    PresetNote,
    PresetQuestion,
)
from app.rag.ingest import embed_batches, ingest, load_course
from app.rag.splitter import split_materials

FOLDER = Path(__file__).resolve().parents[2] / "courses/python-list-dict"


def test_course_and_sources():
    data = load_course(FOLDER)
    assert len(data.chunks) == 10
    assert [c.seq for c in data.chunks] == list(range(1, 11))
    assert max(len(c.content) for c in data.chunks) <= 400
    for group in (data.presets.lectures, data.presets.questions):
        assert len(group) == 5
        assert len({data.source(x)[0].seq for x in group}) == 5


def test_fenced_markdown():
    block = "```python\n\n## heading\nprint(1)\n```"
    chunks = split_materials("## title\n" + block + "\n\nmore", ["title"], len(block))
    assert [c.content for c in chunks] == [block, "more"]


@pytest.mark.parametrize(
    "body", ["## B\nabc", "## A\n" + "x" * 401, "## A\n```py\nx", "## A\n"]
)
def test_invalid_section(body):
    with pytest.raises(ValueError):
        split_materials(body, ["A"])


def test_bad_source(tmp_path):
    folder = shutil.copytree(FOLDER, tmp_path / "course")
    path = folder / "preset.yaml"
    path.write_text(
        path.read_text(encoding="utf8").replace("quote: ", "quote: missing # ", 1),
        encoding="utf8",
    )
    with pytest.raises(ValueError, match="kp1"):
        load_course(folder)


def test_embedding_batches():
    sizes = []

    def fake(batch):
        sizes.append(len(batch))
        return [[1.0] * 1024 for _ in batch]

    assert len(embed_batches(["x"] * 41, fake)) == 41
    assert sizes == [20, 20, 1]
    for invalid in ([], [[1.0]], [[0.0] * 1024], [[float("nan")] * 1024]):
        with pytest.raises(ValueError):
            embed_batches(["x"], lambda _: invalid)


@pytest.mark.skipif(
    os.getenv("ASKWISE_TEST_DB") != "1", reason="需要迁移后的本地测试库"
)
def test_repeat_ingest_and_isolation():
    import chromadb
    from app.config import settings

    assert settings.checkpoint_test_db_url != settings.checkpoint_db_url
    data = load_course(FOLDER)
    data.course.id = uuid.uuid4().hex
    cid = data.course_id
    client = chromadb.EphemeralClient()
    col = client.create_collection(
        "test-" + uuid.uuid4().hex,
        metadata={"hnsw:space": "cosine"},
        embedding_function=None,
    )

    def fake(batch):
        return [[1.0] * 1024 for _ in batch]

    engine = create_engine(settings.test_database_url)
    try:
        with engine.connect() as conn:
            conn.begin()  # 外层事务在连接关闭时回滚，保留已有数据
            first = ingest(data, conn, col, fake)
            assert ingest(data, conn, col, fake) == first
            assert col.count() == 10
            with pytest.raises(ValueError, match="向量"):
                ingest(data, conn, col, lambda _: [])
            assert set(col.get()["ids"]) == set(first)
            data.course.version = "v2"
            second = ingest(data, conn, col, fake)
            assert set(first).isdisjoint(second)
            assert set(col.get()["ids"]) == set(first + second)
            versions = select(CourseVersion.id).where(CourseVersion.course_id == cid)
            for table, condition, expected in [
                (Course, Course.id == cid, 1),
                (KnowledgePoint, KnowledgePoint.course_id == cid, 5),
                (CourseVersion, CourseVersion.course_id == cid, 2),
                (DocumentChunk, DocumentChunk.version_id.in_(versions), 20),
                (PresetQuestion, PresetQuestion.version_id.in_(versions), 10),
                (PresetNote, PresetNote.version_id.in_(versions), 10),
            ]:
                assert (
                    conn.scalar(
                        select(func.count()).select_from(table).where(condition)
                    )
                    == expected
                )
    finally:
        engine.dispose()
        client.delete_collection(col.name)
