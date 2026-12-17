"""Uploads: STS token + OSS PUT, both through the Transport (spec §2.1).

Public API: upload, oss_put_headers, file_object.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import mimetypes
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from .contracts import Transport, UploadedFile, UploadSource
from .errors import AuthError, InvalidRequest, QwenError, UpstreamRejected

STS_PATH = "/api/v2/files/getstsToken"
OSS_REGION = "ap-southeast-1"
OSS_USER_AGENT = "aliyun-sdk-js/6.23.0 Chrome 132.0.0.0 on Windows 10 64-bit"

_MAGIC: tuple[tuple[bytes, str], ...] = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF8", "image/gif"),
    (b"%PDF", "application/pdf"),
    (b"\x1aE\xdf\xa3", "video/webm"),
    (b"ID3", "audio/mpeg"),
)


def _sniff(data: bytes) -> str | None:
    for magic, content_type in _MAGIC:
        if data.startswith(magic):
            return content_type
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "audio/wav"
    if data[4:8] == b"ftyp":
        return "video/mp4"
    return None


def _hmac(key: bytes, text: str) -> bytes:
    return hmac.new(key, text.encode(), hashlib.sha256).digest()


def oss_put_headers(*, sts: dict, content_type: str, now: datetime | None = None) -> dict[str, str]:
    """Headers for the OSS PUT, signed with OSS V4 (``OSS4-HMAC-SHA256``) from the STS credentials."""
    moment = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    stamp = moment.strftime("%Y%m%dT%H%M%SZ")
    day = stamp[:8]
    headers = {
        "content-type": content_type,
        "x-oss-content-sha256": "UNSIGNED-PAYLOAD",
        "x-oss-date": stamp,
        "x-oss-security-token": str(sts.get("security_token") or ""),
        "x-oss-user-agent": OSS_USER_AGENT,
    }
    uri = f"/{sts.get('bucketname', '')}/{quote(str(sts.get('file_path', '')), safe='/')}"
    canonical_headers = "".join(f"{name}:{headers[name].strip()}\n" for name in sorted(headers))
    canonical_request = "\n".join(["PUT", uri, "", canonical_headers, "", "UNSIGNED-PAYLOAD"])
    scope = f"{day}/{OSS_REGION}/oss/aliyun_v4_request"
    string_to_sign = "\n".join([
        "OSS4-HMAC-SHA256", stamp, scope, hashlib.sha256(canonical_request.encode()).hexdigest(),
    ])
    key = _hmac(f"aliyun_v4{sts.get('access_key_secret', '')}".encode(), day)
    for part in (OSS_REGION, "oss", "aliyun_v4_request"):
        key = _hmac(key, part)
    signature = hmac.new(key, string_to_sign.encode(), hashlib.sha256).hexdigest()
    headers["authorization"] = f"OSS4-HMAC-SHA256 Credential={sts.get('access_key_id', '')}/{scope},Signature={signature}"
    return headers


def _kind(content_type: str) -> tuple[str, str]:
    """(type/showType, file_class) for a MIME type."""
    major = content_type.split("/", 1)[0]
    if major == "image":
        return "image", "vision"
    if major in ("video", "audio"):
        return major, major
    return "file", "document"


def file_object(sts: dict, *, filename: str, size: int, content_type: str) -> UploadedFile:
    """Qwen's uploaded-file object for ``messages[0].files``."""
    kind, file_class = _kind(content_type)
    now_ms = int(time.time() * 1000)
    file_id = str(sts.get("file_id") or "")
    return {
        "type": kind,
        "file": {
            "created_at": now_ms,
            "data": {},
            "filename": filename,
            "hash": None,
            "id": file_id,
            "meta": {"name": filename, "size": size, "content_type": content_type},
            "update_at": now_ms,
        },
        "id": file_id,
        "url": sts.get("file_url", ""),
        "name": filename,
        "collection_name": "",
        "progress": 0,
        "status": "uploaded",
        "greenNet": "success",
        "size": size,
        "error": "",
        "itemId": str(uuid.uuid4()),
        "file_type": content_type,
        "showType": kind,
        "file_class": file_class,
        "uploadTaskId": str(uuid.uuid4()),
    }


async def _read(transport: Transport, source: UploadSource) -> tuple[bytes, str, str | None]:
    """(bytes, filename, declared content type) of an upload source."""
    if source.data is not None:
        return source.data, source.filename or "upload", source.content_type
    if source.path is not None:
        path = Path(source.path)
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise InvalidRequest(f"cannot read {path}: {exc.strerror or exc}") from None
        return data, source.filename or path.name, source.content_type
    url = source.url or ""
    if url.startswith("data:"):
        header, _, encoded = url.partition(",")
        declared = header[5:].split(";", 1)[0] or None
        try:
            data = base64.b64decode(encoded) if ";base64" in header else unquote(encoded).encode()
        except ValueError:
            raise InvalidRequest("malformed data: URL") from None
        return data, source.filename or "upload", source.content_type or declared
    if not url.startswith(("http://", "https://")):
        raise InvalidRequest(f"cannot upload from {url!r}: expected an http(s) or data: URL")
    response = await transport.send_raw("GET", url)
    if not response.ok:
        raise UpstreamRejected(f"downloading {url} failed: HTTP {response.status}", status=response.status)
    name = source.filename or Path(urlsplit(url).path).name or "upload"
    declared = next((v for k, v in response.headers.items() if k.lower() == "content-type"), None)
    return response.body, name, source.content_type or (declared.split(";", 1)[0].strip() if declared else None)


async def upload(transport: Transport, source: UploadSource, *, token: str | None) -> UploadedFile:
    """Upload one file: STS token from Qwen, then a signed PUT to OSS, both through ``transport``."""
    data, filename, content_type = await _read(transport, source)
    content_type = (
        content_type
        or mimetypes.guess_type(filename)[0]
        or _sniff(data)
        or "application/octet-stream"
    )
    answer = await transport.fetch_json(
        STS_PATH, {"filename": filename, "filesize": len(data), "filetype": content_type}, token=token,
    )
    sts = answer.get("data") if answer.get("success") is not False else None
    if not isinstance(sts, dict) or not sts.get("file_url"):
        status = answer.get("status")
        detail = answer.get("raw") or answer.get("data") or answer
        if status == 401:
            raise AuthError("upload refused: not authorised", status=401)
        raise UpstreamRejected(f"upload refused by Qwen: {str(detail)[:300]}", status=status)
    put_url = str(sts["file_url"]).split("?", 1)[0]
    response = await transport.send_raw(
        "PUT", put_url, headers=oss_put_headers(sts=sts, content_type=content_type), body=data,
    )
    if not response.ok:
        raise QwenError(
            f"OSS upload failed: HTTP {response.status}: {response.body[:300].decode('utf-8', 'replace')}",
            status=response.status,
        )
    return file_object(sts, filename=filename, size=len(data), content_type=content_type)
