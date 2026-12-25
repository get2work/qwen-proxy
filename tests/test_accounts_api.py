"""The dashboard's account routes (server/accounts_api.py, account_changes.py) and GET /ui/api/usage/estimate: what they
answer, that a running server uses a change at once, and what nobody is told. create_app with one fake Qwen per account
(test_moving.py's world), and test_accounts_server's fake Chromes where a tab matters. accounts.json, its lock and sends.db are
real files."""

from __future__ import annotations

import json
import logging
import re
import time

import pytest

from account_fakes import CODE_A, ID_A, ID_B, browser_account, code_account, configure, local, longest_stall
from qwen_proxy import accounts
from qwen_proxy.account_runtime import RUNTIMES
from qwen_proxy.accounts import DEFAULT, Group
from qwen_proxy.chat_log import CHATS, ChatRecord
from qwen_proxy.client import QwenClient
from qwen_proxy.errors import ModelQuotaExhausted, QuotaExhausted, TransportError, UploadQuotaExhausted
from qwen_proxy.send_log import SENDS
from qwen_proxy.server import eventlog
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import Settings, set_settings
from qwen_proxy.usage import USAGE
from test_accounts_server import ask as ask_chrome, world as chromes  # noqa: F401  (fixture)
from test_b_browser import quiet_captcha  # noqa: F401  (autouse fixture)
from test_integration_chat import FakeQwen, qwen_sse
from test_model_limit import captured, soon_ms
from test_moving import ID_C, ask, fresh, said, use, web, world  # noqa: F401  (fixtures: world, fresh is autouse)
from test_send_log import Clock, send, usage

HOUR = 3600.0
COUNTED = re.compile(r"Counted from what went through qwen-proxy since (\d\d \w+ )?\d\d:\d\d, compared with 3 earlier times this limit was "
                     r"reached\. Use on Qwen's website is not included, and the figure assumes that Qwen has not changed the limit\.")
URL = "/ui/api/accounts"
GROUP = {"browser": [ID_A, ID_B], "code": [], "projects": ["app"], "other_projects": False}
TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")


async def change(http, method: str, path: str, body: dict | None = None, **headers: str):
    token = (await http.get("/ui/api/session")).json()["token"]
    return await http.request(method, f"{URL}{path}", json=body,
                              headers={"X-QP-Token": token, "Sec-Fetch-Site": "same-origin"} | headers)


async def shown(http, **headers: str) -> dict:
    reply = await http.get(URL, headers=headers)
    assert reply.status_code == 200, reply.text
    return reply.json()


def chat(number: int, project: str, account: str | None) -> None:
    CHATS.add(ChatRecord(f"{number:08d}-0000-4000-8000-000000000000", account, None, project, "SECRET TITLE", "qwen4-max", 1.0, 1.0))


# -- reading ---------------------------------------------------------------------------------------------------


async def test_without_accounts_json_only_the_defaults_are_there():
    set_settings(Settings())
    backend = QwenClient(FakeQwen())
    async with local(create_app(backend_factory=lambda: backend)) as http:
        body = await shown(http)
    assert body == {
        "configured": False, "error": None,
        "rotation": {"on": True, "captcha": "never", "order": "list", "return": False,
                     "events": ["chat_limit", "model_limit", "upload_limit", "code_quota"]},
        "browser": [{"id": "default", "label": "default", "default": True, "enabled": True, "group": None, "running": None,
                     "signed_in": None, "login_problem": None, "limits": [], "signin": None}],
        "code": [{"id": "default", "label": "default", "default": True, "enabled": True, "group": None, "logged_in": False,
                  "verified": None, "linked_browser": "default", "weekly_left_pct": None, "limits": [], "signin": None}],
        "groups": [], "moves": []}
    assert not accounts.accounts_path().exists() and not SENDS.path.exists()


async def test_what_the_accounts_know_of_themselves_is_shown(world):  # noqa: F811
    configure(browser_account(ID_A, "one", 9301), browser_account(ID_B, "two", 9302, enabled=False),
              code_account(CODE_A, "one code", ID_A),
              groups=(Group("office", (ID_B, ID_A), (CODE_A,), ("app",)), Group("rest", (DEFAULT,), other_projects=True)))
    use(rotate_order="least_used", rotate_return=True, rotate_captcha="wait")
    back, met = time.time() + 7200, time.time()
    account = web(ID_A)
    account.usage.note_chat_limit(QuotaExhausted("SECRET SENTENCE", recovers_at=back))
    account.usage.note_model_limit(ModelQuotaExhausted("x", model="qwen4-max", recovers_at=None))
    account.usage.note_upload_limit(UploadQuotaExhausted("x", recovers_at=back))
    account.captcha.begin()
    account.captcha.block(600, "300")
    account.switches.logged_in = True
    code = RUNTIMES.choose(CODE_A).code.route
    code.state.exhausted_until, code.state.cooldown_until = back, back + 60
    USAGE.parts["agent"] = {"remaining_percent": 12.0, "resets_at": "2026-12-28T02:00:00+02:00"}
    USAGE.parts_at["agent"] = USAGE._clock()
    calls = [list(qwen.calls) for qwen in (world.default, world.a, world.b)]

    body = await shown(world.http)
    assert body["rotation"] | {"events": 0} == {"on": True, "captcha": "wait", "order": "least_used", "return": True, "events": 0}
    default, one, two = body["browser"]
    assert (default["group"], one["group"], two["group"]) == ("rest", "office", "office")
    assert (one["signed_in"], one["running"], two["enabled"], two["limits"]) == (True, None, False, [])
    limits = {row["kind"]: row for row in one["limits"]}
    assert set(limits) == {"chat", "model", "upload", "captcha", "block"}
    assert [limits[k]["until"] is None for k in ("chat", "model", "upload", "captcha", "block")] == [False, True, False, True, False]
    assert limits["model"]["model"] == "qwen4-max" and limits["chat"]["model"] is None
    for row in one["limits"]:
        assert set(row) == {"kind", "model", "since", "until"} and TIME.fullmatch(row["since"])
        assert abs(accounts_time(row["since"]) - met) < 60
    mine, linked = body["code"]
    assert mine["weekly_left_pct"] == 12.0
    assert mine["limits"] == [{"kind": "reserve", "model": None, "since": None, "until": "2026-12-28T00:00:00Z"}]
    assert (linked["id"], linked["linked_browser"], linked["logged_in"], linked["verified"], linked["weekly_left_pct"]) == (
        CODE_A, ID_A, False, False, None)                                              # the link counts once it is confirmed
    assert [(row["kind"], accounts_time(row["until"])) for row in linked["limits"]] == [
        ("code_quota", int(back)), ("code_rate", int(back + 60))]
    assert body["groups"][0] == {"name": "office", "browser": [ID_B, ID_A], "code": [CODE_A], "projects": ["app"],
                                 "other_projects": False}
    assert calls == [qwen.calls for qwen in (world.default, world.a, world.b)] and "SECRET" not in json.dumps(body)


def accounts_time(iso: str) -> float:
    from datetime import datetime

    return datetime.fromisoformat(iso).timestamp()


async def test_since_is_when_the_limit_was_met_first(world):  # noqa: F811
    state, start = web(ID_A).usage, time.time()
    now = start
    state._wall = lambda: now
    for later in (0, 1000):
        now = start + later
        state.note_chat_limit(QuotaExhausted("x", recovers_at=start + HOUR))
        state.note_model_limit(ModelQuotaExhausted("x", model="qwen4-max", recovers_at=start + HOUR))
    assert [since for _, _, since, _ in state.limits()] == [start, start]
    now = start + 2 * HOUR
    assert state.limits() == []
    state.note_chat_limit(QuotaExhausted("x", recovers_at=None))
    state.note_model_limit(ModelQuotaExhausted("x", model="qwen4-max", recovers_at=None))
    assert [since for _, _, since, _ in state.limits()] == [now, now]                   # another one


async def test_a_chrome_in_use_is_running_and_one_nobody_used_is_not_asked(chromes):  # noqa: F811
    assert (await ask_chrome(chromes.http, "work")).status_code == 200
    asked = len(chromes.b.tabs)
    _, work, home = (await shown(chromes.http))["browser"]
    assert (work["running"], work["signed_in"], home["running"], home["signed_in"]) == (True, True, None, None)
    assert ID_B not in RUNTIMES._web and len(chromes.b.tabs) == asked
    text = json.dumps(await shown(chromes.http))
    assert "@" not in text and chromes.a.tab().token not in text and str(accounts.accounts_path().parent) not in text


async def test_a_move_is_listed_with_its_reason(world):  # noqa: F811
    world.a.replies, world.b.replies = [captured(soon_ms()), ], [qwen_sse("b")]
    assert said(await ask(world, model="qwen4-max-thinking")) == "b"
    [move] = (await shown(world.http))["moves"]
    assert TIME.fullmatch(move.pop("time")) and re.fullmatch("[0-9a-f]{12}", move.pop("request_id"))
    assert move == {"route": "web", "model": "qwen4-max", "from": ID_A, "to": ID_B, "reason": "model_limit", "note": None}
    eventlog.REQUESTS.recent()[0].moves[:] = [{"from": DEFAULT, "to": CODE_A, "event": "code_quota", "ms": 5, "route": "code"}]
    assert (await shown(world.http))["moves"][0]["route"] == "code"


async def test_a_chrome_a_turn_did_not_find_is_not_running(world):  # noqa: F811
    world.a.replies, world.b.up, world.b.start_error = [captured(soon_ms())], False, TransportError("no browser found")
    assert (await ask(world)).status_code == 429
    assert [row["running"] for row in (await shown(world.http))["browser"]] == [None, None, False, None]


@pytest.mark.parametrize("text", ["{", '{"version": 1, "browser": [{"id": "jane@example.com"}]}', "elsewhere"])
async def test_a_file_that_cannot_be_used_is_said_without_its_path(world, text):  # noqa: F811
    if text == "elsewhere":
        text = json.dumps({"version": 1, "browser": [
            {"id": i, "label": label, "profile": str(accounts.accounts_path().parent / "mine"), "port": port, "custom_path": True}
            for i, label, port in ((ID_A, "one", 9301), (ID_B, "two", 9302))]})
    accounts.accounts_path().write_text(text, encoding="utf-8")
    body = await shown(world.http)
    assert body["configured"] is True and "accounts.json" in body["error"] and [b["id"] for b in body["browser"]] == [DEFAULT]
    refused = await change(world.http, "PUT", "/groups/x", GROUP)
    assert refused.status_code == 409 and accounts.accounts_path().read_text(encoding="utf-8") == text
    for said_ in (body["error"], refused.json()["error"]["message"]):
        assert str(accounts.accounts_path().parent) not in said_ and "\\" not in said_ and "@" not in said_


@pytest.mark.parametrize("where", ["label", "field"])
async def test_an_address_in_a_file_edited_by_hand_is_in_no_answer_and_not_in_the_log(world, where, caplog):  # noqa: F811
    caplog.set_level(logging.DEBUG)
    doc = json.loads(accounts.accounts_path().read_text(encoding="utf-8"))
    doc["browser"][0]["label" if where == "label" else "jane.doe@example.com"] = "jane.doe@example.com"
    accounts.accounts_path().write_text(json.dumps(doc), encoding="utf-8")
    replies = [await change(world.http, "PUT", "/groups/office", GROUP), await change(world.http, "DELETE", "/groups/office"),
               await change(world.http, "PATCH", f"/{ID_B}", {"label": "x"})]
    assert [reply.status_code for reply in replies] == [409] * 3
    said_ = [reply.json()["error"]["message"] for reply in replies] + [(await shown(world.http))["error"]]
    assert len(set(said_)) == 1 and "qwen-proxy accounts list" in said_[0]
    assert "request failed: 409" in caplog.text and "jane" not in caplog.text + "".join(said_)


async def test_an_address_typed_as_a_name_is_told_to_whoever_typed_it_and_not_to_the_log(world, caplog):  # noqa: F811
    caplog.set_level(logging.DEBUG)
    typed = "jane.doe@example.com"
    replies = [await change(world.http, "PATCH", f"/{ID_A}", {"label": typed}),
               await change(world.http, "PUT", "/groups/office", GROUP | {"browser": [typed]})]
    for reply in replies:
        assert reply.status_code == 400 and typed in reply.json()["error"]["message"]
    logged = [record.getMessage() for record in caplog.records if record.name.startswith("qwen_proxy")]
    assert sum("request failed: 400" in text for text in logged) == 2 and not [text for text in logged if "jane" in text]


# -- changing ----------------------------------------------------------------------------------------------------


async def test_a_new_group_is_used_by_the_next_request(world):  # noqa: F811
    assert (await change(world.http, "DELETE", "/groups/office")).json()["groups"] == []
    world.default.replies = [qwen_sse("default")]
    assert said(await ask(world)) == "default"
    reply = await change(world.http, "PUT", "/groups/private%20use", {
        "browser": [ID_B, ID_A, ID_B], "code": [], "projects": [], "other_projects": True})
    assert reply.status_code == 200 and "notice" not in reply.json()
    assert reply.json()["groups"] == [{"name": "private use", "browser": [ID_B, ID_A], "code": [], "projects": [],
                                       "other_projects": True}]
    world.b.replies = [qwen_sse("b")]
    assert said(await ask(world)) == "b"
    # The same name in another case is the same group, and what is sent is all of it.
    reply = await change(world.http, "PUT", "/groups/PRIVATE%20USE", GROUP)
    assert reply.json()["groups"] == [{"name": "private use", **GROUP}]
    assert accounts.load().groups == (Group("private use", (ID_A, ID_B), projects=("app",)),)


async def test_a_label_and_an_account_switched_off_work_at_once(world):  # noqa: F811
    world.b.replies = [qwen_sse("b")]
    reply = await change(world.http, "PATCH", f"/{ID_A}", {"enabled": False, "label": " desk "})
    row = reply.json()["browser"][1]
    assert (row["id"], row["label"], row["enabled"]) == (ID_A, "desk", False)
    assert "stays open until qwen-proxy stops" in reply.json()["notice"]                 # its client was in use
    answer = await ask(world)
    assert said(answer) == "b" and world.a.calls == []
    reply = await change(world.http, "PATCH", f"/{ID_A}", {"enabled": True})
    world.a.replies = [qwen_sse("a")]
    assert "notice" not in reply.json() and said(await ask(world)) == "a"


async def test_chats_that_stay_behind_are_said_and_never_named(world):  # noqa: F811
    configure(*accounts.load().browser, groups=(Group("office", (ID_A,), projects=("site",)),))
    for number, (project, account) in enumerate([("App", None), ("app", ID_C), ("app", ID_A), ("site", ID_A)]):
        chat(number, project, account)
    said_ = (await change(world.http, "PUT", "/groups/office", GROUP)).json()["notice"]
    assert said_.startswith("2 recorded chats of app are on accounts outside the group and stay there")
    assert "1 recorded chat of site is not on the default account and stays there" in said_            # it left the group
    assert "SECRET" not in said_
    # Nothing changes for them: nothing to say.
    assert "notice" not in (await change(world.http, "PUT", "/groups/office", GROUP | {"browser": [ID_B, ID_A]})).json()
    said_ = (await change(world.http, "DELETE", "/groups/office")).json()["notice"]
    assert said_.startswith("2 recorded chats of app are not on the default account and stay there")
    for number in range(5):
        chat(10 + number, f"p{number}", ID_C)
    said_ = (await change(world.http, "PUT", "/groups/rest", GROUP | {"other_projects": True})).json()["notice"]
    assert "The same goes for" in said_ and said_.count("recorded chat") == 4


@pytest.mark.parametrize(("method", "path", "body", "status", "text"), [
    ("PUT", "/groups/x", {"browser": [ID_A]}, 400, "is missing"),
    ("PUT", "/groups/x", GROUP | {"browser": "all"}, 400, "must be a list of text"),
    ("PUT", "/groups/x", GROUP | {"other_projects": 1}, 400, "true or false"),
    ("PUT", "/groups/x", GROUP | {"name": "y"}, 400, "not a field"),
    ("PUT", "/groups/x", GROUP, 400, "already in group office"),
    ("PUT", "/groups/office", GROUP | {"browser": ["browser-dddddddddddd"]}, 400, "no browser account"),
    ("PUT", "/groups/office", GROUP | {"browser": ["one"]}, 400, "no browser account"),
    ("PUT", "/groups/office", GROUP | {"projects": ["a/b"]}, 400, "cannot contain /"),
    ("PUT", "/groups/me@home", GROUP | {"browser": []}, 400, "1-40 letters"),
    ("PUT", "/groups/default", GROUP | {"browser": []}, 400, "1-40 letters"),
    ("DELETE", "/groups/x", None, 409, "no group 'x'"),
    ("PATCH", f"/{ID_A}", {}, 400, "nothing to change"),
    ("PATCH", f"/{ID_A}", {"port": 9400}, 400, "only label and enabled"),
    ("PATCH", f"/{ID_A}", {"enabled": "no"}, 400, "true or false"),
    ("PATCH", f"/{ID_A}", {"label": "TWO"}, 400, "account 'TWO' already has this label"),
    ("PATCH", f"/{ID_A}", {"label": "me@home"}, 400, "1-40 letters"),
    ("PATCH", f"/{ID_A}", {"label": "C:\\temp"}, 400, "1-40 letters"),
    ("PATCH", f"/{ID_A}", {"label": "a /b"}, 400, "1-40 letters"),
    ("PATCH", f"/{ID_A}", {"label": "/" + "x" * 50}, 400, "1-40 letters"),
    ("PUT", "/groups/c:%5Cx", GROUP | {"browser": []}, 400, "1-40 letters"),
    ("DELETE", "/groups/c:%5C" + "x" * 50, None, 409, "no group"),
    ("PATCH", "/default", {"label": "mine"}, 400, "default account"),
    ("PATCH", "/one", {"label": "mine"}, 409, "no account 'one'")])
async def test_a_refused_change_says_why_and_changes_nothing(world, method, path, body, status, text):  # noqa: F811
    before = accounts.accounts_path().read_bytes()
    reply = await change(world.http, method, path, body)
    assert (reply.status_code, reply.json()["error"]["type"]) == (status, "invalid_request_error"), reply.text
    assert text in reply.json()["error"]["message"] and accounts.accounts_path().read_bytes() == before


async def test_a_notice_keeps_the_spelling_of_a_label(world):  # noqa: F811
    configure(*accounts.load().browser, code_account(CODE_A, "one code", ID_A))
    said_ = (await change(world.http, "PUT", "/groups/office", GROUP)).json()["notice"]
    assert said_ == "The group lacks one code, the same Qwen login as one."


async def test_a_change_does_not_read_the_chats_again_on_the_loop(world, monkeypatch):  # noqa: F811
    """Several thousand chats take 30 ms to read, and another thread must not do it: the record belongs to the loop."""
    configure(*accounts.load().browser, groups=(Group("office", (ID_A,), projects=("site",)),))
    chat(1, "app", ID_C)
    monkeypatch.setattr(CHATS, "records", lambda: pytest.fail("chats.json was read"))
    assert (await change(world.http, "PUT", "/groups/office", GROUP)).json()["notice"].startswith("1 recorded chat of app")


async def test_a_command_that_holds_the_file_stops_only_the_change(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(accounts, "_LOCK_WAIT", 0.6)
    with accounts.changing():
        worst, reply = await longest_stall(change(world.http, "PUT", "/groups/office", GROUP))
        assert (await world.http.get(URL)).status_code == 200                             # reading waits for nobody
    assert reply.status_code == 409 and "nothing was changed, try again" in reply.json()["error"]["message"]
    assert worst < 0.4 and str(accounts.accounts_path().parent) not in reply.text


async def test_two_changes_at_once_are_both_kept(world):  # noqa: F811
    import asyncio

    replies = await asyncio.gather(*[change(world.http, "PUT", f"/groups/g{n}", GROUP | {"browser": [], "projects": [f"p{n}"]})
                                     for n in range(6)])
    assert {r.status_code for r in replies} == {200} and {g.name for g in accounts.load().groups} == {"office", *(f"g{n}" for n in range(6))}


async def test_somebody_who_may_not_use_the_accounts_learns_and_changes_nothing(world):  # noqa: F811
    world.a.replies, world.b.replies = [captured(soon_ms())], [qwen_sse("b")]
    await ask(world)
    before = accounts.accounts_path().read_bytes()
    seen = []
    async with local(world.app, client=("192.168.1.9", 5)) as there:
        seen.append(await there.get(URL))
        for method, path, body in (("PUT", "/groups/office", GROUP), ("DELETE", "/groups/office", None),
                                   ("PATCH", f"/{ID_A}", {"enabled": False})):
            reply = await change(there, method, path, body)
            assert reply.status_code == 403 and reply.json()["error"]["code"] == "account_forbidden"
            seen.append(reply)
        estimate = await there.get("/ui/api/usage/estimate")
        assert estimate.status_code == 200 and estimate.json()["rows"] == []
        send(SENDS)
        history = await there.get("/ui/api/usage/history")
        assert [(a["account"], a["label"]) for a in history.json()["accounts"]] == [(DEFAULT, None)]
        seen.append(history)
        configure()
        assert (await there.get(URL)).json() == seen[0].json()                            # the same without any accounts
    for reply in (*seen, estimate):
        assert not [word for word in ("office", ID_A, ID_B, '"one"') if word in reply.text]
    configure(browser_account(ID_A, "one", 9301))
    assert before != accounts.accounts_path().read_bytes()


# -- GET /ui/api/usage/estimate ------------------------------------------------------------------------------------


@pytest.fixture
def clock(monkeypatch) -> Clock:
    moved = Clock()
    monkeypatch.setattr(SENDS, "clock", moved)
    monkeypatch.setattr(SENDS, "_next_prune", {})
    return moved


def three_periods(clock: Clock, account: str) -> None:
    """Four limits with 12, 14 and 16 sends between them, then 6."""
    clock.now -= 3 * 86400
    for count in (3, 12, 14, 16, 6):
        for _ in range(count):
            clock.now += 600
            send(SENDS, account=account, usage=usage(100_000, 10))
        if count != 6:
            clock.now += 60
            send(SENDS, ModelQuotaExhausted("x", recovers_at=clock.now + 4 * HOUR), account=account)
            clock.now += 4 * HOUR
    assert SENDS.flush(60)                                                            # a reader waits 10 s for a slow disk


async def test_the_estimate_is_a_range_from_the_real_record(world, clock):  # noqa: F811
    three_periods(clock, ID_A)
    began = clock.now - 3000 - 600
    send(SENDS, account=ID_B)
    send(SENDS, account="browser-eeeeeeeeeeee")                                           # it was removed
    send(SENDS, account="api-key")
    send(SENDS, account=ID_A, model="CRIMSON MODEL")
    body = (await world.http.get("/ui/api/usage/estimate")).json()
    assert body["recording"] is True and TIME.fullmatch(body["since"]) and set(body) == {"recording", "since", "rows"}
    one, two = body["rows"]
    assert abs(accounts_time(one.pop("period_start")) - began) <= 601
    assert COUNTED.fullmatch(one.pop("reason"))
    assert one == {"account": ID_A, "route": "web", "model": "qwen4-max", "sends": 6, "prompt_tokens": 600_000,
                   "tokens_complete": True, "periods": 3, "limit": {"sends": [12, 17], "prompt_tokens": [1_100_000, 1_700_000]},
                   "used_pct": [35, 55], "at_least": False, "confidence": "low"}
    assert (two["account"], two["limit"], two["used_pct"], two["confidence"], two["prompt_tokens"], two["tokens_complete"]) == (
        ID_B, None, None, "none", None, False)


async def test_the_estimate_without_and_with_a_broken_record(world):  # noqa: F811
    assert (await world.http.get("/ui/api/usage/estimate")).json() == {"recording": True, "since": None, "rows": []}
    assert not SENDS.path.exists()
    SENDS.path.write_bytes(b"not a database " * 100)
    reply = await world.http.get("/ui/api/usage/estimate")
    assert reply.status_code == 502 and "cannot be read" in reply.text and str(SENDS.path.parent) not in reply.text


def test_the_command_prints_the_same_range(clock, capsys):
    from qwen_proxy import cli

    three_periods(clock, DEFAULT)
    assert cli.main(["usage", "history"]) == 0
    [line] = [line for line in capsys.readouterr().out.splitlines() if "share of its limit used" in line]
    assert line.startswith("    share of its limit used: about 35-55 % (low confidence): Counted from ") and COUNTED.search(line)


def running() -> dict:
    [row] = [r for r in SENDS.estimates()["rows"] if r["account"] == DEFAULT]
    return row


def test_after_an_hour_without_any_send_the_share_is_a_least_one_and_any_account_ends_the_silence(clock, capsys):
    from qwen_proxy import cli

    three_periods(clock, DEFAULT)
    assert running()["used_pct"] == [35, 55]
    for _ in range(2):                                                                 # another account and route at work
        clock.now += 0.6 * HOUR
        send(SENDS, account=CODE_A, route="code")
    assert running()["used_pct"] == [35, 55]
    clock.now += 1.2 * HOUR                                                            # nothing, up to now
    assert (running()["used_pct"], running()["at_least"]) == ([35, 100], True)
    send(SENDS)
    clock.now += 1
    row = running()
    assert (row["used_pct"], row["at_least"], row["sends"], row["limit"]["sends"]) == ([35, 100], True, 7, [12, 17])
    assert COUNTED.match(row["reason"]) and re.search(r"qwen-proxy recorded nothing from .+ to .+, so more can be used\.$", row["reason"])
    assert cli.main(["usage", "history"]) == 0
    assert "    share of its limit used: at least 35 % (low confidence): Counted from what " in capsys.readouterr().out


def test_a_clock_set_back_is_told_as_long_as_the_period_lasts(clock):
    three_periods(clock, DEFAULT)
    clock.now -= 3 * HOUR
    assert "clock was set back" in running()["reason"]                                  # nothing sent since
    for _ in range(3):
        clock.now += 60
        send(SENDS)
    row = running()
    assert row["used_pct"] is None and "clock was set back" in row["reason"] and row["period_start"] <= clock.now and row["sends"] >= 6
    clock.now += 3.2 * HOUR                                                            # past the latest row again
    send(SENDS)
    assert "clock was set back" in running()["reason"]


def test_a_least_share_while_the_record_is_off(clock):
    three_periods(clock, DEFAULT)
    set_settings(Settings(send_log=False))
    assert SENDS.estimates()["recording"] is False and "Messages are not recorded now" in running()["reason"]
    assert (running()["used_pct"], running()["at_least"]) == ([35, 100], True)
