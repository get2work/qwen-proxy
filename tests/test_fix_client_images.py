"""Live-test fix A5: ``image_url`` parts in chat messages are uploaded and attached, never read from disk."""

from __future__ import annotations

import base64
import json

import pytest

from fakes import FakeTransport, collect
from qwen_proxy.client import QwenClient
from qwen_proxy.contracts import ChatRequest
from qwen_proxy.errors import InvalidRequest

COMPLETIONS = "/api/v2/chat/completions"
STS = ("POST", "/api/v2/files/getstsToken")
PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                    "1f15c4890000000d49444154789c63f8cfc0f01f0005000201a5f3b7a40000000049454e44ae426082")
REPLY = 'data: {"response_id": "r", "choices": [{"delta": {"content": "Yes", "phase": "answer"}}]}\n\n'


def sts(payload, token):
    name = payload["filename"]
    return {"success": True, "data": {"file_url": f"https://oss.example/b/{name}?sig=1", "file_id": f"id-{name}",
                                      "bucketname": "b", "file_path": name, "access_key_id": "k",
                                      "access_key_secret": "s", "security_token": "t"}}


def transport() -> FakeTransport:
    return FakeTransport(streams={COMPLETIONS: [REPLY]}, json_routes={STS: sts})


def image_message(*urls: str) -> dict:
    parts = [{"type": "text", "text": "Is there an image attached? Answer yes or no."}]
    parts += [{"type": "image_url", "image_url": {"url": url}} for url in urls]
    return {"role": "user", "content": parts}


async def test_data_url_and_http_url_parts_are_uploaded_and_attached():
    data_url = "data:image/png;base64," + base64.b64encode(PNG).decode()
    fake = transport()
    request = ChatRequest(model="qwen4-max", messages=[image_message(data_url, "https://example.com/cat.jpg", data_url)])
    await collect(QwenClient(fake).create_chat(request))
    puts = [c for c in fake.called("send_raw") if c["method"] == "PUT"]
    assert [p["body"] for p in puts][0] == PNG and len(puts) == 2  # the repeated data URL is sent once
    assert [c["url"] for c in fake.called("send_raw") if c["method"] == "GET"] == ["https://example.com/cat.jpg"]
    message = fake.called("stream")[0]["payload"]["messages"][0]
    assert [f["file_type"] for f in message["files"]] == ["image/png", "image/jpeg"]
    assert [f["file_class"] for f in message["files"]] == ["vision", "vision"]
    assert "base64" not in message["content"] and "Is there an image attached?" in message["content"]


@pytest.mark.parametrize("url", ["C:\\Users\\me\\secret.png", "/etc/passwd", "file:///etc/passwd", "~/.ssh/id_rsa"])
async def test_local_paths_are_refused_before_anything_is_read_or_sent(url):
    fake = transport()
    request = ChatRequest(model="qwen4-max", messages=[image_message(url)])
    with pytest.raises(InvalidRequest, match="data: URL or an http"):
        await collect(QwenClient(fake).create_chat(request))
    assert fake.calls == []


async def test_input_image_parts_and_string_urls_count_too():
    fake = transport()
    content = [{"type": "input_text", "text": "look"}, {"type": "input_image", "image_url": "https://example.com/a.png"}]
    await collect(QwenClient(fake).create_chat(ChatRequest(model="m", messages=[{"role": "user", "content": content}])))
    files = fake.called("stream")[0]["payload"]["messages"][0]["files"]
    assert len(files) == 1 and json.dumps(files).count("a.png") >= 1
