"""课堂状态定义（对应 TRD 第 3 节）。

课堂状态保存在 LangGraph 的检查点中，是课堂进度的唯一来源。
所有字段都允许缺省：节点只返回本次更新的字段，由 LangGraph 合并到已有状态。
"""

from typing import Literal, TypedDict

from langchain_core.messages import AnyMessage

# 写入检查点的阶段。讲解中、答疑中、出题中、判分中这类处理中的名称
# 不写入检查点，由正在运行的操作推导（TRD 6.3 节）。
Stage = Literal["AWAITING_ACTION", "QUIZZING", "REVIEW"]


class GradingResult(TypedDict):
    """判分结果，由 grade 节点写入，供保存提交和回顾使用。"""

    score: int
    total: int
    wrong_question_ids: list[str]
    wrong_kps: list[str]


class ClassroomState(TypedDict, total=False):
    """课堂在检查点中保存的全部字段，按写入时机分组。"""

    # 开课：会话 ID 同时用作 thread_id，课程和资料版本固定
    session_id: str
    course_id: str
    version_id: str

    # 初始化与讲解：下一讲从 1 开始，总数来自课程，已讲 ID 列表初始为空
    next_segment: int
    total_segments: int
    taught_kps: list[str]
    current_lecture: str
    lecture_texts: dict[str, str]  # 内存课堂按讲保留正文，独立于最近六条对话

    # 阶段切换：只在中断点变化
    stage: Stage

    # 互动：已校验动作字典、已回答次数（从 0 起）、摘要、困惑知识点 ID
    action: dict
    question_seq: int
    summary: str
    confusion: list[str]

    # 消息更新：最近 6 条原始消息，节点整体覆盖，
    # 不要用 add_messages 合并历史，否则无法保证只留下 6 条
    recent_messages: list[AnyMessage]

    # 生成与保存测验：操作 ID、校验通过的题目数据、入库后的测验 ID
    returned_quiz_id: str
    quiz_op_id: str
    quiz_origin: str
    quiz_error: str | None
    quiz_draft: list[dict]
    quiz_id: str

    # 交卷与保存结果：请求 ID、题目 ID 到选项 ID 的映射、提交记录 ID
    submission_request_id: str
    submitted_answers: dict[str, str]
    submission_id: str

    # 判分结果：答对题数、总题数、错题 ID 列表和错题知识点 ID 列表
    grading_result: GradingResult
