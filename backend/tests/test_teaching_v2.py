from pathlib import Path
from uuid import uuid5
import json
from app.rag.ingest import load_course

ROOT = Path(__file__).resolve().parents[2] / "courses"
V2 = ROOT / "python-list-dict-v2"


def test_versioned_lessons():
    old = load_course(ROOT / "python-list-dict")
    new = load_course(V2)
    assert old.course_id == new.course_id and old.version_id != new.version_id
    assert old.course.knowledge_points == new.course.knowledge_points
    ids = lambda d: {uuid5(d.version_id, str(c.seq)) for c in d.chunks}
    assert ids(old).isdisjoint(ids(new))
    suggestions = json.loads((V2 / "suggestions.json").read_text(encoding="utf8"))
    for p, n in zip(new.course.knowledge_points, new.presets.lectures, strict=True):
        assert 2 <= len(suggestions[p.id]) <= 3
        first = next(c for c in new.chunks if c.heading == p.name)
        assert "```python" in first.content and n.text in first.content
        if p.id == "kp3":
            assert all(
                x in first.content
                for x in ("students", "classmates", "变量名", "002", "小雨")
            )


def test_teaching_contract():
    from app.classroom.prompts.lecturer import lecture_prompt

    data = load_course(V2)
    system = "".join(
        m.content
        for m in lecture_prompt(
            data.course.knowledge_points[2],
            [type("Hit", (), {"heading_path": "字典", "content": "classmates"})()],
            1,
        )
    )
    assert all(
        word in system
        for word in ("变量名", "classmates", "预期输出", "思考题", "编号前留空格")
    )



def test_v2_fallback_keeps_example_and_output():
    from app.classroom.lecture import LectureResources

    data = load_course(V2)
    for note in data.presets.lectures:
        text, refs = LectureResources(data).preset(note.kp_id)
        example = data.source(note)[0].content.split("```python")[1].split("```")[0]
        assert example in text and note.text in text and "预期输出：" in text
        assert refs[0]["chunk_id"] == str(uuid5(data.version_id, str(data.source(note)[0].seq)))
        if note.kp_id == "kp4":
            assert "小宇 3" in text
