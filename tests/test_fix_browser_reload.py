"""Live fix: the tab's login is renewed before a request, a request lost to a tab reload is
sent once more (never a video), and trouble slows requests down. Fake DevTools page from test_b_browser."""

from __future__ import annotations

import asyncio
import json
import logging
import time

import pytest

from qwen_proxy import browser as browser_mod
from qwen_proxy.browser import REFRESH_URL, BrowserTransport
from qwen_proxy.contracts import completion_path
from qwen_proxy.errors import AuthError, TransportError
from qwen_proxy.settings import Settings
from test_b_browser import CHALLENGE, FakeChrome, Resp, collect, fast, quiet_captcha, sse  # noqa: F401
from test_fix_server_refresh import jwt

REFRESHED = Resp(text=json.dumps({"success": True, "data": {"access_token": "new-access", "refresh_token": "r"}}))


@pytest.fixture
async def chrome():
    async with FakeChrome() as fake:
        fake.add_tab("https://chat.qwen.ai/c/abc")
        yield fake


@pytest.fixture
async def transport(chrome):
    t = fast(BrowserTransport(Settings(), port=chrome.port))
    yield t
    await t.close()


def answer_refresh(tab, answer: Resp, delay: float = 0.02) -> None:
    async def pause(args):
        await asyncio.sleep(delay)  # long enough for the other requests to queue up behind it
        tab.live[args["id"]].resp = answer

    tab._pause_refresh = pause


def refreshes(tab) -> int:
    return sum(REFRESH_URL in a["url"] for a in tab.started)


def reload_of(tab, after: float = 0.0):
    """An on_start hook: the tab reloads (its in-page requests are gone) ``after`` seconds later."""

    async def reload():
        await asyncio.sleep(after)
        tab.live.clear()

    return reload


# -- the login is renewed before the request ------------------------------------------------------------


async def test_expired_token_is_renewed_once_before_five_concurrent_requests(chrome, transport):
    tab = chrome.tab()
    tab.token = jwt(time.time() - 60)
    answer_refresh(tab, REFRESHED)
    sent_with = []

    def route(args):
        sent_with.append(tab.token)
        return Resp(text='{"success": true}') if tab.token == "new-access" else Resp(status=401, text="expired")

    chrome.routes["/api/v2/x"] = route
    results = await asyncio.gather(*(transport.fetch_json("/api/v2/x", method="GET") for _ in range(5)))
    assert results == [{"success": True}] * 5
    assert refreshes(tab) == 1 and sent_with == ["new-access"] * 5
    assert tab.token == "new-access"


async def test_token_close_to_expiry_is_renewed_first(chrome, transport):
    tab = chrome.tab()
    tab.token = jwt(time.time() + 60)  # inside the 120 s margin
    answer_refresh(tab, REFRESHED)
    chrome.routes["/api/v2/chat/completions"] = Resp(ct="text/event-stream", chunks=sse({"ok": 1}))
    await collect(transport.stream(completion_path("chat-0001"), {}))
    assert refreshes(tab) == 1 and REFRESH_URL in tab.started[0]["url"] and tab.started[1]["mode"] == "stream"


async def test_valid_token_and_explicit_token_need_no_renewal(chrome, transport):
    tab = chrome.tab()
    tab.token = jwt(time.time() + 900)
    chrome.routes["/api/v2/x"] = Resp(text="{}")
    await transport.fetch_json("/api/v2/x")
    tab.token = jwt(time.time() - 60)
    await transport.fetch_json("/api/v2/x", token="api-key-token")  # not the tab's login
    assert refreshes(tab) == 0


async def test_failed_renewal_says_log_in_and_is_not_repeated_within_30_s(chrome, transport):
    tab = chrome.tab()
    tab.token = jwt(time.time() - 60)
    answer_refresh(tab, Resp(status=401, text='{"success": false, "data": {"code": "Unauthorized"}}'))
    chrome.routes["/api/v2/x"] = Resp(text="{}")
    for _ in range(3):
        with pytest.raises(AuthError, match="log in to chat.qwen.ai"):
            await transport.fetch_json("/api/v2/x")
    assert refreshes(tab) == 1
    assert not any("/api/v2/x" in a["url"] for a in tab.started)  # nothing sent with the dead token
    transport._renewed_at -= 31
    with pytest.raises(AuthError):
        await transport.fetch_json("/api/v2/x")
    assert refreshes(tab) == 2


# -- a request lost to a reload -------------------------------------------------------------------------


async def test_lost_json_request_is_sent_once_more_after_the_reload(chrome, transport):
    tab = chrome.tab()
    answers = iter([Resp(stall=True, on_start=reload_of(tab)), Resp(text='{"success": true, "data": {"id": "sts"}}')])
    chrome.routes["/api/v2/files/getstsToken"] = lambda args: next(answers)
    answer = await transport.fetch_json("/api/v2/files/getstsToken", {"filename": "a.png"})
    assert answer["data"] == {"id": "sts"} and len(tab.started) == 2


async def test_lost_stream_is_sent_once_more_after_the_reload(chrome, transport):
    tab = chrome.tab()
    answers = iter([Resp(ct="text/event-stream", chunks=[None] * 50, stall=True, on_start=reload_of(tab)),
                    Resp(ct="text/event-stream", chunks=sse({"ok": 1}))])
    chrome.routes["/api/v2/chat/completions"] = lambda args: next(answers)
    text = await collect(transport.stream(completion_path("chat-0001"), {"messages": [{"chat_type": "t2t"}]}))
    assert '"ok": 1' in text and len(tab.started) == 2


async def test_lost_twice_is_a_clear_error_after_one_resend(chrome, transport):
    tab = chrome.tab()
    chrome.routes["/api/v2/chat/completions"] = lambda args: Resp(chunks=[None] * 50, stall=True, on_start=reload_of(tab))
    with pytest.raises(TransportError, match="reloaded") as info:
        await collect(transport.stream(completion_path("chat-0001"), {}))
    assert "sent twice" in info.value.message and len(tab.started) == 2


async def test_video_request_is_never_resent(chrome, transport):
    tab = chrome.tab()
    chrome.routes["/api/v2/chat/completions"] = lambda args: Resp(chunks=[None] * 50, stall=True, on_start=reload_of(tab))
    with pytest.raises(TransportError, match="video"):
        await collect(transport.stream(completion_path("chat-0001"), {"messages": [{"chat_type": "t2v"}]}))
    assert len(tab.started) == 1


async def test_stream_lost_after_qwen_answered_is_not_resent(chrome, transport):
    tab = chrome.tab()
    chrome.routes["/api/v2/chat/completions"] = lambda args: Resp(
        ct="text/event-stream", chunks=sse({"a": 1}) + [None] * 50, stall=True, on_start=reload_of(tab, after=0.05))
    with pytest.raises(TransportError, match="started answering"):
        await collect(transport.stream(completion_path("chat-0001"), {}))
    assert len(tab.started) == 1


async def test_evaluate_racing_the_navigation_counts_as_a_reload(chrome, transport, monkeypatch):
    tab = chrome.tab()
    raced = []
    real = tab.op_poll

    def poll(a):
        if not raced:
            raced.append(1)
            raise ValueError("Execution context was destroyed.")
        return real(a)

    monkeypatch.setattr(tab, "op_poll", poll)
    chrome.routes["/api/v2/x"] = Resp(text='{"ok": 1}')
    assert await transport.fetch_json("/api/v2/x") == {"ok": 1}
    assert len(tab.started) == 2


# -- back-off ---------------------------------------------------------------------------------------------


async def test_captcha_spaces_the_next_requests_and_warns(chrome, caplog):
    t = fast(BrowserTransport(Settings(backoff=1), port=chrome.port))
    t._SLOW_FOR = 300.0
    tab = chrome.tab()
    answers = iter([Resp(ct="text/html", text=CHALLENGE)] + [Resp(text="{}")] * 3)

    def route(args):
        if not tab.started[:-1]:
            tab.captcha, tab.solve_after = "slider", 2
        return next(answers)

    chrome.routes["/api/v2/x"] = route
    try:
        with caplog.at_level(logging.WARNING, logger="qwen_proxy.browser"):
            await t.fetch_json("/api/v2/x")          # challenged, solved, sent again
            started = time.monotonic()
            await t.fetch_json("/api/v2/x")
            await t.fetch_json("/api/v2/x")
        assert time.monotonic() - started >= 1.8     # two gaps of 1 s
        assert any("spacing Qwen requests 1 s apart" in r.getMessage() for r in caplog.records)
    finally:
        await t.close()


async def test_two_lost_requests_start_the_back_off_one_does_not(chrome, transport, caplog):
    transport._SLOW_FOR = 300.0
    tab = chrome.tab()
    chrome.routes["/api/v2/x"] = lambda args: (
        Resp(stall=True, on_start=reload_of(tab)) if len(tab.started) % 2 else Resp(text="{}"))
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.browser"):
        await transport.fetch_json("/api/v2/x")
        assert transport._slow_until == 0.0
        await transport.fetch_json("/api/v2/x")
    assert transport._slow_until > time.monotonic()
    assert any("reloaded twice" in r.getMessage() for r in caplog.records)


async def test_no_back_off_when_it_is_off(chrome):
    t = fast(BrowserTransport(Settings(backoff=0), port=chrome.port))
    t._SLOW_FOR = 300.0
    try:
        t._note_trouble("captcha")
        assert t._slow_until == 0.0
    finally:
        await t.close()


# -- the page helper ------------------------------------------------------------------------------------------


def test_helper_is_non_enumerable_and_keeps_no_window_state():
    js = browser_mod._HELPER_JS
    assert "Object.defineProperty(window, '__qpxCall'" in js and "enumerable: false" in js
    assert "window.__qpxState =" not in js and "delete window.__qpxState" in js
    assert "window.__qpxCall = " not in js
