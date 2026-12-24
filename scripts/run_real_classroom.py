"""任务 2.5，运行真实讲师与助教。默认只生成第一讲。"""

import argparse
import asyncio
from pathlib import Path
import sys
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from langgraph.checkpoint.memory import InMemorySaver
from app.core.logging import configure_logging, log_context
from app.classroom.graph import build_graph
from app.classroom.lecture import LectureResources
from app.classroom.mock_scenario import build_mock_models
from app.classroom.prompts.assistant import Summary
from app.classroom.runner import start_classroom, apply_action
from app.llm.client import ModelClient, new_llm
from app.rag.ingest import load_course


def display(event):
    kind, data = event["event"], event["data"]
    if kind == "msg_start":
        print("\n[助教]" if data["role"] == "assistant" else "\n[讲师]")
    elif kind == "msg_delta":
        print(data["text"], end="", flush=True)
    elif kind == "notice":
        print("\n[提示]", data["code"])
    elif kind == "snapshot":
        print("\n[最终正文]", data["text"])
    elif kind == "msg_end":
        print("\n来源", data["origin"], data["kp_id"])
        for ref in data["citations"]:
            print(f"[{ref['number']}] {ref['heading_path']} · {ref['chunk_id']}")


async def main():
    p = argparse.ArgumentParser(description="真实课堂讲解与追问，使用百炼和 DeepSeek")
    p.add_argument(
        "--course",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "courses/python-list-dict",
    )
    p.add_argument("--segments", type=int, default=1)
    p.add_argument(
        "--ask", action="append", default=[], help="最后一讲结束后提问，可多次传入"
    )
    args = p.parse_args()
    data = load_course(args.course)
    codes = [point.id for point in data.course.knowledge_points]
    if not 1 <= args.segments <= len(codes):
        p.error("讲段数超出课程范围")
    models = build_mock_models()
    model = new_llm()
    graph = build_graph(
        ModelClient(model, "lecturer", 600),
        ModelClient(model, "assistant", 400),
        models.examiner,
        codes,
        InMemorySaver(),
        lecture_resources=LectureResources(data),
        summarizer=ModelClient(model, "summary", 200, schema=Summary),
    )
    session = uuid4().hex
    for index in range(args.segments):
        if index == 0:
            snap = await start_classroom(
                graph,
                session,
                str(data.course_id),
                str(data.version_id),
                len(codes),
                on_event=display,
            )
        else:
            snap = await apply_action(
                graph, session, {"type": "continue"}, on_event=display
            )
        print("已讲", snap.values["taught_kps"], snap.values["stage"])

    for question in args.ask:
        print("\n[学生]", question)
        snap = await apply_action(
            graph, session, {"type": "ask", "text": question}, on_event=display
        )
        values = snap.values
        print(
            "追问次数",
            values["question_seq"],
            "下一讲",
            values["next_segment"],
            values["stage"],
        )
        print("互动摘要", values["summary"], "困惑知识点", values["confusion"])


if __name__ == "__main__":
    print("日志", configure_logging())
    with log_context(scope="classroom"):
        asyncio.run(main())
