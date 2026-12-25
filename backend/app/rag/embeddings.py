"""课程入库和检索共用的百炼向量接口。"""

import logging
from itertools import batched
from math import isfinite
from time import perf_counter

logger = logging.getLogger(__name__)


def embed(texts, *, request_timeout=None):
    import dashscope

    from app.config import settings

    start = perf_counter()
    metrics = dict(
        event="model_call",
        mode="embedding",
        model=settings.embedding_model,
        attempt=1,
        batch_size=len(texts),
        tokens_in=None,
        tokens_out=None,
        status="error",
    )
    try:
        response = dashscope.TextEmbedding.call(
            model=settings.embedding_model,
            input=texts,
            dimension=1024,
            workspace=settings.dashscope_workspace_id or None,
            api_key=settings.dashscope_api_key,
            **({"request_timeout": request_timeout} if request_timeout is not None else {}),
        )
        if response.status_code != 200:
            raise RuntimeError(
                f"百炼向量服务失败 HTTP {response.status_code}，{response.code}"
            )
        usage = getattr(response, "usage", None) or {}
        metrics["tokens_in"] = usage.get("input_tokens", usage.get("total_tokens"))
        result = ordered_vectors(response.output["embeddings"], len(texts))
        metrics["status"] = "ok"
        return result
    except Exception as exc:
        metrics["error_code"] = type(exc).__name__
        raise
    finally:
        metrics["duration_ms"] = round((perf_counter() - start) * 1000, 2)
        logger.info("model_call", extra=metrics)


def ordered_vectors(rows, count):
    """兼容百炼两种序号字段，拒绝缺失、冲突和重复的序号。"""
    vectors = {}
    for row in rows:
        index = row.get("text_index", row.get("index"))
        if (
            type(index) is not int
            or row.get("index", index) != index
            or not 0 <= index < count
            or index in vectors
        ):
            raise ValueError("向量返回的文本序号异常")
        vectors[index] = row["embedding"]
    if len(vectors) != count:
        raise ValueError("向量返回的文本序号不完整")
    return [vectors[i] for i in range(count)]


def embed_batches(texts, embed):
    vectors = []
    for batch in batched(texts, 20):
        result = embed(list(batch))
        if len(result) != len(batch) or any(
            len(v) != 1024 or not all(map(isfinite, v)) or not any(v) for v in result
        ):
            raise ValueError("向量数量、维度或数值异常")
        vectors.extend(result)
    return vectors
