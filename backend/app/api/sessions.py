"""课堂基础信息。历史课堂只按开课时的版本读取。"""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select

from app.api.auth import Database, require_owned_session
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
