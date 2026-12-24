"""两个等待节点。

interrupt() 是节点的第一条可执行语句：恢复时节点会从头执行，
所以它前面不能有写数据库、调用模型、打印或计数之类的代码。
"""

from langgraph.types import interrupt

from app.classroom.schemas import ActionPayload, SubmissionPayload
from app.classroom.state import ClassroomState


def await_action(state: ClassroomState) -> dict:
    """等待学生动作，载荷只暴露阶段、讲段和已讲知识点。"""
    payload = interrupt(
        {
            "stage": "AWAITING_ACTION",
            "segment": state["next_segment"] - 1,
            "taught_kps": state["taught_kps"],
        }
    )
    action = ActionPayload.model_validate(payload)
    return {"action": action.model_dump(exclude_none=True), "quiz_error": None}


def await_submission(state: ClassroomState) -> dict:
    """等待交卷，载荷只暴露阶段和测验 ID。"""
    payload = interrupt({"stage": "QUIZZING", "quiz_id": state["quiz_id"]})
    submission = SubmissionPayload.model_validate(payload)
    return {
        "submission_request_id": submission.request_id,
        "submitted_answers": submission.answers,
    }
