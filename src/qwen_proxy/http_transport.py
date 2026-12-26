"""HttpTransport: contracts.Transport with aiohttp and the waf package's artefacts (QWEN_BROWSER=0).

Public API: HttpTransport (plus the constants FE_VERSION, REFRESH_URL).

There is no browser login here: every Qwen call carries the API key's access
token (or none, as a guest), so :meth:`HttpTransport.logged_in` is always False.
Whether the forged WAF headers still pass Qwen's 2026 WAF is unverified (spec §15).
"""

from __future__ import annotations

import asyncio
import codecs
import json
import re
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from typing import Any

import aiohttp
from yarl import URL

from .contracts import (
    AUTHS_URL,
    MEMBER_HOST,
    QWEN_BASE_URL,
    ChatMode,
    HttpMethod,
    JsonDict,
    RawResponse,
    TokenPair,
    TransportKind,
    entitlement_url,
    request_url,
)
from .errors import (
    AuthError,
    CaptchaRequired,
    InvalidRequest,
    KeyExpired,
    QwenError,
    RateLimited,
    TransportError,
    UpstreamRejected,
    UpstreamTimeout,
    WafBlocked,
)
from .apikey import refusal_details, refusal_text
from .payload import new_chat_body
from .settings import Settings, get_settings
from .sse import quota_in, raise_for_answer

FE_VERSION = "0.3.65"
REFRESH_URL = "https://auth.qwen.ai/api/v2/auths/refresh"
BX_V = "2.5.37"
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36"
)
_CHALLENGE_MARKERS = ("FAIL_SYS_USER_VALIDATE", "RGV587", "rgv587", "_____tmd_____", "aliyun_waf_aa")
_VERSION_RE = re.compile(r"qwen-chat-fe/([\d.]+)/")
_TIMEOUTS = (asyncio.TimeoutError, TimeoutError)

WafHeaders = Callable[[], Awaitable[dict[str, str]]]


def _challenged(text: str) -> bool:
    head = text[:800]
    return any(marker in head for marker in _CHALLENGE_MARKERS)


def _timezone_header() -> str:
    """``Tue Oct 27 2026 15:11:03 GMT-0500``, as the web app sends it."""
    return time.strftime("%a %b %d %Y %H:%M:%S GMT%z", time.localtime())


def _status_error(status: int, content_type: str, text: str) -> QwenError:
    quota = quota_in(text)
    if quota is not None:
        return quota
    if status == 429:
        return RateLimited("Qwen rate limit (HTTP 429)", status=429)
    if status == 401:
        return AuthError("Qwen refused the token (HTTP 401)", status=401)
    if "text/html" in content_type or _challenged(text):
        return WafBlocked(
            f"Qwen's WAF blocked the request (HTTP {status}); browser-less mode cannot pass a challenge, "
            "try QWEN_BROWSER=1",
            status=status,
        )
    if 400 <= status < 500:
        return UpstreamRejected(f"Qwen rejected the request: HTTP {status}: {text[:300]}", status=status)
    return QwenError(f"HTTP {status}: {text[:300]}", status=status)


class HttpTransport:
    """Plain aiohttp to chat.qwen.ai with locally built WAF headers and cookies.

    ``waf_headers`` returns the per-request WAF headers (``Cookie``, ``bx-ua``,
    ``bx-umidtoken``, ``bx-v``); the default builds them with the ``waf``
    package. ``base_url``/``refresh_url`` exist for tests.
    """

    kind: TransportKind = "http"

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        session_factory: Callable[[], aiohttp.ClientSession] | None = None,
        base_url: str = QWEN_BASE_URL,
        refresh_url: str = REFRESH_URL,
        waf_headers: WafHeaders | None = None,
        json_timeout: float = 60,
        idle_timeout: float = 60,
    ) -> None:
        self._settings = settings
        self._session_factory = session_factory
        self.base_url = base_url.rstrip("/")
        self.refresh_url = refresh_url
        self._waf = waf_headers or self._default_waf
        self.json_timeout = json_timeout
        self.idle_timeout = idle_timeout
        self.version = FE_VERSION
        self._session: aiohttp.ClientSession | None = None
        self._start_lock = asyncio.Lock()
        self._fingerprint: str | None = None
        self._midtoken: Any = None
        self._device_id = str(uuid.uuid4())

    @property
    def settings(self) -> Settings:
        return self._settings or get_settings()

    # -- lifecycle ---------------------------------------------------------

    async def start(self) -> None:
        if self._session is not None and not self._session.closed:
            return
        async with self._start_lock:
            if self._session is not None and not self._session.closed:
                return
            self._session = self._session_factory() if self._session_factory else aiohttp.ClientSession()
            await self._read_version()

    async def _read_version(self) -> None:
        # The SPA's own version; a stale one is a known cause of silent empty streams.
        try:
            async with self._session.get(  # type: ignore[union-attr]
                self.base_url + "/",
                headers={"User-Agent": _USER_AGENT, "Accept": "text/html"},
                timeout=aiohttp.ClientTimeout(total=10),
            ) as response:
                match = _VERSION_RE.search(await response.text(errors="replace"))
        except (aiohttp.ClientError, *_TIMEOUTS):
            return
        if match:
            self.version = match.group(1)

    async def close(self) -> None:
        session, self._session = self._session, None
        if session is not None and not session.closed:
            await session.close()

    async def _ready(self) -> aiohttp.ClientSession:
        await self.start()
        assert self._session is not None
        return self._session

    # -- headers -----------------------------------------------------------

    async def _default_waf(self) -> dict[str, str]:
        from .waf.bxua import bx_ua
        from .waf.fingerprint import fingerprint
        from .waf.midtoken import MidToken
        from .waf.ssxmod import ssxmod_cookies

        if self._fingerprint is None:
            self._fingerprint = fingerprint()
            self._midtoken = MidToken()
        cookies = ssxmod_cookies(self._fingerprint)
        cookie = "; ".join([*(f"{k}={v}" for k, v in cookies.items()), "qwen_age_verification=passed"])
        headers = {"Cookie": cookie, "bx-ua": bx_ua(self._fingerprint), "bx-v": BX_V}
        return await self._midtoken.attach(headers)

    async def _headers(self, token: str | None, *, accept: str = "application/json, text/plain, */*") -> dict[str, str]:
        headers = {
            "User-Agent": _USER_AGENT,
            "Accept": accept,
            "Accept-Language": "en-US,en;q=0.9",
            "Content-Type": "application/json",
            "Origin": self.base_url,
            "Referer": self.base_url + "/",
            "Sec-Fetch-Dest": "empty",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Site": "same-origin",
            "sec-ch-ua": '"Not)A;Brand";v="8", "Chromium";v="138", "Google Chrome";v="138"',
            "sec-ch-ua-mobile": "?0",
            "sec-ch-ua-platform": '"Windows"',
            "X-Requested-With": "XMLHttpRequest",
            "X-Accel-Buffering": "no",
            "source": "web",
            "version": self.version,
            "timezone": _timezone_header(),
            "x-request-id": str(uuid.uuid4()),
        }
        headers.update(await self._waf())
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def _target(self, method: str, path: str, body: Any = None) -> URL:
        """Every request's URL comes from here: the destructive-call guard runs on the URL and body actually sent."""
        return request_url(method, path, self.base_url, body)

    # -- Transport ---------------------------------------------------------

    async def fetch_json(
        self,
        path: str,
        payload: JsonDict | None = None,
        *,
        method: HttpMethod = "POST",
        token: str | None = None,
        before_send: Callable[[], Awaitable[None] | None] | None = None,
    ) -> JsonDict:
        url = self._target(method, path, payload if method != "GET" else None)
        session = await self._ready()
        headers = await self._headers(token)
        if path == AUTHS_URL:
            headers |= {"Sec-Fetch-Site": "same-site", "x-request-origin": self.base_url}
        if before_send is not None:
            guard = before_send()
            if guard is not None:
                await guard
        try:
            async with session.request(
                method,
                url,
                json=payload if method != "GET" else None,
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=self.json_timeout),
                allow_redirects=path != AUTHS_URL,  # none may carry the token to another host
            ) as response:
                status = response.status
                content_type = response.headers.get("Content-Type", "")
                text = await response.text(errors="replace")
        except _TIMEOUTS:
            raise UpstreamTimeout(f"{method} {path} timed out after {self.json_timeout:g} s") from None
        except aiohttp.ClientError as exc:
            raise TransportError(f"{method} {path} failed: {exc}") from exc
        if _challenged(text) or (status == 200 and "text/html" in content_type):
            raise _status_error(status if status != 200 else 403, "text/html", text)
        if status != 200:
            return {"success": False, "status": status, "raw": text[:2000]}
        try:
            value = json.loads(text)
        except ValueError:
            return {"success": False, "status": status, "raw": text[:2000]}
        return value if isinstance(value, dict) else {"success": True, "data": value}

    async def locale(self) -> dict[str, str]:
        """``la``/``tz`` for Qwen's usage requests: there is no page to ask, so en-US and ``$TZ`` (else UTC)."""
        import os

        return {"la": "en-US", "tz": os.environ.get("TZ") or "UTC"}

    async def fetch_entitlement(
        self, method: HttpMethod, url: str, payload: JsonDict | None = None, *, token: str | None = None,
    ) -> JsonDict:
        """One of Qwen's usage and reset-card requests (``contracts.ENTITLEMENT_CALLS`` only) with the API key's
        ``token``; without one there is no login to ask for. Never sent twice. Answers as
        :meth:`BrowserTransport.fetch_entitlement` does."""
        url = entitlement_url(method, url)
        if not token:
            raise AuthError("browser-less mode reads Qwen's usage only with an API key (QWEN_API_KEY)")
        session = await self._ready()
        headers = {
            "User-Agent": _USER_AGENT, "Accept": "application/json", "Content-Type": "application/json",
            "Origin": self.base_url, "Referer": self.base_url + "/", "Authorization": f"Bearer {token}",
        }
        if URL(url).host == MEMBER_HOST:
            headers["X-DeviceId"] = self._device_id
        try:
            async with session.request(
                method, URL(url, encoded=True), json=payload if method != "GET" else None, headers=headers,
                timeout=aiohttp.ClientTimeout(total=self.json_timeout), allow_redirects=False,
            ) as response:
                status = response.status
                text = await response.text(errors="replace")
        except _TIMEOUTS:
            raise UpstreamTimeout(f"{method} {URL(url).path} timed out after {self.json_timeout:g} s") from None
        except aiohttp.ClientError as exc:
            raise TransportError(f"{method} {URL(url).path} failed: {exc}") from exc
        try:
            data = json.loads(text)
        except ValueError:
            data = None
        if status == 200 and isinstance(data, dict):
            return data
        return {"success": False, "status": status, "raw": text[:300], "body": data if isinstance(data, dict) else None}

    async def create_chat(
        self,
        *,
        model: str,
        chat_type: str,
        chat_mode: ChatMode,
        token: str | None,
        project_id: str | None,
    ) -> str:
        body = new_chat_body(model=model, chat_type=chat_type, chat_mode=chat_mode, project_id=project_id)
        answer = await self.fetch_json("/api/v2/chats/new", body, token=token)
        raise_for_answer(answer, "creating a chat")
        chat_id = (answer.get("data") or {}).get("id") if isinstance(answer.get("data"), dict) else None
        if not chat_id:
            raise UpstreamRejected(f"creating a chat returned no id: {str(answer)[:300]}")
        return str(chat_id)

    async def stream(self, path: str, payload: JsonDict, *, token: str | None = None) -> AsyncIterator[str]:
        url = self._target("POST", path, payload)
        session = await self._ready()
        headers = await self._headers(token, accept="text/event-stream")
        timeout = aiohttp.ClientTimeout(total=None, sock_connect=30, sock_read=self.idle_timeout)
        try:
            async with session.post(url, json=payload, headers=headers, timeout=timeout) as response:
                content_type = response.headers.get("Content-Type", "")
                if response.status >= 400 or "text/html" in content_type:
                    raise _status_error(response.status, content_type, await response.text(errors="replace"))
                decoder = codecs.getincrementaldecoder("utf-8")("replace")
                head = ""
                async for raw in response.content.iter_any():
                    text = decoder.decode(raw)
                    if len(head) < 800:
                        head += text
                        if _challenged(head):
                            raise _status_error(403, "text/html", head)
                    if text:
                        yield text
                tail = decoder.decode(b"", final=True)
                if tail:
                    yield tail
        except _TIMEOUTS:
            raise UpstreamTimeout(f"Qwen went silent for {self.idle_timeout:g} s") from None
        except aiohttp.ClientError as exc:
            raise TransportError(f"stream {path} failed: {exc}") from exc

    async def send_raw(
        self,
        method: HttpMethod,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
        max_bytes: int | None = None,
        follow_redirects: bool = True,
    ) -> RawResponse:
        target = self._target(method, url, body)
        session = await self._ready()
        try:
            async with session.request(
                method, target, headers=dict(headers or {}), data=body,
                timeout=aiohttp.ClientTimeout(total=300), allow_redirects=follow_redirects,
            ) as response:
                if max_bytes is None:
                    return RawResponse(response.status, dict(response.headers), await response.read())
                data = bytearray()
                async for piece in response.content.iter_chunked(1 << 16):
                    data += piece
                    if len(data) > max_bytes:
                        raise InvalidRequest(f"{url.split('?', 1)[0]} is larger than {max_bytes} bytes")
                return RawResponse(response.status, dict(response.headers), bytes(data))
        except _TIMEOUTS:
            raise UpstreamTimeout(f"{method} {url} timed out") from None
        except aiohttp.ClientError as exc:
            raise TransportError(f"{method} {url} failed: {exc}") from exc

    async def logged_in(self, *, relogin: bool = False) -> bool:
        return False

    async def renew_login(self) -> bool:
        return False

    async def refresh_tokens(self, refresh_token: str) -> TokenPair:
        # auth.qwen.ai reads only the refresh_token cookie; a Bearer refresh token is refused.
        session = await self._ready()
        headers = {
            "User-Agent": _USER_AGENT,
            "Accept": "application/json",
            "Origin": self.base_url,
            "Referer": self.base_url + "/",
            "source": "web",
            "Version": self.version,
            "Timezone": _timezone_header(),
            "x-request-origin": self.base_url,
            "Cookie": f"refresh_token={refresh_token}",
        }
        try:
            async with session.get(
                self.refresh_url, headers=headers, timeout=aiohttp.ClientTimeout(total=30),
            ) as response:
                status = response.status
                text = await response.text(errors="replace")
        except _TIMEOUTS:
            raise UpstreamTimeout("token refresh timed out") from None
        except aiohttp.ClientError as exc:
            raise TransportError(f"token refresh failed: {exc}") from exc
        if _challenged(text):
            raise CaptchaRequired("auth.qwen.ai answered with a WAF challenge; refreshing needs the browser transport")
        try:
            answer = json.loads(text)
        except ValueError:
            answer = {}
        data = answer.get("data") if isinstance(answer, dict) else None
        if status == 200 and isinstance(data, dict) and answer.get("success") is not False and data.get("access_token"):
            return TokenPair(str(data["access_token"]), str(data.get("refresh_token") or refresh_token))
        said = refusal_details(answer)
        raise KeyExpired(
            f"Qwen refused the refresh token (HTTP {status}{refusal_text(said)}); get a new API key with the bookmarklet",
            status=status, details=said,
        )
