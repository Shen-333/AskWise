"""用真实状态图和固定模型验证助教分支，不请求外部服务。"""

import json
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid5

import pytest
from langchain_core.messages import AIMessage, AIMessageChunk
from langgraph.checkpoint.memory import InMemorySaver

from app.classroom.graph import build_graph
from app.classroom.lecture import LectureResources
from app.classroom.llm_mock import MockChatModel
from app.classroom.runner import start_classroom, apply_action
from app.llm.client import ModelClient
from app.rag.ingest import load_course
from app.rag.retriever import Hit

pytestmark = pytest.mark.asyncio
DATA = load_course(Path(__file__).resolve().parents[2] / "courses/python-list-dict")
POINTS = [p.id for p in DATA.course.knowledge_points]
QUESTION = "为什么 items[1] 是第二个元素？"
ANSWER = "列表从 0 开始，所以 `items[1]` 是梨。[1]"
MEMORY = '{"summary":"学生在学列表索引","confusion":["kp1"]}'
LECTURE = '示例\n```python\nitems=["苹果","梨"]\nprint(items[1])\n```\n梨。[1]'
L2 = '修改\n```python\nitems=[]\nitems.append("桃")\n```\n追加。[1]'


def hit(seq):
    chunk = DATA.chunks[seq - 1]
    return Hit(
        str(uuid5(DATA.version_id, str(seq))),
        "kp1" if seq == 1 else "kp2",
        chunk.heading,
        chunk.content,
        0.2,
    )


class Bot:
    def __init__(self, output=ANSWER):
        self.prompts = []
        self.output = output

    async def astream(self, messages, **kwargs):
        self.prompts.append(json.loads(messages[-1].content))
        for char in self.output:
            yield AIMessageChunk(content=char)


async def setup_classroom(bot, summary, search):
    graph = build_graph(
        MockChatModel(responses=[LECTURE, L2]),
        bot,
        MockChatModel(),
        POINTS,
        InMemorySaver(),
        lecture_resources=LectureResources(DATA, search),
        summarizer=summary,
    )
    await start_classroom(
        graph, "s", str(DATA.course_id), str(DATA.version_id), len(POINTS)
    )
    return graph


async def ask(graph, text=QUESTION):
    events = []
    snap = await apply_action(
        graph, "s", {"type": "ask", "text": text}, on_event=events.append
    )
    state = snap.values
    assert state["stage"] == "AWAITING_ACTION"
    reply = state["recent_messages"][-1]
    assert reply.name == "assistant"
    assert state["recent_messages"][-2].content == text
    assert events[0]["event"] == "msg_start" and events[-1]["event"] == "msg_end"
    assert all(e["data"]["message_id"] == reply.id for e in events)
    assert events[-1]["data"]["citations"] == reply.additional_kwargs["citations"]
    return state, reply, events


async def test_context_and_followup_across_segments():
    bot = Bot()
    summary = MockChatModel(responses=[MEMORY] * 4)
    search = AsyncMock(
        side_effect=[[hit(1)], [hit(1)], [hit(3)], [hit(1)], [hit(1)], [hit(1)]]
    )
    graph = await setup_classroom(bot, summary, search)
    state, reply, events = await ask(graph)
    assert state["question_seq"] == 1 and state["next_segment"] == 2
    assert state["current_lecture"] == bot.prompts[0]["当前讲义"] == LECTURE
    assert (
        reply.content
        == "".join(e["data"]["text"] for e in events if e["event"] == "msg_delta")
        == ANSWER
    )
    assert reply.additional_kwargs["citations"][0]["chunk_id"] == hit(1).chunk_id
    await apply_action(graph, "s", {"type": "continue"})
    for i in range(3):
        state, reply, _ = await ask(graph, "回到第一讲，为什么取到梨？")
        assert state["question_seq"] == i + 2
    assert state["current_lecture"] == L2 and state["next_segment"] == 3
    assert state["taught_kps"] == ["kp1", "kp2"]
    assert len(state["recent_messages"]) == len(bot.prompts[-1]["最近对话"]) == 6
    assert bot.prompts[-1]["互动摘要"] == "学生在学列表索引"
    assert bot.prompts[-1]["本次资料"][0]["原文"] == hit(1).content
    assert search.await_args.kwargs == dict(
        course_id=str(DATA.course_id),
        version_id=str(DATA.version_id),
        kp_ids=["kp1", "kp2"],
        top_k=4,
        query="回到第一讲，为什么取到梨？\n列表的修改",
    )


@pytest.mark.parametrize("failure", [None, TimeoutError()])
async def test_no_chat_on_empty_or_failed_retrieval(failure):
    bot = Bot()
    summary = MockChatModel()
    search = AsyncMock(side_effect=[[hit(1)], failure or []])
    graph = await setup_classroom(bot, summary, search)
    state, reply, events = await ask(graph, "今天天气怎么样")
    assert search.await_args.kwargs["query"] == "今天天气怎么样\n列表的创建与索引"
    assert not bot.prompts and summary.call_count == 0
    assert state["question_seq"] == 1
    assert events[-2]["data"]["text"] == reply.content
    if failure:
        assert "稍后再试" in reply.content and not reply.additional_kwargs["citations"]
    else:
        assert "依据不足" in reply.content
        assert reply.additional_kwargs["citations"][0]["chunk_id"] == hit(1).chunk_id


@pytest.mark.parametrize(
    "bad", ["[{", '{"summary":"新摘要","confusion":["kp5"]}', TimeoutError()]
)
async def test_invalid_memory_preserves_answer_and_previous_state(bad):
    summarizer = AsyncMock()
    summarizer.ainvoke.side_effect = [
        AIMessage(content=MEMORY),
        bad if isinstance(bad, Exception) else AIMessage(content=bad),
    ]
    graph = await setup_classroom(Bot(), summarizer, AsyncMock(return_value=[hit(1)]))
    await ask(graph)
    state, reply, _ = await ask(graph)
    assert state["summary"] == "学生在学列表索引" and state["confusion"] == ["kp1"]
    assert reply.content == ANSWER and state["question_seq"] == 2


async def test_timeout_retries_once():
    model = MockChatModel(faults={1: "timeout", 2: "timeout"})
    summary = MockChatModel()
    graph = await setup_classroom(
        ModelClient(model, "assistant", 400), summary, AsyncMock(return_value=[hit(1)])
    )
    state, reply, _ = await ask(graph)
    assert "稍后再试" in reply.content
    assert model.call_count == 2 and summary.call_count == 0
    assert state["question_seq"] == 1 and state["next_segment"] == 2


async def test_invalid_citation_replaces_draft():
    summary = MockChatModel()
    graph = await setup_classroom(
        Bot("错误引用。[9]"), summary, AsyncMock(return_value=[hit(1)])
    )
    _, reply, events = await ask(graph)
    assert "依据不足" in reply.content and summary.call_count == 0
    assert events[-3]["data"]["code"] == "missing_citation"
    assert (
        events[-2]["event"] == "snapshot"
        and events[-2]["data"]["text"] == reply.content
    )


async def test_clean_stream_matches_checkpoint_and_event():
    summary = MockChatModel(responses=[MEMORY])
    graph = await setup_classroom(
        Bot("见 `items[1]`。[2][9][2]"),
        summary,
        AsyncMock(side_effect=[[hit(1)], [hit(2), hit(1)]]),
    )
    state, reply, events = await ask(graph)
    assert reply.content == "见 `items[1]`。[2][2]"
    assert events[-2]["event"] == "snapshot"
    assert events[-2]["data"]["text"] == state["recent_messages"][-1].content
    assert events[-1]["data"]["citations"] == [
        {"number": 2, "chunk_id": hit(1).chunk_id, "heading_path": hit(1).heading_path}
    ]


@pytest.mark.parametrize("confirmed", [False, True])
async def test_weak_title_match_rechecked_without_title(confirmed):
    from dataclasses import replace

    question = "如何取第二项？" if confirmed else "今天天气怎么样"
    search = AsyncMock(
        side_effect=[
            [hit(1)],
            [replace(hit(1), distance=0.496)],
            [hit(1)] if confirmed else [],
        ]
    )
    bot = Bot()
    summary = MockChatModel(responses=[MEMORY])
    graph = await setup_classroom(bot, summary, search)
    state, reply, _ = await ask(graph, question)
    assert search.await_count == 3
    first, second = [c.kwargs for c in search.await_args_list[-2:]]
    assert first["query"] == question + "\n列表的创建与索引"
    assert second == {**first, "query": question}
    assert state["question_seq"] == 1
    assert len(bot.prompts) == summary.call_count == int(confirmed)
    assert reply.additional_kwargs["origin"] == (
        "model" if confirmed else "insufficient"
    )
