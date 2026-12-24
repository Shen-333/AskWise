"""用独立 PostgreSQL schema 验证真实的登录和课堂路由。"""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.security import hash_password
from app.db.models import ClassroomSession, User
from app.main import build_app
from app.rag.ingest import _save_course, load_course

ORIGIN = "http://localhost:5173"
COURSES = "/api/courses"
ROOMS = "/api/sessions/"


@pytest.fixture
def students(pg_room):
    data = load_course(
        Path(__file__).resolve().parents[2] / "courses/python-list-dict-v2"
    )
    password = uuid4().hex
    with Session(pg_room.engine) as db, db.begin():
        _save_course(db, data)
        a = db.get(User, db.get(ClassroomSession, UUID(pg_room.sid)).user_id)
        a.username = "student1"
        a.password_hash = hash_password(password)
        db.add(User(username="student2", password_hash=hash_password(password)))
    app = build_app(pg_room.engine, ORIGIN, 1)
    with TestClient(app) as first, TestClient(app) as second:
        for i, client in enumerate([first, second], 1):
            client.headers["origin"] = ORIGIN
            response = client.post(
                "/api/auth/login",
                json={"username": f"student{i}", "password": password},
            )
            assert response.status_code == 204
        yield first, second, data, f"{COURSES}/{data.course_id}/sessions"


def error(response, status, code):
    assert response.status_code == status
    assert response.json()["error"]["code"] == code


def test_access(pg_room):
    with TestClient(
        build_app(pg_room.engine, ORIGIN, 1), headers={"origin": ORIGIN}
    ) as client:
        base = f"{COURSES}/{pg_room.data.course_id}/sessions"
        for path in [COURSES, base + "/current", ROOMS + pg_room.sid]:
            error(client.get(path), 401, "unauthenticated")
        error(client.post(base), 401, "unauthenticated")


def test_catalog_and_ownership(students, pg_room):
    a, b, v2, base = students
    (card,) = a.get(COURSES).json()
    assert card["id"] == str(v2.course_id) and card["slug"] == v2.course.id
    assert card["version_id"] == str(v2.version_id) and card["version_no"] == "v2"
    assert [p["code"] for p in card["knowledge_points"]] == [
        f"kp{i}" for i in range(1, 6)
    ]
    assert len({UUID(p["id"]) for p in card["knowledge_points"]}) == 5
    current = base + "/current"
    assert a.get(current).json() == {"session_id": pg_room.sid}
    assert b.get(current).json() is None
    old = a.get(ROOMS + pg_room.sid).json()["session"]
    assert (
        old["version_id"] == str(pg_room.data.version_id) and old["version_no"] == "v1"
    )
    error(a.post(base), 409, "active_session_exists")
    error(
        b.post(base, headers={"origin": "https://invalid.example"}),
        403,
        "invalid_origin",
    )
    error(b.get(ROOMS + pg_room.sid), 403, "forbidden")
    assert b.get(ROOMS + pg_room.sid).json() == b.get(ROOMS + str(uuid4())).json()
    created = b.post(
        base,
        json={
            "user_id": a.get("/api/auth/me").json()["id"],
            "version_id": old["version_id"],
        },
    )
    assert created.status_code == 201
    assert b.get(current).json() == created.json()
    sid = created.json()["session_id"]
    error(a.get(ROOMS + sid), 403, "forbidden")
    detail = b.get(ROOMS + sid)
    assert detail.headers["cache-control"] == "no-store"
    room = detail.json()["session"]
    assert room["id"] == sid and room["version_id"] == card["version_id"]
    assert room["course_title"] == card["title"] and room["status"] == "active"
    assert set(room) == {
        "id",
        "course_id",
        "course_title",
        "version_id",
        "version_no",
        "status",
        "created_at",
    }
    with Session(pg_room.engine) as db, db.begin():
        db.get(ClassroomSession, UUID(pg_room.sid)).status = "ended"
    assert a.get(current).json() is None
    assert a.get(ROOMS + pg_room.sid).json()["session"]["status"] == "ended"
    new = a.post(base)
    assert new.status_code == 201
    assert (
        a.get(ROOMS + new.json()["session_id"]).json()["session"]["version_no"] == "v2"
    )


def test_invalid_course(students):
    a, *_ = students
    missing = f"{COURSES}/{uuid4()}/sessions"
    error(a.post(missing), 404, "course_not_found")
    error(a.get(missing + "/current"), 404, "course_not_found")
    error(a.post(COURSES + "/slug/sessions"), 422, "invalid_request")


def test_concurrent_create(students):
    _, b, _, base = students
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = sorted(
            pool.map(b.post, [base, base]), key=lambda r: r.status_code
        )
    assert first.status_code == 201
    error(second, 409, "active_session_exists")
    assert b.get(base + "/current").json() == first.json()
