"""POST /ui/api/chats/prune with ``older_than``: a chat used after the page chose it stays, however long the deletion waits
or takes. The real route, chat record, client and, for the captcha, BrowserTransport over test_b_browser's fake Chrome. Not
here: how the real page of chat.qwen.ai sends a parked request again."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from dataclasses import replace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from account_fakes import LoginChrome, local
from fakes import FAKE_OWNER
from qwen_proxy import chats
from qwen_proxy.chat_cache import CACHE
from qwen_proxy.chat_log import CHATS, ChatRecord
from qwen_proxy.client import QwenClient
from qwen_proxy.contracts import ChatRequest
from qwen_proxy.http_transport import HttpTransport
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import Settings, set_settings
from test_b_browser import CHALLENGE, Resp, quiet_captcha, transport  # noqa: F401 (fixtures)
from test_fix_chats_delete_all import no_waf
from test_integration_chat import FakeQwen, qwen_sse

BATCH = chats.BATCH_DELETE_PATH
OK = {"success": True, "data": {"status": True}}
OLD = 30 * 86400


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(chats, "PAUSE", 0)
    CACHE.clear()
    set_settings(Settings(chat_title=""))
    yield
    CACHE.clear()


@pytest.fixture
async def chrome():
    async with LoginChrome("someone") as fake:
        fake.add_tab("https://chat.qwen.ai/")
        yield fake


def record(count: int, age: float = OLD) -> list[str]:
    ids = [str(uuid.uuid4()) for _ in range(count)]
    for chat_id in ids:
        at = time.time() - age
        CHATS.add(ChatRecord(chat_id, None, None, None, "t", "qwen4-max", at, at, owner=FAKE_OWNER))
    return ids


async def prune(backend, ids: list[str], **more) -> dict:
    app = create_app(backend_factory=lambda: backend)
    async with local(app) as http:
        token = (await http.get("/ui/api/session")).json()["token"]
        answer = await http.post("/ui/api/chats/prune", headers={"X-QP-Token": token, "Sec-Fetch-Site": "same-origin"},
                                 json={"ids": ids, "confirm": f"DELETE {len(ids)}", **more})
    return answer.json()


def deletes(qwen: FakeQwen) -> list:
    """What went out to delete: the ids of each batch, or one id."""
    calls = [c for c in qwen.called("fetch_json") if c["path"] == BATCH or c["method"] == "DELETE"]
    return [c["payload"]["ids"] if c["path"] == BATCH else c["path"].rsplit("/", 1)[1] for c in calls]


def left() -> set[str]:
    return {r.id for r in CHATS.records()}


# -- a captcha --------------------------------------------------------------------------------------------------------


def batches(tab) -> list[list[str]]:
    return [json.loads(s["body"])["ids"] for s in tab.started if s["url"].endswith("batch_delete")]


async def test_a_chat_used_while_the_batch_waits_for_a_captcha_stays(chrome, transport):  # noqa: F811
    ids, tab = record(3), chrome.tab()

    async def used():
        CHATS.touch(ids[1])

    answers = [Resp(status=200, ct="text/html", text=CHALLENGE, on_start=used), Resp(text=json.dumps(OK))]
    chrome.routes[BATCH] = lambda args: answers.pop(0)
    tab.captcha, tab.solve_after = "puzzle", 6
    assert await prune(QwenClient(transport), ids, older_than="7d") == {"deleted": 2, "gone": 0, "failed": 0, "kept": 1, "errors": []}
    assert batches(tab) == [ids, [ids[0], ids[2]]]  # the first one the WAF refused before Qwen saw it
    assert left() == {ids[1]}


async def test_a_batch_parked_behind_a_captcha_is_taken_back_before_the_captcha_is_solved(chrome, transport):  # noqa: F811
    """The page sends such a request by itself as soon as the captcha is gone, too early to look whether a chat was used."""
    ids, tab = record(3), chrome.tab()
    waiting = []
    abort = tab.op_abort

    def aborted(args):
        waiting.append((args["id"], tab.captcha))
        return abort(args)

    tab.op_abort = aborted

    async def used():
        CHATS.touch(ids[1])

    answers = [Resp(text=json.dumps(OK), parked=True, on_start=used), Resp(text=json.dumps(OK))]
    chrome.routes[BATCH] = lambda args: answers.pop(0)
    tab.captcha, tab.solve_after = "puzzle", 6
    assert (await prune(QwenClient(transport), ids, older_than="7d"))["kept"] == 1
    assert batches(tab) == [ids, [ids[0], ids[2]]]
    assert waiting[0] == (next(s["id"] for s in tab.started if s["url"].endswith("batch_delete")), "puzzle")
    assert left() == {ids[1]}


async def test_even_without_the_field_a_parked_batch_is_taken_back_before_checking_the_login_again(chrome, transport):  # noqa: F811
    ids, tab = record(2), chrome.tab()
    chrome.routes[BATCH] = Resp(text=json.dumps(OK), parked=True)
    tab.captcha, tab.solve_after = "puzzle", 6
    assert await prune(QwenClient(transport), ids) == {"deleted": 2, "gone": 0, "failed": 0, "errors": []}
    assert batches(tab) == [ids, ids] and len(tab.aborted) == 1


async def test_a_wait_before_the_first_send_counts_too(chrome, transport, monkeypatch):  # noqa: F811
    """The tab's login, Qwen's anti-bot script or a back-off can hold the request before it ever leaves."""
    ids, tab = record(2), chrome.tab()
    chrome.routes[BATCH] = Resp(text=json.dumps(OK))
    pace = transport._pace

    async def held():
        CHATS.touch(ids[0])
        await pace()

    monkeypatch.setattr(transport, "_pace", held)
    assert (await prune(QwenClient(transport), ids, older_than="7d"))["kept"] == 1
    assert batches(tab) == [[ids[1]]]


# -- one by one -------------------------------------------------------------------------------------------------------


async def test_a_chat_used_between_two_single_deletions_stays():
    ids = record(3)

    def first(payload, token):
        CHATS.touch(ids[1])
        return OK

    path = "/api/v2/chats/{}".format
    qwen = FakeQwen(json_routes={("POST", BATCH): {"success": False, "status": 500, "raw": "no"},
                                 ("DELETE", path(ids[0])): first, ("DELETE", path(ids[1])): OK, ("DELETE", path(ids[2])): OK})
    assert await prune(QwenClient(qwen), ids, older_than="7d") == {"deleted": 2, "gone": 0, "failed": 0, "kept": 1, "errors": []}
    assert deletes(qwen) == [ids, ids[0], ids[2]]
    assert left() == {ids[1]}


async def test_a_chat_used_before_the_batch_is_sent_again_without_the_gone_ones_stays():
    ids = record(3)
    path = "/api/v2/chats/{}".format
    gone = {"success": False, "data": {"code": "Not_Found"}}
    answers = [gone, OK]

    def there(payload, token):
        CHATS.touch(ids[2])
        return {"success": True, "data": {"id": ids[1]}}

    qwen = FakeQwen(json_routes={("POST", BATCH): lambda payload, token: answers.pop(0),
                                 ("GET", path(ids[0])): gone, ("GET", path(ids[1])): there})
    assert await prune(QwenClient(qwen), ids, older_than="7d") == {"deleted": 1, "gone": 1, "failed": 0, "kept": 1, "errors": []}
    assert deletes(qwen) == [ids, [ids[1]]]


# -- a running turn ---------------------------------------------------------------------------------------------------


class Held(FakeQwen):
    """Its replies wait until ``go`` is set."""

    def __init__(self, *replies) -> None:
        super().__init__(*replies, json_routes={("POST", BATCH): OK})
        self._chat_ids = iter(str(uuid.uuid4()) for _ in range(9))
        self.asked, self.go = asyncio.Event(), asyncio.Event()

    async def stream(self, path, payload, *, token=None):
        self.asked.set()
        await self.go.wait()
        async for chunk in super().stream(path, payload, token=token):
            yield chunk


def ask(*texts: str, **more) -> dict:
    roles = ("user", "assistant")
    return {"model": "qwen4-max", "messages": [{"role": roles[n % 2], "content": t} for n, t in enumerate(texts)], **more}


@pytest.mark.parametrize("how", ["named", "continued"])
async def test_a_chat_with_a_turn_running_counts_as_used(how):
    """Its last use is written only when the turn ends."""
    qwen = Held(qwen_sse("Hello"), qwen_sse("Again", rid="resp-2"))
    backend = QwenClient(qwen)
    async with local(create_app(backend_factory=lambda: backend)) as http:
        if how == "named":
            busy, idle = record(2)
            turn = ask("hi", conversation_id=busy, parent_id="resp-0")
        else:
            qwen.go.set()
            busy = (await http.post("/v1/chat/completions", json=ask("hi"))).json()["conversation_id"]
            CHATS.remove([busy])  # a record that is only changed takes the later use from the file
            [idle] = record(1)
            CHATS.add(replace(CHATS.get(idle), id=busy))
            qwen.go.clear()
            qwen.asked.clear()
            turn = ask("hi", "Hello", "and now?")
        running = asyncio.ensure_future(http.post("/v1/chat/completions", json=turn))
        await asyncio.wait_for(qwen.asked.wait(), 60)
        assert time.time() - CHATS.get(busy).last_used > OLD - 60
        assert (await prune(backend, [busy, idle], older_than="7d"))["kept"] == 1
        assert deletes(qwen) == [[idle]]
        qwen.go.set()
        assert (await running).json()["conversation_id"] == busy
    assert not CHATS.is_running(busy) and time.time() - CHATS.get(busy).last_used < 60


async def test_a_turn_that_is_given_up_no_longer_holds_its_chat():
    [chat_id] = record(1)
    qwen = Held(qwen_sse("Hello"))
    events = QwenClient(qwen).create_chat(ChatRequest(model="qwen4-max", messages=[{"role": "user", "content": "hi"}],
                                                      conversation_id=chat_id, parent_id="resp-0"))
    reading = asyncio.ensure_future(anext(events))
    await asyncio.wait_for(qwen.asked.wait(), 60)
    assert CHATS.is_running(chat_id)
    reading.cancel()
    with pytest.raises(asyncio.CancelledError):
        await reading
    await events.aclose()
    assert not CHATS.is_running(chat_id)


# -- the field --------------------------------------------------------------------------------------------------------


async def test_all_used_sends_nothing_and_without_the_field_all_go_as_before():
    ids = record(2, age=3600)
    qwen = FakeQwen(json_routes={("POST", BATCH): OK})
    assert await prune(QwenClient(qwen), ids, older_than="7d") == {"deleted": 0, "gone": 0, "failed": 0, "kept": 2, "errors": []}
    assert deletes(qwen) == [] and left() == set(ids)
    assert await prune(QwenClient(qwen), ids) == {"deleted": 2, "gone": 0, "failed": 0, "errors": []}


@pytest.mark.parametrize("bad", ["", "7", "soon", 7, False, ["7d"]])
async def test_an_age_that_cannot_be_read_deletes_nothing(bad):
    ids = record(1)
    qwen = FakeQwen(json_routes={("POST", BATCH): OK})
    assert "older_than" in (await prune(QwenClient(qwen), ids, older_than=bad))["error"]["message"]
    assert deletes(qwen) == [] and left() == set(ids)


async def test_the_transport_without_a_browser_looks_before_it_sends_too():
    seen = []

    async def handler(request: web.Request) -> web.Response:
        seen.append((await request.json())["ids"])
        return web.json_response(OK)

    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", handler)
    async with TestServer(app, host="127.0.0.1") as server:
        plain = HttpTransport(base_url=str(server.make_url("")).rstrip("/"), waf_headers=no_waf)
        ids = record(2)
        try:
            report = await chats.delete_chats(plain, ids, token="t", unused=lambda wanted: [i for i in wanted if i != ids[0]])
        finally:
            await plain.close()
    assert (report.kept, report.deleted, seen) == ([ids[0]], [ids[1]], [[ids[1]]])
