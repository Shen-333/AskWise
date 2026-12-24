"""用独立 PostgreSQL schema 验证真实的登录和课堂路由。"""

import asyncio
import json
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.orm import Session

from app.classroom.graph import build_graph
from app.classroom.llm_mock import MockChatModel
from app.classroom.mock_scenario import teaching_quiz
from app.core.security import hash_password
from app.db.models import (
    ClassroomMessage,
    ClassroomOperation,
    ClassroomSession,
    Question,
    Submission,
    User,
)
from app.db.repository import ClassroomRepository
from app.main import build_app
from app.rag.ingest import _save_course, load_course

ORIGIN = "http://localhost:5173"
COURSES = "/api/courses"
ROOMS = "/api/sessions/"


@pytest.fixture
def graphs():
    saver = InMemorySaver()

    @asynccontextmanager
    async def factory(engine, room):
        def examiner(taught):
            items = teaching_quiz(taught)
            for item in items:
                item.pop("id")
            return MockChatModel(responses=[json.dumps(items)])

        yield (
            build_graph(
                MockChatModel(role="lecturer", responses=["讲解 [1]"]),
                MockChatModel(role="assistant", responses=["答疑 [1]"]),
                examiner,
                [f"kp{i}" for i in range(1, 6)],
                saver,
                repository=ClassroomRepository(engine),
            ),
            5,
        )

    return factory


@pytest.fixture
def students(pg_room, graphs):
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
    app = build_app(pg_room.engine, ORIGIN, 1, graph_factory=graphs)
    with TestClient(app) as first:
        # 两套 Cookie 共用单 worker 的事件循环与生命周期。
        second = TestClient(app)
        second.portal = first.portal
        for i, client in enumerate([first, second], 1):
            client.headers["origin"] = ORIGIN
            response = client.post(
                "/api/auth/login",
                json={"username": f"student{i}", "password": password},
            )
            assert response.status_code == 204
        try:
            yield first, second, data, f"{COURSES}/{data.course_id}/sessions"
        finally:
            second.close()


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


def wait_op(pg_room, sid, request=None, status="completed"):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        for row in pg_room.rows(ClassroomOperation):
            if (
                str(row.session_id) == sid
                and (row.request_id == request if request else row.action == "start")
                and row.status != "running"
            ):
                assert row.status == status
                return str(row.id)
        time.sleep(0.02)
    pytest.fail("后台操作没有写入终态")


def test_actions(students, pg_room, monkeypatch):
    first, client, _, base = students
    sid = client.post(base).json()["session_id"]
    wait_op(pg_room, sid)
    url = ROOMS + sid + "/actions"

    def send(action, key, **kw):
        return client.post(url, json=dict(action=action, request_id=key, **kw))

    def done(action, key, **kw):
        response = send(action, key, **kw)
        assert response.status_code == 202, response.text
        assert wait_op(pg_room, sid, key) == response.json()["operation_id"]
        return response.json()

    error(
        first.post(url, json=dict(action="continue", request_id="x")), 403, "forbidden"
    )
    for bad in ["", "   ", "字" * 201]:
        error(send("ask", "x", text=bad), 422, "invalid_request")
    error(send("end", "x"), 422, "invalid_request")
    error(send("submit", "x", answers={}), 409, "stage_not_allowed")
    error(send("start", "x"), 409, "stage_not_allowed")
    done("ask", "ask", text="  为什么？  ")
    assert any(row.content == "为什么？" for row in pg_room.rows(ClassroomMessage))
    for n in range(2, 6):
        done("continue", str(n))
    error(send("continue", "6"), 409, "stage_not_allowed")
    done("quiz", "q")
    questions = pg_room.rows(Question)
    assert len(questions) == 5
    blank = next(str(q.id) for q in questions if q.type == "fill_blank")
    choice = next(str(q.id) for q in questions if q.type == "single_choice")
    for answers in [{choice: "Z"}, {blank: "0" * 65}, {blank: 2}, {"other": "A"}]:
        error(send("submit", "s", answers=answers), 422, "invalid_request")
    answers = {blank: "002"}
    from app.classroom import runner

    original = runner.apply_submission
    release = False

    async def blocked(*args, **kwargs):
        while not release:
            await asyncio.sleep(0.01)
        return await original(*args, **kwargs)

    monkeypatch.setattr(runner, "apply_submission", blocked)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(
                pool.map(lambda _: send("submit", "s", answers=answers), range(2))
            )
        assert all(r.status_code == 202 for r in responses)
        saved = responses[0].json()
        assert responses[1].json() == saved
        error(send("submit", "s2", answers=answers), 409, "operation_in_progress")
    finally:
        release = True
    assert wait_op(pg_room, sid, "s") == saved["operation_id"]
    assert send("submit", "s", answers=answers).json() == saved
    error(send("submit", "s2", answers=answers), 409, "stage_not_allowed")
    (row,) = pg_room.rows(Submission)
    assert row.answers == answers and row.op_id == saved["operation_id"]


def test_blocked_model(students, pg_room, monkeypatch):
    a, b, _, base = students
    sid = b.post(base).json()["session_id"]
    wait_op(pg_room, sid)
    url = ROOMS + sid + "/actions"
    original = MockChatModel.astream
    blocked = True

    async def stream(self, *args, **kwargs):
        nonlocal blocked
        if self.role == "lecturer" and blocked:
            blocked = False
            while not release:
                await asyncio.sleep(0.01)
        async for item in original(self, *args, **kwargs):
            yield item

    monkeypatch.setattr(MockChatModel, "astream", stream)
    body = dict(action="continue", request_id="same")
    release = False
    try:
        accepted = b.post(url, json=body)
        assert accepted.status_code == 202
        for _ in range(300):
            if not blocked:
                break
            time.sleep(0.01)
        assert not blocked
        assert b.post(url, json=body).json() == accepted.json()
        error(
            b.post(url, json=dict(body, request_id="other")),
            409,
            "operation_in_progress",
        )
        assert (
            a.post(
                ROOMS + pg_room.sid + "/actions",
                json=dict(action="start", request_id="same"),
            ).status_code
            == 202
        )
        wait_op(pg_room, pg_room.sid, "same")
        assert any(
            r.status == "running" and str(r.session_id) == sid
            for r in pg_room.rows(ClassroomOperation)
        )
    finally:
        release = True
    assert wait_op(pg_room, sid, "same") == accepted.json()["operation_id"]


def test_retry_first_lesson(students, pg_room, monkeypatch):
    _, b, _, base = students
    original = MockChatModel.astream

    async def fail(*args, **kw):
        raise RuntimeError("model stopped")
        yield

    monkeypatch.setattr(MockChatModel, "astream", fail)
    sid = b.post(base).json()["session_id"]
    wait_op(pg_room, sid, status="failed")
    monkeypatch.setattr(MockChatModel, "astream", original)
    assert (
        b.post(
            ROOMS + sid + "/actions", json={"action": "start", "request_id": "retry"}
        ).status_code
        == 202
    )
    wait_op(pg_room, sid, "retry")
    assert len(pg_room.rows(ClassroomMessage)) == 1
