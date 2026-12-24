"""讲师和助教节点：调用模型生成教学内容，结果写入状态。"""

from collections.abc import Awaitable, Callable

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage

from app.classroom.assistant import generate_answer
from app.llm.client import ModelClient
from app.classroom.lecture import LectureResources, generate_lecture
from app.classroom.state import ClassroomState

# 节点都是异步函数，返回本次更新的字段
Node = Callable[[ClassroomState], Awaitable[dict]]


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
