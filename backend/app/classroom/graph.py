"""课堂状态图：注册 8 个节点和条件边（TRD 4.1 节）。

图定义与检查点保存器解耦：内存演示和 PostgreSQL 续课共用同一份图。
"""

from functools import partial

from langchain_core.language_models import BaseChatModel
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from app.classroom.lecture import LectureResources
from app.classroom.nodes import (
    await_action,
    await_submission,
    grade,
    make_answer_node,
    make_generate_quiz_node,
    make_lecture_node,
    save_quiz,
    save_submission,
)
from app.classroom.nodes.quiz import Examiner
from app.classroom.nodes.teaching import with_persistence
from app.classroom.state import ClassroomState
from app.db.repository import ClassroomRepository
from app.llm.client import ModelClient


def _route_action(state: ClassroomState) -> str:
    """按学生动作选择下一个节点。"""
    return state["action"]["type"]


def build_graph(
    lecturer: BaseChatModel | ModelClient,
    assistant: BaseChatModel | ModelClient,
    examiner: Examiner,
    segment_kps: list[str],
    checkpointer: BaseCheckpointSaver | None = None,
    *,
    repository: ClassroomRepository | None = None,
    lecture_resources: LectureResources | None = None,
    summarizer: BaseChatModel | ModelClient | None = None,
) -> CompiledStateGraph:
    """构建并编译课堂状态图。

    三个角色的模型由调用方创建，课堂之间不共享实例；
    segment_kps 是讲段序号到知识点 ID 的映射，索引 0 对应第 1 讲。
    """
    if summarizer is not None and lecture_resources is None:
        raise ValueError("启用助教摘要需传入课程资料")
    builder = StateGraph(ClassroomState)

    lecture = make_lecture_node(lecturer, segment_kps, lecture_resources)
    answer = make_answer_node(assistant, lecture_resources, summarizer)
    if repository is not None:
        lecture = with_persistence(lecture, repository, lecturer, segments=segment_kps)
        answer = with_persistence(answer, repository, assistant)
    builder.add_node("lecture", lecture)
    builder.add_node("await_action", await_action)
    builder.add_node("answer", answer)
    builder.add_node(
        "generate_quiz",
        make_generate_quiz_node(examiner, lecture_resources, repository),
    )
    builder.add_node(
        "save_quiz", repository.save_quiz if repository is not None else save_quiz
    )
    builder.add_node("await_submission", await_submission)
    grader = (
        grade
        if repository is None
        else partial(grade, read_questions=repository.grading_questions)
    )
    builder.add_node("grade", grader)
    builder.add_node(
        "save_submission",
        repository.save_submission if repository is not None else save_submission,
    )

    builder.add_edge(START, "lecture")
    builder.add_edge("lecture", "await_action")
    builder.add_conditional_edges(
        "await_action",
        _route_action,
        {"ask": "answer", "continue": "lecture", "quiz": "generate_quiz"},
    )
    builder.add_edge("answer", "await_action")
    builder.add_conditional_edges(
        "generate_quiz",
        lambda state: "retry" if state.get("quiz_error") else "ready",
        {"retry": "await_action", "ready": "save_quiz"},
    )
    builder.add_edge("save_quiz", "await_submission")
    builder.add_edge("await_submission", "grade")
    builder.add_edge("grade", "save_submission")
    builder.add_edge("save_submission", END)

    return builder.compile(checkpointer=checkpointer)
