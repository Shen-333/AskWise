"""课堂模型适配器。构造真实模型时才读取配置，重试只在本层进行。"""

import asyncio
import json
import logging
from contextlib import contextmanager
from time import perf_counter

from langchain_core.messages import AIMessage, AIMessageChunk, SystemMessage
from pydantic import BaseModel, ValidationError

from app.core.logging import note_attempt

logger = logging.getLogger(__name__)
TIMEOUT = 30


def new_llm(**kwargs):
    from langchain_deepseek import ChatDeepSeek
    from app.config import settings

    return ChatDeepSeek(
        model=settings.chat_model,
        api_key=settings.deepseek_api_key,
        request_timeout=TIMEOUT,
        max_retries=0,
        stream_usage=True,
        extra_body={"thinking": {"type": "disabled"}},
        **kwargs,
    )


def text_of(message) -> str:
    """只提取正文，忽略推理、工具调用和空块。"""
    if isinstance(message.content, str):
        return message.content
    parts = []
    for block in message.content:
        if isinstance(block, str):
            parts.append(block)
        elif isinstance(block, dict) and block.get("type") == "text":
            parts.append(block.get("text") or "")
        elif getattr(block, "type", None) == "text":
            parts.append(block.text)
    return "".join(parts)


class OutputError(ValueError):
    """模型没有返回可用内容。"""


class StreamMismatch(OutputError):
    """重试无法接续已经发送的正文，调用方需丢弃未完成消息。"""


def _retryable(exc):
    status = getattr(exc, "status_code", None)
    if status is not None:
        return status in (408, 409, 429) or status >= 500
    from httpx import TransportError
    from openai import APIConnectionError

    return isinstance(
        exc,
        (
            APIConnectionError,
            TransportError,
            OSError,
            OutputError,
            ValidationError,
            json.JSONDecodeError,
        ),
    )


def _usage(message, record):
    usage = message.usage_metadata or message.response_metadata.get("token_usage") or {}
    # 流式用量通常是最后一块的累计值，不能把每块的累计数字相加。
    if usage:
        record["tokens_in"] = usage.get("input_tokens", usage.get("prompt_tokens"))
        record["tokens_out"] = usage.get(
            "output_tokens", usage.get("completion_tokens")
        )


_QUIZ_FIELDS = {
    "type", "stem", "options", "id", "text", "answer", "explanation", "kp_id", "source_ref",
}
_RULE_FIELDS = {
    "blank_options": "options", "blank_marker": "stem", "blank_answer": "answer",
    "duplicate_id": "options", "duplicate_text": "options", "unknown_answer": "answer",
    "choice_count": "options", "boolean_options": "options", "question_count": "",
}
_FIELD_ERRORS = {
    "missing", "int_type", "string_type", "string_too_short", "literal_error",
    "list_type", "model_type", "greater_than_equal", "blank_parts",
}


def quiz_issues(exc):
    """只返回固定错误码与白名单路径，不记录模型值、异常消息或任意键名。"""
    issues = []
    for err in exc.errors(include_input=False, include_context=False, include_url=False)[:8]:
        code = err["type"]
        path = "questions"
        for part in err["loc"]:
            if isinstance(part, int):
                path += f"[{part}]"
            elif part in _QUIZ_FIELDS:
                path += "." + part
        if _RULE_FIELDS.get(code):
            path += "." + _RULE_FIELDS[code]
        if code not in _FIELD_ERRORS and code not in _RULE_FIELDS:
            code = "invalid"
        issues.append({"path": path, "code": code})
    return issues


def _quiz_feedback(exc):
    # Never repeat the failed completion, its input values or exception message.
    if isinstance(exc, ValidationError):
        issues = quiz_issues(exc)
        hints = ", ".join(f"{e['path']} ({e['code']})" for e in issues)
        if any(e["code"].startswith("blank_") for e in issues):
            hints += "。填空 stem 仅含 before 和 after 两段文字，不写占位符，options 为空数组，答案为单行短字符串"
    elif isinstance(exc, json.JSONDecodeError):
        hints = "请输出可解析的完整 JSON 对象"
    elif isinstance(exc, OutputError):
        hints = "逐题复核题型与数量、实际讲义、代码和资料编号的对应关系"
    else:
        return ""
    return f"上次试卷未通过校验（数组从 0 编号）：{hints}。请按原要求重新生成完整试卷。"


class ModelClient:
    """注入底层聊天模型。结构化调用可指定 Pydantic 输出类型。"""

    def __init__(
        self,
        model,
        role: str,
        max_tokens: int,
        *,
        schema: type[BaseModel] | None = None,
        on_timeout_retry=None,
    ):
        self.model = model
        self.role = role
        self.max_tokens = max_tokens
        self.schema = schema
        self.on_timeout_retry = on_timeout_retry

    def _retry_notice(self, exc):
        if self.on_timeout_retry is None:
            return
        from httpx import TimeoutException
        from openai import APITimeoutError

        if isinstance(exc, (TimeoutError, TimeoutException, APITimeoutError)) or (
            getattr(exc, "status_code", None) == 408
        ):
            self.on_timeout_retry()

    @contextmanager
    def _attempt(self, attempt, mode):
        note_attempt(self.role, attempt)
        start = perf_counter()
        record = dict(
            event="model_call",
            node=self.role,
            model=getattr(self.model, "model_name", None),
            attempt=attempt,
            mode=mode,
            tokens_in=None,
            tokens_out=None,
            status="cancelled",
        )
        try:
            yield record
            record["status"] = "ok"
        except Exception as exc:
            record.update(status="error", error_code=type(exc).__name__)
            if self.role == "examiner" and isinstance(exc, ValidationError):
                record["validation_issues"] = quiz_issues(exc)
            raise
        finally:
            record["duration_ms"] = round((perf_counter() - start) * 1000, 2)
            logger.info("model_call", extra=record)

    async def astream(self, messages):
        """失败后只能续传与首次已展示前缀一致的正文，禁止混拼两次回答。"""
        sent = ""
        for attempt in (1, 2):
            pending = sent
            try:
                with self._attempt(attempt, "stream") as record:
                    started = perf_counter()
                    deadline = asyncio.get_running_loop().time() + TIMEOUT
                    stream = self.model.astream(messages, max_tokens=self.max_tokens)
                    while True:
                        try:
                            # 计时器只包住模型读取，不能在 yield 期间取消消费方。
                            async with asyncio.timeout_at(deadline):
                                chunk = await anext(stream)
                        except StopAsyncIteration:
                            break
                        _usage(chunk, record)
                        text = text_of(chunk)
                        if pending:
                            n = min(len(text), len(pending))
                            if text[:n] != pending[:n]:
                                raise StreamMismatch("重试内容与已输出文本不一致")
                            pending, text = pending[n:], text[n:]
                        if text:
                            record.setdefault("first_token_ms", round((perf_counter() - started) * 1000, 2))
                            sent += text
                            yield AIMessageChunk(content=text)
                    if pending or not sent.strip():
                        raise OutputError("流式正文为空或未完整重放")
                return
            except Exception as exc:
                if attempt == 2 or not _retryable(exc):
                    raise
                self._retry_notice(exc)

    async def ainvoke(self, messages, *, transform=None):
        """请求 JSON 对象。数组型根模型通过 questions 信封传输，返回时还原数组。"""
        root = self.schema is not None and self.schema.__pydantic_root_model__
        instruction = (
            '只输出 json 对象，格式为 {"questions": [...]}，将题目数组放在 questions 字段。'
            if root
            else "只输出一个有效的 json 对象。"
        )
        prompt = [SystemMessage(content=instruction), *messages]
        for attempt in (1, 2):
            try:
                with self._attempt(attempt, "json") as record:
                    async with asyncio.timeout(TIMEOUT):
                        reply = await self.model.ainvoke(
                            prompt,
                            max_tokens=self.max_tokens,
                            response_format={"type": "json_object"},
                        )
                    _usage(reply, record)
                    value = json.loads(text_of(reply))
                    if root and isinstance(value, dict):
                        value = value.get("questions")
                    if not root and not isinstance(value, dict):
                        raise OutputError("需要 JSON 对象")
                    if self.schema:
                        validated = self.schema.model_validate(value)
                        # 范围和来源错误也在同一次尝试内记录，避免节点再叠加重试。
                        content = (
                            validated.model_dump_json()
                            if transform is None
                            else json.dumps(
                                transform(validated),
                                ensure_ascii=False,
                                allow_nan=False,
                            )
                        )
                    else:
                        content = json.dumps(value, ensure_ascii=False, allow_nan=False)
                    return AIMessage(
                        content=content, usage_metadata=reply.usage_metadata
                    )
            except Exception as exc:
                if attempt == 2 or not _retryable(exc):
                    raise
                self._retry_notice(exc)
                if self.role == "examiner" and root and (hint := _quiz_feedback(exc)):
                    prompt = [SystemMessage(content=instruction + hint), *messages]
