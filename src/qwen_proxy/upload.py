"""Uploads: STS token + OSS PUT, both through the Transport (spec §2.1).

Public API: upload, parse_file, oss_put_headers, file_object (also MAX_DOWNLOAD_BYTES).

An http(s) URL to upload comes from an API client, so it is fetched only from
public addresses (checked after DNS resolution) and up to MAX_DOWNLOAD_BYTES.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import mimetypes
import re
import socket
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit

import aiohttp
from aiohttp.abc import AbstractResolver, ResolveResult

from .attachments import clean_name
from .contracts import JsonDict, Transport, UploadedFile, UploadSource
from .errors import (AuthError, InvalidRequest, QwenError, RateLimited, TransportError, UploadQuotaExhausted,
                     UpstreamRejected, UpstreamTimeout)

logger = logging.getLogger(__name__)

STS_PATH = "/api/v2/files/getstsToken"
PARSE_PATH = "/api/v2/files/parse"
PARSE_STATUS_PATH = "/api/v2/files/parse/status"
PARSE_POLL_SECONDS = 2.0  # the site's own interval; read at use, so tests can shorten it
PARSE_TIMEOUT = 120.0
_PARSING = ("running", "pending", "processing", "waiting", "queued")
LIMIT_MAX_HOURS = 24  # the upload limit is a daily one: a longer wait is bad data
_DAILY = re.compile(r"\bdaily\b|\btoday", re.IGNORECASE)
MAX_DOWNLOAD_BYTES = 64 * 1024 * 1024
_MAX_REDIRECTS = 5
_REDIRECTS = (301, 302, 303, 307, 308)
# Parsers disagree about these (urlsplit vs Chrome on "http://127.0.0.1\@example.com/"), so they are refused.
_AMBIGUOUS = re.compile(r"[\\\s\x00-\x1f\x7f]")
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


def _public_address(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


async def _resolve(host: str, port: int) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


async def _public_addresses(host: str, port: int) -> list[str]:
    """``host``'s addresses; InvalidRequest when any is private, loopback, link-local or reserved."""
    try:
        addresses = await _resolve(host, port)
    except OSError as exc:
        raise InvalidRequest(f"cannot resolve {host}: {exc.strerror or exc}") from None
    if not addresses:
        raise InvalidRequest(f"cannot resolve {host}")
    private = next((a for a in addresses if not _public_address(a)), None)
    if private is not None:
        raise InvalidRequest(
            f"refusing to download from {host}: it resolves to {private}, a private, loopback or link-local address"
        )
    return addresses


async def _check_url(url: str) -> str:
    """The normalised form of ``url`` to fetch; InvalidRequest unless it is a plain http(s) URL of a public host."""
    if _AMBIGUOUS.search(url):
        raise InvalidRequest(f"cannot upload from {url!r}: backslashes, whitespace and control characters are not allowed")
    parts = urlsplit(url)
    try:
        port = parts.port
    except ValueError:
        raise InvalidRequest(f"bad port in {url!r}") from None
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or not parts.hostname:
        raise InvalidRequest(f"cannot upload from {url!r}: expected an http(s) or data: URL")
    if "@" in parts.netloc:
        raise InvalidRequest(f"cannot upload from {url!r}: user names and passwords in URLs are not allowed")
    try:
        host = parts.hostname.encode("idna").decode("ascii").lower()
    except UnicodeError:
        raise InvalidRequest(f"bad host name in {url!r}") from None
    if "%" in host:
        raise InvalidRequest(f"bad host name in {url!r}")
    await _public_addresses(host, port or (443 if scheme == "https" else 80))
    netloc = f"[{host}]" if ":" in host else host
    if port is not None:
        netloc += f":{port}"
    return urlunsplit((scheme, netloc, parts.path or "/", parts.query, ""))


class _PublicResolver(AbstractResolver):
    """Resolves for the connection itself, so a DNS answer that changes after :func:`_check_url` is checked too."""

    async def resolve(self, host: str, port: int = 0, family: socket.AddressFamily = socket.AF_INET) -> list[ResolveResult]:
        return [
            {"hostname": host, "host": address, "port": port, "proto": 0, "flags": socket.AI_NUMERICHOST,
             "family": socket.AF_INET6 if ":" in address else socket.AF_INET}
            for address in await _public_addresses(host, port)
        ]

    async def close(self) -> None:
        pass


def _too_big(url: str) -> InvalidRequest:
    return InvalidRequest(f"{url} is larger than {MAX_DOWNLOAD_BYTES // (1024 * 1024)} MB")


async def _download(url: str) -> tuple[bytes, str | None]:
    """GET ``url`` from public addresses only, following redirects by hand so each hop is checked."""
    connector = aiohttp.TCPConnector(resolver=_PublicResolver())
    async with aiohttp.ClientSession(connector=connector, timeout=aiohttp.ClientTimeout(total=300)) as session:
        for _ in range(_MAX_REDIRECTS + 1):
            url = await _check_url(url)  # IP literals never reach the resolver
            try:
                async with session.get(url, allow_redirects=False) as response:
                    location = response.headers.get("Location")
                    if response.status in _REDIRECTS and location:
                        url = urljoin(url, location)
                        continue
                    if not 200 <= response.status < 300:
                        raise UpstreamRejected(f"downloading {url} failed: HTTP {response.status}", status=response.status)
                    if (response.content_length or 0) > MAX_DOWNLOAD_BYTES:
                        raise _too_big(url)
                    body = bytearray()
                    async for chunk in response.content.iter_chunked(1 << 16):
                        body += chunk
                        if len(body) > MAX_DOWNLOAD_BYTES:
                            raise _too_big(url)
                    return bytes(body), response.headers.get("Content-Type")
            except (asyncio.TimeoutError, TimeoutError):
                raise UpstreamTimeout(f"downloading {url} timed out") from None
            except aiohttp.ClientError as exc:
                raise TransportError(f"downloading {url} failed: {exc}") from exc
    raise InvalidRequest(f"too many redirects downloading {url}")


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
    url = await _check_url(url)
    name = source.filename or clean_name(urlsplit(url).path) or "upload"
    if transport.kind == "http":
        data, declared = await _download(url)
    else:
        # The page cannot show us a redirect's target to check, so a redirect fails the download.
        response = await transport.send_raw("GET", url, max_bytes=MAX_DOWNLOAD_BYTES, follow_redirects=False)
        if not response.ok:
            raise UpstreamRejected(f"downloading {url} failed: HTTP {response.status}", status=response.status)
        if len(response.body) > MAX_DOWNLOAD_BYTES:
            raise _too_big(url)
        data = response.body
        declared = next((v for k, v in response.headers.items() if k.lower() == "content-type"), None)
    return data, name, source.content_type or (declared.split(";", 1)[0].strip() if declared else None)


def _limit_error(answer: JsonDict) -> RateLimited | None:
    """The error when ``answer`` is a ``RateLimited`` refusal: :class:`UploadQuotaExhausted` when it gives hours to wait
    or speaks of the day, else a plain, short RateLimited. Live, 2026-12-23: ``data: {code: "RateLimited", details,
    template, num}``, ``num`` the whole hours left (5 at 14:04 and at 14:09); whether ``success`` is false in it was not
    recorded, and a RateLimited that is not the daily limit was not seen."""
    data = answer.get("data")
    if isinstance(answer.get("raw"), str):  # a status other than 200: the transport passes the body on as text
        try:
            body = json.loads(answer["raw"])
        except ValueError:
            return None
        data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, dict) or data.get("code") != "RateLimited":
        return None
    hours, template, details = data.get("num"), str(data.get("template") or ""), str(data.get("details") or "")
    known = (isinstance(hours, (int, float)) and not isinstance(hours, bool) and 0 < hours <= LIMIT_MAX_HOURS
             and (not template or "hour" in template.lower()))
    if not known and not _DAILY.search(f"{details}\n{template}"):
        return RateLimited(f"Qwen is rate limiting file uploads: {(details or template)[:300] or 'it gave no reason'}",
                           status=answer.get("status"))
    recovers_at = time.time() + hours * 3600 if known else None
    when = (f"it should be back at about {time.strftime('%Y-%m-%d %H:%M', time.localtime(recovers_at))}" if known
            else "Qwen did not say when it is back")
    return UploadQuotaExhausted(
        f"Qwen's daily file-upload limit for this account is reached; {when}. Images, PDFs and Office files cannot be "
        "sent until then; text chat may still work",
        recovers_at=recovers_at, said=details[:300], status=answer.get("status"))


async def upload(transport: Transport, source: UploadSource, *, token: str | None,
                 asking: Callable[[int], object] | None = None) -> UploadedFile:
    """Upload one file: STS token from Qwen, then a signed PUT to OSS, both through ``transport``. ``asking`` gets its size
    just before Qwen is asked to take it."""
    data, filename, content_type = await _read(transport, source)
    content_type = (
        content_type
        or mimetypes.guess_type(filename)[0]
        or _sniff(data)
        or "application/octet-stream"
    )
    if asking is not None:
        asking(len(data))
    answer = await transport.fetch_json(
        STS_PATH, {"filename": filename, "filesize": len(data), "filetype": content_type}, token=token,
    )
    sts = answer.get("data") if answer.get("success") is not False else None
    if not isinstance(sts, dict) or not sts.get("file_url"):
        status = answer.get("status")
        detail = answer.get("raw") or answer.get("data") or answer
        if status == 401:
            raise AuthError("upload refused: not authorised", status=401)
        if (limit := _limit_error(answer)) is not None:
            raise limit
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


async def parse_file(transport: Transport, uploaded: UploadedFile, *, token: str | None) -> None:
    """Have Qwen parse an uploaded document and wait until it has: what chat.qwen.ai does before it attaches a file to
    a project (POST parse, then parse/status every 2 s; memory note "qwen project files"). Seen live for project
    files only; for a chat attachment it is assumed to be the same. A status this code cannot read is logged and the
    file is attached as it is."""
    file_id = str(uploaded.get("id") or "")
    name = str(uploaded.get("name") or file_id)
    answer = await transport.fetch_json(PARSE_PATH, {"file_id": file_id}, token=token)
    if answer.get("status") == 401:
        raise AuthError("file parse refused: not authorised", status=401)
    if (limit := _limit_error(answer)) is not None:
        raise limit
    if answer.get("success") is False:
        detail = answer.get("raw") or answer.get("data") or answer
        raise UpstreamRejected(f"Qwen refused to parse {name!r}: {str(detail)[:300]}", status=answer.get("status"))
    deadline = time.monotonic() + PARSE_TIMEOUT
    while True:
        answer = await transport.fetch_json(PARSE_STATUS_PATH, {"file_id_list": [file_id]}, token=token)
        rows = answer.get("data") if isinstance(answer.get("data"), list) else []
        status = next((str(row.get("status") or "").lower() for row in rows
                       if isinstance(row, dict) and str(row.get("file_id")) == file_id), None)
        if status == "success":
            return
        if status == "failed":
            raise InvalidRequest(f"Qwen could not read {name!r}: its parse failed")
        if status not in _PARSING:
            logger.warning("Unreadable parse status for %s (%.200s); attaching it as it is", name, answer)
            return
        if time.monotonic() >= deadline:
            raise UpstreamTimeout(f"Qwen was still parsing {name!r} after {PARSE_TIMEOUT:g} s")
        await asyncio.sleep(PARSE_POLL_SECONDS)
