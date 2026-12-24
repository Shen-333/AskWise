"""出题、保存测验、判分和保存提交。"""

import uuid
from collections.abc import Awaitable, Callable

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage

from app.classroom.examiner import generate_exam
from app.classroom.lecture import LectureResources
from app.db.repository import ClassroomRepository
from app.classroom.llm_mock import MockChatModel
from app.classroom.quiz_validation import QuizUnavailable
from app.classroom.schemas import QuizOutput
from app.llm.client import ModelClient
from app.classroom.state import ClassroomState, GradingResult

Node = Callable[[ClassroomState], Awaitable[dict]]


# 可直接注入聊天模型，也可注入按已讲范围选择模型的函数。
Examiner = BaseChatModel | ModelClient | Callable[[frozenset[str]], BaseChatModel]


def make_generate_quiz_node(
    examiner: Examiner,
    resources: LectureResources | None = None,
    repository: ClassroomRepository | None = None,
) -> Node:
    """创建出题节点：调用出题官，校验题目并确认知识点都已讲过。"""

    async def generate_quiz(state: ClassroomState) -> dict:
        taught = frozenset(state.get("taught_kps", []))
        if not taught:
            raise ValueError("尚未讲解，不能出题")
        model = (
            examiner
            if isinstance(examiner, (BaseChatModel, ModelClient))
            else examiner(taught)
        )
        if not isinstance(model, MockChatModel):
            if resources is not None:
                try:
                    return await generate_exam(model, resources, state, repository)
                except QuizUnavailable as exc:
                    return {"quiz_error": str(exc), "stage": "AWAITING_ACTION"}
            if repository is not None:
                raise ValueError("持久化出题必须提供课程资料")
        # 保留无教材的适配器测试与按讲段范围选卷的模拟脚本。
        scope = "、".join(sorted(taught))
        reply = await model.ainvoke(
            [
                HumanMessage(
                    content=f"请仅根据已讲知识点（{scope}）生成 3 道题，只输出 JSON 数组"
                )
            ]
        )
        quiz = QuizOutput.model_validate_json(reply.content)

        out_of_scope = sorted({q.kp_id for q in quiz.root if q.kp_id not in taught})
        if out_of_scope:
            raise ValueError(f"题目涉及未讲知识点：{out_of_scope}")

        return {
            "quiz_op_id": f"quiz-op-{uuid.uuid4().hex}",
            "quiz_origin": "mock" if isinstance(model, MockChatModel) else "model",
            "quiz_draft": quiz.model_dump(),
        }

    return generate_quiz


def save_quiz(state: ClassroomState) -> dict:
    """分配测验 ID 和稳定的题目 ID，阶段进入答题。

    复制每道题再改 ID，禁止原地修改共享的示范样例。
    """
    quiz_id = f"quiz-{uuid.uuid4().hex[:12]}"
    questions = []
    for index, question in enumerate(state["quiz_draft"], start=1):
        saved = dict(question)
        saved["id"] = f"q{index}"
        questions.append(saved)
    return {"quiz_id": quiz_id, "quiz_draft": questions, "stage": "QUIZZING"}


def grade(state: ClassroomState) -> dict:
    """按题目 ID 比较选项 ID，未作答算错；只做计算，不调用模型。"""
    answers = state.get("submitted_answers", {})
    wrong_ids: list[str] = []
    wrong_kps: list[str] = []
    for question in state["quiz_draft"]:
        question_id = question["id"]
        if answers.get(question_id) == question["answer"]:
            continue
        wrong_ids.append(question_id)
        if question["kp_id"] not in wrong_kps:
            wrong_kps.append(question["kp_id"])

    total = len(state["quiz_draft"])
    result: GradingResult = {
        "score": total - len(wrong_ids),
        "total": total,
        "wrong_question_ids": wrong_ids,
        "wrong_kps": wrong_kps,
    }
    return {"grading_result": result}


def save_submission(state: ClassroomState) -> dict:
    """写入模拟提交 ID，保留判分结果，阶段进入回顾。"""
    return {"submission_id": f"sub-{uuid.uuid4().hex[:12]}", "stage": "REVIEW"}
