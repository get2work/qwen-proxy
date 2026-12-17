"""Lane C: OSS signing against a fixed clock, the upload flow, the file object, TTS (payload, URL, WAV)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import struct
from datetime import datetime, timezone

import pytest

from fakes import FakeBackend, FakeTransport
from qwen_proxy.contracts import DoneEvent, RawResponse, SpeechRequest, UploadSource
from qwen_proxy.errors import AuthError, EmptyReply, InvalidRequest, QwenError, UpstreamRejected
from qwen_proxy.tts import TTS_CONFIG_PATH, speech, tts_config, wav_wrap
from qwen_proxy import upload as upload_mod
from qwen_proxy.upload import file_object, oss_put_headers, upload

STS = {
    "file_url": "https://bucket-x.oss-ap-southeast-1.aliyuncs.com/u/1/cat%20pic.png?Expires=1&Signature=z",
    "file_id": "file-42",
    "bucketname": "bucket-x",
    "file_path": "u/1/cat pic.png",
    "access_key_id": "STS.KEYID",
    "access_key_secret": "SECRET",
    "security_token": "SEC-TOKEN",
}
NOW = datetime(2026, 12, 17, 8, 30, 5, tzinfo=timezone.utc)
STS_ROUTE = ("POST", "/api/v2/files/getstsToken")


# -- OSS V4 signature -------------------------------------------------------


def test_oss_headers_shape():
    headers = oss_put_headers(sts=STS, content_type="image/png", now=NOW)
    assert headers["x-oss-date"] == "20261217T083005Z"
    assert headers["x-oss-content-sha256"] == "UNSIGNED-PAYLOAD"
    assert headers["x-oss-security-token"] == "SEC-TOKEN"
    assert headers["content-type"] == "image/png"
    assert headers["x-oss-user-agent"].startswith("aliyun-sdk-js/")
    assert headers["authorization"].startswith(
        "OSS4-HMAC-SHA256 Credential=STS.KEYID/20261217/ap-southeast-1/oss/aliyun_v4_request,Signature="
    )


def test_oss_signature_follows_v4_from_the_public_docs():
    """Recomputed step by step from Aliyun's published OSS V4 algorithm."""
    headers = oss_put_headers(sts=STS, content_type="image/png", now=NOW)
    canonical = (
        "PUT\n/bucket-x/u/1/cat%20pic.png\n\n"
        "content-type:image/png\n"
        "x-oss-content-sha256:UNSIGNED-PAYLOAD\n"
        "x-oss-date:20261217T083005Z\n"
        "x-oss-security-token:SEC-TOKEN\n"
        f"x-oss-user-agent:{headers['x-oss-user-agent']}\n"
        "\n\nUNSIGNED-PAYLOAD"
    )
    scope = "20261217/ap-southeast-1/oss/aliyun_v4_request"
    to_sign = f"OSS4-HMAC-SHA256\n20261217T083005Z\n{scope}\n{hashlib.sha256(canonical.encode()).hexdigest()}"
    key = b"aliyun_v4SECRET"
    for part in ("20261217", "ap-southeast-1", "oss", "aliyun_v4_request"):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    expected = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
    assert headers["authorization"].endswith("Signature=" + expected)


def test_oss_signature_depends_on_time_and_secret():
    a = oss_put_headers(sts=STS, content_type="image/png", now=NOW)["authorization"]
    b = oss_put_headers(sts={**STS, "access_key_secret": "other"}, content_type="image/png", now=NOW)["authorization"]
    c = oss_put_headers(sts=STS, content_type="image/png", now=NOW.replace(second=6))["authorization"]
    assert len({a, b, c}) == 3


# -- file object ------------------------------------------------------------


@pytest.mark.parametrize("content_type, kind, file_class", [
    ("image/png", "image", "vision"),
    ("video/mp4", "video", "video"),
    ("audio/wav", "audio", "audio"),
    ("application/pdf", "file", "document"),
    ("text/plain", "file", "document"),
])
def test_file_object(content_type, kind, file_class):
    obj = file_object(STS, filename="x", size=10, content_type=content_type)
    assert obj["type"] == obj["showType"] == kind and obj["file_class"] == file_class
    assert obj["id"] == obj["file"]["id"] == "file-42" and obj["url"] == STS["file_url"]
    assert obj["file"]["meta"] == {"name": "x", "size": 10, "content_type": content_type}
    assert obj["status"] == "uploaded" and obj["greenNet"] == "success" and obj["file_type"] == content_type
    assert obj["itemId"] != obj["uploadTaskId"]


# -- upload flow ------------------------------------------------------------


async def test_upload_bytes_goes_through_the_transport():
    transport = FakeTransport(json_routes={STS_ROUTE: {"success": True, "data": STS}})
    obj = await upload(transport, UploadSource(data=b"\x89PNG\r\n\x1a\nrest", filename="cat pic.png"), token="tok")
    [sts_call] = transport.called("fetch_json")
    assert sts_call["payload"] == {"filename": "cat pic.png", "filesize": 12, "filetype": "image/png"}
    assert sts_call["token"] == "tok"
    [put] = transport.called("send_raw")
    assert put["method"] == "PUT"
    assert put["url"] == "https://bucket-x.oss-ap-southeast-1.aliyuncs.com/u/1/cat%20pic.png"
    assert put["body"] == b"\x89PNG\r\n\x1a\nrest" and put["headers"]["authorization"].startswith("OSS4-HMAC-SHA256")
    assert obj["file_class"] == "vision" and obj["size"] == 12


async def test_upload_sniffs_type_without_extension(tmp_path):
    path = tmp_path / "blob"
    path.write_bytes(b"%PDF-1.7 ...")
    transport = FakeTransport(json_routes={STS_ROUTE: {"success": True, "data": STS}})
    obj = await upload(transport, UploadSource(path=path), token=None)
    assert transport.called("fetch_json")[0]["payload"]["filetype"] == "application/pdf"
    assert obj["name"] == "blob"


async def test_upload_data_url():
    url = "data:image/png;base64," + base64.b64encode(b"pixels").decode()
    transport = FakeTransport(json_routes={STS_ROUTE: {"success": True, "data": STS}})
    await upload(transport, UploadSource(url=url, filename="p.bin"), token=None)
    assert transport.called("fetch_json")[0]["payload"]["filetype"] == "image/png"
    assert transport.called("send_raw")[0]["body"] == b"pixels"


async def test_upload_http_url_downloads_via_transport(monkeypatch):
    async def resolve(host, port):
        return ["93.184.216.34"]

    monkeypatch.setattr(upload_mod, "_resolve", resolve)

    class Downloading(FakeTransport):
        async def send_raw(self, method, url, *, headers=None, body=None, **kw):
            await super().send_raw(method, url, headers=headers, body=body, **kw)
            if method == "GET":
                return RawResponse(200, {"Content-Type": "image/jpeg; q=1"}, b"\xff\xd8\xffjpeg")
            return RawResponse(200, {}, b"")

    transport = Downloading(json_routes={STS_ROUTE: {"success": True, "data": STS}})
    obj = await upload(transport, UploadSource(url="https://example.com/a/photo"), token=None)
    get, put = transport.called("send_raw")
    assert get["method"] == "GET" and put["body"] == b"\xff\xd8\xffjpeg"
    assert obj["name"] == "photo" and obj["file_type"] == "image/jpeg"


async def test_upload_bad_sources():
    transport = FakeTransport()
    with pytest.raises(InvalidRequest):
        await upload(transport, UploadSource(url="ftp://x/y"), token=None)
    with pytest.raises(InvalidRequest):
        await upload(transport, UploadSource(path=__import__("pathlib").Path("does-not-exist.bin")), token=None)


async def test_upload_sts_refused():
    transport = FakeTransport(json_routes={STS_ROUTE: {"success": False, "status": 401, "raw": ""}})
    with pytest.raises(AuthError):
        await upload(transport, UploadSource(data=b"x", filename="a.txt"), token=None)
    transport = FakeTransport(json_routes={STS_ROUTE: {"success": False, "data": {"code": "Bad"}}})
    with pytest.raises(UpstreamRejected):
        await upload(transport, UploadSource(data=b"x", filename="a.txt"), token=None)


async def test_upload_oss_failure():
    class Failing(FakeTransport):
        async def send_raw(self, method, url, *, headers=None, body=None, **kw):
            return RawResponse(403, {}, b"<Error>SignatureDoesNotMatch</Error>")

    transport = Failing(json_routes={STS_ROUTE: {"success": True, "data": STS}})
    with pytest.raises(QwenError, match="SignatureDoesNotMatch"):
        await upload(transport, UploadSource(data=b"x", filename="a.txt"), token=None)


# -- TTS --------------------------------------------------------------------


def test_wav_header():
    pcm = b"\x01\x00\x02\x00" * 5
    wav = wav_wrap(pcm)
    assert len(wav) == 44 + len(pcm) and wav[44:] == pcm
    riff, size, wave, fmt, fmt_len, audio_format, channels, rate, byte_rate, align, bits, data, data_len = (
        struct.unpack("<4sI4s4sIHHIIHH4sI", wav[:44])
    )
    assert (riff, wave, fmt, data) == (b"RIFF", b"WAVE", b"fmt ", b"data")
    assert size == 36 + len(pcm) and fmt_len == 16 and audio_format == 1 and channels == 1
    assert rate == 24000 and byte_rate == 48000 and align == 2 and bits == 16 and data_len == len(pcm)


async def test_tts_config_url_and_data():
    route = ("GET", TTS_CONFIG_PATH)
    transport = FakeTransport(json_routes={route: {"success": True, "data": {"audio_tts_speakers": ["a"]}}})
    assert await tts_config(transport, "tok") == {"audio_tts_speakers": ["a"]}
    assert TTS_CONFIG_PATH == ("/api/v2/tts/config?omni_speakers=v1&audio_tts_speakers=v1"
                               "&omni_language=v1&audio_tts_language=v1")
    with pytest.raises(UpstreamRejected):
        await tts_config(FakeTransport(), None)


def _tts_stream(*pcm_parts: bytes) -> list[str]:
    frames = [{"choices": [{"index": 0, "delta": {"tts": base64.b64encode(p).decode()}}]} for p in pcm_parts]
    return [f"data: {json.dumps(f)}\n\n" for f in frames] + ["data: [DONE]\n\n"]


async def test_speech_runs_a_turn_then_voices_it():
    transport = FakeTransport(streams={"/api/v2/tts/completions": _tts_stream(b"\x01\x00", b"\x02\x00")})
    backend = FakeBackend(replies=[[DoneEvent("chat-0005", "resp-5")]], fake_transport=transport)
    result = await speech(backend, SpeechRequest(text="Hello there", token="tok", project_id="p1"))
    [turn] = backend.requests
    assert "Hello there" in turn.messages[0]["content"] and turn.reasoning_effort == "none"
    assert turn.token == "tok" and turn.project_id == "p1"
    [call] = transport.called("stream")
    assert call["path"] == "/api/v2/tts/completions?chat_id=chat-0005" and call["token"] == "tok"
    assert call["payload"]["messages"] == [{"id": "resp-5", "role": "assistant", "sub_chat_type": "tts"}]
    assert result.format == "wav" and result.audio[44:] == b"\x01\x00\x02\x00" and result.sample_rate == 24000


async def test_speech_raw_pcm():
    transport = FakeTransport(streams={"/api/v2/tts/completions": _tts_stream(b"\x05\x00")})
    backend = FakeBackend(replies=[[DoneEvent("chat-0001", "r")]], fake_transport=transport)
    result = await speech(backend, SpeechRequest(text="x", wav=False))
    assert result.format == "pcm16" and result.audio == b"\x05\x00"


async def test_speech_without_audio_or_reply_id_fails():
    transport = FakeTransport(streams={"/api/v2/tts/completions": ["data: [DONE]\n\n"]})
    with pytest.raises(EmptyReply):
        await speech(FakeBackend(replies=[[DoneEvent("chat-0001", "r")]], fake_transport=transport), SpeechRequest(text="x"))
    with pytest.raises(EmptyReply):
        await speech(FakeBackend(replies=[[DoneEvent("chat-0001", None)]], fake_transport=transport), SpeechRequest(text="x"))
