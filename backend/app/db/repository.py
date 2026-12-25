"""课堂业务事务。每次写入锁定本课堂，提交完成后才返回节点增量。"""

from contextlib import contextmanager
from uuid import UUID

from langchain_core.messages import AIMessage, HumanMessage
from sqlalchemy import Connection, Engine, func, select
from sqlalchemy.orm import Session

from app.classroom.grading import validate_answers
from app.classroom.state import ClassroomState
from app.db.models import (
    ClassroomMessage,
    ClassroomSession,
    CourseVersion,
    DocumentChunk,
    KnowledgePoint,
    MessageCitation,
    Question,
    Quiz,
    Submission,
)


def _message_uuid(value: str | None) -> UUID | None:
    """沿用流式消息的 UUID。框架自动生成的非 UUID 标识由列默认值替代。"""
    if value:
        try:
            return UUID(value)
        except ValueError:
            pass
    return None


class ClassroomRepository:
    def __init__(self, engine: Engine | Connection):
        self.engine = engine

    @contextmanager
    def _transaction(self, state: ClassroomState):
        with (
            Session(self.engine, join_transaction_mode="create_savepoint") as db,
            db.begin(),
        ):
            room = db.scalar(
                select(ClassroomSession)
                .join(CourseVersion, CourseVersion.id == ClassroomSession.version_id)
                .where(
                    ClassroomSession.id == UUID(state["session_id"]),
                    ClassroomSession.course_id == UUID(state["course_id"]),
                    ClassroomSession.version_id == UUID(state["version_id"]),
                    CourseVersion.course_id == ClassroomSession.course_id,
                    ClassroomSession.status == "active",
                )
                .with_for_update(of=ClassroomSession)
            )
            if room is None:
                raise ValueError("课堂不存在、已结束或绑定资料不符")
            yield db, room

    @staticmethod
    def _chunk(db, room, code, chunk_id=None, *, mock_ref=None):
        query = (
            select(DocumentChunk)
            .join(KnowledgePoint)
            .where(
                DocumentChunk.version_id == room.version_id,
                KnowledgePoint.course_id == room.course_id,
                KnowledgePoint.code == code,
            )
        )
        if chunk_id:
            query = query.where(DocumentChunk.id == UUID(chunk_id))
        elif mock_ref == 1:
            # 水果清单模拟脚本的 [1] 对应各知识点的第一块。
            query = query.order_by(DocumentChunk.seq).limit(1)
        else:
            raise ValueError("缺少已解析的分块 ID")
        chunk = db.scalar(query)
        if chunk is None:
            raise ValueError("分块与课堂版本或知识点不符")
        return chunk

    def teaching(self, state, *, lecture, kp, generated=None):
        """生成前查重。生成后再次查重并写入，模型调用期间不占用连接。"""
        number = state["next_segment"] if lecture else state["question_seq"] + 1
        key = f"lecture:{number}" if lecture else f"answer:{number}"
        role = "lecturer" if lecture else "assistant"
        with self._transaction(state) as (db, room):

            def lookup(message_key):
                return db.scalar(
                    select(ClassroomMessage).where(
                        ClassroomMessage.session_id == room.id,
                        ClassroomMessage.message_key == message_key,
                    )
                )

            saved = lookup(key)
            student = None if lecture else lookup(f"ask:{number}")
            if (
                not lecture
                and saved
                and (not student or student.content != state["action"]["text"])
            ):
                raise ValueError("同一追问序号的内容不一致")
            if saved is None:
                if generated is None:
                    return None
                seq = (
                    db.scalar(
                        select(func.max(ClassroomMessage.seq)).where(
                            ClassroomMessage.session_id == room.id
                        )
                    )
                    or 0
                )
                if not lecture:
                    seq += 1
                    student = ClassroomMessage(
                        session_id=room.id,
                        seq=seq,
                        role="student",
                        message_key=f"ask:{number}",
                        content=state["action"]["text"],
                        origin="student",
                    )
                    db.add(student)

                message = generated["recent_messages"][-1]
                meta = message.additional_kwargs
                origin = meta.get("origin", "mock")
                saved = ClassroomMessage(
                    id=_message_uuid(message.id),
                    session_id=room.id,
                    seq=seq + 1,
                    role=role,
                    message_key=key,
                    content=message.content,
                    origin=origin,
                    memory_delta={
                        k: generated[k]
                        for k in ("summary", "confusion")
                        if k in generated
                    }
                    or None,
                )
                db.add(saved)
                db.flush()
                refs = meta.get("citations", [])
                if origin == "mock" and not refs and "[1]" in message.content:
                    # 模拟助教的唯一回答始终解释第一讲的水果下标。
                    chunk = self._chunk(
                        db, room, kp if lecture else state["taught_kps"][0], mock_ref=1
                    )
                    refs = [{"number": 1, "chunk_id": str(chunk.id)}]
                allowed = [kp] if lecture else state["taught_kps"]
                for ref in refs:
                    chunk = db.scalar(
                        select(DocumentChunk)
                        .join(KnowledgePoint)
                        .where(
                            DocumentChunk.id == UUID(ref["chunk_id"]),
                            DocumentChunk.version_id == room.version_id,
                            KnowledgePoint.course_id == room.course_id,
                            KnowledgePoint.code.in_(allowed),
                        )
                    )
                    if chunk is None:
                        raise ValueError("引用分块不属于当前课堂范围")
                    db.add(
                        MessageCitation(
                            message_id=saved.id, marker=ref["number"], chunk_id=chunk.id
                        )
                    )

            refs = [
                dict(
                    number=marker,
                    chunk_id=str(chunk.id),
                    heading_path=chunk.heading_path,
                )
                for marker, chunk in db.execute(
                    select(MessageCitation.marker, DocumentChunk)
                    .join(DocumentChunk)
                    .where(MessageCitation.message_id == saved.id)
                    .order_by(MessageCitation.marker)
                )
            ]
            messages = list(state.get("recent_messages", []))
            if student is not None:
                messages.append(
                    HumanMessage(
                        id=str(student.id), name="student", content=student.content
                    )
                )
            messages.append(
                AIMessage(
                    id=str(saved.id),
                    name=role,
                    content=saved.content,
                    additional_kwargs=dict(
                        origin=saved.origin, kp_id=kp, citations=refs
                    ),
                )
            )
            update = dict(stage="AWAITING_ACTION", recent_messages=messages[-6:])
            if lecture:
                update.update(
                    next_segment=number + 1,
                    current_lecture=saved.content,
                    taught_kps=[*state["taught_kps"], kp],
                )
            else:
                update.update(question_seq=number, **(saved.memory_delta or {}))
            return update

    def lecture_texts(self, state: ClassroomState) -> dict[str, str]:
        """按讲次读取已提交讲义，避免多轮追问挤掉前几讲。"""
        keys = {f"lecture:{i}": kp for i, kp in enumerate(state["taught_kps"], 1)}
        with self._transaction(state) as (db, room):
            rows = db.execute(
                select(ClassroomMessage.message_key, ClassroomMessage.content).where(
                    ClassroomMessage.session_id == room.id,
                    ClassroomMessage.role == "lecturer",
                    ClassroomMessage.message_key.in_(keys),
                )
            )
            return {keys[key]: text for key, text in rows}

    def question_sources(self, state: ClassroomState) -> dict[str, tuple[str, str]]:
        """返回已讲范围在数据库内的分块、业务编码和原文。"""
        with self._transaction(state) as (db, room):
            rows = db.execute(
                select(DocumentChunk.id, KnowledgePoint.code, DocumentChunk.content)
                .join(KnowledgePoint)
                .where(
                    DocumentChunk.version_id == room.version_id,
                    KnowledgePoint.course_id == room.course_id,
                    KnowledgePoint.code.in_(state["taught_kps"]),
                )
            )
            return {str(key): (code, body) for key, code, body in rows}

    @staticmethod
    def _questions(db: Session, quiz_id: UUID, *, review: bool = False) -> list[dict]:
        """答题时只查题面和定位字段，提交后才补充答案和解析。"""
        fields = [
            Question.id,
            Question.type,
            Question.stem,
            Question.options,
            KnowledgePoint.code.label("kp_id"),
            Question.chunk_id,
        ]
        if review:
            fields.extend([Question.answer, Question.explanation])
        rows = db.execute(
            select(*fields)
            .select_from(Question)
            .join(KnowledgePoint)
            .where(Question.quiz_id == quiz_id)
            .order_by(Question.seq)
        ).mappings()
        questions = [
            dict(row, id=str(row["id"]), chunk_id=str(row["chunk_id"])) for row in rows
        ]
        if not questions:
            raise ValueError("测验没有题目")
        return questions

    def grading_questions(self, state: ClassroomState) -> list[dict]:
        """独立只读查询，不获取写事务使用的课堂行锁。"""
        with Session(self.engine, join_transaction_mode="create_savepoint") as db:
            quiz_id = UUID(state["quiz_id"])
            quiz = db.scalar(
                select(Quiz.id)
                .join(ClassroomSession)
                .where(
                    Quiz.id == quiz_id,
                    ClassroomSession.id == UUID(state["session_id"]),
                    ClassroomSession.course_id == UUID(state["course_id"]),
                    ClassroomSession.version_id == UUID(state["version_id"]),
                    ClassroomSession.status == "active",
                )
            )
            if quiz is None:
                raise ValueError("测验不存在或不属于当前进行中的课堂")
            rows = db.execute(
                select(
                    Question.id,
                    Question.options,
                    Question.answer,
                    KnowledgePoint.code,
                    Question.type,
                )
                .join(KnowledgePoint)
                .where(Question.quiz_id == quiz_id)
                .order_by(Question.seq)
            )
            questions = [
                dict(id=str(key), options=options, answer=answer, kp_id=code, type=kind)
                for key, options, answer, code, kind in rows
            ]
            if not questions:
                raise ValueError("测验没有题目")
            return questions

    def save_quiz(self, state: ClassroomState):
        op = state["quiz_op_id"]
        with self._transaction(state) as (db, room):
            quiz = db.scalar(select(Quiz).where(Quiz.op_id == op))
            if quiz is not None and quiz.session_id != room.id:
                raise ValueError("出题操作属于其他课堂")
            if quiz is None:
                if db.scalar(
                    select(Quiz.id).where(
                        Quiz.session_id == room.id, Quiz.returned_at.is_(None)
                    )
                ):
                    raise ValueError("本课堂已存在其他测验")
                if not state["quiz_draft"]:
                    raise ValueError("测验不能为空")
                origin = state["quiz_origin"]
                quiz = Quiz(session_id=room.id, op_id=op, origin=origin)
                db.add(quiz)
                db.flush()
                for seq, item in enumerate(state["quiz_draft"], 1):
                    code = item["kp_id"]
                    if code not in state["taught_kps"]:
                        raise ValueError("题目涉及未讲知识点")
                    chunk = self._chunk(
                        db,
                        room,
                        code,
                        item.get("chunk_id"),
                        mock_ref=item.get("source_ref") if origin == "mock" else None,
                    )
                    db.add(
                        Question(
                            quiz_id=quiz.id,
                            seq=seq,
                            kp_id=chunk.kp_id,
                            chunk_id=chunk.id,
                            origin=origin,
                            type=item["type"],
                            stem=item["stem"],
                            options=item["options"],
                            answer=item["answer"],
                            explanation=item["explanation"],
                        )
                    )
            draft = self._questions(db, quiz.id)
            return dict(
                quiz_id=str(quiz.id),
                quiz_origin=quiz.origin,
                quiz_draft=draft,
                stage="QUIZZING",
            )

    @staticmethod
    def _draft_quiz(db: Session, room: ClassroomSession, state: ClassroomState) -> UUID:
        """不能只依赖检查点阶段，业务提交可能已经成功。"""
        if state.get("stage") != "QUIZZING" or not state.get("quiz_id"):
            raise ValueError("仅答题阶段可以访问草稿")
        quiz_id = db.scalar(
            select(Quiz.id)
            .outerjoin(Submission, Submission.quiz_id == Quiz.id)
            .where(
                Quiz.session_id == room.id,
                Quiz.id == UUID(state["quiz_id"]),
                Submission.id.is_(None),
            )
        )
        if quiz_id is None:
            raise ValueError("测验不属于当前课堂或已经交卷")
        return quiz_id

    def save_draft(self, state: ClassroomState, answers: dict[str, str]) -> None:
        """替换整份草稿。与交卷共用课堂锁，防止晚到的草稿覆盖已提交状态。"""
        with self._transaction(state) as (db, room):
            quiz_id = self._draft_quiz(db, room, state)
            validate_answers(self._questions(db, quiz_id), answers)
            room.draft_answers = dict(answers)

    def load_draft(self, state: ClassroomState) -> dict[str, str]:
        with self._transaction(state) as (db, room):
            self._draft_quiz(db, room, state)
            return dict(room.draft_answers)

    def save_submission(self, state: ClassroomState):
        op = state["submission_request_id"]
        with self._transaction(state) as (db, room):
            quiz = db.get(Quiz, UUID(state["quiz_id"]))
            if quiz is None or quiz.session_id != room.id:
                raise ValueError("测验不属于当前课堂")
            saved = db.scalar(select(Submission).where(Submission.op_id == op))
            if saved is not None and saved.quiz_id != quiz.id:
                raise ValueError("交卷请求属于其他测验")
            if saved is None:
                saved = db.scalar(
                    select(Submission).where(Submission.quiz_id == quiz.id)
                )
            if saved is None:
                result = state["grading_result"]
                saved = Submission(
                    session_id=room.id,
                    user_id=room.user_id,
                    quiz_id=quiz.id,
                    op_id=op,
                    answers=state["submitted_answers"],
                    score=result["score"],
                    total=result["total"],
                    result=result,
                )
                db.add(saved)
                room.draft_answers = {}
                db.flush()
            return dict(
                quiz_draft=self._questions(db, quiz.id, review=True),
                submission_id=str(saved.id),
                submission_request_id=saved.op_id,
                grading_result=saved.result,
                submitted_answers=saved.answers,
                stage="REVIEW",
            )
