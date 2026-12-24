"""验证业务事务提交后、检查点更新前崩溃的恢复，以及请求重放。"""

from uuid import uuid4

import pytest

from app.classroom.runner import (
    ActionRejectedError,
    apply_action,
    apply_submission,
    read_snapshot,
    resume_pending_save,
)
from app.db.models import Question, Quiz, Submission


def test_replay_saves_with_same_and_different_request_ids(pg_room, pg_run):
    async def run():
        sid = pg_room.sid
        async with pg_room.open() as (graph, repo, _):
            await pg_room.start(graph)
            quiz = (await apply_action(graph, sid, {"type": "quiz"})).values
            original = pg_room.rows(Question)
            for _ in range(2):
                replay = repo.save_quiz(dict(quiz, quiz_draft=[]))
                assert replay["quiz_id"] == quiz["quiz_id"]
                assert replay["quiz_draft"] == quiz["quiz_draft"]
            assert len(pg_room.rows(Quiz)) == 1
            assert len(original) == 3 and pg_room.rows(Question) == original
            request = {"request_id": uuid4().hex, "answers": {}}
            result = (await apply_submission(graph, sid, request)).values
            rows = pg_room.rows(Submission)
            assert len(rows) == 1 and rows[0].score == 0
            for key in (request["request_id"], uuid4().hex):
                changed = dict(
                    result,
                    submission_request_id=key,
                    submitted_answers={str(q.id): q.answer for q in original},
                    grading_result={"score": 3, "total": 3},
                )
                replay = repo.save_submission(changed)
                for field in (
                    "submission_id",
                    "submission_request_id",
                    "submitted_answers",
                    "grading_result",
                ):
                    assert replay[field] == result[field]
                assert pg_room.rows(Submission) == rows
            with pytest.raises(ActionRejectedError):
                await apply_submission(graph, sid, request)

    pg_run(run())


@pytest.mark.parametrize("node", ["save_quiz", "save_submission"])
def test_resume_after_committed_write(pg_room, pg_run, node):
    async def run():
        sid = pg_room.sid
        async with pg_room.open(fail_after=node) as (graph, repo, _):
            await pg_room.start(graph)
            await apply_action(graph, sid, {"type": "continue"})
            if node == "save_quiz":
                with pytest.raises(RuntimeError, match="injected after commit"):
                    await apply_action(graph, sid, {"type": "quiz"})
            else:
                quiz = (await apply_action(graph, sid, {"type": "quiz"})).values
                answers = dict(
                    zip([q["id"] for q in quiz["quiz_draft"]], "BFC", strict=True)
                )
                request = dict(request_id=uuid4().hex, answers=answers)
                with pytest.raises(RuntimeError, match="injected after commit"):
                    await apply_submission(graph, sid, request)
                with pytest.raises(ValueError, match="已经交卷"):
                    repo.save_draft(quiz, answers)

            # 观察连接看得见已提交的数据，检查点却仍停在保存节点之前。
            checkpoint = await read_snapshot(graph, sid)
            assert checkpoint.next == (node,)
            before = {t: pg_room.rows(t) for t in (Quiz, Question, Submission)}
            assert len(before[Quiz]) == 1 and len(before[Question]) == 3
            assert before[Quiz][0].op_id == checkpoint.values["quiz_op_id"]
            if node == "save_quiz":
                assert "quiz_id" not in checkpoint.values
                assert not before[Submission]
            else:
                assert "submission_id" not in checkpoint.values
                assert len(before[Submission]) == 1
                assert before[Submission][0].op_id == request["request_id"]
                assert before[Submission][0].answers == answers

        async with pg_room.open() as (graph, _, bots):
            updates = []
            resumed = await resume_pending_save(
                graph, sid, lambda name, _: updates.append(name)
            )
            assert updates == [node]
            assert bots.examiner.call_count == 0
            assert resumed.values["quiz_id"] == str(before[Quiz][0].id)
            assert [q["id"] for q in resumed.values["quiz_draft"]] == [
                str(q.id) for q in before[Question]
            ]
            for table, rows in before.items():
                assert pg_room.rows(table) == rows
            if node == "save_quiz":
                assert resumed.next == ("await_submission",)
                assert resumed.values["stage"] == "QUIZZING"
                assert all("answer" not in q for q in resumed.values["quiz_draft"])
            else:
                assert resumed.values["stage"] == "REVIEW"
                assert resumed.values["submission_id"] == str(before[Submission][0].id)
                assert resumed.values["grading_result"] == before[Submission][0].result
                assert resumed.values["grading_result"]["score"] == 2
            with pytest.raises(ActionRejectedError):
                await resume_pending_save(graph, sid)

    pg_run(run())


@pytest.mark.parametrize(
    "node,stage", [("save_quiz", "QUIZZING"), ("save_submission", "REVIEW")]
)
def test_lifespan_reconciles_committed_save(pg_room, pg_run, node, stage):
    from contextlib import asynccontextmanager
    from uuid import UUID

    from sqlalchemy.orm import Session

    from app.db.models import ClassroomOperation
    from app.main import build_app

    async def run():
        sid = pg_room.sid
        async with pg_room.open(fail_after=node) as (graph, _, _):
            await pg_room.start(graph)
            if node == "save_quiz":
                with pytest.raises(RuntimeError, match="after commit"):
                    await apply_action(graph, sid, {"type": "quiz"})
            else:
                await apply_action(graph, sid, {"type": "quiz"})
                with pytest.raises(RuntimeError, match="after commit"):
                    await apply_submission(
                        graph, sid, {"request_id": uuid4().hex, "answers": {}}
                    )
        with Session(pg_room.engine) as db, db.begin():
            db.add(
                ClassroomOperation(
                    session_id=UUID(sid),
                    request_id="interrupted",
                    action="quiz" if node == "save_quiz" else "submit",
                    status="running",
                )
            )
        before = [pg_room.rows(t) for t in (Quiz, Question, Submission)]

        @asynccontextmanager
        async def factory(engine, room):
            async with pg_room.open() as (graph, _, bots):
                yield graph, 2
                assert bots.examiner.call_count == 0

        app = build_app(pg_room.engine, "http://localhost", 1, graph_factory=factory)
        for _ in range(2):
            async with app.router.lifespan_context(app):
                assert pg_room.rows(ClassroomOperation)[0].status == "failed"
                async with pg_room.open() as (graph, _, _):
                    snap = await read_snapshot(graph, sid)
                    assert snap.values["stage"] == stage
                assert [pg_room.rows(t) for t in (Quiz, Question, Submission)] == before

    pg_run(run())
