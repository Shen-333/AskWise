"""讲师和助教节点：调用模型生成教学内容，结果写入状态。"""

import asyncio
from collections.abc import Awaitable, Callable

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage

from app.db.repository import ClassroomRepository
from app.classroom.assistant import generate_answer
from app.llm.client import ModelClient
from app.classroom.llm_mock import MockChatModel
from app.classroom.lecture import LectureResources, generate_lecture
from app.classroom.state import ClassroomState

# 节点都是异步函数，返回本次更新的字段
Node = Callable[[ClassroomState], Awaitable[dict]]


def with_persistence(
    node: Node,
    repository: ClassroomRepository,
    model: BaseChatModel | ModelClient,
    *,
    segments: list[str] | None = None,
) -> Node:
    """生成和降级共用一个事务入口。重放先读已提交记录，避免再次调用模型。"""

    async def persist(state: ClassroomState) -> dict:
        if segments is None:
            kp = state["taught_kps"][-1]
        else:
            index = state["next_segment"] - 1
            if not 0 <= index < len(segments):
                raise ValueError("讲段序号超出课程范围")
            kp = segments[index]
        kwargs = dict(lecture=segments is not None, kp=kp)
        previous = await asyncio.to_thread(repository.teaching, state, **kwargs)
        if previous is not None:
            message = previous["recent_messages"][-1]
            if (
                isinstance(model, MockChatModel)
                and message.additional_kwargs["origin"] == "mock"
            ):
                model.reuse_saved(message.content)
            return previous
        generated = await node(state)
        return await asyncio.to_thread(
            repository.teaching, state, generated=generated, **kwargs
        )

    return persist


def make_lecture_node(
    lecturer: BaseChatModel | ModelClient,
    segment_kps: list[str],
    resources: LectureResources | None = None,
) -> Node:
    """创建讲师节点：取当前讲段的知识点，流式生成讲解。"""

    async def lecture(state: ClassroomState) -> dict:
        segment = state["next_segment"]
        if segment > state["total_segments"]:
            raise ValueError("全部讲段已经讲完，没有下一讲")
        kp_id = segment_kps[segment - 1]

        if resources is not None:
            text, metadata, message_id = await generate_lecture(
                lecturer, resources, state, kp_id
            )
            message = AIMessage(
                content=text, name="lecturer", id=message_id, additional_kwargs=metadata
            )
        else:
            pieces: list[str] = []
            async for chunk in lecturer.astream(
                [HumanMessage(content=f"请讲解知识点 {kp_id}")]
            ):
                pieces.append(chunk.content)
            text = "".join(pieces)

            message = AIMessage(content=text, name="lecturer")
        messages = [*state.get("recent_messages", []), message][-6:]
        return {
            "next_segment": segment + 1,
            "taught_kps": [*state.get("taught_kps", []), kp_id],
            "current_lecture": text,
            "lecture_texts": {**state.get("lecture_texts", {}), kp_id: text},
            "stage": "AWAITING_ACTION",
            "recent_messages": messages,
        }

    return lecture


def make_answer_node(
    assistant: BaseChatModel | ModelClient,
    resources: LectureResources | None = None,
    summarizer: BaseChatModel | ModelClient | None = None,
) -> Node:
    """创建助教节点：接续当前讲义回答追问，记录问题与回答。"""

    async def answer(state: ClassroomState) -> dict:
        question = state["action"].get("text") or ""

        memory = {}
        if summarizer is not None:
            if resources is None:
                raise ValueError("助教缺少课程资料")
            reply, memory = await generate_answer(
                assistant, summarizer, resources, state
            )
        else:
            pieces = []
            async for chunk in assistant.astream([HumanMessage(content=question)]):
                pieces.append(chunk.content)
            reply = AIMessage(content="".join(pieces), name="assistant")

        new_messages = [HumanMessage(content=question, name="student"), reply]
        return {
            **memory,
            "question_seq": state.get("question_seq", 0) + 1,
            "stage": "AWAITING_ACTION",
            "recent_messages": [*state.get("recent_messages", []), *new_messages][-6:],
        }

    return answer
