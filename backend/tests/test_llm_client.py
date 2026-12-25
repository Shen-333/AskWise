"""固定响应测试，不导入项目密钥、不发起联网请求。"""

import asyncio
import json
import logging
from unittest.mock import AsyncMock

import httpx
import pytest
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage
from pydantic import BaseModel

from app.classroom.mock_scenario import QUIZ_JSON
from app.classroom.schemas import QuizOutput
from app.classroom.graph import build_graph
from app.classroom.runner import start_classroom, apply_action
from app.llm.client import ModelClient, StreamMismatch, OutputError
from langgraph.checkpoint.memory import InMemorySaver

pytestmark = pytest.mark.asyncio
PROMPT = [HumanMessage(content="讲解")]
USAGE = {"input_tokens": 5, "output_tokens": 3, "total_tokens": 8}


class Summary(BaseModel):
    summary: str
    confusion: list[str]


class Fake:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.calls = 0

    async def astream(self, messages, **kwargs):
        self.calls += 1
        for part in next(self.responses):
            if isinstance(part, Exception):
                raise part
            yield AIMessageChunk(content=part) if isinstance(part, str) else part


async def collect(model):
    return [
        x.content async for x in ModelClient(model, "lecturer", 600).astream(PROMPT)
    ]


async def test_text_only_and_cumulative_tokens(caplog):
    chunk = AIMessageChunk(
        content=[
            {"type": "thinking", "text": "隐藏"},
            {"type": "text", "text": "苹果"},
        ],
        usage_metadata=USAGE,
    )
    model = Fake([chunk, "梨", AIMessageChunk(content="", usage_metadata=USAGE)])
    with caplog.at_level(logging.INFO, logger="app.llm.client"):
        assert await collect(model) == ["苹果", "梨"]
    record = caplog.records[-1]
    assert (record.tokens_in, record.tokens_out, record.status) == (5, 3, "ok")


async def test_partial_timeout_resume(caplog):
    model = Fake(["苹果", TimeoutError()], ["苹", "果梨"])
    with caplog.at_level(logging.INFO, logger="app.llm.client"):
        assert await collect(model) == ["苹果", "梨"]
    assert [(r.attempt, r.status) for r in caplog.records] == [(1, "error"), (2, "ok")]
    assert caplog.records[-1].tokens_in is None


async def test_mismatched_prefix():
    model = Fake(["苹果", TimeoutError()], ["桃"])
    with pytest.raises(StreamMismatch):
        await collect(model)
    assert model.calls == 2


@pytest.mark.parametrize(
    "failure,expected", [(TimeoutError(), TimeoutError), ("", OutputError)]
)
async def test_stop_after_two_attempts(failure, expected):
    model = Fake([failure], [failure], ["不应调用"])
    with pytest.raises(expected):
        await collect(model)
    assert model.calls == 2


async def test_cancellation():
    model = AsyncMock()
    model.ainvoke.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await ModelClient(model, "summary", 200).ainvoke(PROMPT)
    assert model.ainvoke.await_count == 1


@pytest.mark.parametrize("bad", ["[{", '{"summary":"缺字段"}'])
async def test_json_retry(bad):
    model = AsyncMock()
    model.ainvoke.side_effect = [
        AIMessage(content=bad),
        AIMessage(content='{"summary":"列表","confusion":[]}', usage_metadata=USAGE),
    ]
    reply = await ModelClient(model, "summary", 200, schema=Summary).ainvoke(PROMPT)
    assert Summary.model_validate_json(reply.content).summary == "列表"
    assert reply.usage_metadata == USAGE
    assert model.ainvoke.await_count == 2
    assert model.ainvoke.call_args.kwargs == {
        "max_tokens": 200,
        "response_format": {"type": "json_object"},
    }


async def test_json_timeout(monkeypatch):
    monkeypatch.setattr("app.llm.client.TIMEOUT", 0.01)

    async def slow(*args, **kwargs):
        await asyncio.sleep(2)

    model = AsyncMock()
    model.ainvoke.side_effect = slow
    with pytest.raises(TimeoutError):
        await ModelClient(model, "summary", 200).ainvoke(PROMPT)
    assert model.ainvoke.await_count == 2


async def test_quiz_root_array_and_graph():
    model = AsyncMock()
    model.ainvoke.return_value = AIMessage(
        content=json.dumps({"questions": json.loads(QUIZ_JSON)})
    )
    examiner = ModelClient(model, "examiner", 900, schema=QuizOutput)
    graph = build_graph(
        ModelClient(Fake(["讲段一"], ["讲段二"]), "lecturer", 600),
        ModelClient(Fake(["回答"]), "assistant", 400),
        examiner,
        ["kp1", "kp2"],
        InMemorySaver(),
    )
    snap = await start_classroom(graph, "test", "course", "v1", 2)
    assert snap.values["current_lecture"] == "讲段一"
    snap = await apply_action(graph, "test", {"type": "ask", "text": "为什么？"})
    assert snap.values["recent_messages"][-1].content == "回答"
    await apply_action(graph, "test", {"type": "continue"})
    snap = await apply_action(graph, "test", {"type": "quiz"})
    assert len(snap.values["quiz_draft"]) == 3
    assert snap.values["stage"] == "QUIZZING"


async def test_transport_error_retry():
    model = Fake([httpx.ReadError("interrupted")], ["恢复"])
    assert await collect(model) == ["恢复"]
    assert model.calls == 2


async def test_quiz_diagnostics_are_safe(caplog):
    from app.core.logging import event_data
    from pydantic import ValidationError

    questions = json.loads(QUIZ_JSON)
    questions[0]["source_ref"] = "PRIVATE_FIELD"
    questions[1]["answer"] = "PRIVATE_ANSWER"
    model = AsyncMock(model_name="test")
    model.ainvoke.return_value = AIMessage(content=json.dumps({"questions": questions}))
    with caplog.at_level(logging.INFO, logger="app.llm.client"), pytest.raises(ValidationError):
        await ModelClient(model, "examiner", 900, schema=QuizOutput).ainvoke(PROMPT)
    calls = [event_data(r) for r in caplog.records if getattr(r, "event", "") == "model_call"]
    assert [r["attempt"] for r in calls] == [1, 2]
    assert calls[0]["validation_issues"] == [
        {"path": "questions[0].source_ref", "code": "int_type"},
        {"path": "questions[1].answer", "code": "unknown_answer"},
    ]
    assert "PRIVATE" not in json.dumps(calls)


@pytest.mark.parametrize("bad_stem", ["缺空", "____", "___ 或 ___", {"before": "只有一段"}])
async def test_blank_retry_corrects_only_with_safe_fields(bad_stem):
    questions = json.loads(QUIZ_JSON)
    questions[0].update(type="fill_blank", options=[], answer="1", stem=bad_stem,
                        explanation="PRIVATE_REPLY")
    bad = AIMessage(content=json.dumps({"questions": questions}))
    questions[0].update(stem={"before": "读取第二项 items[", "after": "]"}, explanation="下标为一")
    model = AsyncMock()
    model.ainvoke.side_effect = [bad, AIMessage(content=json.dumps({"questions": questions}))]
    reply = await ModelClient(model, "examiner", 900, schema=QuizOutput).ainvoke(PROMPT)
    assert json.loads(reply.content)[0]["stem"] == "读取第二项 items[___]"
    first, retry = [c.args[0] for c in model.ainvoke.await_args_list]
    assert "questions[0].stem" not in first[0].content
    assert "questions[0].stem" in retry[0].content and "before" in retry[0].content
    assert "PRIVATE_REPLY" not in str(retry)
    assert first[1:] == retry[1:] == PROMPT
