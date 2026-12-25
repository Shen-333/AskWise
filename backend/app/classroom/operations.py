"""单 worker 调度。只在受理动作时持锁，模型执行期间以数据库 running 标志互斥。"""

import asyncio
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4
from weakref import WeakValueDictionary

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.classroom import runner
from app.classroom.events import EventBus
from app.classroom.grading import validate_answers
from app.classroom.graph import build_graph
from app.classroom.lecture import LectureResources
from app.classroom.prompts.assistant import Summary
from app.classroom.schemas import QuizOutput
from app.core.errors import ApiError
from app.core.logging import (
    checkpoint_write, emit, operation, operation_context, stage_change,
)
from app.db.models import ClassroomOperation as Operation
from app.db.models import ClassroomSession, CourseVersion, Quiz, Submission
from app.db.repository import ClassroomRepository
from app.llm.client import ModelClient, new_llm
from app.rag.ingest import load_course

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Room:
    id: UUID
    course_id: UUID
    version_id: UUID


def timeout_notice():
    from langgraph.config import get_stream_writer

    get_stream_writer()({
        "event": "notice",
        "data": {"code": "timeout_retry", "text": "模型响应超时，正在自动重试…"},
    })


def real_graph(engine, room, saver):
    with Session(engine) as db:
        version = db.get(CourseVersion, room.version_id)
        folder = Path(version.source_path).parent.name
    data = load_course(Path(__file__).resolve().parents[3] / "courses" / folder)
    if (data.course_id, data.version_id) != (room.course_id, room.version_id):
        raise ValueError("课堂教材版本不匹配")
    model = new_llm()
    codes = [kp.id for kp in data.course.knowledge_points]
    graph = build_graph(
        ModelClient(model, "lecturer", 600, on_timeout_retry=timeout_notice),
        ModelClient(model, "assistant", 400, on_timeout_retry=timeout_notice),
        ModelClient(model, "examiner", 1800, schema=QuizOutput, on_timeout_retry=timeout_notice),
        codes,
        saver,
        lecture_resources=LectureResources(data),
        repository=ClassroomRepository(engine),
        summarizer=ModelClient(model, "summary", 200, schema=Summary),
    )
    return graph, len(codes)


class LoggedSaver(AsyncPostgresSaver):
    """以保存器调用为单位，覆盖检查点和节点中间写入。"""

    async def aput(self, *args, **kwargs):
        with checkpoint_write("checkpoints"):
            return await super().aput(*args, **kwargs)

    async def aput_writes(self, *args, **kwargs):
        with checkpoint_write("checkpoint_writes"):
            return await super().aput_writes(*args, **kwargs)


@asynccontextmanager
async def open_graph(engine, room):
    url = engine.url.set(drivername="postgresql").render_as_string(hide_password=False)
    async with LoggedSaver.from_conn_string(url) as saver:
        yield await asyncio.to_thread(real_graph, engine, room, saver)


def check_action(snapshot, action, payload):
    """返回是否继续执行上次失败的节点。只允许原动作、原内容重试。"""
    state = snapshot.values
    if not runner.pending_interrupts(snapshot):
        if not state and action == "start":
            return False
        node = snapshot.next
        if node == ("lecture",):
            expected = "start" if not state.get("taught_kps") else "continue"
            if action == expected:
                return True
        if action == "ask" and node == ("answer",) and state.get("action") == payload:
            return True
        if action == "quiz" and node in (("generate_quiz",), ("save_quiz",)):
            return True
        if (
            action == "submit"
            and node in (("grade",), ("save_submission",))
            and payload["answers"] == state.get("submitted_answers")
        ):
            return True
        raise ApiError("stage_not_allowed")
    stage = state.get("stage")
    if stage == "QUIZZING" and action == "submit":
        try:
            validate_answers(state["quiz_draft"], payload["answers"])
        except ValueError as exc:
            raise ApiError("invalid_request") from exc
        return False
    if stage == "AWAITING_ACTION":
        if (
            action == "ask"
            or (
                action == "continue"
                and state["next_segment"] <= state["total_segments"]
            )
            or (action == "quiz" and state["taught_kps"])
        ):
            return False
    raise ApiError("stage_not_allowed")


class Operations:
    def __init__(self, engine, factory=open_graph):
        self.engine = engine
        self.factory = factory
        self.locks = WeakValueDictionary()
        self.tasks = set()
        self.events = EventBus()

    def lock(self, sid):
        return self.locks.setdefault(sid, asyncio.Lock())

    def _lookup(self, room, request_id):
        with Session(self.engine) as db:
            existing = db.scalar(
                select(Operation.id).where(
                    Operation.session_id == room.id, Operation.request_id == request_id
                )
            )
            if existing:
                return existing
            self._check_idle(db, room)

    def require_idle(self, room):
        with Session(self.engine) as db:
            self._check_idle(db, room)

    @staticmethod
    def _check_idle(db, room):
        if db.get(ClassroomSession, room.id).status != "active":
            raise ApiError("stage_not_allowed")
        if db.scalar(
            select(Operation.id).where(
                Operation.session_id == room.id, Operation.status == "running"
            )
        ):
            raise ApiError("operation_in_progress")

    def _insert(self, room, request_id, action, oid):
        with operation_context(room.id, oid, action), Session(self.engine) as db:
            db.add(
                Operation(
                    id=oid,
                    session_id=room.id,
                    request_id=request_id,
                    action=action,
                    status="running",
                )
            )
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                existing = self._lookup(room, request_id)
                if not existing:
                    raise
                return existing

    async def accept(self, room, request_id, action, payload):
        async with self.lock(room.id):
            existing = await asyncio.to_thread(self._lookup, room, request_id)
            if existing:
                with operation_context(room.id, existing, action):
                    emit("idempotent_hit")
                return existing
            async with self.factory(self.engine, room) as (graph, _):
                snap = await runner.read_snapshot(graph, str(room.id))
                if action == "submit":
                    quiz_id = payload.pop("quiz_id", None)
                    if (quiz_id or snap.values.get("returned_quiz_id")) and str(
                        quiz_id
                    ) != snap.values.get("quiz_id"):
                        raise ApiError("stage_not_allowed")
                retry = check_action(snap, action, payload)
            oid = uuid4()
            existing = await asyncio.to_thread(
                self._insert, room, request_id, action, oid
            )
            if existing:
                with operation_context(room.id, existing, action):
                    emit("idempotent_hit")
                return existing
            self.schedule(room, oid, action, payload, retry)
            return oid

    def schedule(self, room, oid, action, payload, retry=False):
        with operation_context(room.id, oid, action):
            emit("operation_accepted", status="running")
        channel = self.events.start(room.id, oid, action)
        task = asyncio.create_task(
            self._execute(room, oid, action, payload, retry, channel)
        )
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def _finish(self, oid, status):
        with Session(self.engine) as db, db.begin():
            db.execute(
                update(Operation).where(Operation.id == oid).values(status=status)
            )

    async def _execute(self, room, oid, action, payload, retry, channel):
        with operation(room.id, oid, action) as result:
            await self._run_operation(room, oid, action, payload, retry, channel, result)

    async def _run_operation(self, room, oid, action, payload, retry, channel, result):
        callbacks = dict(on_event=channel.on_event, on_update=channel.on_update)
        stage = {"start": "NOT_STARTED", "submit": "QUIZZING"}.get(
            action, "AWAITING_ACTION"
        )
        status = "failed"
        sid = str(room.id)
        try:
            async with self.factory(self.engine, room) as (graph, total):
                if retry:
                    snap = await runner.retry_pending_node(graph, sid, **callbacks)
                elif action == "start":
                    snap = await runner.start_classroom(
                        graph,
                        sid,
                        str(room.course_id),
                        str(room.version_id),
                        total,
                        **callbacks,
                    )
                elif action == "submit":
                    snap = await runner.apply_submission(
                        graph, sid, dict(payload, request_id=str(oid)), **callbacks
                    )
                else:
                    snap = await runner.apply_action(graph, sid, payload, **callbacks)
                stage_change(stage, snap.values["stage"])
                stage = snap.values["stage"]
                if not snap.values.get("quiz_error"):
                    status = "completed"
                else:
                    result["error_code"] = "quiz_unavailable"
        except Exception as exc:
            result["error_code"] = type(exc).__name__
            logger.error("课堂操作失败 op=%s error=%s", oid, type(exc).__name__)
        finally:
            result["status"] = status
            # 与下次受理共用临界区，终态提交后才能关闭当前通道。
            async with self.lock(room.id):
                try:
                    await asyncio.to_thread(self._finish, oid, status)
                except Exception as exc:
                    result.update(status="failed", error_code="terminal_write_failed")
                    self.events.abort(room.id)
                    logger.error(
                        "操作终态写入失败 op=%s error=%s", oid, type(exc).__name__
                    )
                else:
                    self.events.finish(room.id, stage, status)

    async def close(self):
        tasks = list(self.tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def _interrupted(self):
        with Session(self.engine) as db, db.begin():
            interrupted = db.execute(
                update(Operation)
                .where(Operation.status == "running")
                .values(status="failed")
                .returning(Operation.session_id, Operation.id, Operation.action)
            ).all()
            rows = db.execute(
                select(
                    ClassroomSession.id,
                    ClassroomSession.course_id,
                    ClassroomSession.version_id,
                )
                .join(Operation)
                .where(
                    ClassroomSession.status == "active", Operation.status == "failed"
                )
                .distinct()
            )
            rooms = [Room(*row) for row in rows]
        for sid, oid, action in interrupted:
            with operation_context(sid, oid, action):
                emit("operation_end", status="failed", error_code="server_restart")
        return rooms

    def _matches(self, room, snap):
        state = snap.values
        if (
            state.get("session_id"),
            state.get("course_id"),
            state.get("version_id"),
        ) != tuple(map(str, (room.id, room.course_id, room.version_id))):
            return False
        with Session(self.engine) as db:
            quiz = db.scalar(
                select(Quiz).where(
                    Quiz.session_id == room.id, Quiz.returned_at.is_(None)
                )
            )
            if snap.next == ("save_quiz",):
                return quiz is not None and quiz.op_id == state.get("quiz_op_id")
            if (
                snap.next == ("save_submission",)
                and quiz
                and str(quiz.id) == state.get("quiz_id")
            ):
                return (
                    db.scalar(
                        select(Submission.id).where(
                            Submission.quiz_id == quiz.id,
                            Submission.op_id == state.get("submission_request_id"),
                        )
                    )
                    is not None
                )
            return False

    async def recover(self):
        for room in await asyncio.to_thread(self._interrupted):
            async with self.factory(self.engine, room) as (graph, _):
                snap = await runner.read_snapshot(graph, str(room.id))
                if not runner.pending_interrupts(snap) and await asyncio.to_thread(
                    self._matches, room, snap
                ):
                    with operation(room.id, uuid4(), "recover"):
                        saved = await runner.resume_pending_save(graph, str(room.id))
                        stage_change(snap.values.get("stage"), saved.values["stage"])
