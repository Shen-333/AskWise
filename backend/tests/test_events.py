"""事件总线及本机 Uvicorn 断流重连测试。"""

import asyncio
import json
import socket
import threading
import time
from contextlib import asynccontextmanager, contextmanager
from uuid import UUID, uuid4, uuid5

import httpx
import pytest
import uvicorn
from langchain_core.messages import AIMessageChunk
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from sqlalchemy.orm import Session

from app.api.sessions import EventStream
from app.classroom.events import EventBus
from app.classroom.graph import build_graph
from app.classroom.lecture import LectureResources
from app.classroom.llm_mock import MockChatModel
from app.core.security import hash_password
from app.db.models import (
    ClassroomMessage,
    ClassroomOperation,
    ClassroomSession,
    Question,
    User,
)
from app.db.repository import ClassroomRepository
from app.llm.client import ModelClient
from app.main import build_app
from app.rag.retriever import Hit


def unpack(raw):
    name, data, empty = raw.decode().split("\n", 2)
    assert name.startswith("event: ") and data.startswith("data: ") and empty == "\n"
    return name[7:], json.loads(data[6:])


def emit(ch, event, **fields):
    ch.on_event(dict(event=event, data=dict(message_id="m", **fields)))


@pytest.mark.asyncio
async def test_atomic_snapshot_thread_delivery_isolation_and_completion():
    bus = EventBus()
    sid, oid = uuid4(), uuid4()
    ch = bus.start(sid, oid, "ask")
    first = bus.stream(sid)
    assert unpack(await anext(first)) == ("op_started", dict(id=str(oid), action="ask"))
    emit(ch, "msg_start", role="assistant")
    emit(ch, "msg_delta", text="旧")
    emit(ch, "snapshot", text="首行\n")
    second = bus.stream(sid)
    await anext(second)
    await asyncio.to_thread(emit, ch, "msg_delta", text="新")
    assert unpack(await anext(second)) == (
        "snapshot",
        dict(message_id="m", role="assistant", text="首行\n"),
    )
    assert unpack(await anext(second)) == ("msg_delta", dict(message_id="m", text="新"))
    assert [unpack(await anext(first))[0] for _ in range(4)] == [
        "msg_start",
        "msg_delta",
        "snapshot",
        "msg_delta",
    ]
    other = uuid4()
    bus.start(other, uuid4(), "quiz")
    bus.finish(other, "QUIZZING", "completed")
    emit(
        ch,
        "msg_end",
        role="assistant",
        origin="model",
        citations=[dict(number=1, chunk_id="c", heading_path="课", private="secret")],
        kp_id="kp1",
    )
    bus.finish(sid, "AWAITING_ACTION", "completed")
    for stream in (first, second):
        end, stage = [unpack(raw) async for raw in stream]
        assert end == (
            "msg_end",
            dict(
                message_id="m",
                role="assistant",
                origin="model",
                kp_id="kp1",
                citations=[dict(number=1, chunk_id="c", heading_path="课")],
            ),
        )
        assert stage == ("stage", dict(stage="AWAITING_ACTION", status="completed"))
    assert [unpack(raw) async for raw in bus.stream(sid)] == [stage]
    assert not ch.queues and not bus.active


@pytest.mark.asyncio
async def test_slow_client_ping_and_cancel():
    bus = EventBus(capacity=1, heartbeat=0.01)
    sid = uuid4()
    ch = bus.start(sid, uuid4(), "ask")
    slow, fast = bus.stream(sid), bus.stream(sid)
    await anext(slow)
    await anext(fast)
    assert unpack(await anext(fast)) == ("ping", {})
    emit(ch, "msg_start", role="assistant")
    await anext(fast)
    emit(ch, "msg_delta", text="a")
    assert [item async for item in slow] == []
    assert unpack(await anext(fast))[1]["text"] == "a"
    waiting = asyncio.create_task(anext(fast))
    await asyncio.sleep(0)
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    assert not ch.queues
    bus.abort(sid)
    assert not bus.active


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [TimeoutError, OSError])
async def test_send_failure_removes_queue(error):
    bus = EventBus()
    sid = uuid4()
    ch = bus.start(sid, uuid4(), "continue")

    async def fail_send(message):
        if message["type"] == "http.response.body":
            assert ch.queues
            raise error()

    with pytest.raises(error):
        await EventStream(bus.stream(sid)).stream_response(fail_send)
    assert not ch.queues
    assert bus.active[sid] is ch
    bus.finish(sid, "AWAITING_ACTION", "completed")


@pytest.mark.asyncio
async def test_public_paper_and_safe_failure():
    bus = EventBus()
    sid = uuid4()
    ch = bus.start(sid, uuid4(), "quiz")
    stream = bus.stream(sid)
    await anext(stream)
    q = dict(
        id="real-id",
        stem="只填数字 items[___]",
        kp_id="kp1",
        type="fill_blank",
        options=[],
        answer="secret",
        explanation="secret",
        chunk_id="secret",
    )
    ch.on_update("generate_quiz", dict(quiz_draft=[q]))
    ch.on_update(
        "save_quiz", dict(quiz_id="quiz", quiz_origin="preset", quiz_draft=[q])
    )
    bus.finish(sid, "QUIZZING", "completed")
    notice, quiz, stage = [unpack(raw) async for raw in stream]
    assert notice[1]["code"] == "preset_quiz"
    assert quiz == (
        "quiz_ready",
        dict(
            id="quiz",
            origin="preset",
            questions=[
                dict(
                    id=q["id"],
                    seq=1,
                    stem=q["stem"],
                    kp_id="kp1",
                    type="fill_blank",
                    options=[],
                )
            ],
        ),
    )
    assert stage[1]["stage"] == "QUIZZING"
    ch = bus.start(sid, uuid4(), "submit")
    stream = bus.stream(sid)
    await anext(stream)
    emit(ch, "notice", code="invalid_output:secret", text="预置讲义")
    bus.finish(sid, "QUIZZING", "failed")
    frames = [unpack(raw) async for raw in stream]
    assert "secret" not in str(frames)
    assert frames[-2][1]["code"] == "operation_failed"
    assert frames[-1] == ("stage", dict(stage="QUIZZING", status="failed"))


@contextmanager
def serve(app):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                loop="asyncio:SelectorEventLoop",
                access_log=False,
                log_level="error",
                ws="none",
            )
        )
        worker = threading.Thread(
            target=server.run, kwargs={"sockets": [sock]}, daemon=True
        )
        worker.start()
        try:
            for _ in range(500):
                if server.started:
                    break
                time.sleep(0.01)
            assert server.started
            yield "http://127.0.0.1:" + str(sock.getsockname()[1])
        finally:
            server.should_exit = True
            worker.join(8)
            assert not worker.is_alive()


def frames(response):
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-store"
    lines = response.iter_lines()
    for line in lines:
        data = next(lines)
        assert next(lines) == ""
        yield unpack((line + "\n" + data + "\n\n").encode())


def test_live_reconnect_and_quiz(pg_room, monkeypatch):
    data = pg_room.data
    gates = [threading.Event() for _ in range(3)]
    prefix = "示例\n"
    suffix = "```python\nprint(1)\n```\n讲解。[1]"

    async def pause(index):
        async with asyncio.timeout(10):
            while not gates[index].is_set():
                await asyncio.sleep(0.01)

    class Lecturer:
        async def astream(self, prompt):
            yield AIMessageChunk(content=prefix)
            await pause(1)
            yield AIMessageChunk(content=suffix)

    async def search(**kwargs):
        if kwargs["top_k"] != 3:
            await pause(2)
            return []
        chunk = data.chunks[0]
        return [
            Hit(
                str(uuid5(data.version_id, "1")),
                "kp1",
                chunk.heading,
                chunk.content,
                0.3,
            )
        ]

    @asynccontextmanager
    async def factory(engine, room):
        async with AsyncPostgresSaver.from_conn_string(pg_room.dsn) as saver:
            await saver.setup()
            graph = build_graph(
                Lecturer(),
                MockChatModel(),
                ModelClient(MockChatModel(), "examiner", 1800),
                [p.id for p in data.course.knowledge_points],
                saver,
                repository=ClassroomRepository(engine),
                lecture_resources=LectureResources(data, search),
            )
            yield graph, 5

    from app.classroom import runner

    original = runner.start_classroom

    async def gated(*args, **kwargs):
        await pause(0)
        return await original(*args, **kwargs)

    monkeypatch.setattr(runner, "start_classroom", gated)
    password = uuid4().hex
    with Session(pg_room.engine) as db, db.begin():
        owner = db.get(User, db.get(ClassroomSession, UUID(pg_room.sid)).user_id)
        owner.username = "a"
        owner.password_hash = hash_password(password)
        db.add(User(username="b", password_hash=owner.password_hash))
    origin = "http://localhost:5173"
    app = build_app(pg_room.engine, origin, 1, graph_factory=factory)
    path = f"/api/sessions/{pg_room.sid}"
    url = path + "/events"
    with (
        serve(app) as base,
        httpx.Client(
            base_url=base, headers={"origin": origin}, trust_env=False
        ) as client,
    ):
        for name, code in [("b", 401), ("a", 403)]:
            denied = client.get(url)
            assert denied.status_code == code and "event:" not in denied.text
            assert (
                client.post(
                    "/api/auth/login", json=dict(username=name, password=password)
                ).status_code
                == 204
            )
        result = client.post(
            path + "/actions", json=dict(action="start", request_id="first")
        )
        assert result.status_code == 202
        with client.stream("GET", url) as response:
            events = frames(response)
            assert next(events) == (
                "op_started",
                dict(action="start", id=result.json()["operation_id"]),
            )
            gates[0].set()
            kind, start = next(events)
            assert kind == "msg_start" and start["role"] == "lecturer"
            assert next(events) == (
                "msg_delta",
                dict(message_id=start["message_id"], text=prefix),
            )
        with client.stream("GET", url) as response:
            events = frames(response)
            assert next(events)[0] == "op_started"
            assert next(events) == ("snapshot", dict(**start, text=prefix))
            gates[1].set()
            delta, end, stage = list(events)
            assert delta == (
                "msg_delta",
                dict(message_id=start["message_id"], text=suffix),
            )
            assert end[0] == "msg_end" and end[1]["citations"][0]["number"] == 1
            assert stage == ("stage", dict(stage="AWAITING_ACTION", status="completed"))
            assert pg_room.rows(ClassroomOperation)[0].status == "completed"
            assert pg_room.rows(ClassroomMessage)[0].content == prefix + suffix
        with client.stream("GET", url) as response:
            assert list(frames(response)) == [stage]
        assert (
            client.post(
                path + "/actions", json=dict(action="quiz", request_id="quiz")
            ).status_code
            == 202
        )
        with client.stream("GET", url) as response:
            events = frames(response)
            assert next(events)[0] == "op_started"
            gates[2].set()
            remaining = list(events)
            assert [kind for kind, _ in remaining] == ["notice", "quiz_ready", "stage"]
            assert "answer" not in str(remaining) and "explanation" not in str(
                remaining
            )
            assert [q["id"] for q in remaining[1][1]["questions"]] == [
                str(q.id) for q in pg_room.rows(Question)
            ]
            assert remaining[-1][1]["stage"] == "QUIZZING"
