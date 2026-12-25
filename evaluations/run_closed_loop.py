"""5.8 固定两讲闭环。默认只预览，--live 续跑未开始的轮次，--report 离线复算。"""

import argparse
import asyncio
import hashlib
import json
import logging
from pathlib import Path
from statistics import mean
from time import perf_counter
from uuid import uuid4

from filelock import FileLock

import run_single_agent as shared
from app.classroom.runner import apply_action, apply_submission, read_snapshot, start_classroom
from app.core.logging import operation

COUNT = 10
CAP = {"chat": 10, "embedding": 5}
TIME_LIMIT = 360
ARCHIVE = Path(__file__).with_name("closed-loop.json")
BATCHES = {
    "baseline": (ARCHIVE, COUNT),
    "diagnosis": (ARCHIVE.with_name("closed-loop-diagnosis.json"), 3),
    "retest": (ARCHIVE.with_name("closed-loop-retest.json"), COUNT),
}
STEPS = ("L1", "Q1", "L2", "quiz", "submit", "review")
QUESTION = shared.schedule()[0]["question"]


class Budget(shared.Budget):
    def charge(self, key):
        if self.used[key] >= CAP[key]:
            raise RuntimeError("本轮预算已用尽")
        self.used[key] += 1


def signature(data, settings):
    # Keep 4.8's shared graph and prompt fingerprints, not its sample or five-lesson plan.
    files = shared.signature(data, settings.chat_model, settings.embedding_model)["files"]
    for p in (Path(__file__).resolve(), shared.ROOT / "backend/app/rag/embeddings.py",
              shared.ROOT / "uv.lock"):
        files[p.relative_to(shared.ROOT).as_posix()] = hashlib.sha256(
            p.read_text(encoding="utf8").encode()
        ).hexdigest()
    digest = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
    return dict(version=str(data.version_id), model=settings.chat_model,
                embedding=settings.embedding_model, temperature=0, fingerprint=digest,
                rounds=COUNT, cap=CAP, timeout_s=TIME_LIMIT, steps=list(STEPS), question="Q1")


def load(path, config):
    if not path.exists():
        return {"config": config, "rounds": []}
    archive = json.loads(path.read_text(encoding="utf8"))
    rows = archive["rounds"]
    if (archive["config"] != config or len(rows) > config.get("rounds", COUNT)
            or len({r["id"] for r in rows}) != len(rows)
            or [r["round"] for r in rows] != list(range(1, len(rows) + 1))
            or any(r["status"] not in {"completed", "failed", "interrupted", "running"}
                   for r in rows)):
        raise ValueError("配置、样本编号或状态异常，拒绝混批")
    for row in rows:
        if row["status"] == "running":
            row.update(status="interrupted", error="interrupted", usage_incomplete=True)
    return archive


def completed(row):
    score, total = row.get("score"), row.get("total")
    return (row["status"] == "completed"
            and tuple(s["phase"] for s in row["steps"]) == STEPS
            and row["steps"][-1]["stage"] == "REVIEW"
            and type(score) is int and type(total) is int
            and 0 <= score <= total and total == row.get("size") and total > 0)


def full_model(row):
    return (completed(row) and not row["fallbacks"]
            and all(step.get("origin") == "model" for step in row["steps"][:4]))


async def advance(graph, data, row, phase):
    sid = row["id"]
    if phase == "L1":
        return await start_classroom(graph, sid, str(data.course_id), str(data.version_id),
                                     len(data.course.knowledge_points))
    if phase == "submit":
        paper = (await read_snapshot(graph, sid)).values["quiz_draft"]
        answers = {q["id"]: "1" if q["type"] == "fill_blank" else q["options"][0]["id"]
                   for q in paper}
        return await apply_submission(graph, sid, {"request_id": sid, "answers": answers})
    if phase == "review":
        return await read_snapshot(graph, sid)
    action = {"Q1": {"type": "ask", "text": QUESTION},
              "L2": {"type": "continue"}, "quiz": {"type": "quiz"}}[phase]
    return await apply_action(graph, sid, action)


def record(row, step, state):
    phase = step["phase"]
    step["stage"] = state["stage"]
    if phase in ("L1", "Q1", "L2"):
        step["origin"] = state["recent_messages"][-1].additional_kwargs["origin"]
        if state["taught_kps"] != (["kp1", "kp2"] if phase == "L2" else ["kp1"]):
            raise ValueError("讲授进度异常")
    elif phase == "quiz":
        if state["stage"] != "QUIZZING" or state.get("quiz_error") or not state.get("quiz_draft"):
            raise ValueError("无可提交的试卷")
        step["origin"] = state["quiz_origin"]
        row["size"] = len(state["quiz_draft"])
    elif phase == "review":
        result = state.get("grading_result") or {}
        row.update(score=result.get("score"), total=result.get("total"))
        if not completed(dict(row, status="completed")):
            raise ValueError("回顾或成绩无效")


async def execute(row, graph, data, checkpoint):
    trace = shared.Trace()
    log = logging.getLogger("app")
    level = log.level
    log.setLevel(logging.INFO)
    log.addHandler(trace)
    try:
        async with asyncio.timeout(TIME_LIMIT):
            for phase in STEPS:
                step = {"phase": phase, "stage": None}
                row["steps"].append(step)
                checkpoint()
                tick = perf_counter()
                try:
                    with operation(row["id"], uuid4(), phase):
                        snap = await advance(graph, data, row, phase)
                    record(row, step, snap.values)
                finally:
                    step["ms"] = round((perf_counter() - tick) * 1000, 2)
                    row["ms"] = round(sum(s["ms"] for s in row["steps"]), 2)
                    events = [e for e in trace.records if e.get("session_id") == row["id"]]
                    row.update(shared.usage(events))
                    row["issues"] = [
                        dict(phase=e.get("node"), event=e["event"], code=e.get("error_code"),
                             attempt=e.get("attempt"), fields=e.get("validation_issues", []))
                        for e in events if e.get("error_code")
                    ]
            row["status"] = "completed"
    except Exception as exc:
        row.update(status="failed", error=type(exc).__name__)
    finally:
        log.removeHandler(trace)
        log.setLevel(level)
        row["ended"] = shared.now()
        checkpoint()


async def collect(path, config, data, factory):
    archive = load(path, config)
    rows = archive["rounds"]
    if rows:
        shared.save(path, archive)
    for n in range(len(rows) + 1, config.get("rounds", COUNT) + 1):
        budget = Budget()
        graph = factory(budget)
        row = dict(round=n, id=uuid4().hex, started=shared.now(), status="running",
                   steps=[], used=budget.used, fallbacks=[], errors=[], issues=[])
        rows.append(row)
        shared.save(path, archive)
        await execute(row, graph, data, lambda: shared.save(path, archive))
        print(n, row["status"], row.get("ms"), row["used"], row["fallbacks"],
              row.get("error"), flush=True)
    return rows


def report(rows, count=COUNT):
    done = sum(map(completed, rows))
    full = sum(map(full_model, rows))
    for r in rows:
        print(r["round"], r["id"][:8], r["status"], r["steps"][-1:] or "未开始",
              r.get("score"), r.get("total"), r["used"], r.get("ms"),
              r["fallbacks"], r["issues"], r.get("error"))
    if len(rows) != count or any(r["status"] == "running" for r in rows):
        print(f"进度 {len(rows)}/{count}，未完成采集")
        return
    print(f"流程 {done}/{count}，全模型 {full}/{count}")
    if count == COUNT:
        print("流程目标", "达标" if done >= 9 else "未达标",
              "全模型目标", "达标" if full >= 9 else "未达标")
    if all("ms" in r and not r.get("usage_incomplete") for r in rows):
        print("平均耗时 ms", round(mean(r["ms"] for r in rows), 2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true")
    mode.add_argument("--report", action="store_true")
    parser.add_argument("--batch", choices=BATCHES, default="baseline")
    args = parser.parse_args()
    path, count = BATCHES[args.batch]
    if args.report:
        if not path.exists():
            parser.error("尚无采样记录")
        return report(json.loads(path.read_text(encoding="utf8"))["rounds"], count)
    print(STEPS, count, "轮，每轮预计 5 次对话、4 次向量，上限", CAP, "超时秒", TIME_LIMIT)
    if not args.live:
        return
    if args.batch == "baseline":
        parser.error("保留 5.8 原始基线，请用 --batch diagnosis 或 --batch retest")
    from app.config import settings

    data = shared.load_course(shared.ROOT / "courses/python-list-dict-v2")
    config = dict(signature(data, settings), batch=args.batch, rounds=count)
    lock = shared.ROOT / "data/closed-loop.lock"
    lock.parent.mkdir(exist_ok=True)
    with FileLock(str(lock), timeout=0):
        rows = asyncio.run(collect(path, config, data, lambda budget: shared.classroom(
            data, "multi", shared.new_llm(temperature=0), budget)))
    report(rows, count)


if __name__ == "__main__":
    main()
