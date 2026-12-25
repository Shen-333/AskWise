"""用独立 PostgreSQL schema 验证真实的登录和课堂路由。"""

import asyncio
import json
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import UUID, uuid4, uuid5

import httpx
import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import event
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
        "updated_at",
        "ended_at",
        "display_stage",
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
    path = ROOMS + sid
    before = client.get(path).json()
    assert len(before["messages"]) == 7
    assert [m["segment"] for m in before["messages"]] == [1, 1, 1, 2, 3, 4, 5]
    assert before["progress"]["taught_kps"] == ["kp1", "kp2", "kp3", "kp4", "kp5"]
    answers = {blank: "002"}
    for bad in [
        {choice: "Z"},
        {"wrong": "A"},
        {blank: "x" * 65},
        {blank: "0\n2"},
        {blank: 2},
    ]:
        error(
            client.put(path + "/draft", json={"answers": bad}), 422, "invalid_request"
        )
    assert client.put(path + "/draft", json={"answers": answers}).status_code == 204
    assert client.get(path).json()["draft_answers"] == answers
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
        error(
            client.put(path + "/draft", json={"answers": {}}),
            409,
            "operation_in_progress",
        )
        assert client.get(path).json()["session"]["display_stage"] == "判分中"
    finally:
        release = True
    assert wait_op(pg_room, sid, "s") == saved["operation_id"]
    assert send("submit", "s", answers=answers).json() == saved
    error(send("submit", "s2", answers=answers), 409, "stage_not_allowed")
    (row,) = pg_room.rows(Submission)
    assert row.answers == answers and row.op_id == saved["operation_id"]
    review = client.get(path).json()
    assert review["submission"]["answers"] == answers
    assert review["draft_answers"] == {}
    assert review["session"]["display_stage"] == "回顾中"
    assert (
        review["submission"]["wrong_question_ids"] == row.result["wrong_question_ids"]
    )
    assert review["submission"]["wrong_kps"] == row.result["wrong_kps"]
    assert all(
        q["answer"] and q["explanation"] and q["chunk_id"]
        for q in review["quiz"]["questions"]
    )
    error(
        client.put(path + "/draft", json={"answers": answers}), 409, "stage_not_allowed"
    )
    assert client.post(path + "/end").status_code == 204
    ended = client.get(path).json()
    assert (
        ended["session"]["ended_at"] and ended["session"]["display_stage"] == "已结束"
    )
    assert ended["submission"] == review["submission"]
    assert client.get(base + "/current").json() is None
    error(client.post(path + "/end"), 409, "stage_not_allowed")
    error(send("continue", "after"), 409, "stage_not_allowed")
    assert client.post(base).status_code == 201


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
        detail = b.get(ROOMS + sid).json()
        assert detail["session"]["display_stage"] == "讲解中"
        assert detail["operation"] == dict(
            id=accepted.json()["operation_id"], action="continue", status="running"
        )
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


def test_detail_access_and_citations(students, pg_room):
    other, client, data, base = students
    sid = client.post(base).json()["session_id"]
    wait_op(pg_room, sid)
    path = ROOMS + sid
    detail = client.get(path).json()
    assert (
        detail["operation"] is None
        and detail["session"]["display_stage"] == "等待学生动作"
    )
    assert detail["progress"]["knowledge_points"][0]["code"] == "kp1"
    assert detail["progress"]["next_segment"] == 2 and detail["suggestions"]
    assert detail["messages"][0]["kp_id"] == "kp1"
    ref = detail["messages"][0]["citations"][0]
    url = "/api/chunks/" + ref["chunk_id"]
    params = {"session_id": sid}
    block = client.get(url, params=params).json()
    assert (
        block["heading_path"] == ref["heading_path"]
        and block["content"] == data.chunks[0].content
    )
    assert block["source_name"] == data.course.name
    error(other.get(url, params=params), 403, "forbidden")
    error(other.get(url, params={"session_id": pg_room.sid}), 403, "forbidden")
    for vid, n in [(pg_room.data.version_id, 1), (data.version_id, 9)]:
        error(
            client.get("/api/chunks/" + str(uuid5(vid, str(n))), params=params),
            403,
            "forbidden",
        )
    for who, status, code in [
        (other, 403, "forbidden"),
        (client, 409, "stage_not_allowed"),
    ]:
        error(who.post(path + "/end"), status, code)
        error(who.put(path + "/draft", json={"answers": {}}), status, code)
    client.cookies.clear()
    for response in [
        client.get(url, params=params),
        client.post(path + "/end"),
        client.put(path + "/draft", json={"answers": {}}),
    ]:
        error(response, 401, "unauthenticated")


def test_short_paper_projection(students, pg_room, monkeypatch):
    _, client, data, base = students
    source_id = str(uuid5(data.version_id, "2"))
    source_url = "/api/chunks/" + source_id
    sid = client.post(base).json()["session_id"]
    wait_op(pg_room, sid)
    path = ROOMS + sid
    original = ClassroomRepository.save_quiz

    def short(repo, state):
        return original(
            repo,
            dict(state, quiz_draft=[dict(state["quiz_draft"][0], chunk_id=source_id)]),
        )

    monkeypatch.setattr(ClassroomRepository, "save_quiz", short)
    assert (
        client.post(
            path + "/actions", json=dict(action="quiz", request_id="short")
        ).status_code
        == 202
    )
    wait_op(pg_room, sid, "short")
    sql = []

    def record(conn, cursor, statement, params, context, many):
        if "from questions" in statement.lower():
            sql.append(statement.lower())

    event.listen(pg_room.engine, "before_cursor_execute", record)
    try:
        detail = client.get(path).json()
        assert detail["submission"] is None
        error(client.get(source_url, params={"session_id": sid}), 403, "forbidden")
        (q,) = detail["quiz"]["questions"]
        assert set(q) == {"id", "seq", "type", "options", "stem", "kp_id"}
        assert sql and all(
            "answer" not in s and "explanation" not in s and "*" not in s for s in sql
        )
        assert "quiz_draft" not in str(detail) and "grading_result" not in str(detail)
        error(client.post(path + "/end"), 409, "stage_not_allowed")
        assert (
            client.post(
                path + "/actions",
                json=dict(action="submit", request_id="submit", answers={}),
            ).status_code
            == 202
        )
        wait_op(pg_room, sid, "submit")
        sql.clear()
        review = client.get(path).json()
        assert review["submission"]["total"] == 1
        assert review["quiz"]["questions"][0]["answer"]
        assert review["quiz"]["questions"][0]["chunk_id"] == source_id
        assert (
            client.get(source_url, params={"session_id": sid}).json()["content"]
            == data.chunks[1].content
        )
        assert any(
            "questions.answer" in s and "questions.explanation" in s for s in sql
        )
    finally:
        event.remove(pg_room.engine, "before_cursor_execute", record)


def test_http_restart_at_both_interrupts(pg_room, pg_run):
    from app.classroom.runner import apply_action, apply_submission

    password = uuid4().hex
    with Session(pg_room.engine) as db, db.begin():
        user = db.get(User, db.get(ClassroomSession, UUID(pg_room.sid)).user_id)
        user.username = "resume"
        user.password_hash = hash_password(password)
    path = ROOMS + pg_room.sid

    @asynccontextmanager
    async def factory(engine, room):
        async with pg_room.open() as (graph, _, _):
            yield graph, 2

    async def refresh(draft=None):
        app = build_app(pg_room.engine, ORIGIN, 1, graph_factory=factory)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url=ORIGIN,
                headers={"origin": ORIGIN},
            ) as client,
        ):
            assert (
                await client.post(
                    "/api/auth/login", json=dict(username="resume", password=password)
                )
            ).status_code == 204
            if draft is not None:
                assert (
                    await client.put(path + "/draft", json={"answers": draft})
                ).status_code == 204
            response = await client.get(path)
            assert response.status_code == 200
            return response.json()

    async def run():
        async with pg_room.open() as (graph, _, _):
            await pg_room.start(graph)
        first = await refresh()
        assert first["messages"] and first["progress"]["taught_kps"] == ["kp1"]
        assert await refresh() == first
        async with pg_room.open() as (graph, _, _):
            quiz = (await apply_action(graph, pg_room.sid, {"type": "quiz"})).values
        answers = {quiz["quiz_draft"][0]["id"]: "B"}
        paper = await refresh(answers)
        assert (
            paper["quiz"]["id"] == quiz["quiz_id"] and paper["draft_answers"] == answers
        )
        assert await refresh() == paper
        async with pg_room.open() as (graph, _, _):
            result = (
                await apply_submission(
                    graph, pg_room.sid, dict(request_id="final", answers=answers)
                )
            ).values
        review = await refresh()
        assert review["submission"]["id"] == result["submission_id"]
        assert await refresh() == review
        app = build_app(pg_room.engine, ORIGIN, 1, graph_factory=factory)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url=ORIGIN,
                headers={"origin": ORIGIN},
            ) as client,
        ):
            assert (
                await client.post(
                    "/api/auth/login", json=dict(username="resume", password=password)
                )
            ).status_code == 204
            assert (
                await client.post(path + "/quizzes/" + paper["quiz"]["id"] + "/return")
            ).status_code == 204
            restored = await refresh()
            assert (
                restored["quiz"] is None and restored["progress"] == first["progress"]
            )
            assert len(restored["history"]) == 1
            async with pg_room.open() as (graph, _, _):
                result = await apply_action(graph, pg_room.sid, {"type": "continue"})
                assert result.values["next_segment"] == 3
            assert (await client.post(path + "/end")).status_code == 204

    pg_run(run())


def test_detail_before_first_checkpoint(students, pg_room, monkeypatch):
    from app.classroom import runner

    _, client, _, base = students
    release = False
    original = runner.start_classroom

    async def gated(*args, **kwargs):
        while not release:
            await asyncio.sleep(0.01)
        return await original(*args, **kwargs)

    monkeypatch.setattr(runner, "start_classroom", gated)
    sid = client.post(base).json()["session_id"]
    try:
        view = client.get(ROOMS + sid).json()
        assert view["operation"]["action"] == "start"
        assert view["session"]["display_stage"] == "讲解中"
        assert view["progress"]["next_segment"] == 1
        assert (
            view["messages"]
            == view["progress"]["taught_kps"]
            == view["suggestions"]
            == []
        )
    finally:
        release = True
    wait_op(pg_room, sid)


def test_return_and_repeat(students, pg_room):
    other, c, _, base = students
    sid = c.post(base).json()["session_id"]
    wait_op(pg_room, sid)
    path = ROOMS + sid

    def read():
        return c.get(path).json()

    def act(action, **kw):
        key = uuid4().hex
        r = c.post(path + "/actions", json=dict(action=action, request_id=key, **kw))
        assert r.status_code == 202, r.text
        wait_op(pg_room, sid, key)
        return read()

    first = act("quiz")["quiz"]["id"]
    old = act("submit", answers={}, quiz_id=first)
    url = path + "/quizzes/" + first
    error(other.get(url), 403, "forbidden")
    error(other.post(url + "/return"), 403, "forbidden")
    assert c.post(url + "/return").status_code == 204
    returned = read()
    assert returned["quiz"] is None and returned["submission"] is None
    assert (
        returned["progress"] == old["progress"]
        and returned["messages"] == old["messages"]
    )
    assert returned["suggestions"]
    act("ask", text="为什么？")
    assert act("continue")["progress"]["next_segment"] == 3
    second = act("quiz")["quiz"]["id"]
    assert second != first
    assert c.post(url + "/return").status_code == 204
    assert read()["quiz"]["id"] == second
    assert c.get(url).json()["submission"] == old["submission"]
    error(c.get(path + "/quizzes/" + second), 403, "forbidden")
    error(
        c.put(path + "/draft", json=dict(quiz_id=first, answers={})),
        409,
        "stage_not_allowed",
    )
    error(
        c.post(
            path + "/actions",
            json=dict(action="submit", request_id="stale", quiz_id=first, answers={}),
        ),
        409,
        "stage_not_allowed",
    )
    assert (
        c.put(path + "/draft", json=dict(quiz_id=second, answers={})).status_code == 204
    )
    final = act("submit", answers={}, quiz_id=second)
    assert [h["quiz_id"] for h in final["history"]] == [first, second]
    assert c.post(path + "/end").status_code == 204
    assert c.get(url).json()["quiz"] == old["quiz"]
    error(c.post(url + "/return"), 409, "stage_not_allowed")


def test_lecture_practice(students, pg_room, monkeypatch):
    from app.classroom import practice

    prompts = []

    async def stream(self, prompt):
        from langchain_core.messages import AIMessageChunk
        assert self.role == "lecturer"
        prompts.append(prompt)
        if len(prompts) == 2:
            raise RuntimeError("private upstream error")
        yield AIMessageChunk(content="讲师反馈")

    other, c, _, base = students
    sid = c.post(base).json()["session_id"]
    wait_op(pg_room, sid)
    path = ROOMS + sid
    before = c.get(path).json()
    mid = before["messages"][0]["id"]
    url = f"{path}/lectures/{mid}/practice"
    monkeypatch.setattr(practice, "new_llm", lambda: None)
    monkeypatch.setattr(practice.ModelClient, "astream", stream)
    hint = dict(mode="hint", request_id=uuid4().hex)
    error(other.post(url, json=hint), 403, "forbidden")
    error(c.post(url.replace(mid, str(uuid4())), json=hint), 403, "forbidden")
    for text in (" ", "a" * 1501):
        assert c.post(url, json=dict(mode="answer", request_id=uuid4().hex, text=text)).status_code == 422
    assert len(c.post(url, json=hint).json()) == 1
    assert len(c.post(url, json=hint).json()) == 1
    assert "不能透露" in prompts[0][0].content
    attempt = dict(mode="answer", request_id=uuid4().hex, text="print(items[0])")
    error(c.post(url, json=attempt), 503, "practice_failed")
    assert len(c.post(url, json=attempt).json()) == 2
    assert attempt["text"] in prompts[-1][1].content
    assert "不能给出" in prompts[-1][0].content
    for mode, text in (("answer", "第一项"), ("explain", "")):
        result = c.post(url, json=dict(mode=mode, request_id=uuid4().hex, text=text))
        assert result.status_code == 200
    assert "参考答案并分步" in prompts[-1][0].content
    after = c.get(path).json()
    assert after["progress"] == before["progress"]
    assert after["messages"][0]["practice"] == result.json()
    assert len(result.json()) == 4 and not after["history"]
    for action in ("continue", "quiz"):
        key = uuid4().hex
        assert c.post(path + "/actions", json=dict(action=action, request_id=key)).status_code == 202
        wait_op(pg_room, sid, key)
    assert not c.get(path).json()["messages"][1]["practice"]
    error(c.post(url, json=hint), 409, "stage_not_allowed")


def test_operation_logging(students, pg_room, caplog):
    caplog.set_level("INFO", logger="app")
    _, client, _, base = students
    sid = client.post(base).json()["session_id"]
    wait_op(pg_room, sid)
    path = ROOMS + sid
    body = dict(action="quiz", request_id="private")
    oid = client.post(path + "/actions", json=body).json()["operation_id"]
    wait_op(pg_room, sid, "private")
    assert client.post(path + "/actions", json=body).json()["operation_id"] == oid
    from app.core.logging import event_data
    rows = [event_data(r) for r in caplog.records if getattr(r, "event", None)]
    assert sum(r["event"] == "idempotent_hit" for r in rows) == 1
    for event in ("operation_accepted", "operation_start", "operation_end"):
        assert sum(r["event"] == event for r in rows) == 2
    assert [r["to_stage"] for r in rows if r["event"] == "stage_change"] == [
        "AWAITING_ACTION", "QUIZZING"
    ]
    assert {"classroom_operations", "classroom_messages", "questions", "quizzes"} <= {
        r["table"] for r in rows if r["event"] == "db_write"
    }
    assert "private" not in json.dumps(rows)


def test_running_operation_wins_timestamp_tie(students, pg_room):
    client, *_ = students
    sid = UUID(pg_room.sid)
    from datetime import UTC, datetime

    created = datetime.now(UTC)
    with Session(pg_room.engine) as db, db.begin():
        for i, status in [(1, "running"), (2, "completed")]:
            db.add(ClassroomOperation(
                id=UUID(int=i), session_id=sid, action="submit", status=status,
                created_at=created, request_id=str(i),
            ))
    detail = client.get(ROOMS + str(sid)).json()
    assert detail["session"]["display_stage"] == "判分中"
    assert detail["operation"]["id"] == str(UUID(int=1))


def test_lecture_audio(students, pg_room, tmp_path, monkeypatch, caplog):
    from app import tts
    from app.config import settings
    from app.core.logging import event_data

    caplog.set_level("INFO", logger="app")
    monkeypatch.setattr(settings, "data_dir", str(tmp_path))
    calls = []

    async def synth(text, settings, metrics):
        calls.append(text)
        if len(calls) == 1:
            raise TimeoutError("SECRET")
        metrics["characters"] = 4
        await asyncio.sleep(0.25)
        return b"ID3" + bytes(200)

    monkeypatch.setattr(tts, "synthesize", synth)
    other, c, _, base = students
    sid = c.post(base).json()["session_id"]
    wait_op(pg_room, sid)
    path = ROOMS + sid
    before = c.get(path).json()
    msg = before["messages"][0]
    assert msg["audio_status"] == "none"
    mid = msg["id"]
    url = f"{path}/lectures/{mid}/audio"
    error(other.post(url), 403, "forbidden")
    error(c.post(url.replace(mid, str(uuid4()))), 403, "forbidden")
    error(c.get(url), 404, "audio_missing")
    assert not calls
    error(c.post(url, json={"text": "NEVER_SEND"}), 503, "audio_failed")
    failed = c.get(path).json()
    assert failed["messages"][0] == dict(msg, audio_status="failed")
    assert failed["progress"] == before["progress"]
    with ThreadPoolExecutor(2) as pool:
        requests = [pool.submit(c.post, url) for _ in range(2)]
        for _ in range(40):
            if c.get(path).json()["messages"][0]["audio_status"] == "pending":
                break
            time.sleep(0.01)
        else:
            pytest.fail("pending not visible")
        assert all(r.result().json()["audio_status"] == "ready" for r in requests)
    assert c.get(path).json()["messages"][0] == dict(msg, audio_status="ready")
    error(other.get(url), 403, "forbidden")
    assert c.get(url, headers={"Range": "bytes=0-2"}).content == b"ID3"
    assert c.post(url).status_code == 200
    assert calls == ["讲解", "讲解"]
    audio = [event_data(r) for r in caplog.records if getattr(r, "event", "") == "tts"]
    assert [e["status"] for e in audio] == ["error", "ok"]
    assert audio[-1]["characters"] == 4
    assert "SECRET" not in str(audio)
    next((tmp_path / "audio").glob("*.mp3")).unlink()
    error(c.get(url), 404, "audio_missing")
    assert c.post(url).status_code == 200 and len(calls) == 3
    with Session(pg_room.engine) as db, db.begin():
        row = db.get(ClassroomMessage, UUID(mid))
        row.role = "assistant"
    error(c.post(url), 403, "forbidden")
    error(c.get(url), 403, "forbidden")
