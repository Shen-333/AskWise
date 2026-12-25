"""业务表的模型定义。

业务表都继承 Base。字段类型的约定（见 TRD 8.4 节）：
- ID 使用 uuid 类型，由应用程序生成；
- 时间使用带时区的 timestamptz；
- 题目选项、作答、判分结果和草稿使用 jsonb。

检查点相关的表由 LangGraph 的检查点保存器创建，不要在这里定义。
"""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    MetaData,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.sql import func
from sqlalchemy.types import DateTime

# 约束的统一命名规则。有了它，以后删除或修改约束时才能写出确定的名字。
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(referred_table_name)s_%(column_0_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """所有业务表的基类。"""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class TimestampMixin:
    """为表加上创建时间和更新时间。"""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class Course(Base):
    __tablename__ = "courses"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(unique=True)
    title: Mapped[str]
    description: Mapped[str]
    goal: Mapped[list[str]] = mapped_column(JSONB)
    estimated_minutes: Mapped[int]


class KnowledgePoint(Base):
    __tablename__ = "knowledge_points"
    __table_args__ = (
        UniqueConstraint("course_id", "seq", name="uq_kp_course_seq"),
        UniqueConstraint("course_id", "code", name="uq_kp_course_code"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    course_id: Mapped[UUID] = mapped_column(ForeignKey("courses.id"))
    code: Mapped[str]
    seq: Mapped[int]
    name: Mapped[str]
    teaching_points: Mapped[list[str]] = mapped_column(JSONB)


class CourseVersion(Base):
    __tablename__ = "course_versions"
    __table_args__ = (UniqueConstraint("course_id", "version_no"),)

    id: Mapped[UUID] = mapped_column(primary_key=True)
    course_id: Mapped[UUID] = mapped_column(ForeignKey("courses.id"))
    version_no: Mapped[str]
    source_path: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class DocumentChunk(Base):
    __tablename__ = "document_chunks"
    __table_args__ = (
        UniqueConstraint("version_id", "seq"),
        Index("ix_chunks_version_kp", "version_id", "kp_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    version_id: Mapped[UUID] = mapped_column(ForeignKey("course_versions.id"))
    kp_id: Mapped[UUID] = mapped_column(ForeignKey("knowledge_points.id"))
    seq: Mapped[int]
    heading_path: Mapped[str]
    content: Mapped[str]


class PresetMixin:
    id: Mapped[UUID] = mapped_column(primary_key=True)
    version_id: Mapped[UUID] = mapped_column(ForeignKey("course_versions.id"))
    kp_id: Mapped[UUID] = mapped_column(ForeignKey("knowledge_points.id"))
    chunk_id: Mapped[UUID] = mapped_column(ForeignKey("document_chunks.id"))
    quote: Mapped[str]


class PresetQuestion(PresetMixin, Base):
    __tablename__ = "preset_questions"

    content: Mapped[dict] = mapped_column(JSONB)


class PresetNote(PresetMixin, Base):
    __tablename__ = "preset_notes"

    content: Mapped[str]


class CreatedMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class User(Base):
    __tablename__ = "users"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    username: Mapped[str] = mapped_column(unique=True)
    password_hash: Mapped[str]
    role: Mapped[str] = mapped_column(server_default="student")


class LoginSession(CreatedMixin, Base):
    __tablename__ = "login_sessions"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    # Cookie 使用独立的随机令牌，数据库只保留令牌摘要。
    token_hash: Mapped[str] = mapped_column(unique=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class ClassroomSession(CreatedMixin, Base):
    __tablename__ = "classroom_sessions"
    __table_args__ = (
        CheckConstraint("status IN ('active', 'ended')", name="status"),
        Index(
            "one_active_session_per_course",
            "user_id",
            "course_id",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
        # 供提交表的复合外键验证学生归属。
        UniqueConstraint("id", "user_id", name="uq_session_owner"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    course_id: Mapped[UUID] = mapped_column(ForeignKey("courses.id"))
    version_id: Mapped[UUID] = mapped_column(ForeignKey("course_versions.id"))
    status: Mapped[str] = mapped_column(server_default="active")
    draft_answers: Mapped[dict[str, str]] = mapped_column(
        JSONB, server_default=text("'{}'::jsonb")
    )
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ClassroomMessage(CreatedMixin, Base):
    __tablename__ = "classroom_messages"
    __table_args__ = (
        UniqueConstraint("session_id", "seq", name="uq_message_session_seq"),
        UniqueConstraint("session_id", "message_key", name="uq_message_session_key"),
        CheckConstraint("audio_status IN ('none','pending','ready','failed')", name="audio_status"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    session_id: Mapped[UUID] = mapped_column(ForeignKey("classroom_sessions.id"))
    seq: Mapped[int]
    role: Mapped[str]
    message_key: Mapped[str]
    content: Mapped[str]
    origin: Mapped[str]

    audio_status: Mapped[str] = mapped_column(server_default="none")
    practice: Mapped[list[dict] | None] = mapped_column(JSONB(none_as_null=True))

    # 重放助教节点时同步恢复已提交回答对应的摘要更新。
    memory_delta: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))


class MessageCitation(Base):
    __tablename__ = "message_citations"
    __table_args__ = (CheckConstraint("marker > 0", name="positive_marker"),)

    message_id: Mapped[UUID] = mapped_column(
        ForeignKey("classroom_messages.id"), primary_key=True
    )
    marker: Mapped[int] = mapped_column(primary_key=True)
    chunk_id: Mapped[UUID] = mapped_column(ForeignKey("document_chunks.id"))


class Quiz(CreatedMixin, Base):
    __tablename__ = "quizzes"
    __table_args__ = (
        UniqueConstraint("id", "session_id", name="uq_quiz_session"),
        Index(
            "one_current_quiz",
            "session_id",
            unique=True,
            postgresql_where=text("returned_at IS NULL"),
        ),
    )
    returned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    session_id: Mapped[UUID] = mapped_column(ForeignKey("classroom_sessions.id"))
    # 来自检查点中的 quiz_op_id，重放时沿用原值。
    op_id: Mapped[str] = mapped_column(unique=True)
    origin: Mapped[str]


class Question(Base):
    __tablename__ = "questions"
    __table_args__ = (UniqueConstraint("quiz_id", "seq"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    quiz_id: Mapped[UUID] = mapped_column(ForeignKey("quizzes.id"))
    seq: Mapped[int]
    type: Mapped[str]
    stem: Mapped[str]
    options: Mapped[list[dict[str, str]]] = mapped_column(JSONB)
    answer: Mapped[str]
    explanation: Mapped[str]
    kp_id: Mapped[UUID] = mapped_column(ForeignKey("knowledge_points.id"))
    chunk_id: Mapped[UUID] = mapped_column(ForeignKey("document_chunks.id"))
    origin: Mapped[str]


class Submission(CreatedMixin, Base):
    __tablename__ = "submissions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["quiz_id", "session_id"], ["quizzes.id", "quizzes.session_id"]
        ),
        ForeignKeyConstraint(
            ["session_id", "user_id"],
            ["classroom_sessions.id", "classroom_sessions.user_id"],
        ),
        CheckConstraint("total > 0 AND score BETWEEN 0 AND total", name="valid_score"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    quiz_id: Mapped[UUID] = mapped_column(unique=True)
    session_id: Mapped[UUID]
    user_id: Mapped[UUID]
    op_id: Mapped[str] = mapped_column(unique=True)
    answers: Mapped[dict[str, str]] = mapped_column(JSONB)
    score: Mapped[int]
    total: Mapped[int]
    result: Mapped[dict] = mapped_column(JSONB)


class ClassroomOperation(CreatedMixin, Base):
    __tablename__ = "classroom_operations"
    __table_args__ = (UniqueConstraint("session_id", "request_id"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    session_id: Mapped[UUID] = mapped_column(ForeignKey("classroom_sessions.id"))
    request_id: Mapped[str]
    action: Mapped[str]
    status: Mapped[str]
