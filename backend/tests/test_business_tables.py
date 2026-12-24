"""业务表约束。数据库用例只在显式启用的测试库内运行，退出回滚。"""

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import (
    Base,
    ClassroomMessage,
    ClassroomOperation,
    ClassroomSession,
    DocumentChunk,
    LoginSession,
    MessageCitation,
    Question,
    Quiz,
    Submission,
    User,
)
from app.rag.ingest import _save_course, load_course

NEW_TABLES = {
    "users",
    "login_sessions",
    "classroom_sessions",
    "classroom_messages",
    "message_citations",
    "quizzes",
    "questions",
    "submissions",
    "classroom_operations",
}


def test_business_table_inventory():
    assert set(Base.metadata.tables) == NEW_TABLES | {
        "courses",
        "course_versions",
        "knowledge_points",
        "document_chunks",
        "preset_notes",
        "preset_questions",
    }


@pytest.fixture
def db():
    if os.getenv("ASKWISE_TEST_DB") != "1":
        pytest.skip("需要迁移后的独立测试库")
    from app.config import settings

    assert (
        make_url(settings.test_database_url).database
        != make_url(settings.database_url).database
    )
    engine = create_engine(settings.test_database_url)
    try:
        with Session(engine) as session:
            yield session
    finally:
        engine.dispose()


def add(db, model, **values):
    row = model(**values)
    db.add(row)
    db.flush()
    return row


def rejected(db, model, *, sqlstate="23505", **values):
    # 只回滚预期失败的一条操作，后面的断言仍使用同一份测试数据。
    with pytest.raises(IntegrityError) as info, db.begin_nested():
        add(db, model, **values)
    assert info.value.orig.sqlstate == sqlstate


@pytest.fixture
def rooms(db):
    data = load_course(Path(__file__).resolve().parents[2] / "courses/python-list-dict")
    data.course.id = uuid4().hex
    _save_course(db, data)
    course = dict(course_id=data.course_id, version_id=data.version_id)
    return [
        add(
            db,
            ClassroomSession,
            user_id=add(db, User, username=uuid4().hex, password_hash="fixture").id,
            **course,
        )
        for _ in range(2)
    ]


def test_accounts_and_expiry_index(db):
    schema = inspect(db.connection())
    assert set(Base.metadata.tables) <= set(schema.get_table_names())
    assert any(
        i["column_names"] == ["expires_at"]
        for i in schema.get_indexes("login_sessions")
    )
    fields = dict(username=uuid4().hex, password_hash="fixture")
    student = add(db, User, **fields)
    rejected(db, User, **fields)
    assert student.role == "student"
    token = dict(
        user_id=student.id,
        token_hash=uuid4().hex,
        expires_at=datetime.now(timezone.utc) + timedelta(hours=24),
    )
    add(db, LoginSession, **token)
    rejected(db, LoginSession, **token)


def test_active_session_per_user_and_course(db, rooms):
    a, b = rooms
    assert a.user_id != b.user_id and a.course_id == b.course_id
    assert a.status == "active" and a.draft_answers == {}
    same = dict(user_id=a.user_id, course_id=a.course_id, version_id=a.version_id)
    rejected(db, ClassroomSession, **same)
    a.status = "ended"
    a.ended_at = datetime.now(timezone.utc)
    db.flush()
    assert add(db, ClassroomSession, **same).id != a.id


def test_message_and_request_scope(db, rooms):
    a, b = rooms
    fields = dict(
        seq=1, role="lecturer", origin="model", content="示例", message_key="lecture:1"
    )
    first = add(db, ClassroomMessage, session_id=a.id, **fields)
    rejected(db, ClassroomMessage, session_id=a.id, **dict(fields, seq=2))
    rejected(
        db, ClassroomMessage, session_id=a.id, **dict(fields, message_key="lecture:2")
    )
    second = add(db, ClassroomMessage, session_id=b.id, **fields)
    chunk = db.scalar(
        select(DocumentChunk.id).where(DocumentChunk.version_id == a.version_id)
    )
    ref = dict(marker=1, chunk_id=chunk)
    add(db, MessageCitation, message_id=first.id, **ref)
    rejected(db, MessageCitation, message_id=first.id, **ref)
    add(db, MessageCitation, message_id=second.id, **ref)
    op = dict(request_id="req-1", action="ask", status="running")
    add(db, ClassroomOperation, session_id=a.id, **op)
    rejected(db, ClassroomOperation, session_id=a.id, **op)
    add(db, ClassroomOperation, session_id=b.id, **op)


def test_quiz_and_submission_integrity(db, rooms):
    a, b = rooms
    op = uuid4().hex
    quiz = add(db, Quiz, session_id=a.id, origin="model", op_id=op)
    rejected(db, Quiz, session_id=a.id, origin="model", op_id=uuid4().hex)
    rejected(db, Quiz, session_id=b.id, origin="model", op_id=op)
    other = add(db, Quiz, session_id=b.id, origin="model", op_id=uuid4().hex)
    chunk = db.scalar(
        select(DocumentChunk).where(DocumentChunk.version_id == a.version_id)
    )
    fields = dict(
        quiz_id=quiz.id,
        seq=1,
        type="true_false",
        stem="索引从零开始。",
        options=[{"id": "T", "text": "正确"}, {"id": "F", "text": "错误"}],
        answer="T",
        explanation="首项下标为 0。",
        kp_id=chunk.kp_id,
        chunk_id=chunk.id,
        origin="model",
    )
    question = add(db, Question, **fields)
    rejected(db, Question, **fields)
    response = dict(
        quiz_id=quiz.id,
        session_id=a.id,
        user_id=a.user_id,
        op_id=uuid4().hex,
        answers={str(question.id): "T"},
        score=1,
        total=1,
        result={},
    )
    rejected(db, Submission, sqlstate="23503", **dict(response, user_id=b.user_id))
    rejected(db, Submission, sqlstate="23503", **dict(response, quiz_id=other.id))
    rejected(db, Submission, sqlstate="23514", **dict(response, score=2))
    add(db, Submission, **response)
    rejected(db, Submission, **dict(response, op_id=uuid4().hex))
    rejected(
        db,
        Submission,
        **dict(response, quiz_id=other.id, session_id=b.id, user_id=b.user_id),
    )
