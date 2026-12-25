from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from app import tts


def test_only_lecture_prose():
    content = """**索引**从零开始 [1][2]。

```python
print("SECRET")
```

    print('PRIVATE')

`items[1]` 取第二项[3]。

思考题：请写代码。"""
    assert tts.narration(content) == "索引从零开始。\nitems[1] 取第二项。"
    assert not tts.narration("~~~python\nprint(1)\n~~~")


@pytest.mark.parametrize("url", [
    "http://localhost/audio", "https://x.oss-cn-beijing.aliyuncs.com.evil.org",
    "https://demo@x.oss-cn-beijing.aliyuncs.com/test", "file:///tmp/a.mp3",
    "https://x.oss-cn-beijing.aliyuncs.com:1234/test",
])
def test_reject_unknown_download(url):
    with pytest.raises(ValueError):
        tts.download_url(url)


def config(tmp_path):
    return SimpleNamespace(tts_model="model", tts_voice="", data_path=tmp_path,
                           dashscope_workspace_id="workspace", dashscope_api_key="local-test")


def test_cache_is_per_message_text_model_and_voice(tmp_path):
    settings = config(tmp_path)
    mid = uuid4()
    path = tts.cache_path(mid, "正文", settings)
    assert path != tts.cache_path(uuid4(), "正文", settings)
    assert path != tts.cache_path(mid, "另一段", settings)
    settings.tts_voice = "another"
    assert path != tts.cache_path(mid, "正文", settings)
    settings.tts_voice = ""
    settings.tts_model = "another"
    assert path != tts.cache_path(mid, "正文", settings)


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [True, False])
async def test_speech_download(monkeypatch, tmp_path, bad):
    def handler(request):
        assert request.url.scheme == "https"
        if request.method == "POST":
            assert request.headers["authorization"] == "Bearer local-test"
            assert b'longanfengyue' in request.content
            return httpx.Response(200, json={
                "output": {"audio": {"url": "http://x.oss-cn-beijing.aliyuncs.com/t.mp3?s=demo"}},
                "usage": {"characters": 4},
            })
        assert "authorization" not in request.headers
        return httpx.Response(200, content=b"<html>" if bad else b"ID3" + bytes(200))

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client)
    metrics = {}
    if bad:
        with pytest.raises(ValueError):
            await tts.synthesize("正文", config(tmp_path), metrics)
    else:
        assert await tts.synthesize("正文", config(tmp_path), metrics) == b"ID3" + bytes(200)
    assert metrics == {"characters": 4}
