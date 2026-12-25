"""课堂 JSONL 日志。只写入白名单字段，不序列化原始请求、异常或消息。"""

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
from functools import wraps
from time import perf_counter
from uuid import uuid4

from sqlalchemy import event
from sqlalchemy.orm import Session

from app.core.errors import ApiError


_context = ContextVar("classroom_log", default={})
_EVENTS = {
    "tts",
    "model_call", "retrieval", "fallback", "summary_failed", "db_write",
    "operation_accepted", "operation_start", "operation_end", "stage_change", "idempotent_hit",
}
_FIELDS = (
    "characters", "input_length", "message_id",
    "session_id",
    "operation_id",
    "trace_id",
    "node",
    "duration_ms",
    "scope",
    "action",
    "from_stage",
    "to_stage",
    "table",
    "verb",
    "row_count",
    "first_token_ms",
    "fallback_to",
    "model",
    "mode",
    "attempt",
    "tokens_in",
    "tokens_out",
    "batch_size",
    "tool",
    "course_id",
    "version_id",
    "kp_ids",
    "top_k",
    "hit_count",
    "best_distance",
    "max_score",
    "error_code",
    "error_location",
    "validation_issues",
)


@contextmanager
def log_context(**fields):
    """上下文随 asyncio 任务和 to_thread 传播，退出时恢复外层值。"""
    token = _context.set({**_context.get(), **fields})
    try:
        yield
    finally:
        _context.reset(token)


def event_data(record: logging.LogRecord) -> dict:
    context = _context.get()
    data = {
        "ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(
            timespec="milliseconds"
        ),
        "level": record.levelname,
        "event": record.event,
    }
    for key in _FIELDS:
        if (
            key in record.__dict__
            or key in context
            or key in ("session_id", "operation_id", "trace_id", "node", "duration_ms")
        ):
            data[key] = getattr(record, key, context.get(key))
    data["status"] = getattr(
        record, "status", "error" if data.get("error_code") else "ok"
    )
    if record.event in ("fallback", "summary_failed"):
        attempts = context.get("attempts", {})
        role = {"lecture": "lecturer", "answer": "assistant"}.get(data["node"], data["node"])
        if record.event == "summary_failed":
            role = "summary"
        data["role"] = role
        data["retry_count"] = max(0, attempts.get(role, 0) - 1)
    if data.get("error_code"):
        # 只使用程序固定文案，不采集异常消息、请求体或数据库参数。
        data["error_message"] = {
            "model_call": "模型调用未完成",
            "tts": "讲段朗读未完成",
            "retrieval": "检索未完成",
            "db_write": "数据库写入失败",
            "operation_end": "操作未完成",
            "fallback": "已进入降级流程",
            "summary_failed": "摘要更新失败，沿用原摘要",
        }.get(record.event, "操作异常")
    if record.event == "retrieval":
        data.setdefault("kp_ids", [])
        data.setdefault("max_score", None)
    if record.event == "model_call":
        data["purpose"] = (
            record.node
            if record.mode != "embedding"
            else (
                "ingest_embedding"
                if data.get("scope") == "ingest"
                else "query_embedding"
            )
        )
    return data


class JsonFormatter(logging.Formatter):
    def format(self, record):
        return json.dumps(event_data(record), ensure_ascii=False, allow_nan=False)


def configure_logging(path: Path | None = None) -> Path:
    """每个进程使用一个专用文件处理器，业务输出仍走标准输出。"""
    if path is None:
        from app.config import settings

        path = settings.data_path / "logs" / "events.jsonl"
    path = Path(path).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    log = logging.getLogger("app")
    log.setLevel(logging.INFO)
    for handler in log.handlers[:]:
        if handler.get_name() == "askwise-jsonl":
            if handler.baseFilename == str(path):
                return path
            log.removeHandler(handler)
            handler.close()
    handler = logging.FileHandler(path, encoding="utf8")
    handler.set_name("askwise-jsonl")
    handler.addFilter(lambda record: getattr(record, "event", None) in _EVENTS)
    handler.setFormatter(JsonFormatter())
    log.addHandler(handler)
    return path


def emit(name, **fields):
    level = logging.WARNING if fields.get("error_code") else logging.INFO
    logging.getLogger(__name__).log(level, name, extra={"event": name, **fields})


def operation_context(sid, oid, action):
    return log_context(
        scope="classroom", attempts={}, session_id=str(sid), operation_id=str(oid),
        trace_id=str(oid), node=action, action=action,
    )


def note_attempt(role, attempt):
    attempts = _context.get().get("attempts")
    if attempts is not None:
        attempts[role] = attempt


def current_trace():
    return _context.get().get("trace_id") or uuid4().hex


@contextmanager
def operation(sid, oid, action):
    with operation_context(sid, oid, action):
        start = perf_counter()
        emit("operation_start", status="running")
        result = {"status": "completed"}
        try:
            yield result
        except BaseException as exc:
            code = exc.code if isinstance(exc, ApiError) else type(exc).__name__
            result.update(status="failed", error_code=code)
            raise
        finally:
            emit("operation_end", **result, duration_ms=elapsed(start))


def classroom_action(action):
    """直接写接口没有持久化操作 ID，按请求生成独立的服务端 ID。"""
    def decorate(handler):
        @wraps(handler)
        async def traced(*args, **kwargs):
            with operation(kwargs["room"].id, uuid4(), action):
                return await handler(*args, **kwargs)
        return traced
    return decorate


def stage_change(previous, current):
    if previous != current:
        emit("stage_change", from_stage=previous, to_stage=current)


def elapsed(start):
    return round((perf_counter() - start) * 1000, 2)


@contextmanager
def checkpoint_write(table):
    start = perf_counter()
    try:
        yield
    except BaseException as exc:
        emit("db_write", table=table, verb="upsert", duration_ms=elapsed(start),
             error_code=type(exc).__name__)
        raise
    else:
        emit("db_write", table=table, verb="upsert", duration_ms=elapsed(start))


def _before_write(conn, cursor, statement, parameters, ctx, many):
    if ctx.isinsert or ctx.isupdate or ctx.isdelete:
        ctx.askwise_start = perf_counter()
        ctx.askwise_pending = conn.info.get("askwise_writes")


def _write_result(ctx, error=None):
    start = getattr(ctx, "askwise_start", None)
    if start is None:
        return
    verb = "insert" if ctx.isinsert else "update" if ctx.isupdate else "delete"
    fields = {"error_code": type(error).__name__} if error is not None else {
        "row_count": ctx.cursor.rowcount
    }
    fields.update(table=ctx.compiled.statement.table.name, verb=verb,
                  duration_ms=elapsed(start))
    pending = ctx.askwise_pending
    if pending is None or error is not None:
        emit("db_write", **fields)
    else:
        pending.append((_context.get(), fields))


def _after_write(conn, cursor, statement, parameters, ctx, many):
    _write_result(ctx)


def _failed_write(ctx):
    _write_result(ctx.execution_context, ctx.original_exception)


def _reset_writes(conn):
    conn.info.pop("askwise_writes", None)


@event.listens_for(Session, "after_begin")
def _begin_session(session, transaction, conn):
    if not event.contains(conn.engine, "before_cursor_execute", _before_write):
        return
    pending = session.info.setdefault("askwise_writes", [])
    conn.info["askwise_writes"] = pending
    if transaction.nested:
        session.info.setdefault("askwise_marks", []).append(len(pending))


def _flush_writes(session, committed):
    pending = session.info.get("askwise_writes", [])
    marks = session.info.get("askwise_marks", [])
    start = marks.pop() if marks else 0
    if committed and session.in_nested_transaction():
        return
    for context, fields in pending[start:]:
        if not committed:
            fields.update(status="failed", error_code="transaction_rollback")
        with log_context(**context):
            emit("db_write", **fields)
    del pending[start:]


@event.listens_for(Session, "after_commit")
def _commit_session(session):
    _flush_writes(session, True)


@event.listens_for(Session, "after_rollback")
def _rollback_session(session):
    _flush_writes(session, False)


@event.listens_for(Session, "after_transaction_end")
def _close_session(session, transaction):
    if transaction.parent is None:
        _flush_writes(session, False)


def observe_writes(engine):
    """业务 Session 写入等待提交或回滚，直接连接只报告语句执行结果。"""
    for name, hook in (
        ("begin", _reset_writes),
        ("before_cursor_execute", _before_write),
        ("after_cursor_execute", _after_write),
        ("handle_error", _failed_write),
    ):
        if not event.contains(engine, name, hook):
            event.listen(engine, name, hook)
