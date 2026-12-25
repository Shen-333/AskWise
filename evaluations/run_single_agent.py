"""4.8 配对对照。默认只预览，--live 每次运行剩余轮次，最多六轮。"""

import argparse
import asyncio
from datetime import datetime
import hashlib
import json
import logging
from pathlib import Path
import sys
from time import perf_counter
from uuid import uuid4

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "backend"))

from run_followups import Trace, schedule
from app.classroom.graph import build_graph
from app.classroom.lecture import LectureResources
from app.classroom.nodes import (
    await_action, await_submission, grade, make_answer_node, make_generate_quiz_node,
    make_lecture_node, save_quiz, save_submission,
)
from app.classroom.prompts.assistant import Summary, answer_prompt
from app.classroom.prompts.examiner import examiner_prompt
from app.classroom.prompts.lecturer import lecture_prompt
from app.classroom.quiz_validation import paper_types
from app.classroom.runner import apply_action, apply_submission, start_classroom
from app.classroom.schemas import QuizOutput
from app.classroom.state import ClassroomState
from app.core.logging import operation
from app.llm.client import ModelClient, TIMEOUT, new_llm
from app.rag.ingest import load_course
from app.rag.retriever import MAX_DISTANCE, aretrieve

ORDER = ("single", "multi") * 3
LIMITS = {"lecturer": 600, "assistant": 400, "summary": 200, "examiner": 1800}
CAP = {"chat": 32, "embedding": 15}
ARCHIVE = HERE / "comparison.json"


def plan():
    cases = schedule()
    for i in range(1, 6):
        yield f"L{i}", None if i == 1 else {"type": "continue"}
        for case in cases:
            if case["after"] == i:
                yield case["id"], {"type": "ask", "text": case["question"]}
    yield "quiz", {"type": "quiz"}
    yield "submit", {"answers": {}}


def unified_prompt(data):
    """沿用生产任务规则，去掉三个角色身份。每次仅切换当前任务标签。"""
    points = {p.id: p.name for p in data.course.knowledge_points}
    sample = {"action": {"text": ""}, "current_lecture": ""}
    rules = [
        lecture_prompt(data.course.knowledge_points[0], [])[0].content,
        answer_prompt(sample, [])[0].content,
        examiner_prompt(points, [], [], paper_types(5), lessons={})[0].content,
    ]
    return "你是一名 Python 教师。只执行本次指定的任务，其他任务规则不适用。\n" + "\n".join(
        f"【{name}】{rule.removeprefix('你是面向初学者的 Python 讲师。').removeprefix('你是课堂助教，').removeprefix('你是出题官。')}"
        for name, rule in zip(("讲解", "答疑", "出题"), rules, strict=True)
    )


class Budget:
    def __init__(self):
        self.used = dict.fromkeys(CAP, 0)

    def charge(self, key):
        if self.used[key] >= CAP[key]:
            raise RuntimeError("本轮调用已达到上限")
        self.used[key] += 1

    async def retrieve(self, **kwargs):
        self.charge("embedding")
        return await aretrieve(**kwargs)


class Adapter:
    """在 SDK 调用之前计数，重试亦计入预算。摘要是两组共享的后台步骤。"""

    def __init__(self, model, budget, role, unified):
        self.model = model
        self.model_name = model.model_name
        self.budget = budget
        self.role = role
        self.unified = unified

    def prepare(self, messages):
        self.budget.charge("chat")
        if not self.unified or self.role == "summary":
            return messages
        task = {"lecturer": "讲解", "assistant": "答疑", "examiner": "出题"}[self.role]
        # ModelClient 的 JSON 信封与当前任务的输入原样保留。
        prefix = messages[0].content if self.role == "examiner" else ""
        return [
            SystemMessage(content=self.unified),
            HumanMessage(content=f"当前任务：{task}\n{prefix}\n{messages[-1].content}"),
        ]

    def astream(self, messages, **kwargs):
        return self.model.astream(self.prepare(messages), **kwargs)

    async def ainvoke(self, messages, **kwargs):
        return await self.model.ainvoke(self.prepare(messages), **kwargs)


def classroom(data, mode, model, budget, retrieve=None):
    codes = [p.id for p in data.course.knowledge_points]
    unified = unified_prompt(data) if mode == "single" else None
    resources = LectureResources(data, retrieve or budget.retrieve)

    def client(role, schema=None):
        return ModelClient(Adapter(model, budget, role, unified), role, LIMITS[role], schema=schema)

    teacher, helper = client("lecturer"), client("assistant")
    examiner, summary = client("examiner", QuizOutput), client("summary", Summary)
    if mode == "multi":
        return build_graph(teacher, helper, examiner, codes, InMemorySaver(),
                           lecture_resources=resources, summarizer=summary)

    # 一个生成节点，共用生产检索、输入构造、输出校验与降级函数。
    lecture = make_lecture_node(teacher, codes, resources)
    answer = make_answer_node(helper, resources, summary)
    quiz = make_generate_quiz_node(examiner, resources)

    async def teach(state):
        action = state.get("action", {}).get("type", "start")
        if action == "quiz":
            return await quiz(state)
        return await (answer if action == "ask" else lecture)(state)

    graph = StateGraph(ClassroomState)
    graph.add_node("teacher", teach)
    for node in (await_action, save_quiz, await_submission, grade, save_submission):
        graph.add_node(node.__name__, node)
    graph.add_edge(START, "teacher")
    graph.add_conditional_edges(
        "teacher",
        lambda s: "save_quiz" if s.get("action", {}).get("type") == "quiz"
        and not s.get("quiz_error") else "await_action",
        ["save_quiz", "await_action"],
    )
    graph.add_edge("await_action", "teacher")
    graph.add_edge("save_quiz", "await_submission")
    graph.add_edge("await_submission", "grade")
    graph.add_edge("grade", "save_submission")
    graph.add_edge("save_submission", END)
    return graph.compile(checkpointer=InMemorySaver())


def signature(data, chat, embedding):
    base = ROOT / "backend/app"
    files = [Path(__file__).resolve(), HERE / "followups.yaml", HERE / "run_followups.py",
             *sorted((base / "classroom").rglob("*.py")), base / "rag/retriever.py",
             base / "llm/client.py", ROOT / "courses/python-list-dict-v2/materials.md"]
    return dict(
        version=str(data.version_id), model=chat, embedding=embedding,
        temperature=0, thinking=False, attempts=2, timeout=TIMEOUT, limits=LIMITS,
        cap=CAP, threshold=MAX_DISTANCE, types=paper_types(5), order=list(ORDER),
        script=list(map(list, plan())), unified=unified_prompt(data),
        files={p.relative_to(ROOT).as_posix(): hashlib.sha256(
            p.read_text(encoding="utf8").encode()
        ).hexdigest() for p in files},
    )


def now():
    return datetime.now().astimezone().isoformat()


def save(path, archive):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(archive, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    tmp.replace(path)


def restore(path, config):
    if not path.exists():
        return {"config": config, "rounds": []}
    archive = json.loads(path.read_text(encoding="utf8"))
    rows = archive["rounds"]
    if archive["config"] != config or tuple(r["mode"] for r in rows) != ORDER[:len(rows)]:
        raise ValueError("实验条件或顺序已变化，不允许混批")
    for row in rows:
        if row["status"] == "running":
            row.update(status="interrupted", error="interrupted", ended=now())
    return archive


def generated(row):
    return row.get("questions", []) if row.get("origin") == "model" else []


def rate(n, total):
    return f"{n}/{total}" if total else "无数据"


def usage(events):
    calls = [e for e in events if e["event"] == "model_call"]
    chat = [e for e in calls if e["mode"] != "embedding"]
    vectors = [e for e in calls if e["mode"] == "embedding"]

    def total(group, key):
        if not group or any(e.get(key) is None for e in group):
            return None
        return sum(e[key] for e in group)

    return dict(chat_in=total(chat, "tokens_in"), chat_out=total(chat, "tokens_out"),
                vector_in=total(vectors, "tokens_in"),
                errors=[e.get("error_code") for e in calls if e["status"] != "ok"],
                fallbacks=[e.get("fallback_to") for e in events
                           if e["event"] in ("fallback", "summary_failed")])


def report(path):
    """只统计可观测值。正确性与超纲按档案逐项复核。"""
    archive = json.loads(path.read_text(encoding="utf8"))
    for row in archive["rounds"]:
        print(row["mode"], row["id"], row["status"], row.get("phase"),
              row.get("first_ms"), row.get("total_ms"), usage(row["events"]))
        for step in row["steps"]:
            if step["label"].startswith("Q"):
                print(step["label"], step["origin"], step["text"])
        print("模型题", len(generated(row)), "试卷来源", row.get("origin"))
        for q in generated(row):
            print(q["id"], q["kp_id"], q["stem"], q["options"], q["answer"], q["explanation"])


async def execute(row, graph, data, checkpoint):
    sid = row["id"]
    log = logging.getLogger("app")
    level = log.level
    trace = Trace()
    log.setLevel(logging.INFO)
    log.addHandler(trace)
    start = perf_counter()
    row["first_ms"] = None

    def observe(item):
        if (row["first_ms"] is None and row["phase"] == "L1"
                and item["event"] == "msg_delta" and item["data"]["text"].strip()):
            row["first_ms"] = round((perf_counter() - start) * 1000, 2)

    try:
        for label, action in plan():
            row["phase"] = label
            tick = perf_counter()
            with operation(sid, uuid4(), label):
                if action is None:
                    snap = await start_classroom(graph, sid, str(data.course_id),
                                                 str(data.version_id), 5, on_event=observe)
                elif label == "submit":
                    snap = await apply_submission(graph, sid, dict(action, request_id=sid))
                else:
                    snap = await apply_action(graph, sid, action, on_event=observe)
            state = snap.values
            step = dict(label=label, ms=round((perf_counter() - tick) * 1000, 2),
                        taught=state["taught_kps"], stage=state["stage"])
            row["steps"].append(step)
            if label == "quiz":
                if state.get("quiz_error") or state["stage"] != "QUIZZING":
                    raise ValueError("未生成试卷")
                row.update(origin=state["quiz_origin"], questions=state["quiz_draft"])
            elif label == "submit":
                row["grading"] = state["grading_result"]
            else:
                msg = state["recent_messages"][-1]
                step.update(text=msg.content, **msg.additional_kwargs)
            row["events"] = trace.records
            write_start = perf_counter()
            checkpoint()
            start += perf_counter() - write_start
        row["status"] = "completed"
    except Exception as exc:
        row.update(status="failed", error=type(exc).__name__)
    finally:
        log.removeHandler(trace)
        log.setLevel(level)
        row.update(ended=now(), total_ms=round((perf_counter() - start) * 1000, 2),
                   events=trace.records)
        checkpoint()


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true")
    mode.add_argument("--report", action="store_true")
    args = parser.parse_args()
    if args.report:
        if not ARCHIVE.exists():
            parser.error("尚无真实对照档案")
        report(ARCHIVE)
        return
    data = load_course(ROOT / "courses/python-list-dict-v2")
    print("v2", data.version_id, ORDER, [k for k, _ in plan()])
    print("每轮预计 16 次对话、11 次向量。六轮预计 96、66，上限 192、90。")
    output = 5 * (LIMITS["lecturer"] + LIMITS["assistant"] + LIMITS["summary"]) + LIMITS["examiner"]
    print("每轮输出预算（不含重试）", output, "Token", LIMITS, paper_types(5))
    if not args.live:
        return
    from app.config import settings

    config = signature(data, settings.chat_model, settings.embedding_model)
    archive = restore(ARCHIVE, config)
    if archive["rounds"]:
        save(ARCHIVE, archive)
    for mode in ORDER[len(archive["rounds"]):]:
        budget = Budget()
        graph = classroom(data, mode, new_llm(temperature=0), budget)
        row = dict(id=uuid4().hex, mode=mode, started=now(), status="running",
                   steps=[], events=[], used=budget.used)
        archive["rounds"].append(row)
        save(ARCHIVE, archive)
        await execute(row, graph, data, lambda: save(ARCHIVE, archive))
        print(mode, row["id"], row["status"], row.get("origin"), budget.used, flush=True)
        if row["status"] != "completed":
            break


if __name__ == "__main__":
    asyncio.run(main())
