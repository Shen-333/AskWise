"""按需合成讲师正文。供应商链接和鉴权信息不进入课堂响应。"""

import asyncio
import hashlib
from pathlib import Path
import re
from time import perf_counter
from uuid import UUID

import httpx
from markdown_it import MarkdownIt
from sqlalchemy import update

from app.classroom.practice import split_lecture
from app.core.logging import emit
from app.db.models import ClassroomMessage

DEFAULT_VOICE = "longanfengyue"
MAX_BYTES = 16 * 1024 * 1024


def narration(content: str) -> str:
    body, _ = split_lecture(content)
    paragraphs = []
    for token in MarkdownIt().parse(body):
        if token.type != "inline":
            continue  # 围栏、缩进代码块和 HTML 块
        text = "".join(
            " " if child.type in {"softbreak", "hardbreak"} else child.content
            for child in token.children or []
            if child.type in {"text", "softbreak", "hardbreak", "code_inline"}
        )
        # 只剔除引用编号，保留 items[1] 这类正文里的下标。
        text = re.sub(r"(?<![a-zA-Z0-9_])(?:\[\d+\])+", "", text).strip()
        text = re.sub(r"\s+([，。！？；])", r"\1", text)
        if text:
            paragraphs.append(text)
    return "\n".join(paragraphs)


def cache_path(mid: UUID, text: str, settings) -> Path:
    key = "\0".join((settings.tts_model, settings.tts_voice or DEFAULT_VOICE, text))
    digest = hashlib.sha256(key.encode()).hexdigest()
    return settings.data_path / "audio" / f"{mid.hex}-{digest}.mp3"


def download_url(raw: str) -> httpx.URL:
    url = httpx.URL(raw)
    if (url.scheme not in {"http", "https"} or url.port is not None or url.userinfo
            or not re.fullmatch(r"[a-z0-9-]+\.oss-cn-beijing\.aliyuncs\.com", url.host)):
        raise ValueError("无效的音频地址")
    return url.copy_with(scheme="https")


async def synthesize(text, settings, metrics):
    workspace = settings.dashscope_workspace_id
    if not text or not re.fullmatch(r"[a-zA-Z0-9-]+", workspace) or not settings.dashscope_api_key:
        raise ValueError("缺少朗读正文或语音配置")
    endpoint = (f"https://{workspace}.cn-beijing.maas.aliyuncs.com"
                "/api/v1/services/audio/tts/SpeechSynthesizer")
    async with httpx.AsyncClient(timeout=30, follow_redirects=False) as client:
        response = await client.post(
            endpoint,
            headers={"Authorization": f"Bearer {settings.dashscope_api_key}"},
            json={"model": settings.tts_model, "input": {
                "text": text, "voice": settings.tts_voice or DEFAULT_VOICE, "format": "mp3",
            }},
        )
        response.raise_for_status()
        result = response.json()
        usage = result.get("usage") or {}
        if type(usage.get("characters")) is int:
            metrics["characters"] = usage["characters"]
        url = download_url(result["output"]["audio"]["url"])
        # 下载请求不能携带百炼的 Bearer 头。
        async with client.stream("GET", url) as audio:
            audio.raise_for_status()
            data = bytearray()
            async for part in audio.aiter_bytes():
                data.extend(part)
                if len(data) > MAX_BYTES:
                    raise ValueError("音频过大")
        if len(data) < 128 or not (data.startswith(b"ID3") or
                                   data[0] == 255 and data[1] & 224 == 224):
            raise ValueError("无效 MP3")
        return data


def set_status(engine, mid, status):
    with engine.begin() as conn:
        conn.execute(update(ClassroomMessage).where(
            ClassroomMessage.id == mid
        ).values(audio_status=status))


def store(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    try:
        tmp.write_bytes(data)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


async def generate(engine, sid, mid, text, path, settings):
    # 进程重启后 pending 可再次请求。原子落盘完成时优先复用本地文件。
    if path.is_file():
        await asyncio.to_thread(set_status, engine, mid, "ready")
        return True
    await asyncio.to_thread(set_status, engine, mid, "pending")
    metrics = dict(session_id=str(sid), message_id=str(mid), model=settings.tts_model,
                   characters=None, input_length=len(text), status="error")
    start = perf_counter()
    try:
        async with asyncio.timeout(45):
            data = await synthesize(text, settings, metrics)
        await asyncio.to_thread(store, path, data)
    except Exception as exc:
        metrics["error_code"] = type(exc).__name__
        await asyncio.to_thread(set_status, engine, mid, "failed")
        return False
    else:
        metrics["status"] = "ok"
        await asyncio.to_thread(set_status, engine, mid, "ready")
        return True
    finally:
        emit("tts", duration_ms=round((perf_counter() - start) * 1000, 2), **metrics)
