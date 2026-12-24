"""持久化课堂集成测试共享的事务夹具。"""

import os
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.classroom.runner import new_classroom_state
from app.db.models import ClassroomSession, User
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
