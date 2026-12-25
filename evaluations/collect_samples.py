"""默认只预览。--live 最多执行指定轮数，--report 离线汇总。"""

import argparse
import asyncio
import hashlib
import json
import logging
import sys
from datetime import datetime
from pathlib import Path
from uuid import uuid4, uuid5

from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from run_followups import Trace
from sampling_report import report, select_samples

from app.classroom.graph import build_graph
from app.classroom.lecture import LectureResources
from app.classroom.runner import apply_action, start_classroom
from app.classroom.schemas import QuizOutput
from app.db.models import DocumentChunk
from app.llm.client import ModelClient, new_llm
from app.rag.ingest import load_course

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def signature():
    from app.classroom.quiz_validation import paper_types

    prompts = ROOT / "backend/app/classroom/prompts"
    return dict(
        types=paper_types(2),
        prompts={
            name: hashlib.sha256((prompts / name).read_bytes()).hexdigest()
            for name in ("lecturer.py", "examiner.py")
        },
    )


def sources_for(data):
    from app.config import settings

    engine = create_engine(settings.database_url, hide_parameters=True)
    try:
        with Session(engine) as db:
            rows = db.scalars(
                select(DocumentChunk).where(DocumentChunk.version_id == data.version_id)
            )
            actual = {str(r.id): [r.heading_path, r.content] for r in rows}
    finally:
        engine.dispose()
    expected = {
        str(uuid5(data.version_id, str(c.seq))): [c.heading, c.content]
        for c in data.chunks
    }
    if actual != expected:
        raise ValueError("数据库分块与本地课程不一致，请核对导入版本")
    return actual


def now():
    return datetime.now().astimezone().isoformat()


async def collect(data):
    model = new_llm()
    codes = [p.id for p in data.course.knowledge_points]
    graph = build_graph(
        ModelClient(model, "lecturer", 600),
        ModelClient(model, "assistant", 400),
        ModelClient(model, "examiner", 1800, schema=QuizOutput),
        codes,
        InMemorySaver(),
        lecture_resources=LectureResources(data),
    )
    sid = str(uuid4())
    prompts = ROOT / "backend/app/classroom/prompts"
    row = dict(
        session_id=sid,
        started=now(),
        model=model.model_name,
        prompts={
            name: hashlib.sha256((prompts / name).read_bytes()).hexdigest()
            for name in ("lecturer.py", "examiner.py")
        },
        messages=[],
        questions=[],
        taught=[],
    )
    trace = Trace()
    logger = logging.getLogger("app")
    level = logger.level
    logger.setLevel(logging.INFO)
    logger.addHandler(trace)
    try:
        for step in ("start", "continue", "quiz"):
            if step == "start":
                snap = await start_classroom(
                    graph, sid, str(data.course_id), str(data.version_id), len(codes)
                )
            else:
                snap = await apply_action(graph, sid, {"type": step})
            state = snap.values
            row["taught"] = state["taught_kps"]
            if (
                state["session_id"] != sid
                or state["version_id"] != str(data.version_id)
                or row["taught"] != codes[: 1 if step == "start" else 2]
            ):
                raise ValueError("课堂或范围不匹配")
            if step == "quiz":
                if state.get("quiz_error"):
                    row["failure"] = "quiz_unavailable"
                else:
                    row.update(
                        quiz_origin=state["quiz_origin"], questions=state["quiz_draft"]
                    )
            else:
                msg = state["recent_messages"][-1]
                row["messages"].append(
                    dict(
                        id=msg.id,
                        role=msg.name,
                        text=msg.content,
                        **msg.additional_kwargs,
                    )
                )
    except Exception as exc:
        row["failure"] = step + "/" + type(exc).__name__
    finally:
        logger.removeHandler(trace)
        logger.setLevel(level)
    row.update(events=trace.records, ended=now())
    return row


def save(path, archive):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(archive, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
    )
    tmp.replace(path)


async def main():
    p = argparse.ArgumentParser(description=__doc__)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true")
    mode.add_argument("--report", action="store_true")
    p.add_argument("--limit", type=int, choices=range(1, 9), default=1)
    p.add_argument("--version", choices=["v1", "v2"], default="v1")
    p.add_argument("--batch", choices=["day4-7", "day5-2"], help="独立保存复采结果")
    args = p.parse_args()
    version = args.version
    folder = HERE / args.batch if args.batch else HERE
    if args.batch and version != "v2":
        p.error("复采只支持 v2")
    if args.live:
        folder.mkdir(exist_ok=True)
    archive_path = folder / f"sampling-{version}.json"
    report_path = folder / ("sampling.md" if version == "v1" else "sampling-v2.md")
    data = load_course(
        ROOT
        / "courses"
        / ("python-list-dict-v2" if version == "v2" else "python-list-dict")
    )
    print(
        data.course.id,
        data.course.version,
        data.version_id,
        "第一讲 → 第二讲 → 测验，目标各 20，本批最多",
        args.limit,
        "轮",
    )
    archive = dict(version_id=str(data.version_id), rounds=[])
    if archive_path.exists():
        archive = json.loads(archive_path.read_text(encoding="utf8"))
        if archive["version_id"] != str(data.version_id):
            raise ValueError("归档版本不匹配")
    print("已记录", len(archive["rounds"]), "轮")
    if not args.live and not args.report:
        return
    if args.live:
        if version == "v2":
            if archive.get("rounds") and archive.get("signature") != signature():
                p.error("提示词或题型配置变化，请另建独立批次")
            archive.update(version=version, signature=signature())
        sources = sources_for(data)
        if archive.setdefault("sources", sources) != sources:
            raise ValueError("归档与数据库原文不同")
        for _ in range(args.limit):
            if select_samples(archive)["complete"]:
                break
            row = await collect(data)
            archive["rounds"].append(row)
            save(archive_path, archive)
            print(
                row["session_id"],
                row["taught"],
                row.get("quiz_origin"),
                len(row["questions"]),
                row.get("failure"),
                flush=True,
            )
            if row.get("failure") or not any(
                m["origin"] == "model" for m in row["messages"]
            ):
                break
    if not archive["rounds"]:
        p.error("没有已采记录")
    if args.report or select_samples(archive)["complete"]:
        report(archive, report_path)
    else:
        print("未满 20，请下批续采", select_samples(archive)["stats"])


if __name__ == "__main__":
    asyncio.run(main())
