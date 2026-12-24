"""课堂基础信息。历史课堂只按开课时的版本读取。"""

from contextlib import aclosing
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import select

from app.api.auth import Database, require_owned_session
from app.classroom.operations import Room
from app.db.models import ClassroomSession, Course, CourseVersion

router = APIRouter(prefix="/api/sessions")
OwnedSession = Annotated[ClassroomSession, Depends(require_owned_session)]


class SessionInfo(BaseModel):
    id: UUID
    course_id: UUID
    course_title: str
    version_id: UUID
    version_no: str
    status: Literal["active", "ended"]
    created_at: datetime


class SessionDetail(BaseModel):
    session: SessionInfo


@router.get("/{id}")
def detail(room: OwnedSession, db: Database) -> SessionDetail:
    title, version = db.execute(
        select(Course.title, CourseVersion.version_no)
        .join(CourseVersion)
        .where(Course.id == room.course_id, CourseVersion.id == room.version_id)
    ).one()
    return SessionDetail(
        session=SessionInfo(
            id=room.id,
            course_id=room.course_id,
            course_title=title,
            version_id=room.version_id,
            version_no=version,
            status=room.status,
            created_at=room.created_at,
        )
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
