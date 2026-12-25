"""固定输入离线重放两组，不需要真实模型。"""

import json
from pathlib import Path
import sys
from uuid import uuid4, uuid5

import pytest
from langchain_core.messages import AIMessage, AIMessageChunk

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "evaluations"))
import run_single_agent as exp
from app.rag.retriever import Hit

DATA = exp.load_course(exp.ROOT / "courses/python-list-dict-v2")


def test_schedule_and_budget():
    assert exp.ORDER == ("single", "multi") * 3
    assert [label for label, _ in exp.plan()] == [
        "L1", "Q1", "L2", "Q2", "Q4", "L3", "L4", "Q5", "L5", "Q3", "quiz", "submit"
    ]
    assert "expected" not in json.dumps(list(exp.plan()))
    budget = exp.Budget()
    for kind, count in exp.CAP.items():
        for _ in range(count):
            budget.charge(kind)
        with pytest.raises(RuntimeError):
            budget.charge(kind)
        assert budget.used[kind] == count


def test_resume_and_denominators(tmp_path):
    path = tmp_path / "results.json"
    config = exp.signature(DATA, "model", "embed")
    data = exp.restore(path, config)
    data["rounds"] = [
        {"mode": "single", "status": "failed"},
        {"mode": "multi", "status": "running"},
    ]
    exp.save(path, data)
    restored = exp.restore(path, config)
    assert [r["status"] for r in restored["rounds"]] == ["failed", "interrupted"]
    assert exp.ORDER[len(restored["rounds"]):] == ("single", "multi") * 2
    with pytest.raises(ValueError):
        exp.restore(path, dict(config, model="different"))
    assert exp.rate(0, 0) == "无数据"
    assert exp.generated({"origin":"preset","questions":[1]}) == []
    assert exp.generated({"origin":"model","questions":[1]}) == [1]


class Model:
    model_name = "offline"

    def __init__(self):
        self.prompts = []
        self.exam = None

    async def astream(self, messages, **kwargs):
        self.prompts.append(messages[0].content)
        text = "答复 [1]"
        if kwargs["max_tokens"] == 600:
            text = "```python\nprint(1)\n```\n已讲示例 [1]\n思考题：未解问题"
        yield AIMessageChunk(content=text)

    async def ainvoke(self, messages, **kwargs):
        if kwargs["max_tokens"] == 200:
            return AIMessage(content='{"summary":"摘要","confusion":[]}')
        self.prompts.append(messages[0].content)
        self.exam = json.loads(messages[-1].content.splitlines()[-1])
        return AIMessage(content="invalid")


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["single", "multi"])
async def test_full_lesson(mode):
    model = Model()
    budget = exp.Budget()

    async def retrieve(**kwargs):
        budget.charge("embedding")
        points = {p.name:p.id for p in DATA.course.knowledge_points}
        return [
            Hit(str(uuid5(DATA.version_id, str(c.seq))), points[c.heading], c.heading, c.content, 0.2)
            for c in DATA.chunks if points[c.heading] in kwargs["kp_ids"]
        ][:kwargs["top_k"]]

    graph = exp.classroom(DATA, mode, model, budget, retrieve)
    row = dict(id=uuid4().hex, steps=[])
    await exp.execute(row, graph, DATA, lambda: None)
    assert row["status"] == "completed", row.get("error")
    assert row["origin"] == "preset" and exp.generated(row) == []
    assert row["grading"]["total"] == 5
    assert row["steps"][-1]["stage"] == "REVIEW"
    assert row["first_ms"] is not None
    assert budget.used == {"chat":17, "embedding":11}
    assert len(model.exam["实际讲义"]) == 5
    assert "未解问题" not in str(model.exam)
    # Compare first-attempt role prompts separately from the corrective retry.
    assert len(set(model.prompts[:-1])) == (1 if mode == "single" else 3)
    if mode == "multi":
        assert model.prompts[-1].startswith(model.prompts[-2])
        assert "完整 JSON 对象" in model.prompts[-1]
    else:
        assert model.prompts[-1] == model.prompts[-2]
    assert all(e["session_id"] == row["id"] for e in row["events"])


def test_usage_counts_retries_and_unknowns():
    failed = dict(event="model_call", mode="json", status="error",
                  error_code="OutputError", tokens_in=8, tokens_out=2)
    success = dict(event="model_call", mode="json", status="ok", tokens_in=10, tokens_out=4)
    vector = dict(event="model_call", mode="embedding", status="ok", tokens_in=3)
    assert exp.usage([failed, success, vector]) == dict(
        chat_in=18, chat_out=6, vector_in=3, errors=["OutputError"], fallbacks=[]
    )
    assert exp.usage([dict(failed, tokens_in=None), success])["chat_in"] is None
    assert exp.usage([success])["vector_in"] is None
