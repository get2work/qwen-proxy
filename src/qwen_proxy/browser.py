"""BrowserTransport: contracts.Transport over CDP in a chat.qwen.ai tab (spec §2.2, §2.7).

Public API: BrowserTransport (also REFRESH_URL).

Every request runs as ``fetch()`` inside a real chat.qwen.ai tab, so Qwen's own
page signs it (baxia) and holds the cookies. All page-side work goes through one
small helper, ``window.__qpxCall(name, args)``, re-installed on demand because a
navigation wipes it. Python starts a fetch, then polls the page for its state.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import itertools
import json
import logging
import random
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from typing import Any, TypeVar

from . import cdp
from .captcha import _NoCaptchaAppeared, is_challenge, visible_captcha, wait_for_human
from .cdp import DEFAULT_PORT, CDPPage
from .contracts import QWEN_BASE_URL, ChatMode, HttpMethod, JsonDict, RawResponse, TokenPair, TransportKind
from .errors import (
    AuthError,
    CaptchaRequired,
    ConnectionLost,
    KeyExpired,
    QwenError,
    RateLimited,
    TransportError,
    UpstreamRejected,
    UpstreamTimeout,
    WafBlocked,
)
from .settings import Settings, get_settings

__all__ = ["BrowserTransport", "REFRESH_URL"]

log = logging.getLogger(__name__)

REFRESH_URL = "https://auth.qwen.ai/api/v2/auths/refresh"
_REFRESH_PARAM = "qwen_proxy_refresh"
# Used until the page tells us its own FE version (the live SPA sent 0.3.65 on 2026-12-17).
_FE_VERSION = "0.3.65"
_HEAD = 800

T = TypeVar("T")

_HELPER_JS = r"""(() => {
  const S = window.__qpxState = window.__qpxState || {};
  const b64 = (u8) => { let s = ''; for (let i = 0; i < u8.length; i += 0x8000) s += String.fromCharCode.apply(null, u8.subarray(i, i + 0x8000)); return btoa(s); };
  const unb64 = (t) => Uint8Array.from(atob(t), (c) => c.charCodeAt(0));
  const ops = {
    ready: () => document.readyState === 'complete' && typeof fetch === 'function',
    logged_in: () => !!localStorage.getItem('token'),
    version: () => { const m = document.documentElement.outerHTML.match(/qwen-chat-fe\/([\d.]+)\//); return m ? m[1] : null; },
    scroll: (a) => { window.scrollBy(0, a.dy); return true; },
    start: (a) => {
      const st = S[a.id] = {done: false, status: 0, ct: '', text: '', err: null, bufs: [], headers: {}, body: null, ctl: new AbortController()};
      const h = Object.assign({}, a.headers || {});
      if (a.local_token) { const t = localStorage.getItem('token'); if (t) h['Authorization'] = 'Bearer ' + t; }
      if (a.refresh) { h['Timezone'] = new Date().toString().replace(/\s*\(.*\)\s*$/, ''); h['x-request-origin'] = location.origin; }
      const init = {method: a.method, headers: h, credentials: a.credentials || 'include', signal: st.ctl.signal};
      if (a.body_b64 != null) init.body = unb64(a.body_b64); else if (a.body != null) init.body = a.body;
      (async () => {
        try {
          const r = await fetch(a.url, init);
          st.status = r.status; st.ct = r.headers.get('content-type') || '';
          r.headers.forEach((v, k) => { st.headers[k] = v; });
          if (a.mode === 'stream') {
            const rd = r.body.getReader(); const dec = new TextDecoder();
            for (;;) { const x = await rd.read(); if (x.done) break; st.bufs.push(dec.decode(x.value, {stream: true})); }
            const tail = dec.decode(); if (tail) st.bufs.push(tail);
          } else if (a.mode === 'raw') { st.body = b64(new Uint8Array(await r.arrayBuffer())); }
          else { st.text = await r.text(); }
        } catch (e) { st.err = st.ctl.signal.aborted ? 'aborted' : String((e && e.message) || e); }
        st.done = true;
      })();
      return true;
    },
    poll: (a) => { const st = S[a.id]; if (!st) return null;
      return st.done ? {done: true, status: st.status, ct: st.ct, text: st.text, err: st.err, headers: st.headers, body: st.body} : {done: false, status: st.status}; },
    drain: (a) => { const st = S[a.id]; if (!st) return null;
      return {done: st.done, status: st.status, ct: st.ct, err: st.err, chunk: st.bufs.splice(0).join('')}; },
    abort: (a) => { const st = S[a.id]; delete S[a.id]; if (st && !st.done) { try { st.ctl.abort(); } catch (e) {} } return true; },
    drop: (a) => { delete S[a.id]; return true; },
  };
  window.__qpxCall = (name, args) => ops[name](args || {});
  return window.__qpxCall;
})()"""


def _expr(name: str, args: Mapping[str, Any] | None = None) -> str:
    # The /*qpx*/ marker separates the (constant) helper from the call, for logs and test fakes.
    return f"(window.__qpxCall || {_HELPER_JS})(/*qpx*/{json.dumps(name)}, {json.dumps(args or {})})"


def _status_error(status: int, content_type: str, text: str) -> QwenError:
    snippet = text[:300].strip()
    if status == 429:
        return RateLimited(f"Qwen rate limit (HTTP 429): {snippet}", status=status)
    if status == 401:
        return AuthError(f"Qwen refused the login (HTTP 401): {snippet}", status=status)
    if "text/html" in content_type:
        return WafBlocked(f"WAF blocked the request (HTTP {status})", status=status, details=snippet)
    if 400 <= status < 500:
        return UpstreamRejected(f"HTTP {status}: {snippet}", status=status)
    return QwenError(f"HTTP {status}: {snippet}", status=status)


def _rejection(data: JsonDict, what: str) -> QwenError:
    status = data.get("status")
    inner = data.get("data") if isinstance(data.get("data"), dict) else {}
    code = str(inner.get("code") or "")
    message = inner.get("details") or inner.get("message") or str(data.get("raw") or "")[:300] or code or "success:false"
    text = f"{what} failed: {message}"
    if status == 401 or code.lower() == "unauthorized":
        return AuthError(text, status=status, details=data)
    if status == 429:
        return RateLimited(text, status=status, details=data)
    return UpstreamRejected(text, status=status, details=data)


class BrowserTransport:
    """Transport that runs every Qwen request inside a chat.qwen.ai tab (``kind == "browser"``).

    Chrome is found on ``port`` or launched with the ``QWEN_BROWSER_PROFILE``
    profile (default ``~/.qwen/browser-profile``, so an existing login carries
    over). A closed tab or a restarted Chrome is reconnected on the next call;
    only safe operations are retried after a lost connection.
    """

    kind: TransportKind = "browser"

    # Timing, in seconds or poll ticks; tests shrink them per instance.
    _JSON_TICK = 0.15
    _JSON_TIMEOUT = 60.0
    _RAW_TIMEOUT = 300.0
    _STREAM_TICK = 0.1
    _IDLE_TICKS = 600
    _IDLE_TICKS_AFTER_SOLVE = 150
    _CAPTCHA_EVERY = 5
    _MAX_SOLVES = 3
    _REFRESH_TIMEOUT = 30.0
    _READY_TIMEOUT = 20.0
    _WARMUP_PAUSE = 0.06

    def __init__(self, settings: Settings | None = None, *, port: int = DEFAULT_PORT) -> None:
        self._settings = settings
        self.port = port
        self._page: CDPPage | None = None
        self._proc: Any = None
        self._lock = asyncio.Lock()
        self._refresh_lock = asyncio.Lock()
        self._version = _FE_VERSION
        self._ids = itertools.count(1)
        self._prefix = uuid.uuid4().hex[:6]

    def _cfg(self) -> Settings:
        return self._settings if self._settings is not None else get_settings()

    @property
    def fe_version(self) -> str:
        """The ``version`` header value: the page's FE version, or a fallback before the page is read."""
        return self._version

    # -- connection -----------------------------------------------------------

    async def start(self) -> None:
        await self._ensure()

    async def _ensure(self) -> CDPPage:
        page = self._page
        if page is not None and not page.closed:
            return page
        async with self._lock:
            if self._page is not None and not self._page.closed:
                return self._page
            await self._drop_page()
            cfg = self._cfg()
            if await cdp.probe(self.port) is None:
                log.info("no Chrome on port %s; launching one", self.port)
                self._stop_process()
                self._proc = await cdp.launch_chrome(
                    port=self.port, profile=cfg.browser_profile, headless=cfg.browser_headless, executable=cfg.chrome,
                )
            page = await CDPPage.attach(self.port)
            try:
                if "chat.qwen.ai" not in page.url:
                    await self._open_qwen(page)
                version = await self._call(page, "version")
                if isinstance(version, str) and version:
                    self._version = version
            except BaseException:
                await page.close()
                raise
            self._page = page
            return page

    async def _drop_page(self) -> None:
        page, self._page = self._page, None
        if page is not None:
            await page.close()

    async def _open_qwen(self, page: CDPPage) -> None:
        await page.send("Network.setCookie", {
            "name": "qwen_age_verification", "value": "passed", "domain": ".qwen.ai", "path": "/", "secure": True,
        })
        await page.send("Page.navigate", {"url": QWEN_BASE_URL + "/"})
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._READY_TIMEOUT
        while True:
            with contextlib.suppress(TransportError):
                if await self._call(page, "ready", timeout=5):
                    break
            if page.closed:
                raise ConnectionLost("the chat.qwen.ai tab closed while loading")
            if loop.time() >= deadline:
                raise TransportError(f"chat.qwen.ai did not finish loading within {self._READY_TIMEOUT:g} s")
            await asyncio.sleep(0.2)
        await self._warm_up(page)

    async def _warm_up(self, page: CDPPage) -> None:
        # A fresh tab that fires API calls with no user activity is likelier to be challenged.
        for _ in range(10):
            await page.send("Input.dispatchMouseEvent", {
                "type": "mouseMoved", "x": random.randint(80, 900), "y": random.randint(80, 600),
            })
            await asyncio.sleep(self._WARMUP_PAUSE)
        await self._call(page, "scroll", {"dy": 260})
        await asyncio.sleep(self._WARMUP_PAUSE)
        await self._call(page, "scroll", {"dy": -260})

    async def _retry_once(self, op: Callable[[], Awaitable[T]]) -> T:
        """Run a SAFE operation; after a lost connection reconnect and run it once more."""
        try:
            return await op()
        except ConnectionLost as exc:
            log.info("Chrome connection lost (%s); reconnecting", exc)
            await self._drop_page()
            return await op()

    def _stop_process(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None:
            cdp._terminate(proc)

    async def close(self) -> None:
        async with self._lock:
            await self._drop_page()
            if self._proc is not None:
                await asyncio.to_thread(self._stop_process)

    # -- page helper ------------------------------------------------------------

    async def _call(self, page: CDPPage, name: str, args: Mapping[str, Any] | None = None, *, timeout: float = 30) -> Any:
        return await page.evaluate(_expr(name, args), await_promise=False, timeout=timeout)

    def _new_id(self) -> str:
        return f"{self._prefix}-{next(self._ids)}"

    def _headers(self, token: str | None) -> dict[str, str]:
        headers = {"content-type": "application/json", "source": "web", "version": self._version}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    @staticmethod
    def _url(path: str) -> str:
        return path if path.startswith(("https://", "http://")) else QWEN_BASE_URL + path

    async def _human(self, page: CDPPage, *, seen: bool = False) -> None:
        """Wait for a person; ``seen`` = we already saw the captcha, so if it is gone now it was solved."""
        if self._cfg().browser_headless:
            raise CaptchaRequired("the WAF wants a captcha, which headless Chrome cannot show; run once without headless and solve it")
        try:
            await wait_for_human(page, appear_timeout=0.5 if seen else 5)
        except _NoCaptchaAppeared:
            if not seen:
                raise

    async def _run_request(
        self, page: CDPPage, args: dict[str, Any], *, timeout: float, captcha: bool = True, rid: str | None = None,
    ) -> dict[str, Any]:
        """Start an in-page fetch and poll until it completes; the page entry is always removed."""
        rid = rid or self._new_id()
        await self._call(page, "start", {**args, "id": rid})
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        solves = ticks = 0
        done = False
        try:
            while True:
                await asyncio.sleep(self._JSON_TICK)
                state = await self._call(page, "poll", {"id": rid})
                if state is None:
                    raise ConnectionLost("the page lost the request (tab reloaded?)")
                if state.get("done"):
                    done = True
                    return state
                ticks += 1
                if captcha and ticks % self._CAPTCHA_EVERY == 0 and await visible_captcha(page):
                    solves += 1
                    if solves > self._MAX_SOLVES:
                        raise WafBlocked("the WAF keeps re-challenging after captcha solves")
                    await self._human(page, seen=True)
                    deadline = loop.time() + timeout
                    continue
                if loop.time() >= deadline:
                    raise UpstreamTimeout(f"no answer from {args['url']} within {timeout:g} s")
        finally:
            with contextlib.suppress(Exception):
                await self._call(page, "drop" if done else "abort", {"id": rid}, timeout=5)

    # -- Transport ----------------------------------------------------------------

    async def fetch_json(
        self, path: str, payload: JsonDict | None = None, *, method: HttpMethod = "POST", token: str | None = None,
    ) -> JsonDict:
        op = lambda: self._fetch_json(path, payload, method, token)  # noqa: E731
        return await (self._retry_once(op) if method == "GET" else op())

    async def _fetch_json(self, path: str, payload: JsonDict | None, method: HttpMethod, token: str | None) -> JsonDict:
        page = await self._ensure()
        args: dict[str, Any] = {
            "url": self._url(path), "method": method, "headers": self._headers(token),
            "mode": "json", "local_token": token is None,
        }
        if payload is not None and method != "GET":
            args["body"] = json.dumps(payload, ensure_ascii=False)
        for attempt in range(2):
            state = await self._run_request(page, args, timeout=self._JSON_TIMEOUT)
            text = state.get("text") or ""
            status = int(state.get("status") or 0)
            if state.get("err") and not status:
                raise TransportError(f"in-page fetch of {path} failed: {state['err']}")
            if is_challenge(text):
                if attempt:
                    raise WafBlocked(f"{path}: the WAF challenged again after the captcha", status=status)
                # The WAF refused it before Qwen saw it, so sending again is safe.
                await self._human(page)
                continue
            if status == 200:
                try:
                    data = json.loads(text)
                except ValueError:
                    data = None
                if isinstance(data, dict):
                    return data
                if "text/html" in (state.get("ct") or ""):
                    raise WafBlocked(f"{path}: WAF answered with HTML", status=status, details=text[:300])
            return {"success": False, "status": status, "raw": text}
        raise AssertionError("unreachable")

    async def create_chat(
        self, *, model: str, chat_type: str, chat_mode: ChatMode, token: str | None, project_id: str | None,
    ) -> str:
        body = {
            "chatId": "", "models": [model], "project_id": project_id or "",
            "timestamp": int(time.time() * 1000), "chat_type": chat_type, "chat_mode": chat_mode,
        }
        data = await self.fetch_json("/api/v2/chats/new", body, token=token)
        inner = data.get("data")
        if data.get("success") and isinstance(inner, dict) and inner.get("id"):
            return str(inner["id"])
        raise _rejection(data, "create chat")

    async def stream(self, path: str, payload: JsonDict, *, token: str | None = None) -> AsyncIterator[str]:
        page = await self._ensure()
        args: dict[str, Any] = {
            "url": self._url(path), "method": "POST", "headers": self._headers(token), "mode": "stream",
            "local_token": token is None, "body": json.dumps(payload, ensure_ascii=False),
        }
        resent = False
        while True:
            rid = self._new_id()
            await self._call(page, "start", {**args, "id": rid})
            finished = False
            resend = False
            try:
                held = ""
                checked = False
                idle = solves = 0
                limit = self._IDLE_TICKS
                while True:
                    await asyncio.sleep(self._STREAM_TICK)
                    st = await self._call(page, "drain", {"id": rid})
                    if st is None:
                        raise ConnectionLost("the page lost the stream (tab reloaded?)")
                    chunk = st.get("chunk") or ""
                    got = bool(chunk)
                    status = int(st.get("status") or 0)
                    if st.get("done") and not status:
                        raise TransportError(f"in-page stream failed: {st.get('err') or 'no response'}")
                    if not checked:
                        held += chunk
                        decided = status and (st.get("done") or len(held) >= _HEAD or held.lstrip().startswith("data:"))
                        if decided:
                            if is_challenge(held):
                                if resent:
                                    raise WafBlocked(f"{path}: the WAF challenged again after the captcha", status=status)
                                resend = True
                                break
                            if status >= 400:
                                raise _status_error(status, st.get("ct") or "", held)
                            if "text/html" in (st.get("ct") or ""):
                                raise WafBlocked(f"{path}: WAF answered with HTML", status=status, details=held[:300])
                            checked = True
                            chunk, held = held, ""
                        else:
                            chunk = ""
                    if chunk:
                        yield chunk
                    if st.get("done"):
                        if st.get("err"):
                            raise ConnectionLost(f"the stream broke: {st['err']}")
                        finished = True
                        return
                    if got:
                        idle = 0
                        continue
                    idle += 1
                    if idle % self._CAPTCHA_EVERY == 0 and await visible_captcha(page):
                        solves += 1
                        if solves > self._MAX_SOLVES:
                            raise WafBlocked("the WAF keeps re-challenging after captcha solves")
                        # Parked behind the captcha: Qwen may already hold the message, so never re-send.
                        await self._human(page, seen=True)
                        limit = self._IDLE_TICKS_AFTER_SOLVE
                        idle = 0
                        continue
                    if idle >= limit:
                        raise UpstreamTimeout(f"no data from Qwen for {limit * self._STREAM_TICK:g} s")
            finally:
                if not finished:
                    with contextlib.suppress(Exception):
                        await self._call(page, "abort", {"id": rid}, timeout=5)
                else:
                    with contextlib.suppress(Exception):
                        await self._call(page, "drop", {"id": rid}, timeout=5)
            if resend:
                # Challenged before Qwen accepted it: solve, then send exactly once more.
                await self._human(page)
                resent = True

    async def send_raw(
        self, method: HttpMethod, url: str, *, headers: Mapping[str, str] | None = None, body: bytes | None = None,
    ) -> RawResponse:
        page = await self._ensure()
        args: dict[str, Any] = {
            "url": self._url(url), "method": method, "headers": dict(headers or {}),
            "mode": "raw", "credentials": "omit", "local_token": False,
        }
        if body is not None:
            args["body_b64"] = base64.b64encode(body).decode("ascii")
        state = await self._run_request(page, args, timeout=self._RAW_TIMEOUT, captcha=False)
        status = int(state.get("status") or 0)
        if state.get("err") or not status:
            raise TransportError(f"in-page {method} {url.split('?', 1)[0]} failed: {state.get('err') or 'no response'}")
        return RawResponse(status, dict(state.get("headers") or {}), base64.b64decode(state.get("body") or ""))

    async def logged_in(self) -> bool:
        async def op() -> bool:
            return bool(await self._call(await self._ensure(), "logged_in"))

        return await self._retry_once(op)

    async def refresh_tokens(self, refresh_token: str) -> TokenPair:
        async with self._refresh_lock:
            async def open_session() -> CDPPage:
                return await CDPPage.connect((await self._ensure()).ws_url)

            session = await self._retry_once(open_session)
            nonce = uuid.uuid4().hex
            url = f"{REFRESH_URL}?{_REFRESH_PARAM}={nonce}"

            async def on_paused(params: dict) -> None:
                request = params.get("request") or {}
                cont: dict[str, Any] = {"requestId": params.get("requestId")}
                if request.get("method", "GET") == "GET" and nonce in request.get("url", ""):
                    # The refresh endpoint reads ONLY the httpOnly cookie, so ours replaces the page's.
                    pairs = [{"name": k, "value": v} for k, v in (request.get("headers") or {}).items() if k.lower() != "cookie"]
                    pairs.append({"name": "Cookie", "value": f"refresh_token={refresh_token}"})
                    cont["headers"] = pairs
                await session.send("Fetch.continueRequest", cont, timeout=10)

            unsubscribe = session.on_event("Fetch.requestPaused", on_paused)
            try:
                await session.send("Fetch.enable", {"patterns": [{"urlPattern": url, "requestStage": "Request"}]})
                state = await self._run_request(session, {
                    "url": url, "method": "GET", "headers": {"source": "web", "Version": self._version},
                    "mode": "json", "credentials": "omit", "refresh": True, "local_token": False,
                }, timeout=self._REFRESH_TIMEOUT, captcha=False, rid=nonce)
            finally:
                unsubscribe()
                with contextlib.suppress(Exception):
                    await session.send("Fetch.disable", timeout=5)
                await session.close()
        text = state.get("text") or ""
        status = int(state.get("status") or 0)
        if state.get("err") and not status:
            raise TransportError(f"token refresh failed in the page: {state['err']}")
        if is_challenge(text):
            raise CaptchaRequired("auth.qwen.ai answered the refresh with a WAF challenge; open chat.qwen.ai in Chrome and retry")
        try:
            data = json.loads(text)
        except ValueError:
            data = {}
        inner = data.get("data") if isinstance(data, dict) and isinstance(data.get("data"), dict) else {}
        if isinstance(data, dict) and data.get("success") and inner.get("access_token"):
            return TokenPair(str(inner["access_token"]), str(inner.get("refresh_token") or refresh_token))
        raise KeyExpired(
            f"the refresh token was refused (HTTP {status}); get a new API key with the bookmarklet on chat.qwen.ai",
            status=status,
        )
