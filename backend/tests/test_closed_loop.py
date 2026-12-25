"""Offline checks for the fixed ten-session evaluation."""

import asyncio
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "evaluations"))
import run_closed_loop as loop


def test_caps_and_no_partial_verdict(capsys):
    budget = loop.Budget()
    for key, limit in (("chat", 10), ("embedding", 5)):
        for _ in range(limit):
            budget.charge(key)
        with pytest.raises(RuntimeError):
            budget.charge(key)
        assert budget.used[key] == limit
    loop.report([])
    assert "未完成采集" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_real_graph_with_offline_timeout_and_preset():
    data = loop.shared.load_course(loop.shared.ROOT / "courses/python-list-dict-v2")
    budget = loop.Budget()

    async def timeout(**kwargs):
        budget.charge("embedding")
        raise TimeoutError()

    graph = loop.shared.classroom(data, "multi", SimpleNamespace(model_name="offline"),
                                  budget, timeout)
    row = dict(id=loop.uuid4().hex, steps=[], status="running")
    await loop.execute(row, graph, data, lambda: None)
    assert loop.completed(row), row
    assert row["steps"][3]["origin"] == "preset"
    assert "preset_quiz" in row["fallbacks"]
    assert not loop.full_model(row)
    assert budget.used == {"embedding": 4, "chat": 0}


@pytest.mark.asyncio
async def test_resume_failure_retries_and_rerun(tmp_path, monkeypatch):
    path = tmp_path / "run.json"
    config = {"model": "fake"}
    calls = []

    async def fake(graph, data, row, phase):
        calls.append((row["round"], phase))
        if row["round"] == 1 and phase == "Q1":
            raise KeyboardInterrupt
        if row["round"] == 2 and phase == "submit":
            raise TimeoutError
        if phase == "L1":
            graph.charge("chat")
            graph.charge("chat")
        message = SimpleNamespace(additional_kwargs={"origin": "model"})
        return SimpleNamespace(values={
            "stage": "QUIZZING" if phase == "quiz" else "REVIEW",
            "recent_messages": [message],
            "taught_kps": ["kp1", "kp2"] if phase == "L2" else ["kp1"],
            "quiz_origin": "preset" if row["round"] == 3 else "model",
            "quiz_draft": [{}], "grading_result": {"score": 0, "total": 1},
        })

    monkeypatch.setattr(loop, "advance", fake)
    with pytest.raises(KeyboardInterrupt):
        await loop.collect(path, config, None, lambda b: b)
    with pytest.raises(ValueError):
        loop.load(path, {"model": "changed"})
    rows = await loop.collect(path, config, None, lambda b: b)
    assert len({r["id"] for r in rows}) == 10
    assert rows[0]["status"] == "interrupted"
    assert rows[1]["error"] == "TimeoutError"
    assert sum(map(loop.completed, rows)) == 8
    assert sum(map(loop.full_model, rows)) == 7
    assert not loop.full_model(dict(rows[-1], fallbacks=["previous_summary"]))
    assert rows[-1]["used"]["chat"] == 2
    assert not loop.completed(dict(rows[-1], score=None))
    assert not loop.completed(dict(rows[-1], total=2))
    assert not loop.completed(dict(rows[-1], score=True))
    assert not loop.completed(dict(rows[-1], steps=rows[-1]["steps"][:-1]))
    before = calls.copy()
    assert await loop.collect(path, config, None, lambda b: pytest.fail()) == rows
    assert calls == before
    assert "recent_messages" not in json.dumps(rows)


def test_581_uses_separate_archives():
    paths = [path for path, _ in loop.BATCHES.values()]
    assert len(set(paths)) == 3
    assert loop.BATCHES["baseline"] == (loop.ARCHIVE, 10)
    assert loop.BATCHES["diagnosis"][1] == 3
    assert loop.BATCHES["retest"][1] == 10
