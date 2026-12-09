"""云端接口冒烟测试（执行手册任务 1.3）。

运行方式：在仓库根目录执行
    .venv/Scripts/python.exe scripts/smoke_api.py

检查四项：
1. DeepSeek 流式回复，并且关闭思考模式后返回内容里没有思考内容
2. DeepSeek 的 JSON 输出
3. DeepSeek 的工具调用（首版不使用，只做记录）
4. 百炼向量生成，以及一次最简单的向量检索

脚本不会打印任何密钥。
"""

import json
import sys
import time
from pathlib import Path

import chromadb
import dashscope
from langchain_core.messages import HumanMessage
from langchain_core.tools import tool
from langchain_deepseek import ChatDeepSeek

# 让脚本能导入 backend/app 里的配置
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.config import settings  # noqa: E402

THINKING_BLOCK_TYPES = {"reasoning", "thinking"}
THINKING_KEYS = {"reasoning_content", "thinking", "reasoning"}


def new_llm(**kwargs) -> ChatDeepSeek:
    """创建关闭思考模式的聊天模型。"""
    return ChatDeepSeek(
        model=settings.chat_model,
        api_key=settings.deepseek_api_key,
        request_timeout=30,
        max_retries=1,
        extra_body={"thinking": {"type": "disabled"}},
        **kwargs,
    )


def text_of(message) -> str:
    """把模型返回的内容统一转成字符串。"""
    content = message.content
    if isinstance(content, str):
        return content
    parts = []
    for block in content:
        if isinstance(block, str):
            parts.append(block)
        elif isinstance(block, dict) and block.get("type") == "text":
            parts.append(block.get("text", ""))
        elif hasattr(block, "type") and getattr(block, "text", None) is not None:
            parts.append(block.text)
    return "".join(parts)


def thinking_text(message) -> str:
    """找出返回内容里的思考部分。没有则返回空字符串。"""
    found = []
    content = message.content
    if isinstance(content, list):
        for block in content:
            block_type = block.get("type") if isinstance(block, dict) else getattr(block, "type", None)
            if block_type in THINKING_BLOCK_TYPES:
                found.append(str(block))
    for key in THINKING_KEYS:
        value = (message.additional_kwargs or {}).get(key)
        if value:
            found.append(str(value))
    return "".join(found)


def check_stream() -> str:
    """第 1 项：流式回复，且不含思考内容。"""
    llm = new_llm()
    chunks = 0
    texts = []
    thinking = []
    for chunk in llm.stream([HumanMessage(content="用一句话说明什么是列表。")]):
        chunks += 1
        texts.append(text_of(chunk))
        thinking.append(thinking_text(chunk))
    if chunks < 2:
        raise AssertionError("没有收到流式的分段输出")
    answer = "".join(texts).strip()
    if not answer:
        raise AssertionError("流式输出为空")
    if "".join(thinking).strip():
        raise AssertionError("关闭思考模式后仍然收到了思考内容")
    return f"收到 {chunks} 段，正文约 {len(answer)} 字，不含思考内容"


def check_json() -> str:
    """第 2 项：JSON 输出。"""
    llm = new_llm().bind(response_format={"type": "json_object"})
    prompt = (
        "请用 json 格式回答，只输出一个 JSON 对象，包含 title 和 points 两个字段，"
        "title 是字符串，points 是包含两个字符串的数组。主题：列表的索引。"
    )
    message = llm.invoke([HumanMessage(content=prompt)])
    data = json.loads(text_of(message))
    if "title" not in data or "points" not in data:
        raise AssertionError("返回的 JSON 缺少约定的字段")
    return f"可解析，字段为 {sorted(data)}"


@tool
def add(a: int, b: int) -> int:
    """计算两个整数的和。"""
    return a + b


def check_tool_call() -> str:
    """第 3 项：工具调用。首版不使用，只记录结果。"""
    llm = new_llm().bind_tools([add])
    message = llm.invoke([HumanMessage(content="请用工具计算 17 加 25。")])
    calls = getattr(message, "tool_calls", None) or []
    if not calls:
        raise AssertionError("模型没有发起工具调用")
    names = [call.get("name") for call in calls]
    return f"发起了工具调用：{names}，参数为 {calls[0].get('args')}"


def embed(texts: list[str]) -> list[list[float]]:
    """调用百炼接口，把文字转换成向量。"""
    response = dashscope.TextEmbedding.call(
        model=settings.embedding_model,
        input=texts,
        dimension=1024,
        workspace=settings.dashscope_workspace_id or None,
        api_key=settings.dashscope_api_key,
    )
    if response.status_code != 200:
        raise AssertionError(f"向量接口返回错误，状态码 {response.status_code}，编号 {getattr(response, 'code', '')}")
    return [item["embedding"] for item in response["output"]["embeddings"]]


def check_embedding() -> str:
    """第 4 项：向量维度，以及一次最简单的检索。"""
    documents = ["列表用方括号表示，索引用来按位置取值。", "字典按键取值，键和值成对出现。", "今天的午饭是面条。"]
    vectors = embed(documents)
    if len(vectors) != 3 or len(vectors[0]) != 1024:
        raise AssertionError(f"向量数量或维度不对：{len(vectors)} 个，维度 {len(vectors[0])}")
    query = embed(["怎样按位置从列表里取出一个元素"])[0]

    client = chromadb.EphemeralClient()
    collection = client.create_collection("smoke", metadata={"hnsw:space": "cosine"})
    collection.add(ids=["d1", "d2", "d3"], embeddings=vectors, documents=documents)
    result = collection.query(query_embeddings=[query], n_results=1)
    best = result["documents"][0][0]
    distance = result["distances"][0][0]
    if best != documents[0]:
        raise AssertionError(f"检索到的不是最相关的一段，而是：{best}")
    return f"向量 1024 维，检索命中最相关的一段，余弦距离 {distance:.3f}"


def main() -> int:
    checks = [
        ("DeepSeek 流式回复（关闭思考模式）", check_stream),
        ("DeepSeek JSON 输出", check_json),
        ("DeepSeek 工具调用（仅记录）", check_tool_call),
        ("百炼向量生成与检索", check_embedding),
    ]
    print(f"聊天模型：{settings.chat_model}，向量模型：{settings.embedding_model}")
    passed = 0
    for name, func in checks:
        start = time.perf_counter()
        try:
            detail = func()
            passed += 1
            print(f"[通过] {name}：{detail}（{time.perf_counter() - start:.1f} 秒）")
        except Exception as exc:  # 把失败原因原样打印出来，方便排查
            print(f"[失败] {name}：{type(exc).__name__}: {exc}（{time.perf_counter() - start:.1f} 秒）")
    print(f"结果：{passed}/{len(checks)} 项通过")
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    sys.exit(main())
