"""课堂 JSONL 日志。只写入白名单字段，不序列化原始请求、异常或消息。"""

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import json
import logging
from pathlib import Path


_context = ContextVar("classroom_log", default={})
_EVENTS = {"model_call", "retrieval", "fallback", "summary_failed"}
_FIELDS = (
    "session_id",
    "operation_id",
    "trace_id",
    "node",
    "duration_ms",
    "scope",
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
