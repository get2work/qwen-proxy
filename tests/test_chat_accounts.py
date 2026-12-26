"""The Qwen chats tab with several accounts (server/chat_accounts.py, GET /ui/api/chats?account=, POST /ui/api/chats/prune with
``account``): each chat goes only with the login of the account that made it, no Chrome is started for it, and one account's
trouble is not another's. The real routes, client, BrowserTransport and login check over fake Chromes (account_fakes). Not here:
Qwen's real answers."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from types import SimpleNamespace

import pytest

from account_fakes import ID_A, ID_B, LoginChrome, browser_account, configure, fast_browsers, local
from fakes import FAKE_OWNER
from qwen_proxy import accounts, cdp, chats, projects
from qwen_proxy.account_runtime import DEFAULT_WEB, RUNTIMES
from qwen_proxy.apikey import account_id
from qwen_proxy.browser import RUNNING_ONLY, BrowserTransport
from qwen_proxy.chat_cache import CACHE
from qwen_proxy.chat_log import CHATS, ChatRecord
from qwen_proxy.client import QwenClient
from qwen_proxy.errors import TransportError
from qwen_proxy.server import chat_accounts
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import Settings, set_settings
from test_b_browser import CHALLENGE, Resp, quiet_captcha  # noqa: F401 (autouse fixture)
from test_integration_chat import FakeQwen, fresh_state, jwt, qwen_sse  # noqa: F401 (autouse fixture)

BATCH = chats.BATCH_DELETE_PATH
OK = {"success": True, "data": {"status": True}}
OLD = 30 * 86400
GONE_ID = "browser-cccccccccccc"


def record(account: str | None, count: int = 1, age: float = OLD) -> list[str]:
    ids = [str(uuid.uuid4()) for _ in range(count)]
    for chat_id in ids:
        at = time.time() - age
        owner = accounts.known_login(account) if account in (ID_A, ID_B) else FAKE_OWNER
        CHATS.add(ChatRecord(chat_id, account, None, None, "t", "qwen4-max", at, at, owner=owner))
    return ids


def left() -> set[str]:
    return {r.id for r in CHATS.records()}


def batches(chrome) -> list[list[str]]:
    return [json.loads(a["body"])["ids"] for a in chrome.requests("batch_delete")]


@pytest.fixture
async def world(monkeypatch):
    """The default account (FakeQwen), and "work" and "home", each signed in to a running fake Chrome."""
    fast_browsers(monkeypatch)
    monkeypatch.setattr(chats, "PAUSE", 0)
    CACHE.clear()
    set_settings(Settings(chat_title="", update_check=False, project_header=True))
    monkeypatch.setattr(DEFAULT_WEB.switches, "logged_in", None)
    started = []

    async def launch(**kwargs):
        started.append(kwargs["port"])
        raise TransportError("a Chrome was started")

    monkeypatch.setattr(cdp, "launch_chrome", launch)
    default = FakeQwen(json_routes={("POST", BATCH): OK})
    backend = QwenClient(default)
    async with LoginChrome("a") as chrome_a, LoginChrome("b") as chrome_b:
        for chrome in (chrome_a, chrome_b):
            chrome.add_tab("https://chat.qwen.ai/")
            chrome.routes[BATCH] = Resp(text=json.dumps(OK))
        configs = (browser_account(ID_A, "work", chrome_a.port), browser_account(ID_B, "home", chrome_b.port))
        configure(*configs)
        for config, chrome in zip(configs, (chrome_a, chrome_b)):
            accounts.check_login(config, chrome.email)  # as their first request, which made the chats, did
        app = create_app(backend_factory=lambda: backend)
        async with local(app) as http:
            yield SimpleNamespace(http=http, app=app, default=default, a=chrome_a, b=chrome_b, configs=configs, started=started)
        await RUNTIMES.close()
    CACHE.clear()


async def shown(world, account: str | None = "all", **more) -> dict:
    return (await world.http.get("/ui/api/chats", params={**({} if account is None else {"account": account}), **more})).json()


async def prune(world, ids: list[str], account: str | None, *, http=None, **more):
    http = http or world.http
    token = (await http.get("/ui/api/session")).json()["token"]
    return await http.post("/ui/api/chats/prune", headers={"X-QP-Token": token, "Sec-Fetch-Site": "same-origin"},
                           json={"ids": ids, "confirm": f"DELETE {len(ids)}", **({} if account is None else {"account": account}), **more})


def sent_by_default(world) -> list:
    return [c["payload"]["ids"] for c in world.default.called("fetch_json") if c["path"] == BATCH]


# -- the list ---------------------------------------------------------------------------------------------------------


async def test_the_list_says_whose_each_chat_is_and_the_old_question_still_gets_the_old_answer(world):
    [mine], [work], [home], [gone] = record(None), record(ID_A), record(ID_B), record(GONE_ID)
    record("another-login")
    body = await shown(world)
    assert {c["id"]: (c["account"], c["prunable"]) for c in body["chats"]} == {
        mine: ("default", True), work: (ID_A, True), home: (ID_B, True), gone: (GONE_ID, False)}
    assert body["accounts"] == [
        {"id": "default", "label": "default", "chats": 1, "reason": None}, {"id": ID_A, "label": "work", "chats": 1, "reason": None},
        {"id": ID_B, "label": "home", "chats": 1, "reason": None}, {"id": GONE_ID, "label": None, "chats": 1, "reason": "removed"}]
    assert (body["total"], body["accounts_error"]) == (4, None)
    one = await shown(world, ID_A)
    assert [c["id"] for c in one["chats"]] == [work] and one["total"] == 1 and len(one["accounts"]) == 4
    assert [c["id"] for c in (await shown(world, ID_A, older_than="40d"))["chats"]] == []
    old = await shown(world, None)
    assert set(old) == {"chats", "total", "path"} and [c["id"] for c in old["chats"]] == [mine] and "account" not in old["chats"][0]
    assert world.started == [] and world.a.asked() == world.b.asked() == 0  # Qwen is asked nothing for a list


async def test_the_list_says_which_account_cannot_be_deleted_from_now(world):
    record(ID_A), record(ID_B)
    configure(world.configs[0], browser_account(ID_B, "home", world.b.port, enabled=False))
    world.a.alive = False
    reasons = {a["id"]: a["reason"] for a in (await shown(world))["accounts"]}
    assert reasons == {"default": None, ID_A: "closed", ID_B: "off"}
    world.a.alive = True
    RUNTIMES.web(world.configs[0]).switches.logged_in = False
    assert {a["id"]: a["reason"] for a in (await shown(world))["accounts"]}[ID_A] == "signed_out"


async def test_a_damaged_accounts_file_calls_no_account_removed(world):
    [mine], [work] = record(None), record(ID_A)
    accounts.accounts_path().write_text("{", encoding="utf-8")
    body = await shown(world)
    assert [c["id"] for c in body["chats"]] == [mine] and [a["id"] for a in body["accounts"]] == ["default"]
    assert "invalid JSON" in body["accounts_error"] and str(accounts.accounts_path().parent) not in body["accounts_error"]
    reply = await prune(world, [work], ID_A)
    assert reply.status_code == 503 and str(accounts.accounts_path().parent) not in reply.text and left() == {mine, work}


async def test_a_caller_who_may_not_use_the_accounts_sees_and_deletes_only_the_default_ones(world):
    [mine], [work] = record(None), record(ID_A)
    async with local(world.app, client=("192.168.1.3", 5)) as http:
        page = {"Sec-Fetch-Site": "same-origin"}
        body = (await http.get("/ui/api/chats", params={"account": "all"}, headers=page)).json()
        assert [c["id"] for c in body["chats"]] == [mine] and [a["id"] for a in body["accounts"]] == ["default"]
        assert "work" not in json.dumps(body) and ID_A not in json.dumps(body)
        assert (await http.get("/ui/api/chats", params={"account": ID_A}, headers=page)).status_code == 403
        assert (await prune(world, [work], ID_A, http=http)).status_code == 403
    assert left() == {mine, work} and batches(world.a) == []


# -- which login deletes what -----------------------------------------------------------------------------------------


async def test_each_chat_goes_with_the_login_of_the_account_that_made_it(world):
    mine, work, home = record(None, 2), record(ID_A, 2), record(ID_B, 2)
    for account, ids in (("default", mine), (ID_A, work), (ID_B, home)):
        assert (await prune(world, ids, account, older_than="7d")).json() == {
            "deleted": 2, "gone": 0, "failed": 0, "kept": 0, "errors": [], "stopped": None}
    assert (sent_by_default(world), batches(world.a), batches(world.b)) == ([mine], [work], [home])
    assert left() == set() and world.started == []


@pytest.mark.parametrize("account", [None, "default", ID_B])
async def test_a_chat_of_another_account_is_refused_with_the_whole_request(world, account):
    [work] = record(ID_A)
    [own] = record(ID_B if account == ID_B else None)
    reply = await prune(world, [own, work], account)
    assert reply.status_code == 400 and "nothing was deleted" in reply.json()["error"]["message"]
    assert (sent_by_default(world), batches(world.a), batches(world.b)) == ([], [], []) and left() == {own, work}


async def test_the_default_accounts_key_deletes_only_what_was_made_with_it(world):
    key = jwt()
    set_settings(Settings(chat_title="", update_check=False, api_key=key))
    [by_key], [by_tab], [work] = record(account_id(key)), record(None), record(ID_A)
    assert {c["id"] for c in (await shown(world))["chats"]} == {by_key, work}
    assert (await prune(world, [by_tab], "default")).status_code == 400
    assert (await prune(world, [work], ID_A)).json()["deleted"] == 1
    assert batches(world.a) == [[work]] and sent_by_default(world) == []
    assert key not in json.dumps([a for tab in world.a.tabs.values() for a in tab.started], default=str)


async def test_another_login_in_its_chrome_deletes_nothing(world):
    [work] = record(ID_A)
    tab = world.a.tab()
    tab.email, tab.token = "somebody@else.com", "another-token"
    body = (await prune(world, [work], ID_A)).json()
    assert body["stopped"] == {"reason": "wrong_login", "message": None} and body["deleted"] == 0 and body["errors"] == []
    assert batches(world.a) == [] and left() == {work}


async def test_nothing_is_deleted_while_it_is_not_known_which_login_the_account_has(world):
    """The login check would take whoever is signed in there now for the account's own."""
    [work] = record(ID_A)
    accounts._login_file(ID_A).unlink()
    assert (await prune(world, [work], ID_A)).json()["stopped"]["reason"] == "unchecked"
    assert batches(world.a) == [] and left() == {work} and accounts.known_login(ID_A) is None


async def test_another_login_that_comes_while_the_batch_waits_for_a_captcha_deletes_nothing(world):
    [work] = record(ID_A)
    tab = world.a.tab()

    async def swapped():
        tab.email, tab.token = "somebody@else.com", "another-token"

    answers = [Resp(text=json.dumps(OK), parked=True, on_start=swapped), Resp(text=json.dumps(OK))]
    world.a.routes[BATCH] = lambda args: answers.pop(0)
    tab.captcha, tab.solve_after = "puzzle", 6
    assert (await prune(world, [work], ID_A)).json()["stopped"]["reason"] == "wrong_login"
    assert len(answers) == 1 and left() == {work}  # the parked one was taken back, and none went out after it


@pytest.mark.parametrize(("says", "token", "reason"), [((500, {}), "t", "unchecked"), (None, None, "signed_out")])
async def test_a_sign_in_that_qwen_does_not_confirm_deletes_nothing(world, says, token, reason):
    [work] = record(ID_A)
    tab = world.a.tab()
    tab.says, tab.token = says, token
    assert (await prune(world, [work], ID_A)).json()["stopped"]["reason"] == reason
    assert batches(world.a) == [] and left() == {work}


async def test_a_chat_of_a_removed_account_can_only_be_forgotten(world):
    [work] = record(ID_A)
    configure(world.configs[1])
    reply = await prune(world, [work], ID_A)
    assert reply.status_code == 400 and "only be forgotten" in reply.json()["error"]["message"]
    assert batches(world.a) == [] and sent_by_default(world) == [] and left() == {work}
    token = (await world.http.get("/ui/api/session")).json()["token"]
    done = await world.http.post("/ui/api/chats/forget", headers={"X-QP-Token": token, "Sec-Fetch-Site": "same-origin"}, json={"ids": [work]})
    assert done.json() == {"forgotten": 1} and left() == set()


# -- no Chrome is started ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("used", [False, True])
async def test_a_chrome_that_is_not_open_is_not_started(world, used):
    [work], [home] = record(ID_A), record(ID_B)
    if used:
        assert (await prune(world, record(ID_A), ID_A)).json()["deleted"] == 1
    await world.a.crash()
    assert (await prune(world, [work], ID_A)).json()["stopped"] == {"reason": "closed", "message": None}
    assert (await prune(world, [home], ID_B)).json()["deleted"] == 1
    assert world.started == [] and left() == {work}


async def test_a_chrome_that_closes_during_the_deletion_is_not_started_again(world):
    ids = record(ID_A, 2)
    world.a.tab().captcha = "puzzle"  # holds the parked answer until the Chrome is gone
    world.a.routes[BATCH] = Resp(text=json.dumps(OK), parked=True, on_start=world.a.crash)
    body = (await prune(world, ids, ID_A)).json()
    assert body["stopped"]["reason"] == "closed" and world.started == [] and left() == set(ids)


async def test_the_default_accounts_chrome_is_not_started_either(world):
    [mine] = record(None)
    backend = QwenClient(BrowserTransport(Settings(), port=world.a.port))
    await world.a.crash()
    app = create_app(backend_factory=lambda: backend)
    async with local(app) as http:
        assert (await prune(world, [mine], "default", http=http)).json()["stopped"]["reason"] == "closed"
    await backend.close()
    assert world.started == [] and left() == {mine}


async def test_only_the_deletion_itself_may_not_start_a_chrome(world):
    owner = await chat_accounts.named(ID_A, CHATS.records())
    report, reason = await chat_accounts.delete(owner, record(ID_A), lambda ids: ids, None, lambda: None)
    assert len(report.deleted) == 1 and reason is None and not RUNNING_ONLY.get()


async def test_a_request_after_a_deletion_may_start_a_chrome_as_ever(world):
    await prune(world, record(ID_A), ID_A)
    await world.a.crash()
    await world.http.post("/v1/chat/completions", headers={"X-Qwen-Account": "work"}, json={"messages": [{"role": "user", "content": "hi"}]})
    assert set(world.started) == {world.a.port}


# -- one account's trouble --------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("answer", "reason", "message"), [
    (Resp(status=429, text="slow down"), "limit", "429"),
    (Resp(status=401, text="no"), "signed_out", "refused the login"),
    (Resp(ct="text/html", text=CHALLENGE), "captcha", "")])
async def test_what_stops_one_account_is_said_and_does_not_touch_the_other(world, answer, reason, message):
    work, home = record(ID_A, 3), record(ID_B, 3)
    world.a.routes[BATCH] = answer
    tab = world.a.tab()
    tab.captcha, tab.solve_after = ("puzzle", 6) if reason == "captcha" else (None, 0)
    body = (await prune(world, work, ID_A, older_than="7d")).json()
    assert body["stopped"]["reason"] == reason and message in body["stopped"]["message"] and body["deleted"] == 0
    assert body["errors"] == [f"stopped: {body['stopped']['message']}"]
    assert not [a for a in world.a.tab().started if a["method"] == "DELETE"], "none is tried one by one"
    assert (await prune(world, home, ID_B, older_than="7d")).json()["deleted"] == 3
    assert left() == set(work)


async def test_a_limit_among_single_deletions_ends_them_and_what_went_is_counted(world):
    first, second, third = record(ID_A, 3)
    world.a.routes[BATCH] = Resp(status=500, text="no")
    world.a.routes[f"/api/v2/chats/{first}"] = Resp(text=json.dumps(OK))
    world.a.routes[f"/api/v2/chats/{second}"] = Resp(status=429, text="slow down")
    body = (await prune(world, [first, second, third], ID_A)).json()
    assert (body["deleted"], body["failed"], body["stopped"]["reason"]) == (1, 0, "limit") and left() == {second, third}
    assert len([a for a in world.a.tab().started if a["method"] == "DELETE"]) == 2


# -- a chat in use ----------------------------------------------------------------------------------------------------


class Slow(FakeQwen):
    """Holds what ``at`` names until ``go``: the list of projects, or the reply."""

    def __init__(self, at: str, *replies) -> None:
        super().__init__(*replies, json_routes={("POST", BATCH): OK})
        self.at, self.asked, self.go, self.error = at, asyncio.Event(), asyncio.Event(), None
        self._chat_ids = iter(str(uuid.uuid4()) for _ in range(9))

    async def hold(self):
        self.asked.set()
        await self.go.wait()
        if self.error is not None:
            raise self.error

    async def fetch_json(self, path, payload=None, *, method="POST", token=None, before_send=None):
        if path.startswith("/api/v2/projects") and self.at == "projects":
            await self.hold()
            return {"success": True, "data": [{"id": "p-1", "name": "work"}]}
        return await super().fetch_json(path, payload, method=method, token=token, before_send=before_send)

    async def stream(self, path, payload, *, token=None):
        if self.at == "reply":
            await self.hold()
        async for chunk in super().stream(path, payload, token=token):
            yield chunk


def turn(chat_id: str | None, **more) -> dict:
    named = {} if chat_id is None else {"conversation_id": chat_id, "parent_id": "r0"}
    return {"model": "qwen4-max", "messages": [{"role": "user", "content": "hi"}], **named, **more}


@pytest.fixture
def slow(monkeypatch):
    monkeypatch.setattr(DEFAULT_WEB.switches, "logged_in", None)
    monkeypatch.setattr(projects, "PROJECTS", projects.ProjectRegistry())
    CACHE.clear()
    set_settings(Settings(chat_title="", update_check=False, project_header=True, projects_allowed=("work",)))
    return lambda at, *replies: (qwen := Slow(at, *replies), create_app(backend_factory=lambda client=QwenClient(qwen): client))


@pytest.mark.parametrize("how", ["done", "error", "cancelled", "stream"])
async def test_a_chat_named_by_a_request_that_waits_for_its_project_is_in_use_until_the_request_is_over(slow, how):
    qwen, app = slow("projects", qwen_sse("Hello"))
    busy, idle = record(None, 2)
    async with local(app) as http:
        running = asyncio.ensure_future(http.post("/v1/chat/completions", json=turn(busy, stream=how == "stream"),
                                                  headers={"X-Qwen-Project": "work"}))
        await asyncio.wait_for(qwen.asked.wait(), 60)
        assert CHATS.is_running(busy)
        assert (await prune(None, [busy, idle], None, http=http, older_than="7d")).json()["kept"] == 1
        assert left() == {busy}
        if how == "cancelled":
            running.cancel()
            with pytest.raises(asyncio.CancelledError):
                await running
        else:
            qwen.error = TransportError("lost") if how == "error" else None
            qwen.go.set()
            reply = await running
            assert (reply.status_code == 200) == (how != "error"), reply.text
        for _ in range(200):
            if not CHATS.is_running(busy):
                break
            await asyncio.sleep(0.01)
        assert not CHATS.is_running(busy) and not CHATS._running
        if how != "done" and how != "stream":
            assert (await prune(None, [busy], None, http=http, older_than="7d")).json()["deleted"] == 1


async def test_a_refused_request_holds_nothing(slow):
    qwen, app = slow("projects")
    [chat_id] = record(None)
    async with local(app) as http:
        reply = await http.post("/v1/chat/completions", json=turn(chat_id), headers={"X-Qwen-Account": "nobody"})
        assert reply.status_code == 400 and not CHATS._running


@pytest.mark.parametrize("named", [True, False])
async def test_a_selected_chat_that_is_answering_stays_also_a_new_one(slow, named):
    """The page's Delete at Qwen sends no age. An older caller gets the old keys but cannot delete a running chat either."""
    qwen, app = slow("reply", qwen_sse("Hello"))
    [idle] = record(None)
    [busy] = record(None) if named else [None]
    async with local(app) as http:
        running = asyncio.ensure_future(http.post("/v1/chat/completions", json=turn(busy)))
        await asyncio.wait_for(qwen.asked.wait(), 60)
        busy = busy or next(iter(left() - {idle}))
        body = (await prune(None, [busy, idle], "default", http=http)).json()
        assert (body["deleted"], body["kept"], body["stopped"]) == (1, 1, None) and left() == {busy}
        old = (await prune(None, [busy], None, http=http)).json()
        assert "kept" not in old and old["errors"] and left() == {busy}
        qwen.go.set()
        await running
    assert not CHATS._running
