"""显式联网验证。每次执行会调用真实聊天服务。"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from langchain_core.messages import HumanMessage
from pydantic import BaseModel
from app.core.logging import configure_logging, log_context
from app.llm.client import ModelClient, new_llm


class Summary(BaseModel):
    summary: str
    confusion: list[str]


async def main():
    model = new_llm()
    teacher = ModelClient(model, "lecturer", 600)
    summarizer = ModelClient(model, "summary", 200, schema=Summary)
    parts = [
        chunk.content
        async for chunk in teacher.astream(
            [
                HumanMessage(
                    content='用两句话说明 Python 中 items = ["苹果","梨"] 时 items[1] 为什么是梨。'
                )
            ]
        )
    ]
    if len(parts) < 2:
        raise RuntimeError("未收到多段正文")
    text = "".join(parts)
    print(len(parts), text)
    reply = await summarizer.ainvoke(
        [
            HumanMessage(
                content="把以下讲解压缩为一句中文。返回 json，summary 为摘要字符串，confusion 为困惑知识点字符串数组，没有就用空数组。讲解："
                + text
            )
        ]
    )
    print(Summary.model_validate_json(reply.content).model_dump_json())


if __name__ == "__main__":
    print("日志", configure_logging())
    with log_context(scope="evaluation"):
        asyncio.run(main())
