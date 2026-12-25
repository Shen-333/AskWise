"""讲段语音只允许课堂所有者按消息 ID 请求，不接受客户端提交文本。"""

import asyncio
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse

from app import tts
from app.api.auth import Database, require_owned_session
from app.core.errors import ApiError
from app.db.models import ClassroomMessage, ClassroomSession

router = APIRouter(prefix="/api/sessions")
OwnedSession = Annotated[ClassroomSession, Depends(require_owned_session)]
PATH = "/{id}/lectures/{message_id}/audio"


def lecture(db, sid, mid):
    from app.config import settings

    row = db.get(ClassroomMessage, mid)
    if (not row or row.session_id != sid or row.role != "lecturer"
            or not row.message_key.startswith("lecture:")):
        raise ApiError("forbidden")
    text = tts.narration(row.content)
    path = tts.cache_path(mid, text, settings)
    status = row.audio_status
    db.close()
    return text, path, status, settings


@router.post(PATH)
async def prepare(request: Request, message_id: UUID, room: OwnedSession, db: Database):
    sid = room.id
    text, path, status, settings = lecture(db, sid, message_id)
    if status == "ready" and path.is_file():
        return {"audio_status": "ready"}
    # 单 worker 下共用同一合成任务。刷新或某个等待者断开不取消其他请求。
    state = request.app.state
    tasks = state.audio_tasks
    task = tasks.get(message_id)
    if task is None:
        task = asyncio.create_task(tts.generate(state.engine, sid, message_id, text, path, settings))
        tasks[message_id] = task
        task.add_done_callback(lambda _: tasks.pop(message_id, None))
    if not await asyncio.shield(task):
        raise ApiError("audio_failed")
    return {"audio_status": "ready"}


@router.get(PATH)
def read_audio(message_id: UUID, room: OwnedSession, db: Database):
    _, path, status, _ = lecture(db, room.id, message_id)
    if status != "ready" or not path.is_file():
        raise ApiError("audio_missing")
    return FileResponse(path, media_type="audio/mpeg")
