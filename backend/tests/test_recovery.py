"""重建图和数据库连接后，使用原 thread_id 恢复两个等待节点。"""

from uuid import uuid4

import pytest

from app.classroom.mock_scenario import LECTURE_2
from app.classroom.runner import (
    ActionRejectedError,
    apply_action,
    apply_submission,
    pending_interrupts,
    read_snapshot,
    resume_pending_save,
)
from app.db.models import ClassroomMessage, ClassroomSession, Question, Quiz, Submission


@pytest.mark.parametrize("continue_first", [False, True])
def test_restart_at_action(pg_room, pg_run, continue_first):
    async def run():
        sid = pg_room.sid
        async with pg_room.open() as (graph, _, _):
            before = await pg_room.start(graph)
        async with pg_room.open() as (graph, _, bots):
            snap = await read_snapshot(graph, sid)
            assert snap.next == ("await_action",)
            assert snap.values["stage"] == "AWAITING_ACTION"
            assert snap.values["taught_kps"] == ["kp1"]
            assert snap.values["next_segment"] == 2
            assert snap.values["current_lecture"] == before.values["current_lecture"]
            assert snap.values["recent_messages"] == before.values["recent_messages"]
            assert len(pending_interrupts(snap)) == 1
            with pytest.raises(ActionRejectedError):
                await resume_pending_save(graph, sid)
            if continue_first:
                second = await apply_action(graph, sid, {"type": "continue"})
                assert second.values["current_lecture"] == LECTURE_2
            result = await apply_action(graph, sid, {"type": "quiz"})
            expected = ["kp1", "kp2"] if continue_first else ["kp1"]
            assert result.values["taught_kps"] == expected
            assert {q["kp_id"] for q in result.values["quiz_draft"]} == set(expected)
            assert bots.lecturer.call_count == int(continue_first)
            assert bots.examiner.call_count == 1
            assert len(pg_room.rows(ClassroomMessage)) == len(expected)
            assert len(pg_room.rows(Quiz)) == 1

    pg_run(run())


def test_restart_at_submission_with_draft(pg_room, pg_run):
    async def run():
        sid = pg_room.sid
        async with pg_room.open() as (graph, repo, _):
            first = await pg_room.start(graph)
            with pytest.raises(ValueError, match="答题阶段"):
                repo.save_draft(first.values, {})
            await apply_action(graph, sid, {"type": "continue"})
            before = await apply_action(graph, sid, {"type": "quiz"})
            ids = [q["id"] for q in before.values["quiz_draft"]]
            draft = {ids[0]: "A", ids[1]: "T"}
            repo.save_draft(before.values, draft)
            with pytest.raises(ValueError):
                repo.save_draft(before.values, {ids[0]: "Z"})
            with pytest.raises(ValueError):
                repo.save_draft(dict(before.values, quiz_id=str(uuid4())), {})
            assert pg_room.rows(ClassroomSession)[0].draft_answers == draft
        async with pg_room.open() as (graph, repo, bots):
            after = await read_snapshot(graph, sid)
            assert after.next == ("await_submission",)
            assert after.values["stage"] == "QUIZZING"
            assert after.values["taught_kps"] == ["kp1", "kp2"]
            assert after.values["quiz_id"] == before.values["quiz_id"]
            assert after.values["quiz_draft"] == before.values["quiz_draft"]
            assert [str(row.id) for row in pg_room.rows(Question)] == ids
            assert repo.load_draft(after.values) == draft
            assert not pg_room.rows(Submission)
            with pytest.raises(ActionRejectedError):
                await resume_pending_save(graph, sid)
            final = dict(zip(ids, "BFC", strict=True))
            result = await apply_submission(
                graph, sid, dict(request_id="final", answers=final)
            )
            assert result.values["grading_result"]["score"] == 2
            assert pg_room.rows(Submission)[0].answers == final
            assert pg_room.rows(ClassroomSession)[0].draft_answers == {}
            with pytest.raises(ValueError, match="已经交卷"):
                repo.save_draft(after.values, draft)
            assert bots.examiner.call_count == 0

    pg_run(run())
