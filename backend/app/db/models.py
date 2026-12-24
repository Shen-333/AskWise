"""业务表的模型定义。

业务表都继承 Base。字段类型的约定（见 TRD 8.4 节）：
- ID 使用 uuid 类型，由应用程序生成；
- 时间使用带时区的 timestamptz；
- 题目选项、作答、判分结果和草稿使用 jsonb。

检查点相关的表由 LangGraph 的检查点保存器创建，不要在这里定义。
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import ForeignKey, Index, MetaData, UniqueConstraint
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
