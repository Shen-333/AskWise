"""课堂完整状态、引用与写操作。历史课堂只按开课时的版本读取。"""

from asyncio import to_thread
from contextlib import aclosing
from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.auth import CurrentUser, Database, require_owned_session
from app.api.session_detail import SessionDetail, assemble
from app.classroom.operations import Room
from app.classroom.runner import pending_interrupts, read_snapshot
from app.core.errors import ApiError
from app.db.models import (
    ClassroomMessage,
    ClassroomSession,
    Course,
    CourseVersion,
    DocumentChunk,
    MessageCitation,
    Question,
    Submission,
)
from app.db.repository import ClassroomRepository

router = APIRouter(prefix="/api/sessions")
chunks = APIRouter(prefix="/api/chunks")
OwnedSession = Annotated[ClassroomSession, Depends(require_owned_session)]


async def _snapshot(ops, target):
    async with ops.factory(ops.engine, target) as (graph, _):
        snap = await read_snapshot(graph, str(target.id))
    state = snap.values
    if state and (
        state.get("session_id"),
        state.get("course_id"),
        state.get("version_id"),
    ) != (str(target.id), str(target.course_id), str(target.version_id)):
        raise ApiError("forbidden")
    return snap


@router.get("/{id}")
async def detail(request: Request, room: OwnedSession, db: Database) -> SessionDetail:
    target = Room(room.id, room.course_id, room.version_id)
    owner = room.user_id
    db.close()
    ops = request.app.state.operations
    async with ops.lock(target.id):
        snap = await _snapshot(ops, target)
        return await to_thread(assemble, ops.engine, target.id, owner, snap.values)


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    answers: dict[str, str]


@router.put("/{id}/draft", status_code=204)
async def save_draft(request: Request, room: OwnedSession, db: Database, body: Draft):
    target = Room(room.id, room.course_id, room.version_id)
    db.close()
    ops = request.app.state.operations
    async with ops.lock(target.id):
        await to_thread(ops.require_idle, target)
        snap = await _snapshot(ops, target)
        if snap.values.get("stage") != "QUIZZING" or not pending_interrupts(snap):
            raise ApiError("stage_not_allowed")
        try:
            await to_thread(
                ClassroomRepository(ops.engine).save_draft, snap.values, body.answers
            )
        except ValueError as exc:
            raise ApiError("invalid_request") from exc


def _end(engine, sid, owner, submission_id):
    with Session(engine) as db, db.begin():
        room = db.scalar(
            select(ClassroomSession)
            .where(
                ClassroomSession.id == sid,
                ClassroomSession.user_id == owner,
                ClassroomSession.status == "active",
            )
            .with_for_update()
        )
        saved = db.scalar(
            select(Submission.id).where(
                Submission.session_id == sid, Submission.user_id == owner
            )
        )
        if not room or not saved or str(saved) != submission_id:
            raise ApiError("stage_not_allowed")
        room.status = "ended"
        room.ended_at = datetime.now(UTC)


@router.post("/{id}/end", status_code=204)
async def end(request: Request, room: OwnedSession, db: Database):
    target = Room(room.id, room.course_id, room.version_id)
    owner = room.user_id
    db.close()
    ops = request.app.state.operations
    async with ops.lock(target.id):
        await to_thread(ops.require_idle, target)
        snap = await _snapshot(ops, target)
        if snap.values.get("stage") != "REVIEW":
            raise ApiError("stage_not_allowed")
        await to_thread(
            _end, ops.engine, target.id, owner, snap.values.get("submission_id")
        )


class Chunk(BaseModel):
    id: UUID
    source_name: str
    heading_path: str
    content: str


@chunks.get("/{chunk_id}")
def chunk(chunk_id: UUID, session_id: UUID, user: CurrentUser, db: Database) -> Chunk:
    room = require_owned_session(session_id, user, db)
    cited = (
        select(MessageCitation.message_id)
        .join(ClassroomMessage)
        .where(
            ClassroomMessage.session_id == room.id, MessageCitation.chunk_id == chunk_id
        )
        .exists()
    )
    reviewed = (
        select(Question.id)
        .join(Submission, Submission.quiz_id == Question.quiz_id)
        .where(
            Submission.session_id == room.id,
            Submission.user_id == user.id,
            Question.chunk_id == chunk_id,
        )
        .exists()
    )
    row = db.execute(
        select(DocumentChunk, Course.title)
        .select_from(DocumentChunk)
        .join(CourseVersion)
        .join(Course)
        .where(
            DocumentChunk.id == chunk_id,
            DocumentChunk.version_id == room.version_id,
            Course.id == room.course_id,
            cited | reviewed,
        )
    ).one_or_none()
    if not row:
        raise ApiError("forbidden")
    block, title = row
    return Chunk(
        id=block.id,
        source_name=title,
        heading_path=block.heading_path,
        content=block.content,
    )


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)
    ]


class Ask(Action):
    action: Literal["ask"]
    text: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)
    ]


class Advance(Action):
    action: Literal["start", "continue", "quiz"]


class Submit(Action):
    action: Literal["submit"]
    answers: dict[str, str]


class Accepted(BaseModel):
    operation_id: UUID


@router.post("/{id}/actions", status_code=202)
async def act(
    request: Request,
    room: OwnedSession,
    db: Database,
    body: Annotated[Ask | Advance | Submit, Field(discriminator="action")],
) -> Accepted:
    target = Room(room.id, room.course_id, room.version_id)
    db.close()
    payload = body.model_dump(exclude={"action", "request_id"})
    if body.action != "submit":
        payload["type"] = body.action
    oid = await request.app.state.operations.accept(
        target, body.request_id, body.action, payload
    )
    return Accepted(operation_id=oid)


class EventStream(StreamingResponse):
    media_type = "text/event-stream"

    async def stream_response(self, send):
        # 连接可能在 yield 后、ASGI 写入期间中断，立即清理挂起的订阅。
        async with aclosing(self.body_iterator):
            await super().stream_response(send)


@router.get("/{id}/events", response_class=EventStream)
async def events(request: Request, room: OwnedSession, db: Database):
    sid = room.id
    db.close()
    return EventStream(
        request.app.state.operations.events.stream(sid),
        headers={"X-Accel-Buffering": "no"},
    )
