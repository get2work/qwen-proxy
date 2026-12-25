"""Choosing an account through the server: X-Qwen-Account, the account a chat belongs to, two Qwen Code accounts next to
the default one, and what /health, the request log and the timing line say. create_app over the real client, transport and
Qwen Code route; fake Chromes (account_fakes) and code_fakes' gateway."""

from __future__ import annotations

import json
import logging
import time
from functools import partial
from types import SimpleNamespace

import pytest
from aiohttp import web

from account_fakes import (
    CODE_A,
    CODE_B,
    HANGS,
    ID_A,
    ID_B,
    LoginChrome,
    browser_account,
    code_account,
    configure,
    fast_browsers,
    local,
    logins_lock_held,
    longest_stall,
)
from code_fakes import FakeQwenCode, json_of
from fakes import REFUSED
from qwen_proxy import accounts, cdp, relogin
from qwen_proxy.account_runtime import DEFAULT_WEB, RUNTIMES
from qwen_proxy.accounts import Group
from qwen_proxy.client import QwenClient
from qwen_proxy.code import auth as code_auth
from qwen_proxy.code import router
from qwen_proxy.server import eventlog
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import Settings, set_settings
from qwen_proxy.usage import USAGE
from test_b_browser import Resp, quiet_captcha  # noqa: F401 (autouse fixture)
from test_integration_chat import FakeQwen, fresh_state, jwt, qwen_sse  # noqa: F401 (autouse fixture)
from test_mcp_http import MODELS
from test_usage import ok
from test_usage_server import USE, UsageQwen
from test_wireguard_guard import PEER, PORT, ROOT, TUNNEL

HI = [{"role": "user", "content": "hi"}]
CHAT = "/v1/chat/completions"
QUOTA = {"error": {"code": "insufficient_quota", "message": "You've used up your weekly credits.",
                   "quota": {"member_type": "pro", "reset_at": time.time() + 3600}}}


def on(name: str, **more: str) -> dict[str, str]:
    return {"X-Qwen-Account": name, **more}


def refused(reply, status: int, code: str) -> str:
    assert (reply.status_code, reply.json()["error"]["code"]) == (status, code), reply.text
    return reply.json()["error"]["message"]


@pytest.fixture
async def world(monkeypatch):
    """The default account (FakeQwen) and "work" and "home", each signed in to a running fake Chrome."""
    fast_browsers(monkeypatch)
    set_settings(Settings(chat_title="", update_check=False))
    eventlog.REQUESTS.clear()

    async def no_launch(**kwargs):
        pytest.fail(f"launched a browser: {kwargs}")

    monkeypatch.setattr(cdp, "launch_chrome", no_launch)
    default = FakeQwen(*(qwen_sse("from the default account", rid=f"d{n}") for n in range(6)), json_routes=MODELS)
    backend = QwenClient(default)
    app = create_app(backend_factory=lambda: backend)
    async with LoginChrome("a") as chrome_a, LoginChrome("b") as chrome_b:
        for chrome in (chrome_a, chrome_b):
            chrome.add_tab("https://chat.qwen.ai/")
        configs = (browser_account(ID_A, "work", chrome_a.port), browser_account(ID_B, "home", chrome_b.port))
        configure(*configs)
        async with local(app) as http:
            yield SimpleNamespace(app=app, http=http, default=default, a=chrome_a, b=chrome_b, configs=configs)
        await RUNTIMES.close()


def sent(world) -> tuple[int, int, int]:
    return len(world.default.called("stream")), len(world.a.sent), len(world.b.sent)


async def ask(http, account: str | None = None, *, messages=HI, headers=None, **body):
    named = on(account) if account else {}
    return await http.post(CHAT, json={"messages": messages, **body}, headers=named | (headers or {}))


# -- the header ---------------------------------------------------------------------------------


async def test_the_header_picks_the_account_by_id_or_label_and_without_it_the_default_answers(world):
    for name, count in ((ID_A, (0, 1, 0)), ("Home", (0, 1, 1)), (None, (1, 1, 1)), ("default", (2, 1, 1))):
        assert (await ask(world.http, name)).status_code == 200
        assert sent(world) == count, name


@pytest.mark.parametrize(("name", "status", "code"), [
    ("nobody", 400, "unknown_account"), ("", 400, "unknown_account"), ("home", 403, "account_disabled")])
async def test_an_account_that_cannot_be_used_is_refused_on_every_endpoint_and_never_replaced(world, name, status, code):
    configure(world.configs[0], browser_account(ID_B, "home", world.b.port, enabled=False))
    http, headers = world.http, on(name)
    replies = [
        await http.post(CHAT, json={"messages": HI}, headers=headers),
        await http.post("/v1/completions", json={"prompt": "hi"}, headers=headers),
        await http.post("/v1/images/generations", json={"prompt": "hi"}, headers=headers),
        await http.post("/v1/videos/generations", json={"prompt": "hi"}, headers=headers),
        await http.post("/v1/audio/speech", json={"input": "hi"}, headers=headers),
        *[await http.get(path, headers=headers) for path in ("/v1/models", "/v1/usage", "/v1/audio/voices")],
    ]
    for reply in replies:
        refused(reply, status, code)
    assert sent(world) == (0, 0, 0) and world.default.calls == []


@pytest.mark.parametrize(("text", "said", "default"), [
    ('{"version": 1, "browser": [{"id": 5}]}', "id must be text", 200),   # surely no groups
    ("{", "invalid JSON", 503)])                                          # nobody knows: test_account_groups.py
async def test_a_broken_file_stops_the_added_accounts_and_the_default_only_if_it_may_have_groups(world, text, said, default):
    accounts.accounts_path().write_text(text, encoding="utf-8")
    assert said in refused(await ask(world.http, "work"), 503, "accounts_unreadable")
    assert (await ask(world.http)).status_code == default
    assert sent(world) == (int(default == 200), 0, 0)
    told = (await world.http.get("/health")).json()["accounts"]["error"]
    assert said in told and "accounts.json" in told and str(accounts.accounts_path().parent) not in told


async def test_the_header_may_be_sent_once(world):
    reply = await world.http.post(CHAT, json={"messages": HI},
                                  headers=[("X-Qwen-Account", "work"), ("X-Qwen-Account", "home")])
    refused(reply, 400, "invalid_request")
    assert sent(world) == (0, 0, 0)


@pytest.mark.parametrize(("client", "extra"), [
    ("192.168.1.3", {}), ("127.0.0.1", {"X-Forwarded-For": "192.168.1.3"})])
async def test_only_a_local_caller_may_choose(world, client, extra):
    async with local(world.app, client=(client, 5)) as http:
        refused(await ask(http, "work", headers=extra), 403, "account_forbidden")
        assert (await ask(http, headers=extra)).status_code == 200       # as before, without the header
    assert sent(world) == (1, 0, 0)


async def test_a_trusted_wireguard_peer_may_choose(world):
    set_settings(Settings(chat_title="", update_check=False, port=PORT, wireguard=TUNNEL))
    async with local(world.app, client=(PEER, 5), base=ROOT) as http:
        assert (await ask(http, "work")).status_code == 200
    assert sent(world) == (0, 1, 0)


async def test_an_api_key_and_an_account_are_never_mixed(world):
    key = jwt()
    refused(await ask(world.http, "work", headers={"Authorization": f"Bearer {key}"}), 409, "account_conflict")
    refused(await ask(world.http, "work", token=key), 409, "account_conflict")
    assert sent(world) == (0, 0, 0)
    # The dummy key every OpenAI client sends is not one.
    assert (await ask(world.http, "work", headers={"Authorization": "Bearer sk-local"})).status_code == 200


async def test_the_configured_api_key_is_the_default_accounts_only(world):
    key = jwt()
    set_settings(Settings(chat_title="", update_check=False, api_key=key))
    assert (await ask(world.http, "work")).status_code == 200
    everything = json.dumps([a for tab in world.a.tabs.values() for a in tab.started], default=str)
    assert key not in everything and world.default.calls == []


# -- chats and projects ------------------------------------------------------------------------------


async def test_a_chat_stays_on_the_account_it_was_made_on(world):
    mine = (await ask(world.http, "work")).json()["conversation_id"]
    assert (await ask(world.http, conversation_id=mine)).status_code == 200
    assert (await ask(world.http, "work", conversation_id=mine)).status_code == 200
    assert sent(world) == (0, 3, 0)
    for other in ("home", "default"):
        assert "belongs to account work" in refused(await ask(world.http, other, conversation_id=mine),
                                                     409, "account_conflict")
    configure(browser_account(ID_A, "work", world.a.port, enabled=False), world.configs[1])
    refused(await ask(world.http, conversation_id=mine), 403, "account_disabled")
    configure(world.configs[1])
    assert "was removed" in refused(await ask(world.http, conversation_id=mine), 400, "unknown_account")
    assert sent(world) == (0, 3, 0)


async def test_a_chat_of_the_default_account_does_not_move_to_another(world):
    theirs = (await ask(world.http)).json()["conversation_id"]
    refused(await ask(world.http, "work", conversation_id=theirs), 409, "account_conflict")
    assert (await ask(world.http, conversation_id=theirs)).status_code == 200
    assert sent(world) == (2, 0, 0)


async def test_the_same_conversation_on_two_accounts_is_two_chats(world):
    for name in ("work", "home", None):
        first = (await ask(world.http, name)).json()
        said = first["choices"][0]["message"]["content"]
        longer = [*HI, {"role": "assistant", "content": said}, {"role": "user", "content": "and then?"}]
        second = (await ask(world.http, name, messages=longer)).json()
        assert second["conversation_id"] == first["conversation_id"], name
    assert (len(world.a.created), len(world.b.created), len(world.default.called("create_chat"))) == (1, 1, 1)
    assert sent(world) == (2, 2, 2)


async def test_a_project_is_looked_up_on_the_account_that_answers(world):
    set_settings(Settings(chat_title="", update_check=False, project_header=True))
    for name in ("work", "home"):
        assert (await ask(world.http, name, headers={"X-Qwen-Project": "work"})).status_code == 200
    assert [c["project_id"] for c in (*world.a.created, *world.b.created)] == ["project-a", "project-b"]
    assert DEFAULT_WEB.projects.id_of("work") is None
    assert [RUNTIMES.web(c).projects.id_of("work") for c in world.configs] == ["project-a", "project-b"]


async def test_a_reset_card_is_spent_on_the_account_that_was_named(world):
    set_settings(Settings(allow_api_reset=True))
    mine, theirs = UsageQwen(), UsageQwen()
    for qwen, config in ((mine, world.configs[0]), (theirs, world.configs[1])):
        qwen.answers[USE] = ok(None)
        account = RUNTIMES.web(config)
        account._client = QwenClient(qwen, account=account)
    reply = await world.http.post("/v1/usage/reset", json={"grant_id": "g-1", "confirm": True}, headers=on("work"))
    assert reply.status_code == 200, reply.text
    assert len(mine.sent(USE)) == 1 and theirs.sent() == []
    assert RUNTIMES.web(world.configs[0]).usage.parts and not USAGE.parts
    assert not RUNTIMES.web(world.configs[1]).usage.parts


# -- what is reported ----------------------------------------------------------------------------------


async def test_health_the_request_log_and_the_timing_line_name_the_account_and_no_login(world, caplog):
    await ask(world.http, "work")
    row = eventlog.REQUESTS.recent()[0]
    assert (row.as_dict()["account"], row.as_dict()["account_label"]) == (ID_A, "work")
    assert f"account work ({ID_A})" in eventlog.timing_line(row)
    await ask(world.http)
    assert eventlog.REQUESTS.recent()[0].as_dict()["account"] == "default"

    body = await world.http.get("/health")
    work, home = body.json()["accounts"]["browser"]
    assert (work["id"], work["label"], work["started"], work["logged_in"]) == (ID_A, "work", True, True)
    assert (home["id"], home["started"]) == (ID_B, False)
    tab = world.a.tab()
    assert "@" not in json.dumps(body.json()["accounts"])
    assert tab.email not in body.text and tab.token not in body.text
    assert tab.email not in eventlog.mask(f"signed in as {tab.email}")


@pytest.mark.parametrize("path", ["/health", "/ui/api/status"])
async def test_who_the_accounts_are_is_only_for_callers_who_may_choose_one(world, path):
    configure(*world.configs, groups=(Group("office", (ID_A, ID_B), other_projects=True),))
    set_settings(Settings(chat_title="", update_check=False, rotate=True))
    assert (await ask(world.http)).status_code == 200                     # on an account of the group

    async def seen(client=("127.0.0.1", 5), **headers) -> dict:
        async with local(world.app, client=client) as http:
            reply = await http.get(path, headers=headers)
        assert reply.status_code == 200
        body = reply.json() if path == "/health" else reply.json()["health"]
        told = {name for name in ("accounts", "rotation") if name in body}
        for secret in ("office", ID_A, ID_B, '"work"', '"home"') if not told else ():
            assert secret not in reply.text
        assert (body["status"], body["service"]) == ("ok", "qwen-proxy") and body["captcha"]["pending"] is False
        return body

    here = await seen()
    assert {"accounts", "rotation"} <= here.keys()
    assert {"accounts", "rotation"} <= (await seen(**{"sec-fetch-site": "none"})).keys()  # an address typed into a browser
    for there in (await seen(("192.168.1.9", 5)), await seen(**{"x-forwarded-for": "192.168.1.9"})):
        assert here.keys() - there.keys() == {"accounts", "rotation"}     # everything else a monitor reads stays
    typed = {"sec-fetch-site": "none"}                                     # it may read, not choose an account
    refused(await ask(world.http, "work", headers=typed), 403, "account_forbidden")


async def test_a_refused_login_reaches_the_client_without_naming_it(world):
    await ask(world.http, "work")
    world.b.tab().email = world.a.tab().email
    message = refused(await ask(world.http, "home"), 409, "account_wrong_login")
    assert "same Qwen login as work" in message and "@" not in message
    world.a.tab().token = None
    refused(await ask(world.http, "work"), 401, "account_not_signed_in")
    assert sent(world) == (0, 1, 0)


async def test_a_login_check_that_hangs_sends_nothing_and_is_repeated_at_the_next_request(world, monkeypatch):
    world.a.tab().says = HANGS
    with monkeypatch.context() as short:
        short.setattr(relogin, "_ASK_TIMEOUT", 0.1)
        for _ in range(2):
            asked = world.a.asked()
            message = refused(await ask(world.http, "work"), 503, "account_login_unchecked")
            assert "Qwen did not say who is signed in (no answer)" in message and world.a.asked() > asked
    assert sent(world) == (0, 0, 0) and world.a.created == []
    world.a.tab().says = None
    assert (await ask(world.http, "work")).status_code == 200 and sent(world) == (0, 1, 0)


@pytest.mark.parametrize(("says", "status", "code", "signed_in", "words"), [
    ((200, REFUSED), 401, "account_not_signed_in", False, "no longer valid"),
    ((502, {}), 503, "account_login_unchecked", None, "(HTTP 502)")], ids=["over", "no answer"])
async def test_why_a_login_is_not_confirmed_reaches_the_client_health_and_the_dashboard(world, says, status, code, signed_in, words):
    world.a.tab().says = says
    message = refused(await ask(world.http, "work"), status, code)
    assert words in message and "@" not in message and world.a.tab().token not in message
    row = (await world.http.get("/health")).json()["accounts"]["browser"][0]
    shown = (await world.http.get("/ui/api/accounts")).json()["browser"][1]
    assert row["logged_in"] is shown["signed_in"] is signed_in
    assert row["login_problem"] == shown["login_problem"] and words in shown["login_problem"]
    world.a.tab().says = None                                              # nothing to restart: the next request asks again
    assert (await ask(world.http, "work")).status_code == 200 and sent(world) == (0, 1, 0)
    shown = (await world.http.get("/ui/api/accounts")).json()["browser"][1]
    assert (shown["signed_in"], shown["login_problem"]) == (True, None)


async def test_without_accounts_nothing_new_shows(world):
    configure()
    assert (await ask(world.http)).status_code == 200
    row = eventlog.REQUESTS.recent()[0]
    assert "account" not in row.as_dict() and "account" not in eventlog.timing_line(row)
    assert "accounts" not in (await world.http.get("/health")).json()
    refused(await ask(world.http, "work"), 400, "unknown_account")
    assert sent(world) == (1, 0, 0) and RUNTIMES._web == {} and RUNTIMES._code == {}


@pytest.mark.parametrize(("name", "body"), [("work", {}), ("code work", {"model": "code/qwen4-max"})], ids=["browser", "code"])
async def test_a_login_check_that_waits_for_another_process_does_not_stop_the_server(world, code, name, body):
    async with logins_lock_held():
        worst, reply = await longest_stall(ask(world.http, name, **body))
    assert "another qwen-proxy is checking a login" in refused(reply, 503, "accounts_unreadable")
    assert worst < 0.5, f"the event loop stood still for {worst:.2f} s"
    assert (await ask(world.http, name, **body)).status_code == 200


# -- Qwen Code -----------------------------------------------------------------------------------------


@pytest.fixture
async def code(world, monkeypatch):
    """Two Qwen Code accounts ("code work" with the browser account "work", "code alone" without one) and the
    default's, all logged in on one fake gateway that tells them apart by their token."""
    fake = FakeQwenCode()
    await fake.start()
    set_settings(Settings(chat_title="", update_check=False, code_mode="explicit"))
    default = fake.route()
    tokens = {"default": fake.log_in(default.auth).access_token}
    monkeypatch.setattr(router, "CODE", default)
    monkeypatch.setattr(code_auth, "CodeAuth", partial(code_auth.CodeAuth, base=fake.url()))
    monkeypatch.setattr(router, "CodeBackend", partial(router.CodeBackend, base=fake.url() + "/compatible-mode/v1"))
    configs = code_account(CODE_A, "code work", ID_A), code_account(CODE_B, "code alone")
    configure(*world.configs, *configs)
    for config in configs:
        tokens[config.id] = fake.log_in(RUNTIMES.choose(config.id).code.route.auth).access_token
    # Whose login each token is; "code work" and the browser account "work" are the same person.
    who = {tokens[CODE_A]: world.a.email, tokens[CODE_B]: "alone@example.com"}
    asked: list[str] = []
    gate = SimpleNamespace(down=False)

    async def userinfo(request, record):
        token = fake.bearer(record)
        asked.append(token)
        if gate.down:
            return web.json_response({"error": "server_error"}, status=503)
        return web.json_response({"sub": "u", "member_type": "pro", "email": who.get(token)})

    fake._userinfo = userinfo
    yield SimpleNamespace(fake=fake, default=default, tokens=tokens, configs=configs, who=who, asked=asked, gate=gate)
    await RUNTIMES.close()
    await default.close()
    await fake.close()


def used(code) -> list[str]:
    """Whose login each gateway request carried."""
    names = {f"Bearer {token}": name for name, token in code.tokens.items()}
    return [names[r["headers"]["Authorization"]] for r in code.fake.requests if r["path"].endswith("/chat/completions")]


async def test_each_code_account_sends_with_its_own_login(world, code):
    for name in ("code work", "code alone", None, "work"):               # "work" has "code work" linked to it
        reply = await ask(world.http, name, model="code/qwen4-max")
        assert reply.status_code == 200 and reply.headers["X-Qwen-Backend"] == "code"
    assert used(code) == [CODE_A, CODE_B, "default", CODE_A]
    assert sent(world) == (0, 0, 0)
    files = {config.path for config in code.configs} | {code.default.auth.path}
    assert len(files) == 3 and all(f.exists() for f in files)


async def test_a_code_accounts_limit_is_its_own(world, code):
    code.fake.chat = [json_of(QUOTA, 402)]
    assert (await ask(world.http, "code work", model="code/qwen4-max")).status_code == 429
    states = [RUNTIMES.choose(n).code.route.state for n in ("code work", "code alone", None)]
    assert [s.exhausted() for s in states] == [True, False, False]
    assert [s.requests for s in states] == [1, 0, 0]
    assert (await ask(world.http, "code alone", model="code/qwen4-max")).status_code == 200


def weekly(usage, left: float) -> None:
    usage.parts["agent"] = {"remaining_percent": left, "resets_at": None, "member_type": "pro", "low": None,
                            "low_credits": None}
    usage.read_at, usage.updated_at = usage._clock(), time.time()
    usage.parts_at["agent"] = usage.read_at


async def code_row(world, account_id: str) -> dict:
    rows = (await world.http.get("/health")).json()["accounts"]["code"]
    return next(row for row in rows if row["id"] == account_id)


async def test_the_weekly_percent_comes_from_the_linked_browser_account(world, code):
    set_settings(Settings(chat_title="", update_check=False, code_mode="prefer"))
    weekly(RUNTIMES.choose("work").web.usage, 80.0)
    weekly(USAGE, 5.0)
    assert (await ask(world.http, "work")).headers.get("X-Qwen-Backend") == "code"
    assert "X-Qwen-Backend" not in (await ask(world.http)).headers       # the default's 5 % is under the reserve
    assert used(code) == [CODE_A] and sent(world) == (1, 0, 0)


async def test_a_code_login_is_checked_at_first_use_and_once_per_token(world, code):
    assert (await code_row(world, CODE_A))["verified"] is False
    assert (await ask(world.http, "work")).status_code == 200            # a web turn (QWEN_CODE_MODE=explicit)
    assert code.asked == []
    for _ in range(3):
        assert (await ask(world.http, "code work", model="code/qwen4-max")).status_code == 200
    assert code.asked == [code.tokens[CODE_A]] and accounts.verified(CODE_A)
    assert (await code_row(world, CODE_A))["verified"] is True
    assert "@" not in json.dumps(await code_row(world, CODE_A))
    assert world.a.email not in eventlog.mask(f"signed in as {world.a.email}")


async def test_an_unverified_code_login_gets_nothing_of_the_linked_browser_account(world, code, monkeypatch):
    set_settings(Settings(chat_title="", update_check=False, code_mode="prefer", project_header=True))
    world.a.routes["/api/v2/projects/project-a"] = Resp(text=json.dumps({"success": True, "data": {
        "id": "project-a", "name": "work", "custom_instruction": "PRIVATE INSTRUCTION"}}))
    linked = RUNTIMES.choose("work")
    weekly(linked.web.usage, 80.0)
    code.gate.down = True
    assert "X-Qwen-Backend" not in (await ask(world.http, "work")).headers  # weekly % unknown: the web answers
    row = await code_row(world, CODE_A)
    assert (row["verified"], row["remaining_pct"]) == (False, None)
    project = {"X-Qwen-Project": "work"}
    for _ in range(2):                                                   # a code/ id is served, without the instruction
        reply = await ask(world.http, "work", model="code/qwen4-max", headers=project)
        assert reply.status_code == 200, reply.text
    assert "PRIVATE" not in json.dumps(code.fake.chat_bodies)
    assert len(code.asked) == 1                                          # a failed check is not repeated at every turn

    code.gate.down = False
    linked.code._retry_at = 0.0
    assert (await ask(world.http, "work")).headers.get("X-Qwen-Backend") == "code"
    assert (await code_row(world, CODE_A))["remaining_pct"] == 80.0
    assert (await ask(world.http, "work", model="code/qwen4-max", headers=project)).status_code == 200
    assert "PRIVATE" in json.dumps(code.fake.chat_bodies[-1])


@pytest.mark.parametrize("first", ["browser", "code"])
async def test_a_linked_pair_of_two_logins_is_refused_whichever_comes_first(world, code, first):
    set_settings(Settings(chat_title="", update_check=False, code_mode="prefer"))
    code.who[code.tokens[CODE_A]] = "stranger@example.com"
    weekly(RUNTIMES.choose("work").web.usage, 80.0)
    if first == "browser":
        await RUNTIMES.choose("work").web.client().transport.start()
        await RUNTIMES.choose("work").web.client().transport.fetch_json("/api/v2/projects/")
        message = refused(await ask(world.http, "code work", model="code/qwen4-max"), 409, "account_wrong_login")
        assert "linked browser account" in message and "@" not in message
        refused(await ask(world.http, "code work"), 409, "account_wrong_login")
        # The browser account itself is fine: its automatic turns stay on the web.
        assert "X-Qwen-Backend" not in (await ask(world.http, "work")).headers
        assert used(code) == [] and sent(world) == (0, 1, 0)
    else:
        accounts.check_login(code.configs[0], "stranger@example.com")
        code.gate.down = True                                            # so the web answers, and is refused
        message = refused(await ask(world.http, "work"), 409, "account_wrong_login")
        assert "linked Qwen Code account code work" in message and "@" not in message
        assert used(code) == [] and sent(world) == (0, 0, 0)
    assert (await code_row(world, CODE_A))["remaining_pct"] is None


async def test_two_code_accounts_with_one_login_are_refused_by_the_server_too(world, code):
    code.who[code.tokens[CODE_B]] = world.a.email
    assert (await ask(world.http, "code work", model="code/qwen4-max")).status_code == 200
    message = refused(await ask(world.http, "code alone", model="code/qwen4-max"), 409, "account_wrong_login")
    assert "same Qwen login as code work" in message and used(code) == [CODE_A]


async def test_logging_one_code_account_out_leaves_the_others(world, code):
    await RUNTIMES.choose("code work").code.route.auth.logout()
    reply = await ask(world.http, "code work", model="code/qwen4-max")
    assert reply.status_code == 401 and f"accounts login {CODE_A}" in reply.json()["error"]["message"]
    for name in ("code alone", None):
        assert (await ask(world.http, name, model="code/qwen4-max")).status_code == 200


async def test_a_missing_half_is_an_error_and_never_the_default_accounts(world, code):
    assert "no enabled Qwen Code account" in refused(await ask(world.http, "home", model="code/qwen4-max"),
                                                     400, "invalid_request")
    assert "without an enabled browser account" in refused(await ask(world.http, "code alone"), 400, "account_error")
    assert used(code) == [] and sent(world) == (0, 0, 0)


async def test_the_login_flows_are_apart_and_never_use_the_default_chrome(world, code):
    work, alone, default = (RUNTIMES.choose(n).code for n in ("code work", "code alone", None))
    assert len({id(c.flow) for c in (work, alone, default)}) == 3
    assert (work.flow.port, alone.flow.port, default.flow.port) == (world.a.port, 0, None)


async def test_code_tokens_are_masked_and_not_in_health(world, code, caplog):
    with caplog.at_level(logging.INFO):
        await ask(world.http, "code work", model="code/qwen4-max")
    token = code.tokens[CODE_A]
    health = await world.http.get("/health")
    assert [c["id"] for c in health.json()["accounts"]["code"]] == [CODE_A, CODE_B]
    assert "SECRET" not in health.text and token not in eventlog.mask(f"sent {token}")
    assert eventlog.REQUESTS.recent()[0].as_dict()["account"] == CODE_A
