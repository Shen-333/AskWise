"""用模拟模型在命令行跑一次完整课堂（任务 1.7）。

运行方式（在仓库根目录）：
    uv run --locked python scripts/run_mock_classroom.py --store memory
    uv run --locked python scripts/run_mock_classroom.py --store postgres --init-db
    uv run --locked python scripts/run_mock_classroom.py --store postgres --stop-after 1
    uv run --locked python scripts/run_mock_classroom.py --store postgres --student <已有用户名>
    uv run --locked python scripts/run_mock_classroom.py --store postgres --resume "<session_id>"

内存模式只用于一次跑完；跨进程续课必须使用 postgres 模式。
脚本只打印允许展示的字段，交卷前不输出答案和解析。
"""

import argparse
import asyncio
import sys
import uuid
from pathlib import Path

# 让脚本能导入 backend/app
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.classroom.graph import build_graph
from app.classroom.mock_scenario import (
    SEGMENT_KPS,
    TOTAL_SEGMENTS,
    build_mock_models,
)
from app.classroom.runner import (
    apply_action,
    apply_submission,
    classroom_stage,
    pending_interrupts,
    read_snapshot,
    resume_pending_save,
    start_classroom,
)

# 演示脚本里学生依次选择的答案：标准答案 B、T、C，第二题故意答错
DEMO_ANSWERS = ("B", "F", "C")

# Windows 上 psycopg 需要选择器事件循环
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


def print_quiz(questions: list[dict]) -> None:
    """打印题面和选项，不打印答案与解析。"""
    for question in questions:
        print(f"  {question['id']}. {question['stem']}")
        for option in question["options"]:
            print(f"     {option['id']}. {option['text']}")


def print_pause(count: int, snapshot, *, show_quiz: bool = True) -> None:
    """打印一次新的暂停。新暂停的题面已在 save_quiz 更新里打印过。"""
    values = snapshot.values
    if values.get("stage") == "AWAITING_ACTION":
        print(
            f"\n== 暂停 {count}：等待学生动作"
            f"（下一讲 {values['next_segment']}，已讲 {values['taught_kps']}）"
        )
    else:
        print(f"\n== 暂停 {count}：等待交卷（测验 {values['quiz_id']}）")
        if show_quiz:
            print_quiz(values["quiz_draft"])


def print_existing_pause(snapshot) -> None:
    """恢复课堂时展示已有中断，不重复计入暂停次数。"""
    values = snapshot.values
    if values.get("stage") == "AWAITING_ACTION":
        print(
            f"\n继续已有暂停：等待学生动作"
            f"（下一讲 {values['next_segment']}，已讲 {values['taught_kps']}）"
        )
    else:
        print(f"\n继续已有暂停：等待交卷（测验 {values['quiz_id']}）")
        print_quiz(values["quiz_draft"])


def print_review(values: dict) -> None:
    """交卷后展示得分、逐题结果和复习建议。"""
    result = values["grading_result"]
    answers = values.get("submitted_answers", {})
    print("\n== 回顾")
    print(f"答对 {result['score']} 题，共 {result['total']} 题")
    for question in values["quiz_draft"]:
        answered = answers.get(question["id"], "未作答")
        status = "正确" if answered == question["answer"] else "错误"
        print(
            f"- {question['id']} {status}：你的答案 {answered}，"
            f"正确答案 {question['answer']}"
        )
        print(f"  解析：{question['explanation']}（知识点 {question['kp_id']}）")
    if result["wrong_kps"]:
        print(f"建议复习知识点：{'、'.join(result['wrong_kps'])}")


def print_update(node: str, update: dict) -> None:
    """节点更新回调：只展示允许学生看到的内容。"""
    if node == "lecture":
        print(f"\n[讲师]\n{update['current_lecture']}")
    elif node == "answer":
        print(f"\n[助教]\n{update['recent_messages'][-1].content}")
    elif node == "generate_quiz":
        print(f"\n[出题官] 已生成 {len(update['quiz_draft'])} 道题并通过校验")
    elif node == "save_quiz":
        print("[出题官] 题目已保存，请作答（交卷前不显示答案与解析）：")
        print_quiz(update["quiz_draft"])
    elif node == "grade":
        result = update["grading_result"]
        print(f"\n[系统] 判分完成：答对 {result['score']} 题，共 {result['total']} 题")
    elif node == "save_submission":
        print("[系统] 提交已保存，课堂进入回顾阶段")


def next_demo_action(values: dict) -> dict:
    """按课堂进度选择演示动作：提问 → 继续讲解 → 开始测验。"""
    if values.get("question_seq", 0) == 0:
        return {"type": "ask", "text": "为什么取到的是第二个元素？"}
    if values.get("next_segment", 1) <= values.get("total_segments", 0):
        return {"type": "continue"}
    return {"type": "quiz"}


def print_paused_hint(session_id: str, store: str) -> None:
    """在暂停处退出时，说明如何继续。"""
    print(f"\n课堂 ID：{session_id}")
    if store == "postgres":
        print(
            "继续课堂：uv run --locked python scripts/run_mock_classroom.py "
            f"--store postgres --resume {session_id}"
        )
    else:
        print("内存模式退出后无法恢复；如需跨进程续课请使用 --store postgres")


async def drive(
    graph,
    session_id: str,
    snapshot,
    *,
    fresh: bool,
    store: str,
    stop_after: int | None,
) -> None:
    """按演示剧本推进课堂。

    fresh 为真时，首讲后的初始暂停计入第 1 次暂停；
    恢复时读取到的已有中断不重复计数。
    """
    pause_count = 0

    if fresh and pending_interrupts(snapshot):
        pause_count = 1
        print_pause(pause_count, snapshot)
        if stop_after is not None and pause_count >= stop_after:
            print_paused_hint(session_id, store)
            return
    elif not fresh and pending_interrupts(snapshot):
        print_existing_pause(snapshot)

    while pending_interrupts(snapshot):
        stage = classroom_stage(snapshot)
        if stage == "AWAITING_ACTION":
            action = next_demo_action(snapshot.values)
            print(f"\n[学生] 动作：{action}")
            snapshot = await apply_action(graph, session_id, action, print_update)
        elif stage == "QUIZZING":
            request = {
                "request_id": f"req-{uuid.uuid4().hex[:8]}",
                "answers": {
                    q["id"]: v
                    for q, v in zip(
                        snapshot.values["quiz_draft"], DEMO_ANSWERS, strict=True
                    )
                },
            }
            print(f"\n[学生] 交卷：{request['answers']}")
            snapshot = await apply_submission(graph, session_id, request, print_update)
        else:
            print(f"无法识别的阶段：{stage or '空'}")
            return

        if pending_interrupts(snapshot):
            pause_count += 1
            print_pause(pause_count, snapshot, show_quiz=False)
            if stop_after is not None and pause_count >= stop_after:
                print_paused_hint(session_id, store)
                return

    print_review(snapshot.values)


async def run_memory(args: argparse.Namespace) -> None:
    """内存检查点跑完一次课堂，退出后数据丢失。"""
    from langgraph.checkpoint.memory import InMemorySaver

    if args.resume:
        raise SystemExit("内存模式无法跨进程恢复，请使用 --store postgres")

    session_id = uuid.uuid4().hex
    print(f"新课堂 ID：{session_id}（仅内存，退出后丢失）")

    models = build_mock_models()
    graph = build_graph(
        models.lecturer,
        models.assistant,
        models.examiner,
        SEGMENT_KPS,
        checkpointer=InMemorySaver(),
    )
    snapshot = await start_classroom(
        graph, session_id, "course-1", "v1", TOTAL_SEGMENTS, print_update
    )
    await drive(
        graph,
        session_id,
        snapshot,
        fresh=True,
        store="memory",
        stop_after=args.stop_after,
    )


def create_demo_room(engine, username):
    """使用已入库的演示课，禁止隐式创建账号或改写已有课堂。"""
    from sqlalchemy import select
    from sqlalchemy.orm import Session

    from app.db.models import ClassroomSession, Course, CourseVersion, User

    with Session(engine) as db, db.begin():
        student = db.scalar(select(User).where(User.username == username))
        version = db.scalar(
            select(CourseVersion)
            .join(Course)
            .where(Course.slug == "python-list-dict", CourseVersion.version_no == "v1")
        )
        if student is None or version is None:
            raise SystemExit("请先准备演示学生和 python-list-dict v1 课程")
        active = db.scalar(
            select(ClassroomSession.id).where(
                ClassroomSession.user_id == student.id,
                ClassroomSession.course_id == version.course_id,
                ClassroomSession.status == "active",
            )
        )
        if active:
            raise SystemExit(f"已有课堂，请使用 --resume {active}")
        room = ClassroomSession(
            user_id=student.id, course_id=version.course_id, version_id=version.id
        )
        db.add(room)
        db.flush()
        return str(room.id), str(room.course_id), str(room.version_id)


async def run_postgres(args: argparse.Namespace) -> None:
    from sqlalchemy import create_engine

    from app.config import settings

    engine = create_engine(settings.database_url)
    try:
        await run_persistent(args, engine)
    finally:
        engine.dispose()


async def run_persistent(args: argparse.Namespace, engine) -> None:
    """PostgreSQL 检查点：初始化、新开课或跨进程续课。"""
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    from app.config import settings
    from app.db.repository import ClassroomRepository

    async with AsyncPostgresSaver.from_conn_string(settings.checkpoint_db_url) as saver:
        if args.init_db:
            await saver.setup()
            print("检查点表已创建或已存在")
            return

        if args.resume:
            # 先编译一个只用于读取快照的图，再按进度重建正式实例
            probe_models = build_mock_models()
            probe = build_graph(
                probe_models.lecturer,
                probe_models.assistant,
                probe_models.examiner,
                SEGMENT_KPS,
                checkpointer=saver,
            )
            snapshot = await read_snapshot(probe, args.resume)
            if not snapshot.values:
                raise SystemExit(f"找不到课堂 {args.resume}，不会自动新开")

            models = build_mock_models(
                next_segment=int(snapshot.values.get("next_segment", 1)),
                question_seq=int(snapshot.values.get("question_seq", 0)),
            )
            graph = build_graph(
                models.lecturer,
                models.assistant,
                models.examiner,
                SEGMENT_KPS,
                checkpointer=saver,
                repository=(
                    ClassroomRepository(engine)
                    if snapshot.values["course_id"] != "course-1"
                    else None
                ),
            )
            print(
                f"恢复课堂 {args.resume}，阶段 {classroom_stage(snapshot)}，"
                f"下一讲 {snapshot.values.get('next_segment')}"
            )
            if snapshot.next and not pending_interrupts(snapshot):
                snapshot = await resume_pending_save(graph, args.resume, print_update)
            await drive(
                graph,
                args.resume,
                snapshot,
                fresh=False,
                store="postgres",
                stop_after=args.stop_after,
            )
            return

        if args.student:
            session_id, course_id, version_id = create_demo_room(engine, args.student)
        else:
            session_id, course_id, version_id = uuid.uuid4().hex, "course-1", "v1"
        print(f"新课堂 ID：{session_id}")
        models = build_mock_models()
        graph = build_graph(
            models.lecturer,
            models.assistant,
            models.examiner,
            SEGMENT_KPS,
            checkpointer=saver,
            repository=ClassroomRepository(engine) if args.student else None,
        )
        snapshot = await start_classroom(
            graph, session_id, course_id, version_id, TOTAL_SEGMENTS, print_update
        )
        await drive(
            graph,
            session_id,
            snapshot,
            fresh=True,
            store="postgres",
            stop_after=args.stop_after,
        )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="用模拟模型跑一次课堂")
    parser.add_argument(
        "--store",
        choices=["memory", "postgres"],
        default="memory",
        help="检查点保存位置，默认内存",
    )
    parser.add_argument(
        "--init-db",
        action="store_true",
        help="只创建检查点表，仅用于 postgres",
    )
    parser.add_argument(
        "--stop-after",
        type=int,
        default=None,
        help="在第 N 次暂停后退出",
    )
    parser.add_argument(
        "--resume",
        default=None,
        help="恢复指定课堂 ID，仅用于 postgres",
    )
    parser.add_argument(
        "--student",
        help="新开业务课堂时指定已有用户名，仅限 postgres；省略时仅写检查点",
    )
    parser.add_argument(
        "--v2-quiz",
        type=int,
        choices=range(1, 6),
        help="预览完成指定讲数后的 v2 公开题面",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.v2_quiz:
        from app.classroom.mock_scenario import teaching_quiz
        from app.classroom.quiz_validation import public_questions

        taught = frozenset(f"kp{i}" for i in range(1, args.v2_quiz + 1))
        for q in public_questions(teaching_quiz(taught)):
            print(q["seq"], q["kp_id"], q["type"], q["stem"])
            for option in q["options"]:
                print(option["id"], option["text"])
        return 0
    if args.student and (args.init_db or args.resume or args.store != "postgres"):
        raise SystemExit("--student 仅用于 postgres 新开课堂")
    if args.init_db and args.store != "postgres":
        raise SystemExit("--init-db 只能与 --store postgres 一起使用")
    if args.init_db and args.resume:
        raise SystemExit("--init-db 与 --resume 不能同时使用")

    if args.store == "postgres":
        asyncio.run(run_postgres(args))
    else:
        asyncio.run(run_memory(args))
    return 0


if __name__ == "__main__":
    sys.exit(main())
