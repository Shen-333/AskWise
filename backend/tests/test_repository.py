"""在独立测试库运行。外层事务隔离夹具，每个节点使用自己的保存点。"""

import os
from pathlib import Path
from uuid import UUID, uuid4, uuid5
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import create_engine, select, func
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.classroom.graph import build_graph
from app.classroom.lecture import LectureResources
from app.classroom.mock_scenario import SEGMENT_KPS, QUIZ_QUESTIONS, build_mock_models
from app.classroom.runner import (
    start_classroom,
    apply_action,
    apply_submission,
    new_classroom_state,
)
from app.db.models import (
    ClassroomMessage,
    ClassroomSession,
    DocumentChunk,
    MessageCitation,
    Question,
    Quiz,
    Submission,
    User,
)
from app.db.repository import ClassroomRepository
from app.rag.ingest import _save_course, load_course
from app.rag.retriever import Hit

pytestmark = pytest.mark.skipif(
    os.getenv("ASKWISE_TEST_DB") != "1", reason="需要迁移后的独立测试库"
)


@pytest.fixture
def classroom():
    from app.config import settings

    assert (
        make_url(settings.database_url).database
        != make_url(settings.test_database_url).database
    )
    engine = create_engine(settings.test_database_url)
    data = load_course(Path(__file__).resolve().parents[2] / "courses/python-list-dict")
    data.course.id = uuid4().hex
    try:
        with engine.connect() as conn:
            conn.begin()
            with Session(conn) as db:
                _save_course(db, data)
                user = User(username=uuid4().hex, password_hash="fixture")
                db.add(user)
                db.flush()
                room = ClassroomSession(
                    user_id=user.id,
                    course_id=data.course_id,
                    version_id=data.version_id,
                )
                db.add(room)
                db.flush()
                state = new_classroom_state(
                    str(room.id), str(data.course_id), str(data.version_id), 2
                )
                db.commit()
            yield ClassroomRepository(conn), conn, data, state
    finally:
        engine.dispose()


def count(conn, table, **where):
    return conn.scalar(select(func.count()).select_from(table).filter_by(**where))


@pytest.mark.asyncio
async def test_database_flow_and_replay(classroom):
    repo, conn, data, state = classroom
    sid = state["session_id"]
    models = build_mock_models()
    graph = build_graph(
        models.lecturer,
        models.assistant,
        models.examiner,
        SEGMENT_KPS,
        InMemorySaver(),
        repository=repo,
    )
    first = await start_classroom(
        graph, sid, str(data.course_id), str(data.version_id), 2
    )
    ask = {"type": "ask", "text": "为什么取到的是第二个元素？"}
    answer = await apply_action(graph, sid, ask)
    await apply_action(graph, sid, {"type": "continue"})
    quiz = (await apply_action(graph, sid, {"type": "quiz"})).values
    ids = [q["id"] for q in quiz["quiz_draft"]]
    result = (
        await apply_submission(
            graph, sid, {"request_id": uuid4().hex, "answers": dict(zip(ids, "BFC"))}
        )
    ).values
    assert result["grading_result"]["score"] == 2
    assert result["grading_result"]["wrong_kps"] == ["kp2"]
    assert count(conn, Quiz, session_id=UUID(sid)) == 1
    assert count(conn, Question, quiz_id=UUID(quiz["quiz_id"])) == 3
    messages = conn.execute(
        select(ClassroomMessage.message_key, ClassroomMessage.id)
        .where(ClassroomMessage.session_id == UUID(sid))
        .order_by(ClassroomMessage.seq)
    ).all()
    assert [r.message_key for r in messages] == [
        "lecture:1",
        "ask:1",
        "answer:1",
        "lecture:2",
    ]
    refs = conn.execute(
        select(MessageCitation.message_id, DocumentChunk.seq)
        .join(DocumentChunk)
        .where(MessageCitation.message_id.in_([r.id for r in messages]))
    ).all()
    assert dict(refs) == {messages[0].id: 1, messages[2].id: 1, messages[3].id: 3}
    again = repo.teaching({**first.values, "action": ask}, lecture=False, kp="kp1")
    assert again["recent_messages"] == answer.values["recent_messages"]
    assert (
        repo.save_quiz({**quiz, "quiz_draft": []})["quiz_draft"] == quiz["quiz_draft"]
    )
    for request_id in (result["submission_request_id"], uuid4().hex):
        replay = repo.save_submission(
            {
                **result,
                "submission_request_id": request_id,
                "submitted_answers": {},
                "grading_result": {},
            }
        )
        for key in (
            "submission_id",
            "submitted_answers",
            "grading_result",
            "submission_request_id",
        ):
            assert replay[key] == result[key]
    assert count(conn, Submission, session_id=UUID(sid)) == 1


def test_failed_quiz_rolls_back_and_rejects_wrong_scope(classroom):
    repo, conn, data, state = classroom
    state.update(quiz_op_id=uuid4().hex, quiz_origin="mock", taught_kps=["kp1", "kp2"])
    bad = [dict(q) for q in QUIZ_QUESTIONS]
    bad[1]["chunk_id"] = str(uuid5(data.version_id, "1"))
    with pytest.raises(ValueError, match="分块"):
        repo.save_quiz({**state, "quiz_draft": bad})
    assert count(conn, Quiz, session_id=UUID(state["session_id"])) == 0
    saved = repo.save_quiz({**state, "quiz_draft": QUIZ_QUESTIONS})
    assert len(saved["quiz_draft"]) == 3
    with pytest.raises(ValueError, match="其他测验"):
        repo.save_quiz(
            {**state, "quiz_op_id": uuid4().hex, "quiz_draft": QUIZ_QUESTIONS}
        )
    with pytest.raises(ValueError, match="绑定资料"):
        repo.save_quiz({**state, "version_id": str(uuid4())})


@pytest.mark.asyncio
async def test_preset_and_summary_replay(classroom):
    repo, conn, data, state = classroom
    sid = state["session_id"]
    chunk = data.chunks[0]
    hit = Hit(
        str(uuid5(data.version_id, "1")), "kp1", chunk.heading, chunk.content, 0.1
    )
    search = AsyncMock(side_effect=[[], [hit]])
    summary = AsyncMock()
    summary.ainvoke.return_value = AIMessage(
        content='{"summary":"学生正在学习索引","confusion":["kp1"]}'
    )
    models = build_mock_models()

    def graph():
        return build_graph(
            models.lecturer,
            models.assistant,
            models.examiner,
            SEGMENT_KPS,
            InMemorySaver(),
            repository=repo,
            lecture_resources=LectureResources(data, search),
            summarizer=summary,
        )

    for _ in range(2):
        g = graph()
        s = await start_classroom(g, sid, str(data.course_id), str(data.version_id), 2)
        assert s.values["recent_messages"][-1].additional_kwargs["origin"] == "preset"
        s = await apply_action(g, sid, {"type": "ask", "text": "下标为什么从零开始？"})
        assert s.values["summary"] == "学生正在学习索引"
        assert s.values["confusion"] == ["kp1"]
    assert search.await_count == 2
    assert summary.ainvoke.await_count == 1
    assert count(conn, ClassroomMessage, session_id=UUID(sid)) == 3


def test_bad_citation_rolls_back_student_and_reply(classroom):
    repo, conn, data, state = classroom
    state.update(action={"text": "问题"}, taught_kps=["kp1"])
    reply = AIMessage(
        content="越界引用[1]",
        additional_kwargs={
            "origin": "model",
            "citations": [{"number": 1, "chunk_id": str(uuid5(data.version_id, "3"))}],
        },
    )
    with pytest.raises(ValueError, match="引用分块"):
        repo.teaching(
            state, lecture=False, kp="kp1", generated={"recent_messages": [reply]}
        )
    assert count(conn, ClassroomMessage, session_id=UUID(state["session_id"])) == 0


@pytest.mark.asyncio
async def test_replay_first_lesson_then_continue(classroom):
    repo, conn, data, state = classroom
    sid = state["session_id"]
    for index in range(2):
        models = build_mock_models()
        graph = build_graph(
            models.lecturer,
            models.assistant,
            models.examiner,
            SEGMENT_KPS,
            InMemorySaver(),
            repository=repo,
        )
        first = await start_classroom(
            graph, sid, str(data.course_id), str(data.version_id), 2
        )
        message = first.values["recent_messages"][-1]
        if index == 0:
            saved_id = message.id
        else:
            assert message.id == saved_id
            assert models.lecturer.call_count == 0
    second = await apply_action(graph, sid, {"type": "continue"})
    assert "append" in second.values["current_lecture"]
    assert count(conn, ClassroomMessage, session_id=UUID(sid)) == 2


@pytest.mark.asyncio
async def test_quiz_immediately_after_first_lesson(classroom):
    repo, conn, data, state = classroom
    sid = state["session_id"]
    models = build_mock_models()
    graph = build_graph(
        models.lecturer,
        models.assistant,
        models.examiner,
        SEGMENT_KPS,
        InMemorySaver(),
        repository=repo,
    )
    await start_classroom(graph, sid, str(data.course_id), str(data.version_id), 2)
    result = await apply_action(graph, sid, {"type": "quiz"})
    draft = result.values["quiz_draft"]
    assert len(draft) == 3
    assert {q["kp_id"] for q in draft} == {"kp1"}
    assert {q["chunk_id"] for q in draft} == {str(uuid5(data.version_id, "1"))}


@pytest.mark.asyncio
@pytest.mark.parametrize("has_hits", [True, False])
async def test_examiner_sources_persisted(classroom, has_hits):
    import json
    from app.classroom.nodes.quiz import make_generate_quiz_node
    from app.classroom.schemas import QuizOutput
    from app.llm.client import ModelClient

    repo, conn, data, state = classroom
    state.update(taught_kps=["kp1", "kp2"])
    hits = [
        Hit(
            str(uuid5(data.version_id, str(seq))),
            code,
            data.chunks[seq - 1].heading,
            data.chunks[seq - 1].content,
            0.15,
        )
        for seq, code in [(1, "kp1"), (3, "kp2")]
    ]
    client = AsyncMock()
    items = [
        dict(q, source_ref=1 if q["kp_id"] == "kp1" else 2) for q in QUIZ_QUESTIONS
    ]
    client.ainvoke.return_value = AIMessage(content=json.dumps({"questions": items}))
    resources = LectureResources(data, AsyncMock(return_value=hits if has_hits else []))
    generate = make_generate_quiz_node(
        ModelClient(client, "examiner", 900, schema=QuizOutput), resources, repo
    )
    generated = await generate(state)
    saved = repo.save_quiz({**state, **generated})
    assert saved["quiz_origin"] == ("model" if has_hits else "preset")
    assert len(saved["quiz_draft"]) == (3 if has_hits else 2)
    assert client.ainvoke.await_count == int(has_hits)
    assert [q["chunk_id"] for q in saved["quiz_draft"]] == [
        q["chunk_id"] for q in generated["quiz_draft"]
    ]
