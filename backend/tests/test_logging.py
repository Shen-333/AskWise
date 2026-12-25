"""离线验证日志流，不读取真实凭据或调用外部服务。"""

import asyncio
import json
import logging
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid5

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from app.classroom.graph import build_graph
from app.classroom.lecture import LectureResources
from app.classroom.llm_mock import MockChatModel
from app.classroom.runner import start_classroom, apply_action
from app.core.logging import configure_logging, log_context
from app.llm.client import ModelClient
from app.rag.embeddings import embed
from app.rag.ingest import load_course
from app.rag.retriever import aretrieve


@pytest.fixture
def logfile(tmp_path):
    log = logging.getLogger("app")
    level = log.level
    path = configure_logging(tmp_path / "log/events.jsonl")
    configure_logging(path)
    try:
        yield path
    finally:
        for h in log.handlers[:]:
            if h.name == "askwise-jsonl":
                log.removeHandler(h)
                h.close()
        log.setLevel(level)


def read(path):
    return [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()]


@pytest.fixture
def fake_cloud(monkeypatch):
    config = SimpleNamespace(
        embedding_model="offline",
        dashscope_api_key="private",
        dashscope_workspace_id="",
    )
    monkeypatch.setitem(sys.modules, "app.config", SimpleNamespace(settings=config))
    call = Mock(
        return_value=SimpleNamespace(
            status_code=200,
            usage={"total_tokens": 7},
            output={"embeddings": [{"text_index": 0, "embedding": [1.0] * 1024}]},
        )
    )
    monkeypatch.setitem(
        sys.modules,
        "dashscope",
        SimpleNamespace(TextEmbedding=SimpleNamespace(call=call)),
    )
    return call


def test_ingest_and_failure(logfile, fake_cloud):
    with log_context(scope="ingest", node="ingest"):
        embed(["private"])
    fake_cloud.side_effect = TimeoutError("private")
    with pytest.raises(TimeoutError):
        embed(["private"])
    a, b = read(logfile)
    assert a["purpose"] == "ingest_embedding" and a["tokens_in"] == 7
    assert b["tokens_in"] is None and b["error_code"] == "TimeoutError"
    assert "private" not in logfile.read_text()


@pytest.mark.asyncio
async def test_context_isolation_and_allowlist(logfile):
    log = logging.getLogger("app.test")

    async def emit(sid):
        with log_context(session_id=sid, operation_id="op-" + sid):
            await asyncio.to_thread(
                log.warning,
                "private\ntext",
                extra=dict(
                    event="fallback",
                    error_code="test",
                    api_key="private",
                    headers="private",
                    query="private",
                    error_message="private",
                ),
            )

    await asyncio.gather(emit("a"), emit("b"))
    log.info("private")
    log.warning("private", extra=dict(event="summary_failed"))
    rows = read(logfile)
    assert len(rows) == 3
    assert {(r["session_id"], r["operation_id"]) for r in rows} == {
        ("a", "op-a"),
        ("b", "op-b"),
        (None, None),
    }
    assert "private" not in logfile.read_text()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["ok", "empty", "timeout", "bad_summary"])
async def test_graph_trace(logfile, fake_cloud, case):
    data = load_course(Path(__file__).resolve().parents[2] / "courses/python-list-dict")
    codes = [p.id for p in data.course.knowledge_points]
    index = Mock()
    meta = dict(
        course_id=str(data.course_id),
        version_id=str(data.version_id),
        kp_id=str(uuid5(data.course_id, "kp/kp1")),
        chunk_id=str(uuid5(data.version_id, "1")),
        heading_path=data.chunks[0].heading,
    )
    valid = {"documents": [["private"]], "metadatas": [[meta]], "distances": [[0.3]]}
    empty = {"documents": [[]], "metadatas": [[]], "distances": [[]]}
    index.query.side_effect = [valid, empty if case == "empty" else valid]

    async def retrieve(**kwargs):
        return await aretrieve(collection=index, **kwargs)

    teacher = MockChatModel(responses=["```python\nprint(1)\n```\n说明。[1]"])
    assistant = MockChatModel(
        responses=["private。[1]"],
        faults={1: "timeout", 2: "timeout"} if case == "timeout" else {},
    )
    summary = MockChatModel(
        responses=["{", "{"]
        if case == "bad_summary"
        else ['{"summary":"private","confusion":[]}']
    )
    graph = build_graph(
        ModelClient(teacher, "lecturer", 600),
        ModelClient(assistant, "assistant", 400),
        MockChatModel(),
        codes,
        InMemorySaver(),
        lecture_resources=LectureResources(data, retrieve),
        summarizer=ModelClient(summary, "summary", 200),
    )
    with log_context(scope="classroom"):
        await start_classroom(graph, "s", str(data.course_id), str(data.version_id), 5)
        await apply_action(graph, "s", {"type": "ask", "text": "private"})
    rows = read(logfile)
    assert "private" not in logfile.read_text()
    assert {r["session_id"] for r in rows} == {"s"}
    assert all(r["trace_id"] and r["operation_id"] is None for r in rows)
    assert len({r["trace_id"] for r in rows}) == 2
    ask = [r for r in rows if r["trace_id"] == rows[-1]["trace_id"]]
    assert ask[0]["purpose"] == "query_embedding" and ask[0]["tokens_in"] == 7
    assert ask[1]["event"] == "retrieval" and ask[1]["top_k"] == 4
    if case == "empty":
        assert ask[1]["hit_count"] == 0 and ask[1]["max_score"] is None
        assert len(ask) == 3 and ask[-1]["error_code"] == "no_hits"
    elif case == "timeout":
        assert [r["attempt"] for r in ask[2:4]] == [1, 2]
        assert ask[-1]["event"] == "fallback"
    elif case == "bad_summary":
        assert ask[-1]["event"] == "summary_failed"
    else:
        assert ask[1]["max_score"] == pytest.approx(0.7)
        assert [r["purpose"] for r in ask[2:]] == ["assistant", "summary"]
        assert all(r["status"] == "ok" and r["duration_ms"] >= 0 for r in ask)


def test_transaction_outcomes(logfile):
    from sqlalchemy import Column, Integer, MetaData, String, Table, create_engine
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.orm import Session
    from app.core.logging import observe_writes, operation

    engine = create_engine("sqlite://")
    table = Table("messages", MetaData(), Column("id", Integer, primary_key=True),
                  Column("body", String))
    table.create(engine)
    observe_writes(engine)
    observe_writes(engine)
    with operation("room", "op", "ask"), Session(engine) as db:
        db.execute(table.insert().values(id=1, body="private"))
        assert not any(r["event"] == "db_write" for r in read(logfile))
        db.commit()
        db.execute(table.insert().values(id=2, body="private"))
        db.rollback()
        with pytest.raises(IntegrityError):
            db.execute(table.insert().values(id=1, body="private"))
    rows = read(logfile)
    writes = [r for r in rows if r["event"] == "db_write"]
    assert len(writes) == 3
    assert writes[0]["status"] == "ok"
    assert writes[1]["error_code"] == "transaction_rollback"
    assert writes[2]["error_code"] == "IntegrityError"
    assert all(r["operation_id"] == "op" for r in rows)
    assert "private" not in logfile.read_text(encoding="utf8")


@pytest.mark.asyncio
async def test_operation_retry_and_redaction(logfile):
    from app.core.logging import operation

    async def run(sid):
        with pytest.raises(ValueError), operation(sid, sid + "-op", "ask"):
            model = MockChatModel(responses=["private"], faults={1:"timeout", 2:"timeout"})
            with pytest.raises(TimeoutError):
                async for _ in ModelClient(model, "assistant", 100).astream([]):
                    pass
            logging.getLogger("app.test").warning("private", extra=dict(
                event="fallback", node="answer", error_code="timeout",
                fallback_to="error_notice", answers="private", cookie="private",
            ))
            raise ValueError("private")

    await asyncio.gather(run("a"), run("b"))
    for sid in ("a", "b"):
        rows = [r for r in read(logfile) if r["session_id"] == sid]
        assert [r["event"] for r in rows] == [
            "operation_start", "model_call", "model_call", "fallback", "operation_end"
        ]
        assert rows[-2]["retry_count"] == 1
        assert rows[-1]["status"] == "failed"
        assert rows[-1]["error_code"] == "ValueError"
        assert {r["operation_id"] for r in rows} == {sid + "-op"}
    assert "private" not in logfile.read_text(encoding="utf8")


def test_restart_records_one_failure(logfile, pg_room):
    from uuid import UUID, uuid4
    from sqlalchemy.orm import Session
    from app.classroom.operations import Operations
    from app.db.models import ClassroomOperation

    oid = uuid4()
    with Session(pg_room.engine) as db, db.begin():
        db.add(ClassroomOperation(
            id=oid, session_id=UUID(pg_room.sid), action="ask",
            request_id="private", status="running",
        ))
    ops = Operations(pg_room.engine)
    ops._interrupted()
    ops._interrupted()
    ends = [row for row in read(logfile) if row["event"] == "operation_end"]
    assert len(ends) == 1
    assert ends[0]["operation_id"] == str(oid)
    assert ends[0]["status"] == "failed"
    assert ends[0]["error_code"] == "server_restart"
    assert "private" not in logfile.read_text(encoding="utf8")


def test_checkpoint_failure(logfile):
    from app.core.logging import checkpoint_write, operation

    with pytest.raises(RuntimeError), operation("s", "o", "submit"):
        with checkpoint_write("checkpoints"):
            raise RuntimeError("private")
    rows = read(logfile)
    assert [r["event"] for r in rows] == ["operation_start", "db_write", "operation_end"]
    assert rows[1]["error_code"] == "RuntimeError"
    assert rows[-1]["status"] == "failed"
    assert "private" not in logfile.read_text(encoding="utf8")


def test_query_embedding_timeout(fake_cloud):
    from app.rag.retriever import retrieve
    from uuid import uuid4

    fake_cloud.side_effect = TimeoutError()
    with pytest.raises(TimeoutError):
        retrieve("模拟问题", uuid4(), uuid4(), ["kp1"], collection=Mock())
    assert 0 < fake_cloud.call_args.kwargs["request_timeout"] <= 30
