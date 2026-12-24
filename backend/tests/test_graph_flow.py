"""状态图流程测试（任务 1.7）。

运行方式（在 backend/ 目录下）：
    uv run --locked python -m pytest tests/test_graph_flow.py -v
"""

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from app.classroom.graph import build_graph
from app.classroom.mock_scenario import (
    ANSWER_1,
    LECTURE_1,
    LECTURE_2,
    SEGMENT_KPS,
    TOTAL_SEGMENTS,
    build_mock_models,
)
from app.classroom.runner import (
    ActionRejectedError,
    apply_action,
    apply_submission,
    classroom_stage,
    pending_interrupts,
    read_snapshot,
    start_classroom,
)


async def start_test_classroom(session_id: str):
    """用内存检查点开一节新课堂，返回图、模型和首讲后的快照。"""
    saver = InMemorySaver()
    models = build_mock_models()
    graph = build_graph(
        models.lecturer,
        models.assistant,
        models.examiner,
        SEGMENT_KPS,
        checkpointer=saver,
    )
    snapshot = await start_classroom(
        graph, session_id, "course-1", "v1", TOTAL_SEGMENTS
    )
    return graph, models, snapshot


@pytest.mark.asyncio
async def test_full_classroom_pauses_four_times():
    """完整课堂：3 次等待学生动作、1 次等待交卷，最后 2/3。"""
    graph, models, snapshot = await start_test_classroom("s1")

    # 暂停 1：首讲结束，等待学生动作
    interrupts = pending_interrupts(snapshot)
    assert len(interrupts) == 1
    assert interrupts[0].value == {
        "stage": "AWAITING_ACTION",
        "segment": 1,
        "taught_kps": ["kp1"],
    }
    assert classroom_stage(snapshot) == "AWAITING_ACTION"
    assert snapshot.values["next_segment"] == 2
    assert snapshot.values["taught_kps"] == ["kp1"]
    assert snapshot.values["current_lecture"] == LECTURE_1

    # 暂停 2：一次答疑结束，讲段进度不变
    snapshot = await apply_action(
        graph, "s1", {"type": "ask", "text": "为什么取到的是第二个元素？"}
    )
    assert len(pending_interrupts(snapshot)) == 1
    assert classroom_stage(snapshot) == "AWAITING_ACTION"
    assert snapshot.values["question_seq"] == 1
    assert snapshot.values["next_segment"] == 2
    assert snapshot.values["current_lecture"] == LECTURE_1
    assert snapshot.values["recent_messages"][-1].content == ANSWER_1

    # 暂停 3：第二讲结束
    snapshot = await apply_action(graph, "s1", {"type": "continue"})
    assert len(pending_interrupts(snapshot)) == 1
    assert snapshot.values["next_segment"] == 3
    assert snapshot.values["taught_kps"] == ["kp1", "kp2"]
    assert snapshot.values["current_lecture"] == LECTURE_2

    # 暂停 4：测验已保存，等待交卷
    snapshot = await apply_action(graph, "s1", {"type": "quiz"})
    assert len(pending_interrupts(snapshot)) == 1
    assert classroom_stage(snapshot) == "QUIZZING"
    assert pending_interrupts(snapshot)[0].value["stage"] == "QUIZZING"
    quiz = snapshot.values["quiz_draft"]
    assert [question["id"] for question in quiz] == ["q1", "q2", "q3"]
    assert len({question["stem"] for question in quiz}) == 3

    # 交卷后进入回顾，没有新的中断
    snapshot = await apply_submission(
        graph,
        "s1",
        {"request_id": "req-1", "answers": {"q1": "B", "q2": "F", "q3": "C"}},
    )
    assert pending_interrupts(snapshot) == []
    assert classroom_stage(snapshot) == "REVIEW"
    assert snapshot.values["submission_request_id"] == "req-1"
    assert snapshot.values["submission_id"].startswith("sub-")
    assert snapshot.values["grading_result"] == {
        "score": 2,
        "total": 3,
        "wrong_question_ids": ["q2"],
        "wrong_kps": ["kp2"],
    }
    assert models.lecturer.call_count == 2
    assert models.assistant.call_count == 1
    assert models.examiner.call_count == 1


@pytest.mark.asyncio
async def test_illegal_actions_rejected_and_interrupt_kept():
    """非法动作被拒绝，原中断保留，之后仍能用合法动作继续。"""
    graph, models, snapshot = await start_test_classroom("s2")

    # 等待提问时交卷
    with pytest.raises(ActionRejectedError):
        await apply_submission(graph, "s2", {"request_id": "r0", "answers": {}})
    snapshot = await read_snapshot(graph, "s2")
    assert len(pending_interrupts(snapshot)) == 1
    assert classroom_stage(snapshot) == "AWAITING_ACTION"

    # 讲完两讲后继续讲解
    await apply_action(graph, "s2", {"type": "continue"})
    with pytest.raises(ActionRejectedError) as exc_info:
        await apply_action(graph, "s2", {"type": "continue"})
    assert "讲完" in str(exc_info.value)

    # 拒绝后仍可开始测验
    snapshot = await apply_action(graph, "s2", {"type": "quiz"})
    assert classroom_stage(snapshot) == "QUIZZING"

    # 答题阶段不能提问
    with pytest.raises(ActionRejectedError):
        await apply_action(graph, "s2", {"type": "ask", "text": "还能提问吗？"})

    # 未知题目、未知选项
    with pytest.raises(ActionRejectedError):
        await apply_submission(
            graph, "s2", {"request_id": "r1", "answers": {"q9": "A"}}
        )
    with pytest.raises(ActionRejectedError):
        await apply_submission(
            graph, "s2", {"request_id": "r2", "answers": {"q1": "Z"}}
        )

    # 中断保留，允许部分作答并完成
    snapshot = await apply_submission(
        graph, "s2", {"request_id": "r3", "answers": {"q1": "B"}}
    )
    assert classroom_stage(snapshot) == "REVIEW"
    result = snapshot.values["grading_result"]
    assert result["score"] == 1
    assert result["wrong_question_ids"] == ["q2", "q3"]
    assert result["wrong_kps"] == ["kp2"]

    # 回顾阶段没有中断，不能再交卷
    with pytest.raises(ActionRejectedError):
        await apply_submission(graph, "s2", {"request_id": "r4", "answers": {}})


@pytest.mark.asyncio
async def test_quiz_after_first_lecture_only_contains_taught_kp():
    """第一讲后直接测验，题目只涉及 kp1。"""
    graph, models, snapshot = await start_test_classroom("s3")

    snapshot = await apply_action(graph, "s3", {"type": "quiz"})
    assert classroom_stage(snapshot) == "QUIZZING"
    quiz = snapshot.values["quiz_draft"]
    assert len(quiz) == 3
    assert {question["kp_id"] for question in quiz} == {"kp1"}
    assert models.lecturer.call_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("continue_first", [False, True])
async def test_rebuilt_graph_selects_quiz_at_action_time(continue_first):
    """从第一讲恢复，直接测验和继续后测验应使用不同的题卷。"""
    saver = InMemorySaver()
    models = build_mock_models()
    graph = build_graph(
        models.lecturer,
        models.assistant,
        models.examiner,
        SEGMENT_KPS,
        checkpointer=saver,
    )
    snapshot = await start_classroom(graph, "s4", "course-1", "v1", TOTAL_SEGMENTS)
    assert snapshot.values["next_segment"] == 2
    assert models.lecturer.call_count == 1

    # 按恢复出的进度创建新模型实例，再重新编译图
    rebuilt_models = build_mock_models(
        next_segment=snapshot.values["next_segment"],
        question_seq=snapshot.values["question_seq"],
    )
    rebuilt = build_graph(
        rebuilt_models.lecturer,
        rebuilt_models.assistant,
        rebuilt_models.examiner,
        SEGMENT_KPS,
        checkpointer=saver,
    )
    if continue_first:
        snapshot = await apply_action(rebuilt, "s4", {"type": "continue"})
        assert snapshot.values["current_lecture"] == LECTURE_2
        assert snapshot.values["next_segment"] == 3

    snapshot = await apply_action(rebuilt, "s4", {"type": "quiz"})
    assert classroom_stage(snapshot) == "QUIZZING"
    quiz = snapshot.values["quiz_draft"]
    assert len(quiz) == 3
    expected = {"kp1", "kp2"} if continue_first else {"kp1"}
    assert {q["kp_id"] for q in quiz} == expected
    assert rebuilt_models.examiner.call_count == 1
    assert rebuilt_models.lecturer.call_count == int(continue_first)
    assert models.lecturer.call_count == 1


def test_persistent_classroom_flow(pg_room, pg_run):
    from app.db.models import (
        ClassroomMessage,
        MessageCitation,
        Question,
        Quiz,
        Submission,
    )

    async def run():
        sid = pg_room.sid
        async with pg_room.open() as (graph, _, bots):
            await pg_room.start(graph)
            await apply_action(graph, sid, {"type": "ask", "text": "为什么取到梨？"})
            await apply_action(graph, sid, {"type": "continue"})
            quiz = await apply_action(graph, sid, {"type": "quiz"})
            ids = [q["id"] for q in quiz.values["quiz_draft"]]
            result = await apply_submission(
                graph,
                sid,
                dict(request_id="flow", answers=dict(zip(ids, "BFC", strict=True))),
            )
            assert result.values["stage"] == "REVIEW"
            assert result.values["grading_result"] == dict(
                score=2, total=3, wrong_question_ids=[ids[1]], wrong_kps=["kp2"]
            )
            assert result.values["next_segment"] == 3
            assert bots.examiner.call_count == 1
        assert [row.message_key for row in pg_room.rows(ClassroomMessage)] == [
            "lecture:1",
            "ask:1",
            "answer:1",
            "lecture:2",
        ]
        assert len(pg_room.rows(MessageCitation)) == 3
        assert [str(row.id) for row in pg_room.rows(Question)] == ids
        assert len(pg_room.rows(Quiz)) == len(pg_room.rows(Submission)) == 1

    pg_run(run())
