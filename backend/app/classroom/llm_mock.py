"""按脚本返回内容的模拟聊天模型（任务 1.6）。

第 1 天用它离线跑通课堂，测试可以精确指定某一次调用超时或返回错误格式。
模拟模型只返回原始文本，题目 JSON 的校验由调用方完成，便于测试错误输出。
课堂状态不保存模型实例，脚本游标只用于测试。
"""

from collections.abc import Iterator
from typing import Any, Literal

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from pydantic import Field, PrivateAttr

# 故障类型。故障占用一次调用次数，但不消耗正常脚本，
# 因此首次调用失败后，重试仍能取到原计划的响应。
FAULT_TIMEOUT: Literal["timeout"] = "timeout"
FAULT_BAD_FORMAT: Literal["bad_format"] = "bad_format"
Fault = Literal["timeout", "bad_format"]

# 格式错误时返回的损坏 JSON，由调用方的 Pydantic 校验抛出异常
BAD_FORMAT_TEXT = "[{"


class MockScriptExhaustedError(RuntimeError):
    """正常响应已经用完，说明节点调用次数超出了脚本预期。"""


class MockChatModel(BaseChatModel):
    """按预设脚本依次返回文本的模拟模型。

    每个角色使用一个独立实例：创建时传入该角色的脚本列表，
    每次完整调用（ainvoke 一次，或 astream 完整消费一次）消费一条脚本。
    faults 的键是调用序号（从 1 开始），值为 timeout 或 bad_format。

    用法：
        lecturer = MockChatModel(role="lecturer", responses=[lecture_1, lecture_2])
        async for chunk in lecturer.astream(messages):
            ...
    """

    role: str = "mock"
    responses: list[str] = Field(default_factory=list)
    faults: dict[int, Fault] = Field(default_factory=dict)
    # 流式输出的分段长度，保证一次调用被拆成多个片段
    chunk_size: int = Field(default=8, gt=0)
    # 已发生的调用次数，包含故障调用
    call_count: int = 0

    # 已消费的正常脚本条数，故障调用不推进这个游标
    _response_index: int = PrivateAttr(default=0)

    @property
    def _llm_type(self) -> str:
        """模型标识，固定值。"""
        return "mock-chat-model"

    def reuse_saved(self, text: str) -> None:
        """新进程复用了已保存的脚本响应时，跳过对应脚本，不计模型调用。"""
        if (
            self._response_index < len(self.responses)
            and self.responses[self._response_index] == text
        ):
            self._response_index += 1

    def _next_text(self) -> str:
        """取本次调用的文本，正常调用和流式调用共用。"""
        self.call_count += 1
        fault = self.faults.get(self.call_count)
        if fault == FAULT_TIMEOUT:
            raise TimeoutError(
                f"模拟模型 {self.role} 的第 {self.call_count} 次调用超时"
            )
        if fault == FAULT_BAD_FORMAT:
            return BAD_FORMAT_TEXT
        if self._response_index >= len(self.responses):
            raise MockScriptExhaustedError(
                f"模拟模型 {self.role} 的脚本已用完："
                f"第 {self.call_count} 次调用没有可用的响应"
            )
        text = self.responses[self._response_index]
        self._response_index += 1
        return text

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        """一次性返回本次脚本的全部文本。"""
        message = AIMessage(content=self._next_text())
        return ChatResult(generations=[ChatGeneration(message=message)])

    def _stream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> Iterator[ChatGenerationChunk]:
        """把本次脚本按固定长度分段返回，计数在开始迭代时发生一次。"""
        text = self._next_text()
        for start in range(0, len(text), self.chunk_size):
            piece = text[start : start + self.chunk_size]
            is_last = start + self.chunk_size >= len(text)
            chunk = ChatGenerationChunk(
                # 标记最后一个片段，避免 astream 在末尾再补一个空片段
                message=AIMessageChunk(
                    content=piece,
                    chunk_position="last" if is_last else None,
                )
            )
            if run_manager:
                run_manager.on_llm_new_token(piece, chunk=chunk)
            yield chunk
