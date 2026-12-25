"""课堂运行器：开课、读取快照、校验动作、恢复课堂。

运行器只与状态图交互，业务写入由图中注入的仓储完成。
非法动作在送入图之前被拒绝，原有中断保持不变。
"""

from collections.abc import Callable
from typing import Any
from uuid import uuid4

from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, Interrupt, StateSnapshot
from pydantic import ValidationError

from app.classroom.grading import validate_answers
from app.classroom.schemas import ActionPayload, SubmissionPayload
from app.classroom.state import ClassroomState
from app.core.logging import log_context

# 节点更新回调，参数是节点名和本次更新的字段
UpdateCallback = Callable[[str, dict], None]


class ActionRejectedError(ValueError):
    """学生动作被拒绝，检查点和原有中断不受影响。"""


def thread_config(session_id: str) -> dict:
    """会话 ID 同时用作 thread_id。"""
    return {"configurable": {"thread_id": session_id}}


def new_classroom_state(
    session_id: str,
    course_id: str,
    version_id: str,
    total_segments: int,
) -> ClassroomState:
    """新课堂的显式初始状态。阶段由首讲完成后的节点写入。"""
    return {
        "session_id": session_id,
        "course_id": course_id,
        "version_id": version_id,
        "next_segment": 1,
        "total_segments": total_segments,
        "question_seq": 0,
        "taught_kps": [],
        "recent_messages": [],
        "confusion": [],
        "summary": "",
    }


async def read_snapshot(graph: CompiledStateGraph, session_id: str) -> StateSnapshot:
    """读取课堂快照。只读取不会推进课堂。"""
    return await graph.aget_state(thread_config(session_id))


def pending_interrupts(snapshot: StateSnapshot) -> list[Interrupt]:
    """待恢复的中断。重启后这里仍有值，但不算新的暂停。"""
    return [interrupt for task in snapshot.tasks for interrupt in task.interrupts]


def classroom_stage(snapshot: StateSnapshot) -> str:
    """检查点中的阶段。处理中的状态不写入这里。"""
    return snapshot.values.get("stage", "")


def _error_text(exc: ValidationError) -> str:
    return "；".join(error["msg"] for error in exc.errors())


def _parse_action(payload: Any) -> dict:
    try:
        action = ActionPayload.model_validate(payload)
    except ValidationError as exc:
        raise ActionRejectedError(_error_text(exc)) from exc
    return action.model_dump(exclude_none=True)


def _parse_submission(payload: Any) -> dict:
    try:
        submission = SubmissionPayload.model_validate(payload)
    except ValidationError as exc:
        raise ActionRejectedError(_error_text(exc)) from exc
    return submission.model_dump()


def _require_pending_interrupt(snapshot: StateSnapshot) -> None:
    if not pending_interrupts(snapshot):
        raise ActionRejectedError("课堂当前没有等待恢复的操作")


async def _run(
    graph: CompiledStateGraph,
    session_id: str,
    graph_input: Any,
    on_update: UpdateCallback | None = None,
    on_event: Callable[[dict], None] | None = None,
) -> StateSnapshot:
    """执行一次图调用，返回调用后的快照。

    每个新中断只由调用方计数一次；这里只负责读取。
    """
    config = thread_config(session_id)
    action = (
        graph_input.resume.get("type", "submit")
        if isinstance(graph_input, Command) and isinstance(graph_input.resume, dict)
        else "start"
    )
    node = {
        "start": "lecture",
        "continue": "lecture",
        "ask": "answer",
        "quiz": "generate_quiz",
        "submit": "grade",
    }.get(action)
    if graph_input is None:
        node = "resume_save"
    with log_context(session_id=session_id, trace_id=uuid4().hex, node=node):
        async for mode, chunk in graph.astream(
            graph_input, config, stream_mode=["updates", "custom"]
        ):
            if mode == "custom":
                if on_event is not None:
                    on_event(chunk)
                continue
            for node, update in chunk.items():
                if node == "__interrupt__" or on_update is None:
                    continue
                on_update(node, update)
    return await graph.aget_state(config)


async def resume_pending_save(
    graph: CompiledStateGraph,
    session_id: str,
    on_update: UpdateCallback | None = None,
) -> StateSnapshot:
    """恢复尚未推进检查点的保存节点，不重新发送学生动作或分配操作 ID。"""
    snapshot = await read_snapshot(graph, session_id)
    if pending_interrupts(snapshot) or snapshot.next not in {
        ("save_quiz",),
        ("save_submission",),
    }:
        raise ActionRejectedError("当前没有待恢复的保存节点")
    return await _run(graph, session_id, None, on_update)


async def start_classroom(
    graph: CompiledStateGraph,
    session_id: str,
    course_id: str,
    version_id: str,
    total_segments: int,
    on_update: UpdateCallback | None = None,
    on_event: Callable[[dict], None] | None = None,
) -> StateSnapshot:
    """新开课堂并生成第一讲，只在首次开课时调用。"""
    initial = new_classroom_state(session_id, course_id, version_id, total_segments)
    return await _run(graph, session_id, initial, on_update, on_event)


async def apply_action(
    graph: CompiledStateGraph,
    session_id: str,
    payload: Any,
    on_update: UpdateCallback | None = None,
    on_event: Callable[[dict], None] | None = None,
) -> StateSnapshot:
    """校验学生动作并恢复等待动作的中断。"""
    snapshot = await read_snapshot(graph, session_id)
    _require_pending_interrupt(snapshot)
    values = snapshot.values

    if values.get("stage") != "AWAITING_ACTION":
        raise ActionRejectedError("当前阶段不能执行该操作")

    action = _parse_action(payload)
    if action["type"] == "continue" and values.get("next_segment", 1) > values.get(
        "total_segments", 0
    ):
        raise ActionRejectedError("全部讲段已经讲完，不能继续讲解")
    if action["type"] == "quiz" and not values.get("taught_kps"):
        raise ActionRejectedError("至少完成一个讲段后才能开始测验")

    return await _run(graph, session_id, Command(resume=action), on_update, on_event)


async def apply_submission(
    graph: CompiledStateGraph,
    session_id: str,
    payload: Any,
    on_update: UpdateCallback | None = None,
    on_event: Callable[[dict], None] | None = None,
) -> StateSnapshot:
    """校验交卷载荷并恢复等待交卷的中断。"""
    snapshot = await read_snapshot(graph, session_id)
    _require_pending_interrupt(snapshot)
    values = snapshot.values

    if values.get("stage") != "QUIZZING":
        raise ActionRejectedError("当前阶段不能交卷")

    submission = _parse_submission(payload)
    # 中断恢复前先拒绝非法请求，判分节点再独立核对原卷。
    try:
        validate_answers(values.get("quiz_draft", []), submission["answers"])
    except ValueError as exc:
        raise ActionRejectedError(str(exc)) from exc

    return await _run(
        graph, session_id, Command(resume=submission), on_update, on_event
    )


async def retry_pending_node(
    graph: CompiledStateGraph,
    session_id: str,
    on_update: UpdateCallback | None = None,
    on_event: Callable[[dict], None] | None = None,
) -> StateSnapshot:
    """仅在操作层确认重试载荷一致后恢复失败节点，保留已提交的动作。"""
    snapshot = await read_snapshot(graph, session_id)
    if snapshot.next in {("save_quiz",), ("save_submission",)}:
        return await resume_pending_save(graph, session_id, on_update)
    if pending_interrupts(snapshot) or snapshot.next not in {
        ("lecture",),
        ("answer",),
        ("generate_quiz",),
        ("grade",),
    }:
        raise ActionRejectedError("没有可重试节点")
    return await _run(graph, session_id, None, on_update, on_event)


async def return_to_lesson(graph: CompiledStateGraph, sid: str, quiz_id: str):
    """从已完成的图恢复到等待动作，兼容旧版 REVIEW 检查点。"""
    snap = await read_snapshot(graph, sid)
    state = snap.values
    if state.get("stage") == "REVIEW" and state.get("quiz_id") == quiz_id:
        # 采用讲解完成后的出边，不重跑讲师。保留已讲范围、摘要及消息。
        await graph.aupdate_state(
            thread_config(sid),
            dict(
                stage="AWAITING_ACTION",
                quiz_id="",
                quiz_origin="",
                quiz_op_id="",
                quiz_error=None,
                quiz_draft=[],
                submission_id="",
                submission_request_id="",
                submitted_answers={},
                grading_result={},
                returned_quiz_id=quiz_id,
            ),
            as_node="lecture",
        )
        snap = await read_snapshot(graph, sid)
    if (
        snap.values.get("returned_quiz_id") != quiz_id
        or snap.values.get("stage") != "AWAITING_ACTION"
        or snap.next != ("await_action",)
    ):
        raise ActionRejectedError("当前不能返回课堂")
    if not pending_interrupts(snap):
        await _run(graph, sid, None)
