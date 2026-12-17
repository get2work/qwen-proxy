"""Review 4 fixes on the destructive-call guard, through the REAL HttpTransport against a local aiohttp server
and through BrowserTransport on the fake DevTools page:

* only UUID-shaped chat ids are deleted, and ``batch_delete`` only with ``{"ids": [1..200 UUIDs]}``;
* other bulk endpoints (``DELETE`` of the projects/files/folders/memories roots, ``DELETE /projects/{id}``,
  ``POST /chats/archive/all``) are refused;
* a DELETE, or a POST to those endpoints, with non-ASCII, ``%u`` or invisible characters is refused.
"""

from __future__ import annotations

import json

import pytest

from qwen_proxy.contracts import refuse_delete_all, refuse_destructive
from qwen_proxy.errors import InvalidRequest
from qwen_proxy.http_transport import HttpTransport
from test_fix_chats_delete_all import GOOD_ID, browser, chrome, no_waf, server  # noqa: F401
from test_b_browser import quiet_captcha  # noqa: F401

BATCH = "/api/v2/chats/batch_delete"
ROUTE_WORDS = ["batch_delete", "archive", "new", "abcdefgh12", "chat-0001", GOOD_ID + "0", GOOD_ID[:-1], f"{{{GOOD_ID}}}"]
BAD_BODIES = [
    None, {}, {"ids": []}, {"ids": GOOD_ID}, {"ids": [GOOD_ID, "batch_delete"]}, {"ids": [GOOD_ID], "all": True},
    {"ids": [GOOD_ID] * 201}, {"ids": [None]}, {"ids": [GOOD_ID.replace("-", "")]}, {"chat_ids": [GOOD_ID]},
]
BULK = [
    ("DELETE", "/api/v2/projects/"), ("DELETE", "/api/v2/projects"), ("DELETE", "/api/v2/files/"),
    ("DELETE", "/api/v2/folders"), ("DELETE", "/api/v2/memories/"), ("DELETE", "/API/V2/Projects/"),
    ("DELETE", "/api/v2/projects/abcdefgh12"), ("DELETE", f"/api/v2/projects/{GOOD_ID}"),
    ("POST", "/api/v2/chats/archive/all"), ("PUT", "/api/v2/chats/archive/all"), ("POST", "/api/v2/chats/archive/all/"),
]
# Each of these is refused only by the "unmodelled character" rule (none is a bad id or a changed path otherwise).
UNMODELLED_DELETES = [
    "/api/v2/chats/abc-1234\u200b", "/api/v2/chats/abc-1234\ufeff", "/api/v2/chats/abc-1234\u00ad",
    "/api/v2/chats/abc-1234%u002e", "/api/v2/chats/abc-1234\uff0e", "/api/v2/chats/abc-1234\u00e9", "/api/v2/chats/abc-1234\u2060",
]
UNMODELLED_POSTS = [
    "/api/v2/chats/batch\u200b_delete", "/api/v2/chats/batch_delete\u2060", "/api/v2/chats/\uff42atch_delete",
    "/api/v2/chats/archive%u002fall", "/api/v2/chats/archive/\uff41ll", "/api/v2/chats/archive/al\u200bl",
    "/api/v2/chats/archive%252fall",
]


def batch_body(ids: list[str]) -> dict:
    return {"ids": ids}


def arrived(seen: list[tuple[str, str]]) -> list[tuple[str, str]]:
    return [s for s in seen if s != ("GET", "/")]  # the transport reads the FE version from / on start


# -- the rules themselves ----------------------------------------------------------------------------


@pytest.mark.parametrize("word", ROUTE_WORDS)
def test_only_a_uuid_chat_id_may_be_deleted(word):
    with pytest.raises(InvalidRequest, match="UUID"):
        refuse_destructive("DELETE", f"/api/v2/chats/{word}")
    refuse_destructive("DELETE", f"/api/v2/chats/{GOOD_ID}")
    refuse_destructive("DELETE", f"/api/v2/chats/{GOOD_ID.upper()}")  # case-insensitive
    refuse_destructive("POST", "/api/v2/chats/abcdefgh12", {"title": "x"})  # renaming keeps the looser rule


@pytest.mark.parametrize("body", BAD_BODIES, ids=[str(n) for n in range(len(BAD_BODIES))])
def test_a_batch_delete_needs_1_to_200_uuids(body):
    for sent in (body, json.dumps(body), json.dumps(body).encode()):
        with pytest.raises(InvalidRequest, match="batch delete"):
            refuse_destructive("POST", BATCH, sent)
    refuse_destructive("POST", BATCH, batch_body([GOOD_ID] * 200))
    refuse_destructive("POST", BATCH, f'{{"ids": ["{GOOD_ID}"]}}')


def test_a_duplicate_key_in_a_batch_body_is_refused():
    with pytest.raises(InvalidRequest, match="batch delete"):
        refuse_destructive("POST", BATCH, f'{{"ids": ["{GOOD_ID}"], "ids": ["{GOOD_ID}"]}}')


@pytest.mark.parametrize(("method", "path"), BULK)
def test_bulk_endpoints_are_refused(method, path):
    with pytest.raises(InvalidRequest):
        refuse_destructive(method, path, batch_body([GOOD_ID]))
    refuse_destructive("GET", path)  # reading is fine


@pytest.mark.parametrize(("method", "path"), [m for m in BULK if "{" not in m[1] and GOOD_ID not in m[1] and "abcdefgh12" not in m[1]])
def test_the_bulk_guard_also_holds_where_only_refuse_delete_all_runs(method, path):
    with pytest.raises(InvalidRequest, match="all of the account's"):
        refuse_delete_all(method, path)


@pytest.mark.parametrize("path", UNMODELLED_DELETES)
def test_a_delete_with_an_unmodelled_character_is_refused(path):
    refuse_delete_all("DELETE", "/api/v2/chats/abc-1234")  # control: the plain id passes this layer
    with pytest.raises(InvalidRequest):
        refuse_delete_all("DELETE", path)


@pytest.mark.parametrize("path", UNMODELLED_POSTS)
def test_a_post_to_a_bulk_endpoint_with_an_unmodelled_character_is_refused(path):
    with pytest.raises(InvalidRequest):
        refuse_destructive("POST", path, batch_body([GOOD_ID]))


@pytest.mark.parametrize("method", ["delete", "Delete", "DELETE ", " DELETE\t", "\uff24ELETE"])
def test_the_method_is_normalised(method):
    with pytest.raises(InvalidRequest):
        refuse_destructive(method, "/api/v2/projects/")
    with pytest.raises(InvalidRequest):
        refuse_destructive(method, "/api/v2/chats/batch_delete")


# -- the real HttpTransport ----------------------------------------------------------------------------


async def test_http_transport_sends_only_allowed_destructive_calls(server):
    base, seen = server
    transport = HttpTransport(base_url=base, waf_headers=no_waf)
    try:
        for word in ROUTE_WORDS:
            with pytest.raises(InvalidRequest):
                await transport.fetch_json(f"/api/v2/chats/{word}", method="DELETE", token="t")
            with pytest.raises(InvalidRequest):
                await transport.send_raw("DELETE", f"{base}/api/v2/chats/{word}")
        for body in BAD_BODIES:
            with pytest.raises(InvalidRequest):
                await transport.fetch_json(BATCH, body, method="POST", token="t")
            with pytest.raises(InvalidRequest):
                await transport.send_raw("POST", BATCH, body=json.dumps(body).encode())
        for method, path in BULK:
            with pytest.raises(InvalidRequest):
                await transport.fetch_json(path, batch_body([GOOD_ID]), method=method, token="t")
            with pytest.raises(InvalidRequest):
                await transport.send_raw(method, path)
        for path in UNMODELLED_DELETES:
            with pytest.raises(InvalidRequest):
                await transport.fetch_json(path, method="DELETE", token="t")
        for path in UNMODELLED_POSTS:
            with pytest.raises(InvalidRequest):
                await transport.fetch_json(path, batch_body([GOOD_ID]), token="t")
            with pytest.raises(InvalidRequest):
                await transport.send_raw("POST", path, body=json.dumps(batch_body([GOOD_ID])).encode())
        assert arrived(seen) == []
        # Controls: what qwen-proxy really sends still arrives.
        await transport.fetch_json(f"/api/v2/chats/{GOOD_ID}", method="DELETE", token="t")
        await transport.fetch_json(BATCH, batch_body([GOOD_ID, GOOD_ID.upper()]), token="t")
        await transport.send_raw("POST", BATCH, body=json.dumps(batch_body([GOOD_ID])).encode())
        await transport.fetch_json("/api/v2/projects/", method="GET", token="t")
    finally:
        await transport.close()
    assert arrived(seen) == [("DELETE", f"/api/v2/chats/{GOOD_ID}"), ("POST", BATCH), ("POST", BATCH),
                             ("GET", "/api/v2/projects/")]


async def test_http_transport_stream_is_guarded_too(server):
    base, seen = server
    transport = HttpTransport(base_url=base, waf_headers=no_waf)
    try:
        with pytest.raises(InvalidRequest):
            async for _ in transport.stream("/api/v2/chats/archive/all", {}):
                pass
        with pytest.raises(InvalidRequest):
            async for _ in transport.stream(BATCH, {"ids": ["batch_delete"]}):
                pass
    finally:
        await transport.close()
    assert arrived(seen) == []


# -- BrowserTransport on the fake DevTools page ----------------------------------------------------------


async def test_browser_transport_starts_only_allowed_destructive_calls(chrome, browser):
    tab = chrome.tab()
    for word in ROUTE_WORDS:
        with pytest.raises(InvalidRequest):
            await browser.fetch_json(f"/api/v2/chats/{word}", method="DELETE", token="t")
        with pytest.raises(InvalidRequest):  # past the public guard: the in-page start refuses it
            await browser._fetch_json(f"/api/v2/chats/{word}", None, "DELETE", "t")
    for body in BAD_BODIES:
        with pytest.raises(InvalidRequest):
            await browser.fetch_json(BATCH, body, token="t")
        with pytest.raises(InvalidRequest):
            await browser._fetch_json(BATCH, body, "POST", "t")
        with pytest.raises(InvalidRequest):  # raw bodies travel base64-encoded
            await browser.send_raw("POST", f"https://chat.qwen.ai{BATCH}", body=json.dumps(body).encode())
    for method, path in BULK:
        with pytest.raises(InvalidRequest):
            await browser._fetch_json(path, batch_body([GOOD_ID]), method, "t")
        with pytest.raises(InvalidRequest):
            await browser.send_raw(method, f"https://chat.qwen.ai{path}")
    for path in UNMODELLED_DELETES:
        with pytest.raises(InvalidRequest):
            await browser._fetch_json(path, None, "DELETE", "t")
    for path in UNMODELLED_POSTS:
        with pytest.raises(InvalidRequest):
            await browser._fetch_json(path, batch_body([GOOD_ID]), "POST", "t")
    assert tab.started == []
    await browser.fetch_json(f"/api/v2/chats/{GOOD_ID}", method="DELETE", token="t")  # controls
    await browser.fetch_json(BATCH, batch_body([GOOD_ID]), token="t")
    await browser.send_raw("POST", f"https://chat.qwen.ai{BATCH}", body=json.dumps(batch_body([GOOD_ID])).encode())
    assert [(a["method"], a["url"]) for a in tab.started] == [
        ("DELETE", f"https://chat.qwen.ai/api/v2/chats/{GOOD_ID}"),
        ("POST", f"https://chat.qwen.ai{BATCH}"), ("POST", f"https://chat.qwen.ai{BATCH}"),
    ]
