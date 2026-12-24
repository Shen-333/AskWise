"""模拟聊天模型的测试（任务 1.6）。

运行方式（在 backend/ 目录下）：
    uv run --locked python -m pytest tests/test_llm_mock.py -v
"""

import pytest
from langchain_core.messages import HumanMessage
from pydantic import ValidationError

from app.classroom.llm_mock import (
    FAULT_BAD_FORMAT,
    FAULT_TIMEOUT,
    MockChatModel,
    MockScriptExhaustedError,
)
from app.classroom.mock_scenario import (
    ANSWER_1,
    LECTURE_1,
    LECTURE_2,
    QUIZ_JSON,
)
from app.classroom.schemas import QuizOutput


async def collect_stream(model: MockChatModel, prompt: str = "请继续") -> list[str]:
    """完整消费一次流式输出，返回按顺序收到的文本片段。"""
    pieces = []
    async for chunk in model.astream([HumanMessage(content=prompt)]):
        assert isinstance(chunk.content, str)
        pieces.append(chunk.content)
    return pieces


@pytest.mark.asyncio
async def test_three_calls_return_scripts_in_order():
    """手册必测：连续三次调用得到三份不同内容，顺序与脚本一致。"""
    model = MockChatModel(
        role="examiner",
        responses=["第一份脚本", "第二份脚本", "第三份脚本"],
    )
    results = []
    for _ in range(3):
        reply = await model.ainvoke([HumanMessage(content="请继续")])
        results.append(reply.content)
    assert results == ["第一份脚本", "第二份脚本", "第三份脚本"]
    assert len(set(results)) == 3
    assert model.call_count == 3


@pytest.mark.asyncio
async def test_timeout_only_affects_target_call():
    """手册必测：只设置第 2 次超时，首尾两次调用正常。"""
    model = MockChatModel(
        role="examiner",
        responses=["第一份脚本", "第二份脚本", "第三份脚本"],
        faults={2: FAULT_TIMEOUT},
    )
    first = await model.ainvoke([HumanMessage(content="请继续")])
    assert first.content == "第一份脚本"

    with pytest.raises(TimeoutError) as exc_info:
        await model.ainvoke([HumanMessage(content="请继续")])
    assert "第 2 次" in str(exc_info.value)

    third = await model.ainvoke([HumanMessage(content="请继续")])
    assert third.content == "第二份脚本"
    assert model.call_count == 3


@pytest.mark.asyncio
async def test_roles_stream_in_chunks():
    """讲师和助教按片段输出，拼接后与原文完全一致。"""
    lecturer = MockChatModel(role="lecturer", responses=[LECTURE_1, LECTURE_2])
    assistant = MockChatModel(role="assistant", responses=[ANSWER_1])

    lecture_pieces = await collect_stream(lecturer, "讲第 1 段")
    assert len(lecture_pieces) > 1
    assert all(piece for piece in lecture_pieces)
    assert "".join(lecture_pieces) == LECTURE_1
    assert lecturer.call_count == 1

    answer_pieces = await collect_stream(assistant, "回答追问")
    assert len(answer_pieces) > 1
    assert all(piece for piece in answer_pieces)
    assert "".join(answer_pieces) == ANSWER_1

    second_pieces = await collect_stream(lecturer, "讲第 2 段")
    assert "".join(second_pieces) == LECTURE_2
    assert "".join(second_pieces) != "".join(lecture_pieces)
    assert lecturer.call_count == 2


@pytest.mark.asyncio
async def test_examiner_output_passes_quiz_validation():
    """正常出题：返回文本能通过 QuizOutput 校验并转成状态草稿。"""
    examiner = MockChatModel(role="examiner", responses=[QUIZ_JSON])
    reply = await examiner.ainvoke([HumanMessage(content="请出 3 道题")])

    quiz = QuizOutput.model_validate_json(reply.content)
    assert len(quiz.root) == 3
    assert {question.type for question in quiz.root} == {"single_choice", "true_false"}
    assert {question.kp_id for question in quiz.root} == {"kp1", "kp2"}

    draft = [question.model_dump() for question in quiz.root]
    assert isinstance(draft, list)
    assert all(isinstance(question, dict) for question in draft)


@pytest.mark.asyncio
async def test_bad_format_then_retry_succeeds():
    """错误格式：首次返回损坏 JSON，重试取到原计划的测验。"""
    examiner = MockChatModel(
        role="examiner",
        responses=[QUIZ_JSON],
        faults={1: FAULT_BAD_FORMAT},
    )
    first = await examiner.ainvoke([HumanMessage(content="请出 3 道题")])
    with pytest.raises(ValidationError):
        QuizOutput.model_validate_json(first.content)

    second = await examiner.ainvoke([HumanMessage(content="请再出一次")])
    quiz = QuizOutput.model_validate_json(second.content)
    assert len(quiz.root) == 3


@pytest.mark.asyncio
async def test_stream_timeout_isolated_between_roles():
    """流式超时只影响目标调用，另一角色的计数不受影响。"""
    lecturer = MockChatModel(
        role="lecturer",
        responses=[LECTURE_1, LECTURE_2],
        faults={2: FAULT_TIMEOUT},
    )
    assistant = MockChatModel(role="assistant", responses=[ANSWER_1])

    first_pieces = await collect_stream(lecturer, "讲第 1 段")
    assert "".join(first_pieces) == LECTURE_1
    assert lecturer.call_count == 1

    answer_pieces = await collect_stream(assistant, "回答追问")
    assert "".join(answer_pieces) == ANSWER_1
    assert assistant.call_count == 1

    # 消费流的循环必须放在 pytest.raises 里，创建迭代器时还没执行模型代码
    with pytest.raises(TimeoutError):
        async for _ in lecturer.astream([HumanMessage(content="讲第 2 段")]):
            pass
    assert lecturer.call_count == 2


@pytest.mark.asyncio
async def test_script_exhausted_raises_clear_error():
    """正常响应耗尽时抛出明确异常，指出角色和调用序号。"""
    model = MockChatModel(role="assistant", responses=["唯一回答"])
    await model.ainvoke([HumanMessage(content="问一次")])

    with pytest.raises(MockScriptExhaustedError) as exc_info:
        await model.ainvoke([HumanMessage(content="再问一次")])
    assert "assistant" in str(exc_info.value)
    assert "第 2 次" in str(exc_info.value)
