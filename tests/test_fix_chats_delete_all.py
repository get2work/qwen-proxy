"""Review 3 fix: no id or URL trick reaches ``DELETE /api/v2/chats/`` (Qwen deletes EVERY chat for it).

The reviewer's ids (``%2e``, ``%2E``, ``.\\t``, ``\\n.``) passed ``chat_path`` and the old guard, and
yarl/aiohttp and Chrome's fetch() then normalised them to the collection path. Here they go through the
REAL HttpTransport against a local aiohttp server, and through BrowserTransport on the fake DevTools page.
"""

from __future__ import annotations

import json
import logging

import pytest
from aiohttp import web

from fakes import FakeTransport
from qwen_proxy import chats
from qwen_proxy.browser import BrowserTransport
from qwen_proxy.chat_log import ChatLog, ChatRecord
from qwen_proxy.contracts import completion_path, refuse_delete_all, request_url, tts_path
from qwen_proxy.errors import InvalidRequest
from qwen_proxy.http_transport import HttpTransport
from qwen_proxy.settings import Settings
from test_b_browser import FakeChrome, fast, quiet_captcha  # noqa: F401

REVIEWER_IDS = ["%2e", "%2E", ".\t", "\n."]
MORE_IDS = ["%2e%2e", ".%2e", "%252e", "%2f", "%2F..", ";", "x\n", "abcdefgh/..", "abcdefgh\\..", "abcdefgh;x",
            "%20", " ", "", ".", "..", "abcdefgh?x", "abcdefgh#x", "short"]
BAD_IDS = REVIEWER_IDS + MORE_IDS
# Those that, as a raw path, address the chat list or change under normalisation (the rest are just bad ids).
TRICK_IDS = [cid for cid in BAD_IDS if cid not in ("short", "abcdefgh?x", "abcdefgh#x")]
GOOD_ID = "0b6c2a3e-1f7a-4c8e-9d2b-5a1e3f4c6d7e"


async def no_waf() -> dict[str, str]:
    return {}


@pytest.fixture
async def server():
    seen: list[tuple[str, str]] = []

    async def handler(request: web.Request) -> web.Response:
        seen.append((request.method, request.raw_path))
        if request.method == "POST":  # batch_delete fails: the one-by-one fallback is what the reviewer hit
            return web.json_response({"success": False, "data": {"code": "Bad_Request"}})
        return web.json_response({"success": True, "data": {"status": True}})

    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}", seen
    await runner.cleanup()


# -- the id check -------------------------------------------------------------------------------------


@pytest.mark.parametrize("bad", BAD_IDS)
async def test_only_plain_chat_ids_go_into_a_path(bad):
    with pytest.raises(InvalidRequest, match="not a Qwen chat id"):
        chats.chat_path(bad)
    for build in (completion_path, tts_path):
        with pytest.raises(InvalidRequest):
            build(bad)
    qwen = FakeTransport()
    with pytest.raises(InvalidRequest):
        await chats.rename_chat(qwen, bad, "title", token=None)
    with pytest.raises(InvalidRequest):
        await chats.delete_chats(qwen, [GOOD_ID, bad], token=None)  # the batch id list too
    assert qwen.calls == []
    assert chats.chat_path(GOOD_ID) == f"/api/v2/chats/{GOOD_ID}"


def test_the_record_loader_drops_bad_ids_with_a_warning(tmp_path, caplog):
    path = tmp_path / "chats.json"
    items = [{"id": cid, "last_used": 1.0} for cid in [*REVIEWER_IDS, GOOD_ID]]
    path.write_text(json.dumps({"version": 1, "chats": items}), encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.chat_log"):
        assert [r.id for r in ChatLog(path).records()] == [GOOD_ID]
    assert any("not a Qwen chat id" in r.getMessage() and "'%2e'" in r.getMessage() for r in caplog.records)
    assert ChatRecord.from_json({"id": "%2e"}) is None
    log = ChatLog(path, flush_every=0)
    log.add(ChatRecord("%2E", None, None, None, None, "m", 1.0, 1.0))
    assert [r.id for r in log.records()] == [GOOD_ID]


# -- the guard judges the normalised URL ---------------------------------------------------------------


@pytest.mark.parametrize("path", [
    *(f"/api/v2/chats/{cid}" for cid in TRICK_IDS),
    *(f"https://chat.qwen.ai/api/v2/chats/{cid}" for cid in REVIEWER_IDS),
    "/api/v2/chats/?page=1", "/api/v2/chats/%2e?x=1", "/api/v2/chats/abcdefgh/%2e%2e", "/api/v2/chats/abcdefgh/../",
    "/api/v2/chats%2f", "/api/v2/chats/\t", "\t/api/v2/chats/ ", "/api/v2/x/../chats/", "/api/v2/%63hats/",
])
def test_a_delete_that_normalises_to_the_chat_list_is_refused(path):
    with pytest.raises(InvalidRequest, match="all of the account's Qwen chats"):
        refuse_delete_all("DELETE", path)
    with pytest.raises(InvalidRequest):
        request_url("DELETE", path)
    request_url("GET", "/api/v2/chats/?page=1")  # only DELETE is guarded


def test_a_plain_chat_delete_is_allowed_and_sent_as_is():
    for target in (f"/api/v2/chats/{GOOD_ID}", f"https://chat.qwen.ai/api/v2/chats/{GOOD_ID}"):
        refuse_delete_all("DELETE", target)
        assert str(request_url("DELETE", target)) == f"https://chat.qwen.ai/api/v2/chats/{GOOD_ID}"


# -- the real HttpTransport -----------------------------------------------------------------------------


async def test_http_transport_never_sends_delete_of_the_chat_list(server):
    base, seen = server
    transport = HttpTransport(base_url=base, waf_headers=no_waf)
    try:
        for cid in BAD_IDS:
            with pytest.raises(InvalidRequest):
                await chats.delete_chats(transport, [cid], token="t")
        for cid in TRICK_IDS:
            with pytest.raises(InvalidRequest):
                await transport.fetch_json(f"/api/v2/chats/{cid}", method="DELETE", token="t")
            with pytest.raises(InvalidRequest):  # the lowest send path is guarded too
                await transport.send_raw("DELETE", f"/api/v2/chats/{cid}")
            with pytest.raises(InvalidRequest):
                await transport.send_raw("DELETE", f"{base}/api/v2/chats/{cid}")
        assert not [s for s in seen if s[0] == "DELETE"]
        report = await chats.delete_chats(transport, [GOOD_ID], token="t")  # control: a real delete arrives
    finally:
        await transport.close()
    assert report.deleted == [GOOD_ID]
    assert [s for s in seen if s[0] == "DELETE"] == [("DELETE", f"/api/v2/chats/{GOOD_ID}")]


# -- BrowserTransport on the fake DevTools page ----------------------------------------------------------


@pytest.fixture
async def chrome():
    async with FakeChrome() as fake:
        fake.add_tab("https://chat.qwen.ai/c/abc")
        yield fake


@pytest.fixture
async def browser(chrome):
    t = fast(BrowserTransport(Settings(), port=chrome.port))
    yield t
    await t.close()


async def test_browser_transport_never_starts_delete_of_the_chat_list(chrome, browser):
    for cid in BAD_IDS:
        with pytest.raises(InvalidRequest):
            await chats.delete_chats(browser, [cid], token="t")
    for cid in TRICK_IDS:
        with pytest.raises(InvalidRequest):
            await browser.fetch_json(f"/api/v2/chats/{cid}", method="DELETE", token="t")
        with pytest.raises(InvalidRequest):  # past the public guard: the in-page start refuses it
            await browser._fetch_json(f"/api/v2/chats/{cid}", None, "DELETE", "t")
        with pytest.raises(InvalidRequest):
            await browser.send_raw("DELETE", f"https://chat.qwen.ai/api/v2/chats/{cid}")
    tab = chrome.tab()
    assert not [a for a in tab.started if a["method"] == "DELETE"]
    await browser.fetch_json(f"/api/v2/chats/{GOOD_ID}", method="DELETE", token="t")  # control
    assert [a["url"] for a in tab.started if a["method"] == "DELETE"] == [f"https://chat.qwen.ai/api/v2/chats/{GOOD_ID}"]


async def test_the_page_gets_the_normalised_absolute_url(chrome, browser):
    tab = chrome.tab()
    await browser.fetch_json("/api/v2/x/%2e/y\t", method="GET")
    assert tab.started[-1]["url"] == "https://chat.qwen.ai/api/v2/x/y"
    signed = "https://bucket.oss.example/a.png?Signature=ab%2Fc%3D&x=a+b"
    await browser.send_raw("PUT", signed, body=b"x")
    assert tab.started[-1]["url"] == signed  # another host keeps its exact (signed) bytes
