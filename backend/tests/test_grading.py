"""纯判分与 PostgreSQL 课堂判分契约。"""

from copy import deepcopy
from uuid import UUID, uuid4, uuid5

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import event, func, select
from sqlalchemy.orm import Session

from app.classroom.grading import grade_answers
from app.classroom.graph import build_graph
from app.classroom.mock_scenario import QUIZ_QUESTIONS, SEGMENT_KPS, build_mock_models
from app.classroom.nodes.quiz import grade
from app.classroom.runner import apply_action, apply_submission, start_classroom
from app.db.models import Quiz, Submission

QUESTIONS = [dict(q, id=f"q{i}") for i, q in enumerate(QUIZ_QUESTIONS, 1)]


@pytest.mark.parametrize(
    "choices,score,wrong,kps",
    [
        ("BTC", 3, [], []),
        ("BFC", 2, ["q2"], ["kp2"]),
        ("B-C", 2, ["q2"], ["kp2"]),
        ("BFA", 1, ["q2", "q3"], ["kp2"]),
        ("---", 0, ["q1", "q2", "q3"], ["kp1", "kp2"]),
        ("AFA", 0, ["q1", "q2", "q3"], ["kp1", "kp2"]),
    ],
)
def test_grading_matrix(choices, score, wrong, kps):
    answers = {
        q["id"]: choice
        for q, choice in reversed(list(zip(QUESTIONS, choices)))
        if choice != "-"
    }
    assert grade_answers(QUESTIONS, answers) == dict(
        score=score, total=3, wrong_question_ids=wrong, wrong_kps=kps
    )


@pytest.mark.parametrize("answers", [{"q4": "A"}, {"q1": "Z"}, {"q2": "B"}, {"q2": ""}])
def test_invalid_answers(answers):
    with pytest.raises(ValueError):
        grade_answers(QUESTIONS, answers)


def test_invalid_paper():
    for paper in ([], [QUESTIONS[0]] * 2, [dict(QUESTIONS[0], answer="Z")]):
        with pytest.raises(ValueError):
            grade_answers(paper, {})


def save_paper(classroom, size=3):
    repo, _, data, state = classroom
    if size < 3:
        items = []
        for preset in data.presets.questions[:size]:
            block, _ = data.source(preset)
            items.append(
                dict(
                    preset.model_dump(),
                    chunk_id=str(uuid5(data.version_id, str(block.seq))),
                )
            )
    else:
        items = deepcopy(QUIZ_QUESTIONS)
    saved = repo.save_quiz(
        {
            **state,
            "taught_kps": SEGMENT_KPS[:size],
            "quiz_op_id": uuid4().hex,
            "quiz_origin": "preset" if size < 3 else "mock",
            "quiz_draft": items,
        }
    )
    return {**state, **saved}


@pytest.mark.parametrize("size", [1, 2])
def test_short_preset_uses_actual_length(classroom, size):
    repo, conn, data, _ = classroom
    state = save_paper(classroom, size)
    answers = {state["quiz_draft"][0]["id"]: data.presets.questions[0].answer}
    state.update(submitted_answers=answers, submission_request_id=uuid4().hex)
    result = grade(state, read_questions=repo.grading_questions)
    assert result["grading_result"]["total"] == size
    assert result["grading_result"]["score"] == 1
    saved = repo.save_submission({**state, **result})
    assert len(saved["quiz_draft"]) == size
    assert saved["submitted_answers"] == answers
    assert saved["grading_result"]["wrong_question_ids"] == [
        q["id"] for q in state["quiz_draft"][1:]
    ]


def test_read_only_and_untrusted_snapshot(classroom):
    repo, conn, _, _ = classroom
    state = save_paper(classroom)
    ids = [q["id"] for q in state["quiz_draft"]]
    state["submitted_answers"] = {ids[2]: "A", ids[0]: "B", ids[1]: "F"}
    state["quiz_draft"] = [
        dict(q, answer="F", kp_id="kp5") for q in reversed(state["quiz_draft"])
    ]
    before = deepcopy(state)
    statements = []

    def record(conn, cursor, sql, params, context, many):
        statements.append(sql.strip().split()[0].upper())

    event.listen(conn, "before_cursor_execute", record)
    try:
        for _ in range(2):
            result = grade(state, read_questions=repo.grading_questions)
            assert result == {
                "grading_result": dict(
                    score=1, total=3, wrong_question_ids=ids[1:], wrong_kps=["kp2"]
                )
            }
    finally:
        event.remove(conn, "before_cursor_execute", record)
    assert "SELECT" in statements
    assert set(statements) <= {"SELECT", "SAVEPOINT", "ROLLBACK", "RELEASE"}
    assert state == before
    assert (
        conn.scalar(
            select(func.count())
            .select_from(Submission)
            .where(Submission.quiz_id == UUID(state["quiz_id"]))
        )
        == 0
    )


def test_missing_empty_cross_room_and_fake_answers(classroom):
    repo, conn, _, _ = classroom
    state = save_paper(classroom)
    other = uuid4()
    for patch in (
        dict(session_id=str(other)),
        dict(quiz_id=str(other)),
        dict(version_id=str(other)),
        dict(submitted_answers={str(other): "A"}),
        dict(submitted_answers={state["quiz_draft"][1]["id"]: "Z"}),
    ):
        with pytest.raises(ValueError):
            grade(
                {**state, "submitted_answers": {}, **patch},
                read_questions=repo.grading_questions,
            )
    assert (
        conn.scalar(
            select(func.count())
            .select_from(Submission)
            .where(Submission.quiz_id == UUID(state["quiz_id"]))
        )
        == 0
    )


def test_empty_database_quiz(classroom):
    repo, conn, _, state = classroom
    with Session(conn) as db:
        quiz = Quiz(
            session_id=UUID(state["session_id"]), origin="mock", op_id=uuid4().hex
        )
        db.add(quiz)
        db.flush()
        quiz_id = str(quiz.id)
        db.commit()
    with pytest.raises(ValueError, match="没有题目"):
        repo.grading_questions({**state, "quiz_id": quiz_id})


@pytest.mark.asyncio
async def test_graph_grades_and_reviews_original_paper(classroom, monkeypatch):
    repo, conn, data, state = classroom
    save = repo.save_quiz

    def tampered_save(state):
        result = save(state)
        assert all(
            "answer" not in q and "explanation" not in q for q in result["quiz_draft"]
        )
        result["quiz_draft"][1].update(answer="F", explanation="伪造", kp_id="kp5")
        return result

    monkeypatch.setattr(repo, "save_quiz", tampered_save)
    bots = build_mock_models()
    graph = build_graph(
        bots.lecturer,
        bots.assistant,
        bots.examiner,
        SEGMENT_KPS,
        InMemorySaver(),
        repository=repo,
    )
    sid = state["session_id"]
    await start_classroom(graph, sid, str(data.course_id), str(data.version_id), 2)
    await apply_action(graph, sid, {"type": "continue"})
    snap = await apply_action(graph, sid, {"type": "quiz"})
    ids = [q["id"] for q in snap.values["quiz_draft"]]
    answers = dict(zip(ids, "BFC"))
    result = (
        await apply_submission(
            graph, sid, dict(request_id=uuid4().hex, answers=answers)
        )
    ).values
    assert result["stage"] == "REVIEW"
    assert result["grading_result"] == dict(
        score=2, total=3, wrong_question_ids=[ids[1]], wrong_kps=["kp2"]
    )
    second = result["quiz_draft"][1]
    assert second["answer"] == "T" and second["kp_id"] == "kp2" and second["chunk_id"]
    assert second["explanation"] == QUIZ_QUESTIONS[1]["explanation"]
    row = conn.execute(
        select(Submission.answers, Submission.result).where(
            Submission.id == UUID(result["submission_id"])
        )
    ).one()
    assert row.answers == answers and row.result == result["grading_result"]


def test_cross_classroom_and_cross_paper_rejected(classroom):
    from app.db.models import ClassroomSession, User

    repo, conn, data, state = classroom
    a = save_paper(classroom)
    with Session(conn) as db:
        student = User(username=uuid4().hex, password_hash="fixture")
        db.add(student)
        db.flush()
        room = ClassroomSession(
            user_id=student.id, course_id=data.course_id, version_id=data.version_id
        )
        db.add(room)
        db.flush()
        other_state = dict(state, session_id=str(room.id))
        db.commit()
    b = save_paper((repo, conn, data, other_state))
    with pytest.raises(ValueError, match="不属于当前"):
        repo.grading_questions(dict(a, quiz_id=b["quiz_id"]))
    with pytest.raises(ValueError, match="不属于本次测验"):
        grade(
            dict(a, submitted_answers={b["quiz_draft"][0]["id"]: "B"}),
            read_questions=repo.grading_questions,
        )
    assert (
        conn.scalar(
            select(func.count())
            .select_from(Submission)
            .where(Submission.quiz_id.in_([UUID(a["quiz_id"]), UUID(b["quiz_id"])]))
        )
        == 0
    )
