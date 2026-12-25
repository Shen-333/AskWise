"""Day 4.8 第二轮的两个出题反例和第六轮的检索长等待。"""

import asyncio
import json
from pathlib import Path
from threading import Event

import pytest

from app.classroom.practice import split_lecture
from app.classroom.quiz_validation import ScopeError, Source, validate_quiz
from app.classroom.schemas import QuizOutput
from app.llm.client import OutputError
from app.rag import retriever


@pytest.mark.asyncio
async def test_stalled_search_has_deadline(monkeypatch):
    release = Event()

    def stalled():
        release.wait(1)
        return []

    monkeypatch.setattr(retriever, "retrieve", stalled)
    monkeypatch.setattr(retriever, "RETRIEVAL_TIMEOUT", 0.03)
    try:
        async with asyncio.timeout(0.5):
            with pytest.raises(TimeoutError):
                await retriever.aretrieve()
    finally:
        release.set()


@pytest.fixture
def paper():
    path = Path(__file__).resolve().parents[2] / "evaluations/comparison.json"
    row = json.loads(path.read_text(encoding="utf8"))["rounds"][1]
    lessons = {
        s["taught"][-1]: split_lecture(s["text"])[0]
        for s in row["steps"] if s["label"].startswith("L")
    }
    questions = row["questions"]
    sources = []
    for q in sorted(questions, key=lambda item: item["source_ref"]):
        sources.append(Source(q["kp_id"], q.pop("chunk_id"), "模拟资料"))
        q.pop("id")

    def validate():
        return validate_quiz(QuizOutput.model_validate(questions), set(lessons), sources,
                             latest="kp5", lessons=lessons)

    return questions, lessons, validate


def test_branch_needs_lecture_support(paper):
    questions, lessons, validate = paper
    questions[0].update(stem="只填第二个位置的下标数字 ___", answer="1")
    with pytest.raises(ScopeError):
        validate()
    lessons["kp1"] += "\nif items:\n    print(items[0])\nelse:\n    print('清单为空')"
    assert len(validate()) == 5
    questions[1]["options"][0]["text"] = "if items: print(items[0])"
    lessons["kp1"] = "读取第二项，空列表会发生 IndexError"
    questions[3].update(stem="空列表有第一个元素。", answer="F", explanation="空列表没有元素。")
    with pytest.raises(ScopeError):
        validate()


def test_list_literal_is_not_a_unique_blank(paper):
    questions, _, validate = paper
    questions[3].update(stem="空列表有第一个元素。", answer="F", explanation="空列表没有元素。")
    with pytest.raises(OutputError):
        validate()
    questions[0].update(stem="只填第二个位置的下标数字 ___", answer="1")
    assert len(validate()) == 5
