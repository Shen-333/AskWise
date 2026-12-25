"""接续课堂上下文答疑。回答完成后独立尝试更新摘要。"""

import logging
from uuid import uuid4

from langchain_core.messages import AIMessage
from langgraph.config import get_stream_writer

from app.classroom.citations import parse_citations
from app.classroom.prompts.assistant import Summary, answer_prompt, summary_prompt

logger = logging.getLogger(__name__)


async def _update_memory(summarizer, state, text, points):
    try:
        reply = await summarizer.ainvoke(summary_prompt(state, text, points))
        memory = Summary.model_validate_json(reply.content)
        if not set(memory.confusion).issubset(points):
            raise ValueError("摘要包含未讲知识点")
        return memory.model_dump()
    except Exception as exc:
        # 只返回节点增量，省略两个字段即沿用检查点中的旧值。
        logger.warning(
            "summary_failed %s",
            type(exc).__name__,
            extra={
                "event": "summary_failed",
                "fallback_to": "previous_summary",
                "node": "answer",
                "session_id": state["session_id"],
                "error_code": type(exc).__name__,
            },
        )
        return {}


async def generate_answer(assistant, summarizer, resources, state):
    data = resources.material
    if (str(data.course_id), str(data.version_id)) != (
        state["course_id"],
        state["version_id"],
    ):
        raise ValueError("课堂绑定的课程或版本与加载的教材不一致")
    taught = state["taught_kps"]
    kp = taught[-1]
    points = {p.id: p.name for p in data.course.knowledge_points if p.id in taught}
    title = points[kp]
    mid = str(uuid4())
    write = get_stream_writer()

    def emit(event, **fields):
        write({"event": event, "data": {"message_id": mid, **fields}})

    emit("msg_start", role="assistant")
    pieces = []
    refs = []
    reason = None
    origin = "model"
    try:
        question = state["action"]["text"]
        # 明确回指早先讲段时，当前标题可能将检索偏向错误章节。
        earlier = any(word in question for word in ("最开始", "第一讲", "最初"))
        hits = await resources.retrieve(
            query=question if earlier else question + "\n" + title,
            course_id=state["course_id"],
            version_id=state["version_id"],
            kp_ids=taught,
            top_k=4,
        )
        # 标题可能让无关问题勉强过线。仅在所有候选都偏弱时用原问题复核。
        if not earlier and hits and min(h.distance for h in hits) > 0.45:
            hits = await resources.retrieve(
                query=state["action"]["text"],
                course_id=state["course_id"],
                version_id=state["version_id"],
                kp_ids=taught,
                top_k=4,
            )
    except Exception as exc:
        hits = []
        reason = f"retrieval:{type(exc).__name__}"
    if not hits:
        reason = reason or "no_hits"
    else:
        prompt = answer_prompt(state, hits)
        try:
            async for chunk in assistant.astream(prompt):
                if chunk.content:
                    pieces.append(chunk.content)
                    emit("msg_delta", text=chunk.content)
        except Exception as exc:
            reason = f"model:{type(exc).__name__}"
        if not reason:
            text, refs = parse_citations("".join(pieces), hits)
            if text.strip().startswith("依据不足"):
                reason = "no_evidence"
            elif not refs:
                reason = "missing_citation"

    if reason:
        insufficient = reason in {"no_hits", "no_evidence", "missing_citation"}
        logger.warning(
            "answer_fallback %s",
            reason,
            extra={
                "event": "fallback",
                "fallback_to": "insufficient" if insufficient else "error_notice",
                "node": "answer",
                "session_id": state["session_id"],
                "error_code": reason,
            },
        )
        if insufficient:
            origin = "insufficient"
            _, refs = resources.preset(kp)
            text = f"依据不足，当前课程资料无法回答这个问题。可以回看《{title}》[1]。"
        else:
            origin = "error"
            refs = []
            text = "助教暂时无法回答，请稍后再试。"
        emit("notice", code=reason, text=text)
    if text != "".join(pieces):
        emit("snapshot", text=text)
    metadata = dict(origin=origin, kp_id=kp, citations=refs)
    emit("msg_end", role="assistant", **metadata)
    message = AIMessage(
        content=text, name="assistant", id=mid, additional_kwargs=metadata
    )
    memory = {} if reason else await _update_memory(summarizer, state, text, points)
    return message, memory
