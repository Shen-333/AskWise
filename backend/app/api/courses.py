"""课程目录及开课入口。只有已发布版本可供新课堂使用。"""

from asyncio import to_thread
from uuid import UUID, uuid4

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.api.auth import CurrentUser, Database
from app.classroom.operations import Room
from app.core.logging import operation_context
from app.core.errors import ApiError
from app.db.models import (
    ClassroomOperation,
    ClassroomSession,
    Course,
    CourseVersion,
    KnowledgePoint,
)

router = APIRouter(prefix="/api/courses")
PUBLISHED_VERSION = "v2"


class Topic(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    code: str
    seq: int
    name: str


class CourseCard(BaseModel):
    id: UUID
    slug: str
    title: str
    description: str
    goal: list[str]
    estimated_minutes: int
    version_id: UUID
    version_no: str
    knowledge_points: list[Topic]


class SessionRef(BaseModel):
    session_id: UUID


@router.get("")
def courses(user: CurrentUser, db: Database) -> list[CourseCard]:
    published = db.execute(
        select(Course, CourseVersion)
        .join(CourseVersion)
        .where(CourseVersion.version_no == PUBLISHED_VERSION)
        .order_by(Course.slug)
    ).all()
    topics = {course.id: [] for course, _ in published}
    for point in db.scalars(
        select(KnowledgePoint)
        .where(KnowledgePoint.course_id.in_(topics.keys()))
        .order_by(KnowledgePoint.seq)
    ):
        topics[point.course_id].append(point)
    return [
        CourseCard(
            id=course.id,
            slug=course.slug,
            title=course.title,
            description=course.description,
            goal=course.goal,
            estimated_minutes=course.estimated_minutes,
            version_id=version.id,
            version_no=version.version_no,
            knowledge_points=topics[course.id],
        )
        for course, version in published
    ]


@router.post("/{course_id}/sessions", status_code=201)
async def create_session(
    request: Request, course_id: UUID, user: CurrentUser, db: Database
) -> SessionRef:
    room, oid = await to_thread(_create_room, db, user.id, course_id)
    request.app.state.operations.schedule(room, oid, "start", {})
    return SessionRef(session_id=room.id)


def _create_room(db, user_id, course_id):
    version_id = db.scalar(
        select(CourseVersion.id).where(
            CourseVersion.course_id == course_id,
            CourseVersion.version_no == PUBLISHED_VERSION,
        )
    )
    if version_id is None:
        raise ApiError("course_not_found")
    session_id, oid = uuid4(), uuid4()
    with operation_context(session_id, oid, "start"):
        return _insert_room(db, user_id, course_id, version_id, session_id, oid)


def _insert_room(db, user_id, course_id, version_id, session_id, oid):
    db.add(
        ClassroomSession(
            id=session_id, user_id=user_id, course_id=course_id, version_id=version_id
        )
    )
    try:
        db.flush()
        db.add(
            ClassroomOperation(
                id=oid,
                session_id=session_id,
                request_id=str(oid),
                action="start",
                status="running",
            )
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        diag = getattr(exc.orig, "diag", None)
        if getattr(diag, "constraint_name", None) != "one_active_session_per_course":
            raise
        raise ApiError("active_session_exists") from exc
    return Room(session_id, course_id, version_id), oid


@router.get("/{course_id}/sessions/current")
def current_session(
    course_id: UUID, user: CurrentUser, db: Database
) -> SessionRef | None:
    if db.get(Course, course_id) is None:
        raise ApiError("course_not_found")
    session_id = db.scalar(
        select(ClassroomSession.id).where(
            ClassroomSession.course_id == course_id,
            ClassroomSession.user_id == user.id,
            ClassroomSession.status == "active",
        )
    )
    return SessionRef(session_id=session_id) if session_id else None
