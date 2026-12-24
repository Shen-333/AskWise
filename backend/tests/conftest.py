"""持久化课堂集成测试共享的事务夹具。"""

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import pytest
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg.conninfo import make_conninfo
from sqlalchemy import create_engine, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateSchema, DropSchema

from app.classroom.graph import build_graph
from app.classroom.mock_scenario import SEGMENT_KPS, build_mock_models
from app.classroom.runner import new_classroom_state, read_snapshot, start_classroom
from app.db.models import Base, ClassroomSession, User
from app.db.repository import ClassroomRepository
from app.rag.ingest import _save_course, load_course


@pytest.fixture
def classroom():
    if os.getenv("ASKWISE_TEST_DB") != "1":
        pytest.skip("需要迁移后的独立测试库")
    from app.config import settings

    assert (
        make_url(settings.database_url).database
        != make_url(settings.test_database_url).database
    )
    engine = create_engine(settings.test_database_url)
    data = load_course(Path(__file__).resolve().parents[2] / "courses/python-list-dict")
    data.course.id = uuid4().hex
    try:
        with engine.connect() as conn:
            conn.begin()
            with Session(conn) as db:
                _save_course(db, data)
                user = User(username=uuid4().hex, password_hash="fixture")
                db.add(user)
                db.flush()
                room = ClassroomSession(
                    user_id=user.id,
                    course_id=data.course_id,
                    version_id=data.version_id,
                )
                db.add(room)
                db.flush()
                state = new_classroom_state(
                    str(room.id), str(data.course_id), str(data.version_id), 2
                )
                db.commit()
            yield ClassroomRepository(conn), conn, data, state
    finally:
        engine.dispose()


class PersistentClassroom:
    """每次 open 都重建模型、数据库连接和检查点保存器。"""

    def __init__(self, engine, dsn, data, sid, options):
        self.engine = engine
        self.dsn = dsn
        self.data = data
        self.sid = sid
        self.options = options

    @asynccontextmanager
    async def open(self, *, fail_after=None):
        # 独立连接池，测试的观察连接与节点事务不共享连接。
        engine = create_engine(self.engine.url, connect_args={"options": self.options})
        try:
            repo = ClassroomRepository(engine)
            if fail_after:
                real_save = getattr(repo, fail_after)

                def crash_once(state):
                    nonlocal fail_after
                    result = real_save(state)
                    if fail_after:
                        fail_after = None
                        raise RuntimeError("injected after commit")
                    return result

                setattr(repo, fail_after, crash_once)
            async with AsyncPostgresSaver.from_conn_string(self.dsn) as saver:
                await saver.setup()
                probe = build_mock_models()
                graph = build_graph(
                    probe.lecturer,
                    probe.assistant,
                    probe.examiner,
                    SEGMENT_KPS,
                    saver,
                    repository=repo,
                )
                snapshot = await read_snapshot(graph, self.sid)
                if snapshot.values:
                    bots = build_mock_models(
                        next_segment=snapshot.values["next_segment"],
                        question_seq=snapshot.values["question_seq"],
                    )
                    graph = build_graph(
                        bots.lecturer,
                        bots.assistant,
                        bots.examiner,
                        SEGMENT_KPS,
                        saver,
                        repository=repo,
                    )
                else:
                    bots = probe
                yield graph, repo, bots
        finally:
            engine.dispose()

    async def start(self, graph):
        return await start_classroom(
            graph,
            self.sid,
            str(self.data.course_id),
            str(self.data.version_id),
            len(SEGMENT_KPS),
        )

    def rows(self, table):
        # 本用例独占 schema。独立事务读取，可观察提交与回滚边界。
        with self.engine.connect() as conn:
            query = select(table.__table__)
            if hasattr(table, "seq"):
                query = query.order_by(table.seq)
            return conn.execute(query).mappings().all()


@pytest.fixture
def pg_run():
    # Windows 的 psycopg 异步连接需要 SelectorEventLoop。
    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
        yield runner.run


@pytest.fixture
def pg_room():
    if os.getenv("ASKWISE_TEST_DB") != "1":
        pytest.skip("需要独立 PostgreSQL 测试库")
    from app.config import settings

    url = settings.test_database_url
    if make_url(url).database == make_url(settings.database_url).database:
        pytest.fail("测试库必须与开发库分离")
    schema = "aw_recovery_" + uuid4().hex
    options = "-csearch_path=" + schema
    admin = create_engine(url)
    engine = create_engine(url, connect_args={"options": options})
    try:
        with admin.begin() as conn:
            conn.execute(CreateSchema(schema))
        try:
            Base.metadata.create_all(engine)
            data = load_course(
                Path(__file__).resolve().parents[2] / "courses/python-list-dict"
            )
            with Session(engine) as db, db.begin():
                _save_course(db, data)
                user = User(username=uuid4().hex, password_hash="fixture")
                db.add(user)
                db.flush()
                room = ClassroomSession(
                    user_id=user.id,
                    course_id=data.course_id,
                    version_id=data.version_id,
                )
                db.add(room)
                db.flush()
                sid = str(room.id)
            dsn = make_conninfo(settings.checkpoint_test_db_url, options=options)
            yield PersistentClassroom(engine, dsn, data, sid, options)
        finally:
            engine.dispose()
            with admin.begin() as conn:
                conn.execute(DropSchema(schema, cascade=True))
    finally:
        admin.dispose()
