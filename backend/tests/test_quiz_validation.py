"""出题校验、范围过滤、重试预算与预置短卷。只使用本地响应。"""

import asyncio
import json
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid5

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import ValidationError

from app.classroom.graph import build_graph
from app.classroom.lecture import LectureResources
from app.classroom.mock_scenario import QUIZ_QUESTIONS, SEGMENT_KPS, build_mock_models
from app.classroom.nodes.quiz import make_generate_quiz_node
from app.classroom.quiz_validation import (
    ScopeError,
    SourceError,
    public_questions,
    resolve_hits,
    source_catalog,
    validate_quiz,
)
from app.classroom.runner import apply_action, start_classroom
from app.classroom.schemas import QuizOutput
from app.llm.client import ModelClient
from app.rag.ingest import load_course
from app.rag.retriever import Hit

DATA = load_course(Path(__file__).resolve().parents[2] / "courses/python-list-dict")
STATE = dict(
    session_id="test",
    course_id=str(DATA.course_id),
    version_id=str(DATA.version_id),
    taught_kps=SEGMENT_KPS,
    confusion=["kp2", "kp5"],
)
CAT = source_catalog(DATA, set(SEGMENT_KPS))


def hit(seq, code):
    c = DATA.chunks[seq - 1]
    return Hit(
        str(uuid5(DATA.version_id, str(seq))),
        str(uuid5(DATA.course_id, "kp/" + code)),
        c.heading,
        c.content,
        0.2,
    )


# 故意颠倒检索顺序，引用 1 对应第二讲。
HITS = [hit(3, "kp2"), hit(1, "kp1")]
VALID = deepcopy(QUIZ_QUESTIONS)
VALID[0]["source_ref"] = 2


def reply(questions):
    return AIMessage(content=json.dumps({"questions": questions}))


def setup(responses, hits=HITS):
    model = AsyncMock()
    model.ainvoke.side_effect = responses
    retrieve = AsyncMock(return_value=hits)
    resources = LectureResources(DATA, retrieve)
    client = ModelClient(model, "examiner", 900, schema=QuizOutput)
    return model, resources, make_generate_quiz_node(client, resources)


@pytest.mark.parametrize(
    "bad",
    [
        {"explanation": ""},
        {"answer": "Z"},
        {"answer": ["A", "B"]},
        {"source_ref": True},
        {"options": VALID[0]["options"][:3]},
        {"options": [*VALID[0]["options"][:3], {"id": "A", "text": "其他"}]},
        {
            "type": "true_false",
            "options": [{"id": "T", "text": "是"}, {"id": "F", "text": "否"}],
            "answer": "T",
        },
    ],
)
def test_structure_and_single_answer(bad):
    with pytest.raises(ValidationError):
        QuizOutput.model_validate([{**VALID[0], **bad}, *VALID[1:]])


@pytest.mark.parametrize("bad", [{}, VALID[:2], VALID * 2])
def test_model_count_and_array(bad):
    with pytest.raises(ValidationError):
        QuizOutput.model_validate(bad)


def test_scope_source_and_order():
    sources = resolve_hits(DATA, CAT, HITS)
    quiz = QuizOutput.model_validate(VALID)
    with pytest.raises(ScopeError):
        validate_quiz(quiz, {"kp1"}, sources)
    for ref in (1, 3):
        bad = QuizOutput.model_validate([{**VALID[0], "source_ref": ref}, *VALID[1:]])
        with pytest.raises(SourceError):
            validate_quiz(bad, set(SEGMENT_KPS), sources)
    assert (
        validate_quiz(quiz, set(SEGMENT_KPS), sources)[0]["chunk_id"]
        == HITS[1].chunk_id
    )


@pytest.mark.parametrize(
    "bad",
    [
        replace(HITS[0], chunk_id=str(uuid5(DATA.course_id, "another-version"))),
        replace(HITS[0], content="已过期"),
        replace(HITS[0], kp_id="kp1"),
    ],
)
def test_stale_and_cross_version_hits(bad):
    with pytest.raises(SourceError):
        resolve_hits(DATA, CAT, [bad])


@pytest.mark.asyncio
async def test_retry_repairs_and_confusion_is_scoped():
    model, resources, node = setup([reply(QUIZ_QUESTIONS), reply(VALID)])
    result = await node(STATE)
    assert result["quiz_origin"] == "model"
    assert result["quiz_draft"][0]["chunk_id"] == HITS[1].chunk_id
    assert model.ainvoke.await_count == 2
    request = resources.retrieve.await_args.kwargs
    assert request["top_k"] == 6 and request["kp_ids"] == SEGMENT_KPS
    assert request["version_id"] == str(DATA.version_id)
    prompt = json.loads(model.ainvoke.await_args.args[0][-1].content)
    assert prompt["困惑知识点"] == ["kp2"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad",
    [
        [TimeoutError(), TimeoutError()],
        [reply(VALID[:2]), reply(QUIZ_QUESTIONS)],
        [reply([{**VALID[0], "kp_id": "kp4"}, *VALID[1:]])] * 2,
    ],
)
async def test_two_attempts_total_then_preset(bad, caplog):
    model, resources, node = setup(bad)
    result = await node(STATE)
    assert model.ainvoke.await_count == 2
    assert result["quiz_origin"] == "preset"
    assert [q["kp_id"] for q in result["quiz_draft"]] == SEGMENT_KPS
    assert all(q["chunk_id"] in CAT for q in result["quiz_draft"])
    assert any(getattr(r, "event", None) == "fallback" for r in caplog.records)


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [1, 2, 3, 5])
async def test_no_hits_use_only_covered_presets(size):
    model, resources, node = setup([], [])
    taught = [p.id for p in DATA.course.knowledge_points[:size]]
    result = await node({**STATE, "taught_kps": taught})
    assert [q["kp_id"] for q in result["quiz_draft"]] == taught
    model.ainvoke.assert_not_called()


@pytest.mark.asyncio
async def test_no_safe_preset_and_no_scope():
    model, resources, node = setup([], [])
    resources.material = deepcopy(DATA)
    resources.material.presets.questions.clear()
    with pytest.raises(ValueError):
        await node({**STATE, "taught_kps": []})
    resources.retrieve.assert_not_called()
    resources.retrieve.side_effect = RuntimeError("offline")
    assert (await node(STATE))["quiz_error"]
    with pytest.raises(ScopeError):
        await node({**STATE, "version_id": "wrong"})
    model.ainvoke.assert_not_called()


@pytest.mark.asyncio
async def test_cancel_does_not_fallback():
    model, _, node = setup([asyncio.CancelledError()])
    with pytest.raises(asyncio.CancelledError):
        await node(STATE)
    assert model.ainvoke.await_count == 1


@pytest.mark.asyncio
async def test_graph_and_public_projection():
    model, resources, _ = setup([reply(VALID)])
    resources.retrieve.side_effect = [[], [], HITS]
    bots = build_mock_models()
    graph = build_graph(
        bots.lecturer,
        bots.assistant,
        ModelClient(model, "examiner", 900, schema=QuizOutput),
        SEGMENT_KPS,
        InMemorySaver(),
        lecture_resources=resources,
    )
    await start_classroom(graph, "test", STATE["course_id"], STATE["version_id"], 2)
    await apply_action(graph, "test", {"type": "continue"})
    snap = await apply_action(graph, "test", {"type": "quiz"})
    assert snap.values["quiz_origin"] == "model"
    assert snap.values["stage"] == "QUIZZING"
    public = public_questions(snap.values["quiz_draft"])
    assert len(public) == 3
    for q in public:
        assert set(q) == {"id", "seq", "stem", "type", "options", "kp_id"}
        assert all(set(o) == {"id", "text"} for o in q["options"])


@pytest.mark.asyncio
async def test_empty_bank_returns_to_action_and_can_retry():
    model, resources, _ = setup([], [])
    resources.material = deepcopy(DATA)
    resources.material.presets.questions.clear()
    bots = build_mock_models()
    graph = build_graph(
        bots.lecturer,
        bots.assistant,
        ModelClient(model, "examiner", 900, schema=QuizOutput),
        SEGMENT_KPS,
        InMemorySaver(),
        lecture_resources=resources,
    )
    await start_classroom(graph, "test", STATE["course_id"], STATE["version_id"], 2)
    failed = await apply_action(graph, "test", {"type": "quiz"})
    assert failed.values["stage"] == "AWAITING_ACTION"
    assert failed.values["quiz_error"] and "quiz_id" not in failed.values
    resources.material = DATA
    retry = await apply_action(graph, "test", {"type": "quiz"})
    assert retry.values["stage"] == "QUIZZING"
    assert retry.values["quiz_error"] is None
    assert len(retry.values["quiz_draft"]) == 1
