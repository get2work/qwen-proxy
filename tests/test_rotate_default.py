"""QWEN_PROXY_ROTATE is on without being set. Who has one account notices nothing: the same requests, run once with no setting and
once with rotation off, must give the same answers, the same messages to Qwen, the same /health and the same log. Who has a group
with two accounts moves without a setting, and does not after an explicit 0. Over create_app, the real client, chat cache and
moves, with one fake Qwen per account. Not here: a real limit or captcha of Qwen's; the captcha code itself (test_moving_captcha,
"alone")."""

from __future__ import annotations

import json
import logging
import re
import tempfile
import time
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from account_fakes import CODE_A, CODE_B, ID_A, ID_B, browser_account, code_account, configure, local
from conftest import _reset_process_state
from qwen_proxy import captcha, rotation
from qwen_proxy.account_runtime import DEFAULT_WEB, RUNTIMES
from qwen_proxy.accounts import DEFAULT, Group
from qwen_proxy.breaker import BREAKER, Breaker
from qwen_proxy.captcha import block_error
from qwen_proxy.chat_cache import CACHE
from qwen_proxy.chat_log import CHATS
from qwen_proxy.client import QwenClient
from qwen_proxy.errors import CaptchaRequired
from qwen_proxy.projects import PROJECTS
from qwen_proxy.send_log import SENDS
from qwen_proxy.server import app as app_module
from qwen_proxy.server import eventlog
from qwen_proxy.settings import Settings, load_settings, set_settings
from test_code_moving import asked, codes, left, out, runtime, says  # noqa: F401 (fixture: codes)
from test_code_moving import group as code_group
from test_code_moving import said as said_by_code
from test_handoff import NEWEST, Smart, past, with_an_open_call
from test_integration_chat import LOOKUP, qwen_sse
from test_moving import BOTH, ask, error, fresh, row, said, talk, web, world  # noqa: F401 (fixtures: world, fresh is autouse)

OFFICE = Group("office", (ID_A, ID_B), other_projects=True)
# Who has no second enabled account in a group: the groups (None: no accounts.json at all), who is off, and who answers.
WHO = {
    "no accounts": (None, (), "default"),
    "no group": ((), (), "default"),
    "a group of one": ((Group("office", (ID_A,), other_projects=True),), (), "a"),
    "the second is off": ((OFFICE,), (ID_B,), "a"),
    "two groups of one": ((Group("office", (ID_A,), other_projects=True), Group("home", (ID_B,), projects=("x",))), (), "a"),
}
BACKUP = {"fallback_models": "qwen3.8-max"}
SMALLER = {"fallback_models": "qwen3.7-plus"}
WHAT = {"plain": {}, "chat limit": BACKUP, "model limit": {}, "backup model": BACKUP, "smaller backup model": SMALLER, "too long": {},
        "captcha": {"rotate_captcha": "wait"}, "block": {"rotate_on": "chat_limit,block"}}
NOISE = re.compile(r"chatcmpl-[0-9a-f]+|call_[0-9A-Za-z]+|\b[0-9a-f]{8}-[0-9a-f-]{27}\b|\b[0-9a-f]{32}\b|\d{4}-\d\d-\d\d[T ]\d\d:\d\d\S*|"
                   r"\b\d\d:\d\d\b|\b\d{9,}(\.\d+)?|\btotal [\d.]+s = .*(?= \(attempts)|\b\d+(\.\d+)? ?m?s\b")
OF_THE_CLOCK = {"timing", "id", "t", "duration_ms", "queued_ms", "started_at", "waited_ms_avg", "created", "at", "since", "remaining",
                "waited", "recovers_at", "retry_after", "next_probe", "until", "uptime_s"}


def plain(value):
    """``value`` without what differs between two runs of anything."""
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items() if k not in OF_THE_CLOCK}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    if isinstance(value, str):
        return quiet(value)
    return value if value is None or isinstance(value, int) and abs(value) < 10**8 else type(value).__name__


def quiet(text: str) -> str:
    return NOISE.sub("~", text.replace(str(Path.home()), "HOME"))


def differences(before, now, at: str = "") -> list[str]:
    if isinstance(before, dict) and isinstance(now, dict):
        return [d for k in {**before, **now} for d in differences(before.get(k, "not there"), now.get(k, "not there"), f"{at}.{k}")]
    if isinstance(before, list) and isinstance(now, list) and len(before) == len(now):
        return [d for n, pair in enumerate(zip(before, now)) for d in differences(*pair, f"{at}[{n}]")]
    return [] if before == now else [f"{at}: {str(before)[:600]} != {str(now)[:600]}"]


def heard(reply) -> list:
    headers = {k: v for k, v in reply.headers.items() if k not in ("content-length", "retry-after")}
    late = int(reply.headers.get("retry-after") or 0)
    body = [quiet(line) for line in reply.text.splitlines()]
    return [reply.status_code, headers, round(late / 60), body]


@asynccontextmanager
async def office(monkeypatch, who: str, **changes):
    """The server as after a new start on another computer. ``changes``: what the person set."""
    CHATS.close()
    SENDS.flush()
    home = Path(tempfile.mkdtemp(dir=Path.home()))
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.setenv("QWEN_PROXY_CONFIG", str(home / ".qwen-proxy" / "config.env"))
    monkeypatch.setattr(captcha, "CAPTCHA", captcha.CaptchaState())
    _reset_process_state()
    BREAKER.clear()
    CACHE.clear()
    PROJECTS.clear()
    eventlog.REQUESTS.clear()
    set_settings(Settings(**{"chat_title": "", "update_check": False} | changes))
    monkeypatch.setattr(app_module, "PREFLIGHT_SECONDS", 30)
    fakes = {name: Smart(name) for name in ("default", "a", "b")}
    default = QwenClient(fakes["default"])
    groups, off, mine = WHO.get(who, ((OFFICE,), (), "a"))
    if groups is not None:
        known = configure(*(browser_account(i, label, port, enabled=i not in off) for i, label, port in
                            ((ID_A, "one", 9301), (ID_B, "two", 9302))), groups=groups)
        for config in known.browser:
            account = RUNTIMES.web(config)
            account._client = QwenClient(fakes["a" if config.id == ID_A else "b"], account=account)
    app = app_module.create_app(backend_factory=lambda: default)
    async with local(app) as http:
        yield SimpleNamespace(**fakes, app=app, http=http, mine=fakes[mine], state=DEFAULT_WEB if mine == "default" else web(ID_A))


def windows(state, **sizes: int) -> None:
    """The model list of an account: 1 is the smallest window (100,000 characters)."""
    models = {"qwen4-max": 1_000_000, "qwen3.8-max": 1_000_000, "qwen3.7-plus": 1_000_000} | sizes
    state.live.remember([{"id": m, "info": {"meta": {"max_context_length": c}}} for m, c in models.items()])


async def happens(it, what: str, stream: bool) -> list:
    """What the client is told, request by request."""
    qwen, state, replies = it.mine, it.state, []

    async def say(*messages, **more):
        replies.append(await ask(it, *messages, stream=stream, **more))

    if what == "smaller backup model":
        windows(state, **{"qwen3.7-plus": 1})
        history = await with_an_open_call(it, qwen, stream=stream)
        qwen.out = {"qwen4-max"}
        await say(*history, tools=[LOOKUP])
        await say(*history, {"role": "assistant", "content": f"{qwen.name}-2"}, {"role": "user", "content": "next"}, tools=[LOOKUP])
        return replies
    if what == "too long":
        windows(state, **{"qwen4-max": 1})
        history = [*past(9), NEWEST]
        await say(*history)
        await say(*history, {"role": "assistant", "content": f"{qwen.name}-1"}, {"role": "user", "content": "next"})
        return replies
    windows(state)
    await say(*talk("first"))
    if what == "chat limit":
        qwen.chat_out = True
    elif what in ("model limit", "backup model"):
        qwen.out = {"qwen4-max"}
    elif what in ("captcha", "block"):
        if what == "block":
            state.captcha.block(300, "300")

        async def refuses(path, payload, *, token=None):
            raise block_error(state.captcha) if what == "block" else CaptchaRequired("a slider captcha was not solved")
            yield

        qwen.stream = refuses
    await say(*talk("first", f"{qwen.name}-1", "second"))
    await say(*talk("another one"))
    return replies


async def record(monkeypatch, caplog, who: str, what: str, stream: bool, **changes) -> dict:
    """Everything that anybody gets to see of it: the client, Qwen, whoever reads /health, the dashboard or the log."""
    caplog.set_level(logging.INFO)
    async with office(monkeypatch, who, **WHAT[what] | changes) as it:
        caplog.clear()
        async with it.app.router.lifespan_context(it.app):
            replies = await happens(it, what, stream)
            seen = {
                "client": [heard(r) for r in replies],
                "qwen": {name: [[c.method, plain(c.args)] for c in getattr(it, name).calls] for name in ("default", "a", "b")},
                "rows": [plain(r.as_dict()) for r in eventlog.REQUESTS.recent()],
                "health": plain((await it.http.get("/health")).json()),
                "status": plain((await it.http.get("/ui/api/status")).json()["health"]),
            }
            # Before the shutdown, whose lines depend on how fast the disk is.
            seen["log"] = [quiet(r.getMessage()) for r in caplog.records if r.name.startswith("qwen_proxy")]
    return seen


@BOTH
@pytest.mark.parametrize("what", WHAT)
@pytest.mark.parametrize("who", WHO)
async def test_nobody_with_one_account_notices_the_default(monkeypatch, caplog, who, what, stream):
    before = await record(monkeypatch, caplog, who, what, stream, rotate=False)
    now = await record(monkeypatch, caplog, who, what, stream)
    assert not differences(before, now)
    assert "rotation" not in now["health"] and "rotation" not in now["status"] and len(now["client"]) >= 2
    if what == "smaller backup model":
        assert now["client"][0][0] == 200 and "Summarize everything" not in json.dumps(now["qwen"])
    if what in ("chat limit", "model limit"):
        assert now["client"][-1][0] == 429
    if what in ("captcha", "block"):
        assert now["client"][-1][0] == 503


@BOTH
@pytest.mark.parametrize("mode", ["prefer", "fallback"])
@pytest.mark.parametrize("webs", [(ID_A,), (ID_B,), ()], ids=["with its browser account", "with another login's", "alone"])
async def test_one_account_of_each_kind_is_as_with_rotation_off(world, codes, webs, mode, stream):  # noqa: F811
    seen = []
    for changes in ({"rotate": False}, {}):
        set_settings(Settings(chat_title="", update_check=False, code_mode=mode, **changes))
        code_group(Group("office", webs, (CODE_A,), other_projects=True))
        runtime("one").route.clear()
        CACHE.clear()
        eventlog.REQUESTS.clear()
        for account_id, qwen in ((ID_A, world.a), (ID_B, world.b)):
            web(account_id).usage.clear()
            web(account_id).cache.clear()
            left(account_id, 80.0)
            qwen.replies, qwen._chat_ids = [qwen_sse(f"web {n}") for n in range(4)], (f"{qwen.name}-chat-{n}" for n in range(1, 99))
        codes.one.chat, codes.one.chat_bodies[:] = [says("x"), out(400)], []
        told, mine = [], web(webs[0] if webs else ID_A)
        for n, words in enumerate(("one", "two", "three")):
            if n == 2:
                mine.captcha.block(300, "300")
            reply = await ask(world, *talk(words), stream=stream)
            told.append(heard(reply))
        mine.captcha.unblock()
        seen.append([told, list(asked(codes)), [plain(r.as_dict()) for r in eventlog.REQUESTS.recent()]])
        assert "rotation" not in (await world.http.get("/health")).json()
    assert not differences(*seen) and (seen[0][1] == [0, 0, 0]) == (mode == "fallback" and webs == (ID_B,))


@BOTH
@pytest.mark.parametrize("what", ["captcha", "block"])
async def test_a_captcha_or_a_block_sends_nothing_to_qwen_code_of_another_login(world, codes, what, stream):  # noqa: F811
    """QWEN_CODE_MODE=fallback is about the browser account linked to it; the group's one browser account has another login."""
    set_settings(Settings(chat_title="", update_check=False, code_mode="fallback"))
    code_group(Group("office", (ID_B,), (CODE_A,), other_projects=True))
    if what == "block":
        web(ID_B).captcha.block(300, "300")
    else:
        web(ID_B).captcha.begin()
    world.b.replies = [qwen_sse("web b")]                                           # a real Chrome would wait or refuse here
    reply = await ask(world, stream=stream)
    assert said_by_code(reply) == "web b" and asked(codes) == (0, 0, 0) and reply.headers.get("X-Qwen-Backend") != "code"


# -- two accounts -----------------------------------------------------------------------------------------------


@BOTH
@pytest.mark.parametrize("what", ["chat limit", "model limit"])
async def test_a_group_with_two_moves_without_any_setting(monkeypatch, what, stream):
    async with office(monkeypatch, "two") as it:
        assert "rotation" in (await it.http.get("/health")).json()
        assert said(await ask(it, *talk("first"), stream=stream)) == "a-1"
        it.a.chat_out, it.a.out = what == "chat limit", {"qwen4-max"}
        reply = await ask(it, *talk("first", "a-1", "second"), stream=stream)
        assert said(reply) == "b-1" and it.default.calls == []
        assert [(m["from"], m["to"], m["event"]) for m in row()["moves"]] == [(ID_A, ID_B, what.replace(" ", "_"))]
        assert (await it.http.get("/health")).json()["rotation"]["moves"] == 1
        # The counts stay when the second account is switched off afterwards.
        configure(browser_account(ID_A, "one", 9301), browser_account(ID_B, "two", 9302, enabled=False), groups=(OFFICE,))
        assert (await it.http.get("/health")).json()["rotation"]["moves"] == 1


@BOTH
@pytest.mark.parametrize("value", ["0", "off", "nonsense"])
async def test_an_explicit_no_stays_one(monkeypatch, caplog, value, stream):
    """So does a value nobody can read: it must not use another account."""
    chosen = load_settings(environ={"QWEN_PROXY_ROTATE": value})
    assert chosen.rotate is False and ("using 0" in caplog.text) == (value == "nonsense")
    async with office(monkeypatch, "two", rotate=chosen.rotate) as it:
        it.a.chat_out = True
        reply = await ask(it, stream=stream)
        assert error(reply)["code"] == "quota_exhausted" and "X-Qwen-Account" not in reply.headers
        assert it.b.calls == [] and "moves" not in row() and "rotation" not in (await it.http.get("/health")).json()


def test_without_a_value_it_is_on():
    assert load_settings(environ={}).rotate is Settings().rotate is True
    assert load_settings(environ={"QWEN_PROXY_ROTATE": ""}).rotate is True
    assert rotation.current_rules(Settings()) == rotation.Rules(True)            # nothing else changed: captchas and blocks stay


@BOTH
@pytest.mark.parametrize("what", ["captcha", "block"])
async def test_a_captcha_or_a_block_still_moves_nothing(monkeypatch, what, stream):
    async with office(monkeypatch, "two") as it:
        replies = await happens(it, what, stream)
        assert {error(r)["code"] for r in replies[1:]} == {"captcha_required" if what == "captcha" else "qwen_blocked"}
        assert it.b.calls == []


@BOTH
async def test_a_conversation_too_long_for_the_next_account_goes_with_a_summary(monkeypatch, stream):
    """QWEN_PROXY_HANDOFF=auto still means that for who has a second account."""
    async with office(monkeypatch, "two") as it:
        windows(web(ID_A))
        windows(web(ID_B), **{"qwen4-max": 1})
        history = await with_an_open_call(it, it.a, stream=stream)
        it.a.out = {"qwen4-max"}
        assert said(await ask(it, *history, tools=[LOOKUP], stream=stream)) == "b-1"
        assert len(it.a.asks) == 1 and row()["rollover"] == "summary" and "SUMMARY by a" in it.b.sent[0]["messages"][0]["content"]


@BOTH
async def test_a_smaller_backup_model_of_a_group_gets_a_summary(monkeypatch, stream):
    """Both accounts are out of the model: the backup model answers on the first one, as before with rotation on."""
    async with office(monkeypatch, "two", **SMALLER) as it:
        for account_id in (ID_A, ID_B):
            windows(web(account_id), **{"qwen3.7-plus": 1})
        history = await with_an_open_call(it, it.a, stream=stream)
        it.a.out = it.b.out = {"qwen4-max"}
        assert said(await ask(it, *history, tools=[LOOKUP], stream=stream)).startswith("a-")
        assert it.a.models[-1] == "qwen3.7-plus" and len(it.a.asks) == 1 and it.b.asks == [] and row()["rollover"] == "summary"


@BOTH
async def test_two_qwen_code_accounts_move_without_any_setting(world, codes, stream):  # noqa: F811
    set_settings(Settings(chat_title="", update_check=False, code_mode="prefer"))
    codes.one.chat, codes.two.chat = [out()], [says("two")]
    assert said_by_code(await ask(world, stream=stream)) == "two" and asked(codes) == (1, 1, 0)
    assert [m["to"] for m in row()["moves"]] == [CODE_B]


# -- where something can move ------------------------------------------------------------------------------------


@pytest.mark.parametrize(("groups", "off", "changes", "want"), [
    ((OFFICE,), (), {}, ["office"]), ((OFFICE,), (), {"rotate": False}, []), ((OFFICE,), (ID_A,), {}, []), ((), (), {}, []),
    ((Group("g", (ID_A,), (CODE_A,)),), (), {}, []),                              # one login
    ((Group("g", (), (CODE_A, CODE_B)),), (), {}, ["g"]), ((Group("g", (DEFAULT, ID_B)), Group("h", (ID_A,))), (), {}, ["g"]),
    ((OFFICE,), (), {"rotate_on": "code_quota"}, []), ((OFFICE,), (), {"rotate_on": "off", "rotate_captcha": "now"}, ["office"]),
    ((Group("g", (), (CODE_A, CODE_B)),), (), {"rotate_on": "off", "rotate_reserve": False}, [])])
def test_which_groups_can_move(groups, off, changes, want):
    set_settings(Settings(**changes))
    known = configure(browser_account(ID_A, "one", 9301, enabled=ID_A not in off), browser_account(ID_B, "two", 9302),
                      code_account(CODE_A, "code one", ID_A), code_account(CODE_B, "code two", ID_B), groups=groups)
    assert [g.name for g in rotation.moving_groups()] == [g.name for g in rotation.moving_groups(known)] == want


def test_a_damaged_file_moves_nothing_and_says_nothing():
    from qwen_proxy import accounts

    set_settings(Settings())
    configure(browser_account(ID_A, "one", 9301), browser_account(ID_B, "two", 9302), groups=(OFFICE,))
    accounts.accounts_path().write_text("{", encoding="utf-8")
    assert rotation.moving_groups() == []


@pytest.mark.parametrize(("who", "changes", "lines"), [
    ("two", {}, 1), ("two", {"rotate": False}, 0), ("the second is off", {}, 0), ("no group", {}, 0), ("no accounts", {}, 0)])
async def test_the_start_says_once_that_turns_move(monkeypatch, caplog, who, changes, lines):
    caplog.set_level(logging.INFO)
    async with office(monkeypatch, who, **changes) as it:
        async with it.app.router.lifespan_context(it.app):
            await ask(it)
        said_so = [r for r in caplog.records if "goes to the next account of its group (office)" in r.getMessage()]
    assert len(said_so) == lines and all(r.levelno == logging.INFO and "QWEN_PROXY_ROTATE 0" in r.getMessage() for r in said_so)


@pytest.mark.parametrize(("groups", "warned"), [((OFFICE,), True), ((), False)])
def test_the_breaker_speaks_of_moves_only_where_there_are_some(caplog, groups, warned):
    set_settings(Settings(rotate_captcha="wait"))
    configure(browser_account(ID_A, "one", 9301), browser_account(ID_B, "two", 9302), groups=groups)
    breaker = Breaker(clock=time.time)
    for account_id in (ID_A, ID_B):
        breaker.note(account_id, "captcha")
    assert breaker.open and ("no turn goes to another account" in caplog.text) == warned
