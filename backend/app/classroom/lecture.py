"""真实讲师的检索、流式输出、校验与降级。"""

from collections.abc import Awaitable, Callable
import logging
import traceback
import re
from dataclasses import dataclass
from uuid import uuid5, uuid4

from langgraph.config import get_stream_writer

from app.classroom.citations import parse_citations
from app.classroom.prompts.lecturer import lecture_prompt
from app.rag.ingest import Material
from app.rag.retriever import Hit, aretrieve

logger = logging.getLogger(__name__)


@dataclass
class LectureResources:
    material: Material
    retrieve: Callable[..., Awaitable[list[Hit]]] = aretrieve

    def preset(self, code):
        note = next(n for n in self.material.presets.lectures if n.kp_id == code)
        block, _ = self.material.source(note)
        chunk_id = str(uuid5(self.material.version_id, str(block.seq)))
        text = note.text + " [1]"
        if note.expected_output:
            # 只展示绑定分块中的示例及人工给出的结果，不执行代码。
            example = re.search(r"```python\n.*?```", block.content, re.S)
            if example:
                text = f"{example[0]}\n\n{text}\n\n预期输出：{note.expected_output}"
        return text, [
            dict(number=1, chunk_id=chunk_id, heading_path=block.heading)
        ]


class MissingCitation(ValueError):
    """讲师正文未提供有效的资料编号。"""


def validate_lecture(text, hits):
    text, refs = parse_citations(text, hits)
    if not refs:
        raise MissingCitation("缺少有效引用")
    blocks = re.findall(
        r"^```(?:python|py)?[ \t]*\n(.*?)^```[ \t]*$", text, re.M | re.S | re.I
    )
    if len(blocks) != 1 or not blocks[0].strip():
        raise ValueError("需要一个 Python 示例")
    # 只检查语法，不执行模型生成的代码。
    compile(blocks[0], "<lecture>", "exec")
    return text, refs


async def generate_lecture(lecturer, resources, state, kp_id):
    data = resources.material
    if (
        str(data.course_id) != state["course_id"]
        or str(data.version_id) != state["version_id"]
    ):
        raise ValueError("课堂绑定的课程或版本与加载的教材不一致")
    point = data.course.knowledge_points[state["next_segment"] - 1]
    if point.id != kp_id:
        raise ValueError("讲段顺序与课程不一致")
    write = get_stream_writer()
    message_id = str(uuid4())

    def emit(event, **fields):
        write({"event": event, "data": {"message_id": message_id, **fields}})

    emit("msg_start", role="lecturer")
    pieces = []
    origin = "model"
    reason = None
    location = None
    try:
        hits = await resources.retrieve(
            query=point.name,
            course_id=state["course_id"],
            version_id=state["version_id"],
            kp_ids=[kp_id],
            top_k=3,
        )
    except Exception as exc:
        hits = []
        reason = f"retrieval:{type(exc).__name__}"
        frame = traceback.extract_tb(exc.__traceback__)[-1]
        location = f"{frame.name}:{frame.lineno}"
    if not hits:
        reason = reason or "no_hits"
    else:
        # 采用教材顺序最靠前的命中示例，引用序号仍按检索排序。
        numbers = {hit.chunk_id: i for i, hit in enumerate(hits, 1)}
        example_ref = next(
            (
                numbers[key]
                for block in data.chunks
                if block.heading == point.name
                and "```python" in block.content
                and (key := str(uuid5(data.version_id, str(block.seq)))) in numbers
            ),
            None,
        )
        prompt = lecture_prompt(point, hits, example_ref)
        try:
            async for chunk in lecturer.astream(prompt):
                if chunk.content:
                    pieces.append(chunk.content)
                    emit("msg_delta", text=chunk.content)
        except Exception as exc:
            reason = f"model:{type(exc).__name__}"
            frame = traceback.extract_tb(exc.__traceback__)[-1]
            location = f"{frame.name}:{frame.lineno}"
        if not reason:
            try:
                text, refs = validate_lecture("".join(pieces), hits)
            except MissingCitation:
                reason = "missing_citation"
            except (ValueError, SyntaxError) as exc:
                reason = f"invalid_output:{type(exc).__name__}"
                frame = traceback.extract_tb(exc.__traceback__)[-1]
                location = f"{frame.name}:{frame.lineno}"
    if reason:
        origin = "preset"
        text, refs = resources.preset(kp_id)
        logger.warning(
            "lecture_fallback %s %s",
            reason,
            location,
            extra={
                "event": "fallback",
                "fallback_to": "preset_lecture",
                "error_code": reason,
                "error_location": location,
                "session_id": state["session_id"],
                "node": "lecture",
            },
        )
        emit("notice", code=reason, text="以下内容来自预置讲义")
    # 替换中途失败的半条消息或清理越界标记，避免界面与检查点正文不同。
    if text != "".join(pieces):
        emit("snapshot", text=text)
    metadata = dict(origin=origin, kp_id=kp_id, citations=refs)
    emit("msg_end", role="lecturer", **metadata)
    return text, metadata, message_id
