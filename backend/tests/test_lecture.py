from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid5

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from app.classroom.graph import build_graph
from app.classroom.lecture import LectureResources
from app.classroom.llm_mock import MockChatModel
from app.classroom.runner import start_classroom, apply_action
from app.llm.client import ModelClient
from app.rag.ingest import load_course
from app.rag.retriever import Hit

DATA = load_course(Path(__file__).resolve().parents[2] / "courses/python-list-dict")
CODES = [p.id for p in DATA.course.knowledge_points]
TEXT = '示例\n```python\nitems=["苹果","梨"]\nprint(items[1])\n```\n取第二项。[1]'
pytestmark = pytest.mark.asyncio


def hit(seq):
    c = DATA.chunks[seq - 1]
    return Hit(
        str(uuid5(DATA.version_id, str(seq))),
        CODES[(seq - 1) // 2],
        c.heading,
        c.content,
        0.3,
    )


async def run(model, search):
    events, updates = [], []
    graph = build_graph(
        model,
        MockChatModel(),
        MockChatModel(),
        CODES,
        InMemorySaver(),
        lecture_resources=LectureResources(DATA, search),
    )
    snap = await start_classroom(
        graph,
        "test",
        str(DATA.course_id),
        str(DATA.version_id),
        len(CODES),
        lambda node, update: updates.append(node),
        events.append,
    )
    assert updates == ["lecture"]
    assert snap.values["next_segment"] == 2
    assert snap.values["taught_kps"] == ["kp1"]
    assert snap.values["stage"] == "AWAITING_ACTION"
    msg = snap.values["recent_messages"][-1]
    assert msg.content == snap.values["current_lecture"]
    assert events[0]["event"] == "msg_start"
    assert events[-1]["event"] == "msg_end"
    assert all(e["data"]["message_id"] == msg.id for e in events)
    return graph, events, msg


async def test_stream_and_continue():
    search = AsyncMock(side_effect=[[hit(1), hit(2)], [hit(3)]])
    model = MockChatModel(responses=[TEXT + "[3]", TEXT], chunk_size=1)
    graph, events, msg = await run(model, search)
    assert model.call_count == 1
    assert (
        "".join(e["data"]["text"] for e in events if e["event"] == "msg_delta")
        == TEXT + "[3]"
    )
    assert events[-2]["data"]["text"] == msg.content == TEXT
    assert msg.additional_kwargs["citations"][0]["chunk_id"] == hit(1).chunk_id
    snap = await apply_action(graph, "test", {"type": "continue"})
    assert snap.values["taught_kps"] == ["kp1", "kp2"]
    assert model.call_count == 2
    for i, call in enumerate(search.await_args_list):
        assert call.kwargs == dict(
            query=DATA.course.knowledge_points[i].name,
            course_id=str(DATA.course_id),
            version_id=str(DATA.version_id),
            kp_ids=[CODES[i]],
            top_k=3,
        )


@pytest.mark.parametrize("case", ["empty", "error", "timeout", "bad_ref", "bad_code"])
async def test_preset(case):
    search = AsyncMock(return_value=[] if case == "empty" else [hit(1)])
    if case == "error":
        search.side_effect = TimeoutError
    output = (
        TEXT.replace("。[1]", "。[2]")
        if case == "bad_ref"
        else TEXT.replace("print(", "print((")
    )
    model = MockChatModel(
        responses=[output],
        faults={1: "timeout", 2: "timeout"} if case == "timeout" else {},
    )
    _, events, msg = await run(ModelClient(model, "lecturer", 600), search)
    assert model.call_count == {"empty": 0, "error": 0, "timeout": 2}.get(case, 1)
    assert msg.additional_kwargs["origin"] == "preset"
    if case == "bad_ref":
        assert events[-3]["data"]["code"] == "missing_citation"
    assert msg.additional_kwargs["citations"][0]["chunk_id"] == hit(1).chunk_id
    assert [e["event"] for e in events[-3:]] == ["notice", "snapshot", "msg_end"]
    assert events[-2]["data"]["text"] == msg.content
    assert DATA.presets.lectures[0].text in msg.content
