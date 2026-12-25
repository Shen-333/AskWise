"""课堂公开读模型。历史取自业务表，检查点只提供进度和阶段。"""

import json
from collections import defaultdict
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.courses import Topic
from app.classroom.practice import PracticeTurn, split_lecture
from app.classroom.quiz_validation import public_questions
from app.core.errors import ApiError
from app.db.models import (
    ClassroomMessage,
    ClassroomOperation,
    ClassroomSession,
    Course,
    CourseVersion,
    DocumentChunk,
    KnowledgePoint,
    MessageCitation,
    Quiz,
    Submission,
)
from app.db.repository import ClassroomRepository


class SessionInfo(BaseModel):
    id: UUID
    course_id: UUID
    course_title: str
    version_id: UUID
    version_no: str
    status: Literal["active", "ended"]
    display_stage: str
    created_at: datetime
    updated_at: datetime
    ended_at: datetime | None


class OperationInfo(BaseModel):
    id: UUID
    action: str
    status: str


class Citation(BaseModel):
    number: int
    chunk_id: UUID
    heading_path: str


class Message(BaseModel):
    id: UUID
    seq: int
    role: str
    content: str
    origin: str
    segment: int | None
    kp_id: str | None
    citations: list[Citation]
    audio_status: Literal["none", "pending", "ready", "failed"]
    thought: str | None = None
    practice: list[PracticeTurn] = Field(default_factory=list)


class Progress(BaseModel):
    next_segment: int
    total_segments: int
    taught_kps: list[str]
    knowledge_points: list[Topic]


class PublicQuestion(BaseModel):
    id: UUID
    seq: int
    type: str
    stem: str
    options: list[dict[str, str]]
    kp_id: str


class ReviewedQuestion(PublicQuestion):
    answer: str
    explanation: str
    chunk_id: UUID


class Paper(BaseModel):
    id: UUID
    origin: str
    questions: list[ReviewedQuestion | PublicQuestion]


class Result(BaseModel):
    id: UUID
    score: int
    total: int
    answers: dict[str, str]
    wrong_question_ids: list[str]
    wrong_kps: list[str]


class Attempt(BaseModel):
    quiz_id: UUID
    score: int
    total: int
    created_at: datetime


class Review(BaseModel):
    quiz: Paper
    submission: Result


class SessionDetail(BaseModel):
    history: list[Attempt]
    session: SessionInfo
    operation: OperationInfo | None
    messages: list[Message]
    progress: Progress
    quiz: Paper | None
    submission: Result | None
    draft_answers: dict[str, str]
    suggestions: list[str]


RUNNING = {
    "start": "讲解中",
    "continue": "讲解中",
    "ask": "答疑中",
    "quiz": "出题中",
    "submit": "判分中",
}


@lru_cache(maxsize=1)
def _prompts():
    path = (
        Path(__file__).resolve().parents[3]
        / "courses/python-list-dict-v2/suggestions.json"
    )
    return json.loads(path.read_text(encoding="utf8"))


def _history(db, room, topics):
    refs = defaultdict(list)
    for mid, marker, cid, heading in db.execute(
        select(
            MessageCitation.message_id,
            MessageCitation.marker,
            DocumentChunk.id,
            DocumentChunk.heading_path,
        )
        .select_from(MessageCitation)
        .join(ClassroomMessage)
        .join(DocumentChunk)
        .where(
            ClassroomMessage.session_id == room.id,
            DocumentChunk.version_id == room.version_id,
        )
        .order_by(MessageCitation.marker)
    ):
        refs[mid].append(Citation(number=marker, chunk_id=cid, heading_path=heading))
    messages = []
    codes = {kp.seq: kp.code for kp in topics}
    segment = None
    updated = room.created_at
    for row in db.scalars(
        select(ClassroomMessage)
        .where(ClassroomMessage.session_id == room.id)
        .order_by(ClassroomMessage.seq)
    ):
        kind, _, number = row.message_key.partition(":")
        if kind == "lecture" and number.isdecimal():
            segment = int(number)
        content, thought = (
            split_lecture(row.content) if kind == "lecture" else (row.content, None)
        )
        messages.append(
            Message(
                id=row.id,
                seq=row.seq,
                role=row.role,
                origin=row.origin,
                content=content,
                thought=thought,
                audio_status=row.audio_status,
                practice=row.practice or [],
                segment=segment,
                kp_id=codes.get(segment),
                citations=refs[row.id],
            )
        )
        updated = max(updated, row.created_at)
    return messages, updated


def _paper(db, quiz, submission):
    rows = ClassroomRepository._questions(db, quiz.id, review=submission is not None)
    questions = public_questions(rows)
    if submission is not None:
        for public, row in zip(questions, rows, strict=True):
            public.update(
                answer=row["answer"],
                explanation=row["explanation"],
                chunk_id=row["chunk_id"],
            )
    return Paper(id=quiz.id, origin=quiz.origin, questions=questions)


def _result(saved):
    return Result(
        id=saved.id,
        score=saved.score,
        total=saved.total,
        answers=saved.answers,
        wrong_question_ids=saved.result["wrong_question_ids"],
        wrong_kps=saved.result["wrong_kps"],
    )


def assemble(engine, sid, owner, state):
    with Session(engine) as db, db.begin():
        room = db.scalar(
            select(ClassroomSession)
            .where(ClassroomSession.id == sid, ClassroomSession.user_id == owner)
            .with_for_update()
        )
        if room is None:
            raise ApiError("forbidden")
        title, version, slug = db.execute(
            select(Course.title, CourseVersion.version_no, Course.slug)
            .join(CourseVersion)
            .where(Course.id == room.course_id, CourseVersion.id == room.version_id)
        ).one()
        topics = db.scalars(
            select(KnowledgePoint)
            .where(KnowledgePoint.course_id == room.course_id)
            .order_by(KnowledgePoint.seq)
        ).all()
        latest = db.scalar(
            select(ClassroomOperation)
            .where(ClassroomOperation.session_id == sid)
            .order_by(
                # 同一时间戳下随机 UUID 不能代表受理顺序。正在执行的动作优先。
                (ClassroomOperation.status == "running").desc(),
                ClassroomOperation.created_at.desc(), ClassroomOperation.id.desc()
            )
            .limit(1)
        )
        running = latest if latest and latest.status == "running" else None
        messages, updated = _history(db, room, topics)
        if latest:
            updated = max(updated, latest.created_at)
        quiz = db.scalar(
            select(Quiz).where(Quiz.session_id == sid, Quiz.returned_at.is_(None))
        )
        paper = result = None
        draft = {}
        if quiz:
            saved = db.scalar(
                select(Submission).where(
                    Submission.session_id == sid,
                    Submission.quiz_id == quiz.id,
                    Submission.user_id == owner,
                )
            )
            paper = _paper(db, quiz, saved)
            updated = max(updated, quiz.created_at)
            if saved:
                updated = max(updated, saved.created_at)
                result = _result(saved)
            elif (
                room.status == "active"
                and state.get("stage") == "QUIZZING"
                and state.get("quiz_id") == str(quiz.id)
            ):
                draft = ClassroomRepository(db.connection()).load_draft(state)
        taught = state.get("taught_kps", [])
        if room.status == "ended":
            display = "已结束"
        elif running:
            display = RUNNING[running.action]
        elif result:
            display = "回顾中"
        elif paper:
            display = "答题中"
        elif taught:
            display = "等待学生动作"
        else:
            display = "待开讲"
        prompts = []
        if display == "等待学生动作" and slug == "python-list-dict" and version == "v2":
            prompts = _prompts().get(taught[-1], [])
        history = [
            Attempt(
                quiz_id=row.quiz_id,
                score=row.score,
                total=row.total,
                created_at=row.created_at,
            )
            for row in db.execute(
                select(
                    Submission.quiz_id,
                    Submission.score,
                    Submission.total,
                    Submission.created_at,
                )
                .where(Submission.session_id == sid, Submission.user_id == owner)
                .order_by(Submission.created_at)
            )
        ]
        return SessionDetail(
            history=history,
            session=SessionInfo(
                id=sid,
                course_id=room.course_id,
                course_title=title,
                version_id=room.version_id,
                version_no=version,
                status=room.status,
                display_stage=display,
                created_at=room.created_at,
                updated_at=room.ended_at or updated,
                ended_at=room.ended_at,
            ),
            operation=OperationInfo(
                id=running.id, action=running.action, status=running.status
            )
            if running
            else None,
            messages=messages,
            progress=Progress(
                next_segment=state.get("next_segment", 1),
                total_segments=len(topics),
                taught_kps=taught,
                knowledge_points=topics,
            ),
            quiz=paper,
            submission=result,
            draft_answers=draft,
            suggestions=prompts,
        )


def review(db, room, quiz_id):
    row = db.execute(
        select(Quiz, Submission)
        .join(Submission, Submission.quiz_id == Quiz.id)
        .where(
            Quiz.id == quiz_id,
            Quiz.session_id == room.id,
            Submission.user_id == room.user_id,
        )
    ).one_or_none()
    if not row:
        raise ApiError("forbidden")
    quiz, saved = row
    return Review(quiz=_paper(db, quiz, saved), submission=_result(saved))
