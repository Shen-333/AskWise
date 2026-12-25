"""单 worker 的课堂事件。所有订阅与快照修改都在服务事件循环内完成。"""

import asyncio
import json
from collections import OrderedDict
from collections.abc import AsyncIterator
from uuid import UUID

from app.classroom.quiz_validation import public_questions


def frame(event: str, **data) -> bytes:
    body = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event}\ndata: {body}\n\n".encode()


class Channel:
    """一次操作一个通道。迟到的回调不能写入后续操作。"""

    def __init__(self, oid: UUID, action: str):
        self.loop = asyncio.get_running_loop()
        self.started = frame("op_started", id=str(oid), action=action)
        self.queues: set[asyncio.Queue] = set()
        self.message = None
        self.closed = False

    def send(self, item: bytes | None):
        for queue in tuple(self.queues):
            if queue.full():
                # 丢弃有缺口的流，客户端重读详情后再订阅。
                self.queues.remove(queue)
                while not queue.empty():
                    queue.get_nowait()
                queue.put_nowait(None)
            else:
                queue.put_nowait(item)

    def dispatch(self, callback, *args):
        try:
            current = asyncio.get_running_loop()
        except RuntimeError:
            current = None
        if current is self.loop:
            callback(*args)
        elif not self.loop.is_closed():
            self.loop.call_soon_threadsafe(callback, *args)

    def on_event(self, event):
        self.dispatch(self._message, event["event"], event["data"])

    def _message(self, kind, data):
        if self.closed:
            return
        if kind == "notice":
            code = "timeout_retry" if data.get("code") == "timeout_retry" else "teaching_fallback"
            self.send(frame("notice", code=code, text=data["text"]))
            return
        mid = data.get("message_id")
        if kind == "msg_start":
            self.message = dict(message_id=mid, role=data["role"], text="")
            self.send(frame(kind, message_id=mid, role=data["role"]))
        elif self.message and mid == self.message["message_id"]:
            if kind == "msg_delta":
                self.message["text"] += data["text"]
                self.send(frame(kind, message_id=mid, text=data["text"]))
            elif kind == "snapshot":
                self.message["text"] = data["text"]
                self.send(frame(kind, **self.message))
            elif kind == "msg_end":
                refs = [
                    {key: ref[key] for key in ("number", "chunk_id", "heading_path")}
                    for ref in data["citations"]
                ]
                self.send(
                    frame(
                        kind,
                        message_id=mid,
                        role=self.message["role"],
                        kp_id=data["kp_id"],
                        origin=data["origin"],
                        citations=refs,
                    )
                )
                self.message = None

    def on_update(self, node, update):
        if node == "save_quiz":
            self.dispatch(self._quiz, update)

    def _quiz(self, update):
        if self.closed:
            return
        origin = update["quiz_origin"]
        if origin == "preset":
            self.send(frame("notice", code="preset_quiz", text="本次使用预置测验。"))
        self.send(
            frame(
                "quiz_ready",
                id=update["quiz_id"],
                origin=origin,
                questions=public_questions(update["quiz_draft"]),
            )
        )


class EventBus:
    def __init__(self, capacity=128, heartbeat=15):
        self.capacity = capacity
        self.heartbeat = heartbeat
        self.active: dict[UUID, Channel] = {}
        self.recent: OrderedDict[UUID, bytes] = OrderedDict()

    def start(self, sid, oid, action):
        self.recent.pop(sid, None)
        channel = Channel(oid, action)
        self.active[sid] = channel
        return channel

    def finish(self, sid, stage, status):
        channel = self.active.pop(sid)
        channel.closed = True
        if status == "failed":
            channel.send(
                frame(
                    "notice",
                    code="operation_failed",
                    text="本次操作未完成，请刷新课堂后重试。",
                )
            )
        end = frame("stage", stage=stage, status=status)
        channel.send(end)
        self.recent[sid] = end
        if len(self.recent) > 512:
            self.recent.popitem(last=False)

    def abort(self, sid):
        channel = self.active.pop(sid)
        channel.closed = True
        channel.send(None)

    async def stream(self, sid: UUID) -> AsyncIterator[bytes]:
        channel = self.active.get(sid)
        if channel is None:
            if sid in self.recent:
                yield self.recent[sid]
            return
        # 无 await 的同步区内完成登记和快照序列化，后续只消费新帧。
        queue = asyncio.Queue(maxsize=self.capacity)
        channel.queues.add(queue)
        try:
            snapshot = frame("snapshot", **channel.message) if channel.message else None
            yield channel.started
            if snapshot:
                yield snapshot
            while True:
                try:
                    async with asyncio.timeout(self.heartbeat):
                        item = await queue.get()
                except TimeoutError:
                    yield frame("ping")
                    continue
                if item is None:
                    return
                yield item
                if item.startswith(b"event: stage\n"):
                    return
        finally:
            channel.queues.discard(queue)
