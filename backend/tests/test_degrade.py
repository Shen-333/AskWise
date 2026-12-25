"""4.7 固定响应 + 真实图、业务数据库、事件转换和公开读模型。"""

import asyncio
import json
import logging
from pathlib import Path
from uuid import UUID, uuid4, uuid5

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.orm import Session

from app.api.session_detail import assemble
from app.classroom.events import Channel
from app.classroom.examiner import exam_lessons
from app.classroom.graph import build_graph
from app.classroom.lecture import LectureResources
from app.classroom.llm_mock import MockChatModel
from app.classroom.operations import timeout_notice
from app.classroom.runner import apply_action, apply_submission, return_to_lesson, start_classroom
from app.classroom.schemas import QuizOutput
from app.core.logging import operation
from app.db.models import ClassroomMessage, ClassroomSession, Quiz, Submission
from app.db.repository import ClassroomRepository
from app.llm.client import ModelClient
from app.rag.ingest import _save_course, load_course
from app.rag.retriever import Hit

DATA = load_course(Path(__file__).resolve().parents[2] / "courses/python-list-dict-v2")
CODES = [p.id for p in DATA.course.knowledge_points]
pytestmark = pytest.mark.asyncio


def lecture(i):
    point = DATA.course.knowledge_points[i]
    block = next(b for b in DATA.chunks if b.heading == point.name)
    code = block.content.split("```python")[1].split("```")[0]
    return f"```python{code}```\n{DATA.presets.lectures[i].text} [1]\n思考题：未讲问题"


class Room:
    def __init__(self, pg, failure):
        self.pg = pg
        self.sid = pg.sid
        self.empty = False
        with Session(pg.engine) as db, db.begin():
            _save_course(db, DATA)
            room = db.get(ClassroomSession, UUID(pg.sid))
            room.version_id = DATA.version_id
            self.owner = room.user_id

        def client(role, responses, schema=None):
            fault = "bad_format" if failure == "format" else "timeout"
            broken = failure == role or (role == "examiner" and failure == "format")
            model = MockChatModel(
                role=role, responses=responses, faults={1: fault, 2: fault} if broken else {}
            )
            self.bots[role] = model
            return ModelClient(model, role, 600, schema=schema, on_timeout_retry=timeout_notice)

        self.bots = {}
        texts = [lecture(i) for i in range(5)]
        if failure == "missing_citation":
            texts[2] = texts[2].replace(" [1]", "")
        if failure == "lecturer":
            texts.pop(0)
        self.repo = ClassroomRepository(pg.engine)
        self.graph = build_graph(
            client("lecturer", texts), client("assistant", []),
            client("examiner", [], QuizOutput), CODES, InMemorySaver(),
            lecture_resources=LectureResources(DATA, self.search),
            summarizer=MockChatModel(), repository=self.repo,
        )

    async def search(self, *, kp_ids, **kwargs):
        if self.empty:
            return []
        points = {p.name: p.id for p in DATA.course.knowledge_points}
        return [
            Hit(str(uuid5(DATA.version_id, str(b.seq))), points[b.heading],
                b.heading, b.content, 0.2)
            for b in DATA.chunks if points[b.heading] in kp_ids
        ]

    async def act(self, action):
        channel = Channel(uuid4(), action)
        queue = asyncio.Queue()
        channel.queues.add(queue)
        args = dict(on_update=channel.on_update, on_event=channel.on_event)
        with operation(self.sid, uuid4(), action):
            if action == "start":
                snap = await start_classroom(
                    self.graph, self.sid, str(DATA.course_id), str(DATA.version_id), 5, **args
                )
            else:
                payload = {"type": action}
                if action == "ask":
                    payload["text"] = "学生问题"
                snap = await apply_action(self.graph, self.sid, payload, **args)
        self.state = snap.values
        self.events = []
        while not queue.empty():
            self.events.append(json.loads(queue.get_nowait().decode().split("data: ")[1]))
        self.notices = [e["code"] for e in self.events if "code" in e]
        return assemble(self.pg.engine, UUID(self.sid), self.owner, self.state)


@pytest.mark.parametrize("failure", ["lecturer", "missing_citation"])
async def test_lecture(pg_room, failure, caplog):
    r = Room(pg_room, failure)
    detail = await r.act("start")
    i = 0
    if failure == "missing_citation":
        await r.act("continue")
        detail = await r.act("continue")
        i = 2
        assert any(getattr(e, "error_code", "") == failure for e in caplog.records)
    else:
        assert r.bots["lecturer"].call_count == 2
        assert r.notices[0] == "timeout_retry"
    assert r.notices[-1] == "teaching_fallback"
    assert any("预置讲义" in e.get("text", "") for e in r.events)
    saved = pg_room.rows(ClassroomMessage)[-1]
    assert saved["origin"] == detail.messages[-1].origin == "preset"
    assert DATA.presets.lectures[i].text in saved["content"]
    assert detail.messages[-1].citations and r.state["stage"] == "AWAITING_ACTION"
    assert (await r.act("continue")).progress.next_segment == i + 3


@pytest.mark.parametrize("failure", ["empty", "assistant"])
async def test_answer(pg_room, failure):
    r = Room(pg_room, failure)
    await r.act("start")
    r.empty = failure == "empty"
    msg = (await r.act("ask")).messages[-1]
    assert r.notices[-1] == "teaching_fallback"
    if r.empty:
        assert "依据不足" in msg.content and msg.citations
        assert msg.origin == "insufficient" and not r.bots["assistant"].call_count
    else:
        assert r.notices[0] == "timeout_retry" and r.bots["assistant"].call_count == 2
        assert "稍后再试" in msg.content and msg.origin == "error"
    assert pg_room.rows(ClassroomMessage)[-1]["origin"] == msg.origin
    assert r.state["stage"] == "AWAITING_ACTION"
    r.empty = False
    assert (await r.act("continue")).progress.taught_kps == ["kp1", "kp2"]
    # 模拟较早讲义被六条最近消息挤出后从数据库恢复。
    lessons = await exam_lessons({**r.state, "recent_messages": []}, r.repo)
    assert set(lessons) == {"kp1", "kp2"}
    assert all("未讲问题" not in s and "学生问题" not in s for s in lessons.values())


@pytest.mark.parametrize("failure", ["examiner", "format"])
async def test_short_quiz(pg_room, failure, caplog):
    caplog.set_level(logging.WARNING)
    r = Room(pg_room, failure)
    await r.act("start")
    detail = await r.act("quiz")
    assert r.bots["examiner"].call_count == 2
    assert r.notices == (["timeout_retry"] if failure == "examiner" else []) + ["preset_quiz"]
    assert any(getattr(e, "fallback_to", "") == "preset_quiz" for e in caplog.records)
    assert pg_room.rows(Quiz)[0]["origin"] == detail.quiz.origin == "preset"
    assert r.state["stage"] == "QUIZZING"
    (question,) = detail.quiz.questions
    assert question.kp_id == "kp1"
    public = next(e for e in r.events if "questions" in e)
    for item in [public["questions"][0], question.model_dump()]:
        assert not {"answer", "explanation", "chunk_id"} & item.keys()
    assert "answer" not in r.state["quiz_draft"][0]
    answers = {str(question.id): DATA.presets.questions[0].answer}
    snap = await apply_submission(r.graph, r.sid, dict(request_id=uuid4().hex, answers=answers))
    assert snap.values["stage"] == "REVIEW"
    saved = pg_room.rows(Submission)[0]
    assert saved["total"] == saved["score"] == 1
    await return_to_lesson(r.graph, r.sid, str(detail.quiz.id))
    assert (await r.act("continue")).progress.next_segment == 3



async def test_search_timeout_fallbacks(pg_room, monkeypatch):
    async def timed_out(self, **kwargs):
        raise TimeoutError()

    monkeypatch.setattr(Room, "search", timed_out)
    room = Room(pg_room, None)
    assert (await room.act("start")).messages[-1].origin == "preset"
    msg = (await room.act("ask")).messages[-1]
    assert msg.origin == "error" and "稍后再试" in msg.content
    assert room.state["stage"] == "AWAITING_ACTION"
    paper = (await room.act("quiz")).quiz
    assert paper.origin == "preset" and room.state["stage"] == "QUIZZING"
    assert all(bot.call_count == 0 for bot in room.bots.values())
    snap = await apply_submission(room.graph, room.sid, dict(request_id=uuid4().hex, answers={}))
    assert snap.values["stage"] == "REVIEW"
