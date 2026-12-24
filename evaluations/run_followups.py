"""按 PRD 9.3 重放同一课堂。默认离线预览，加 --live 调用真实服务。"""

import argparse
import ast
import asyncio
import hashlib
import json
import logging
from datetime import datetime
from pathlib import Path
import re
import sys
from uuid import uuid4, uuid5

import yaml
from langgraph.checkpoint.memory import InMemorySaver

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.core.logging import configure_logging, log_context, event_data
from app.classroom.graph import build_graph
from app.classroom.lecture import LectureResources
from app.classroom.mock_scenario import build_mock_models
from app.classroom.prompts.assistant import Summary
from app.classroom.runner import start_classroom, apply_action
from app.llm.client import ModelClient, new_llm
from app.rag.ingest import load_course

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def schedule():
    cases = yaml.safe_load((HERE / "followups.yaml").read_text(encoding="utf8"))
    ordered = sorted(cases, key=lambda c: (c["after"], c["id"]))
    if [(c["id"], c["after"]) for c in ordered] != [
        ("Q1", 1),
        ("Q2", 2),
        ("Q4", 2),
        ("Q5", 4),
        ("Q3", 5),
    ]:
        raise ValueError("请核对五条固定追问及其提问时机")
    return ordered


def question_for(case, lectures):
    """只在实际代码中能确认变量时替换指代，绝不执行生成的代码。"""
    question = case["question"]
    if case["id"] not in {"Q1", "Q4", "Q5"}:
        return question
    kind = ast.Dict if case["id"] == "Q5" else ast.List
    for code in re.findall(
        r"^```(?:python|py)?[ \t]*\n(.*?)^```[ \t]*$",
        lectures[case["kp"]],
        re.M | re.S | re.I,
    ):
        for node in ast.parse(code).body:
            if (
                isinstance(node, ast.Assign)
                and isinstance(node.value, kind)
                and isinstance(node.targets[0], ast.Name)
            ):
                name = node.targets[0].id
                return (
                    question.replace("刚才那个例子", f"刚才的 {name} 示例")
                    .replace("最开始的那个例子", f"最开始的 {name} 示例")
                    .replace("刚才的例子", f"刚才的 {name} 示例")
                )
    return question


class Trace(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        if hasattr(record, "event"):
            self.records.append(event_data(record))


async def run(cases, version="v1"):
    data = load_course(
        ROOT
        / "courses"
        / ("python-list-dict-v2" if version == "v2" else "python-list-dict")
    )
    codes = [p.id for p in data.course.knowledge_points]
    model = new_llm()
    graph = build_graph(
        ModelClient(model, "lecturer", 600),
        ModelClient(model, "assistant", 400),
        build_mock_models().examiner,
        codes,
        InMemorySaver(),
        lecture_resources=LectureResources(data),
        summarizer=ModelClient(model, "summary", 200, schema=Summary),
    )
    sid = uuid4().hex
    path = HERE / f"followups-{sid}.json"
    prompts = ROOT / "backend/app/classroom/prompts"
    run_info = dict(
        session_id=sid,
        started=datetime.now().astimezone().isoformat(),
        model=model.model_name,
        course=data.course.id,
        version=data.course.version,
        version_id=str(data.version_id),
        prompts={
            p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(prompts.glob("*.py"))
            if p.name != "__init__.py"
        },
        cases=cases,
        steps=[],
    )
    sources = {str(uuid5(data.version_id, str(c.seq))): c for c in data.chunks}
    trace = Trace()
    log = logging.getLogger("app")
    level = log.level
    log.setLevel(logging.INFO)
    log.addHandler(trace)
    lectures = {}
    print(path.name, flush=True)

    async def step(label, action=None):
        trace.records = []
        if action is None:
            snap = await start_classroom(
                graph, sid, str(data.course_id), str(data.version_id), len(codes)
            )
        else:
            snap = await apply_action(graph, sid, action)
        state = snap.values
        msg = state["recent_messages"][-1]
        meta = msg.additional_kwargs
        refs = []
        for ref in meta["citations"]:
            chunk = sources[ref["chunk_id"]]
            refs.append(dict(ref, source=chunk.content))
        row = dict(
            id=label,
            question=(action or {}).get("text"),
            text=msg.content,
            origin=meta["origin"],
            citations=refs,
            taught=state["taught_kps"],
            question_seq=state["question_seq"],
            summary=state["summary"],
            trace=trace.records,
        )
        run_info["steps"].append(row)
        path.write_text(
            json.dumps(run_info, ensure_ascii=False, indent=2), encoding="utf8"
        )
        print(label, row["origin"], row["question"] or "", flush=True)
        if row["question"]:
            print(msg.content, flush=True)
            for ref in refs:
                print(ref["number"], ref["heading_path"], ref["source"], flush=True)
        return msg.content

    try:
        for i, kp in enumerate(codes, 1):
            lectures[kp] = await step(f"L{i}", None if i == 1 else {"type": "continue"})
            for case in cases:
                if case["after"] == i:
                    await step(
                        case["id"],
                        {"type": "ask", "text": question_for(case, lectures)},
                    )
        await step("control", {"type": "ask", "text": "今天天气怎么样"})
        run_info["finished"] = datetime.now().astimezone().isoformat()
    finally:
        log.removeHandler(trace)
        log.setLevel(level)
        path.write_text(
            json.dumps(run_info, ensure_ascii=False, indent=2), encoding="utf8"
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--live", action="store_true", help="调用百炼与 DeepSeek，产生 API 费用"
    )
    cases = schedule()
    parser.add_argument("--version", choices=["v1", "v2"], default="v1")
    args = parser.parse_args()
    if args.live:
        print("日志", configure_logging())
        with log_context(scope="evaluation"):
            asyncio.run(run(cases, args.version))
    else:
        for c in cases:
            print(c["id"], c["after"], c["question"])
