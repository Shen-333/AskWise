"""只使用本地归档和夹具，不调用云端。"""

import json
import sys
from pathlib import Path
from uuid import uuid5

import pytest

from app.rag.embeddings import ordered_vectors
from app.rag.ingest import load_course

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "evaluations"))
from sampling_report import report, select_samples, statements

ROOT = Path(__file__).resolve().parents[2]
EVAL = ROOT / "evaluations"


def test_embedding_order():
    assert ordered_vectors(
        [{"index": 1, "embedding": [2]}, {"text_index": 0, "embedding": [1]}], 2
    ) == [[1], [2]]
    for keys in ({}, {"index": 1}, {"index": 0, "text_index": 1}, {"index": False}):
        with pytest.raises(ValueError):
            ordered_vectors([dict(keys, embedding=[0])], 1)
    with pytest.raises(ValueError):
        ordered_vectors([{"index": 0, "embedding": [1]}] * 2, 2)


def test_citation_groups():
    text = "先看 `items[2]`。示例 [1][2]，解释 [1]。下一句 [3]。\n```python\nprint([1])\n```"
    rows = list(statements(text))
    assert [(line, nums) for _, line, nums in rows] == [
        ("示例 [1][2]，解释 [1]。", [1, 2]),
        ("下一句 [3]。", [3]),
    ]


def test_wrapped_citation_keeps_statement():
    line = "空列表没有首项。【来源 [1]】"
    assert list(statements(line)) == [(0, line, [1])]


def test_duplicates_missing_and_preset():
    r = dict(
        session_id="a",
        taught=["kp1", "kp2"],
        quiz_origin="model",
        questions=[dict(id="q1", chunk_id="k"), dict(id="q2", chunk_id="bad")],
        messages=[
            dict(
                origin="model",
                id="m",
                text="陈述 [1]。",
                citations=[dict(number=1, chunk_id="k")],
            )
        ],
    )
    a = dict(
        rounds=[
            r,
            r,
            dict(r, questions=[], messages=[], failure="error"),
            dict(
                r,
                quiz_origin="preset",
                questions=[dict(id="p", stem="预置")],
                messages=[],
            ),
        ],
        sources={"k": ["标题", "正文"]},
    )
    result = select_samples(a)
    assert not result["complete"]
    assert result["stats"] == {
        "重复": 3,
        "缺原文": 1,
        "失败": 1,
        "Q": 1,
        "C": 1,
        "预置题": 1,
    }


def test_archive(tmp_path):
    a = json.loads((EVAL / "sampling-v1.json").read_text(encoding="utf8"))
    data = load_course(ROOT / "courses/python-list-dict")
    assert str(data.version_id) == a["version_id"]
    assert a["sources"] == {
        str(uuid5(data.version_id, str(c.seq))): [c.heading, c.content]
        for c in data.chunks
    }
    result = select_samples(a)
    assert result["complete"] and len(result["Q"]) == len(result["C"]) == 20
    assert result["stats"]["缺原文"] == 0
    for (_, msg, pos, line, nums), ids in result["C"]:
        assert msg["text"][pos:].lstrip().startswith(line)
        assert len(nums) == len(ids)
    path = tmp_path / "sampling.md"
    report(a, path)
    report(a, path)
    body = path.read_text(encoding="utf8")
    assert body.count("### Q") == body.count("### C") == 20
    assert body.count("待评") == 100
    path.write_text("人工判定", encoding="utf8")
    with pytest.raises(ValueError):
        report(a, path)


def test_teaching_archive(tmp_path):
    from collect_samples import signature

    a = json.loads((EVAL / "sampling-v2.json").read_text(encoding="utf8"))
    data = load_course(ROOT / "courses/python-list-dict-v2")
    assert a["version"] == "v2" and str(data.version_id) == a["version_id"]
    assert a["sources"] == {
        str(uuid5(data.version_id, str(c.seq))): [c.heading, c.content]
        for c in data.chunks
    }
    assert all(r["prompts"] == a["signature"]["prompts"] for r in a["rounds"])
    assert a["signature"]["types"] == signature()["types"]
    selected = select_samples(a)
    assert selected["complete"] and selected["stats"]["问句"] >= 1
    assert len(selected["Q"]) == len(selected["C"]) == 20
    assert all("桃会放在哪里？" not in record[3] for record, _ in selected["C"])
    path = tmp_path / "report.md"
    report(a, path)
    assert path.read_text(encoding="utf8").count("待评") == 100


@pytest.mark.parametrize("folder", [EVAL, EVAL / "day4-7", EVAL / "day5-2"])
def test_review_complete(folder):
    import re

    archive = json.loads((folder / "sampling-v2.json").read_text(encoding="utf8"))
    body = (folder / "sampling-v2.md").read_text(encoding="utf8")
    assert archive["sources"] == json.loads(
        (EVAL / "sampling-v2.json").read_text(encoding="utf8")
    )["sources"]
    assert all(row["prompts"] == archive["signature"]["prompts"] for row in archive["rounds"])
    assert select_samples(archive)["complete"]
    assert "待评" not in body
    for kind, pattern in [
        ("Q", r"仅涉及已讲内容　[是否] ｜ 答案有依据　[是否] ｜ 原因　.+"),
        ("C", r"原文支持陈述　(?:支持|部分支持|不支持) ｜ 原因　.+"),
    ]:
        parts = re.split(r"(?m)^### " + kind + r"(\d+) · ", body)
        assert parts[1::2] == [f"{i:02}" for i in range(1, 21)]
        assert all(re.search(pattern, part) for part in parts[2::2])


def test_resampled_defects():
    from app.classroom.quiz_validation import check_list_question
    from app.classroom.schemas import QuizQuestion
    from app.llm.client import OutputError

    archive = json.loads((EVAL / "day4-7/sampling-v2.json").read_text(encoding="utf8"))
    rejected = []
    for i, row in enumerate(archive["rounds"]):
        lessons = {m["kp_id"]: m["text"].split("思考题：")[0] for m in row["messages"]}
        for j, raw in enumerate(row["questions"]):
            q = QuizQuestion.model_validate(raw)
            try:
                check_list_question(q, lessons)
            except OutputError:
                rejected.append(4 * i + j + 1)
    assert rejected == [3, 5, 9, 15, 17]
    corrected = dict(archive["rounds"][3]["questions"][2], answer="D")
    check_list_question(QuizQuestion.model_validate(corrected))
