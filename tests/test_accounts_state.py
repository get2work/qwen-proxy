"""Two added browser accounts next to the default one, for each kind of state that used to be one per process
(account_runtime.py). The real client, transport, captcha and relogin code; fake Chromes and Qwen answers."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from types import SimpleNamespace

import pytest

from account_fakes import (
    CODE_A,
    HANGS,
    ID_A,
    ID_B,
    LoginChrome,
    browser_account,
    code_account,
    configure,
    fast_browsers,
    logins_lock_held,
    longest_stall,
)
from fakes import REFUSED, FakeBackend, FakeTransport, collect
from qwen_proxy import accounts, browser, captcha, cdp, relogin, timing
from qwen_proxy.account import AccountState
from qwen_proxy.account_runtime import DEFAULT_WEB, RUNTIMES, WebAccount
from qwen_proxy.browser import BrowserTransport
from qwen_proxy.chat_log import CHATS, select
from qwen_proxy.client import QwenClient
from qwen_proxy.concurrency import ACROSS, TurnLimiter
from qwen_proxy.contracts import completion_path
from qwen_proxy.errors import (
    AccountNotSignedIn,
    AuthError,
    ConnectionLost,
    LoginUnchecked,
    ModelQuotaExhausted,
    QuotaExhausted,
    QwenBlocked,
    UpstreamStalled,
    UpstreamTimeout,
    WrongLogin,
)
from qwen_proxy.projects import ProjectRef
from qwen_proxy.relogin import RELOGIN, Outcome, ReloginState
from qwen_proxy.settings import Settings, set_settings
from qwen_proxy.stall import StallWatch
from qwen_proxy.usage import USAGE
from test_b_browser import Resp, quiet_captcha  # noqa: F401 (autouse fixture)
from test_c_client import SequenceTransport, content, request, sse
from test_concurrency_pacing import Clock

FRESH = "eyJhbGciOiJIUzI1NiJ9.eyJleHAiOjk5OTk5OTk5OTl9.c2ln"


@pytest.fixture
def pair():
    known = configure(browser_account(ID_A, "work", 9223), browser_account(ID_B, "home", 9224))
    return tuple(RUNTIMES.web(config) for config in known.browser)


async def until(condition) -> None:
    """Fails instead of hanging when an account waits for another one's state."""
    async with asyncio.timeout(60):
        while not condition():
            await asyncio.sleep(0.001)


def hello(count: int = 1) -> SequenceTransport:
    return SequenceTransport(*([sse(content("hello"))] for _ in range(count)))


# -- limits -----------------------------------------------------------------------------------


async def test_a_model_limit_of_one_account_stops_only_that_account(pair):
    a, b = pair
    a.usage.note_model_limit(ModelQuotaExhausted("limit", model="qwen4-max", recovers_at=time.time() + 3600))
    blocked, free, default = hello(), hello(), hello()
    with pytest.raises(ModelQuotaExhausted):
        await collect(QwenClient(blocked, account=a).create_chat(request()))
    assert blocked.called("stream") == []
    await collect(QwenClient(free, account=b).create_chat(request()))
    await collect(QwenClient(default).create_chat(request()))
    assert len(free.called("stream")) == len(default.called("stream")) == 1
    assert a.usage.models() and b.usage.models() == USAGE.models() == []


async def test_a_limit_met_in_a_turn_and_a_good_turn_count_only_for_their_own_account(pair):
    a, b = pair
    limited = SequenceTransport(QuotaExhausted("chat limit", recovers_at=time.time() + 3600))
    with pytest.raises(QuotaExhausted):
        await collect(QwenClient(limited, account=a).create_chat(request()))
    await collect(QwenClient(hello(), account=b).create_chat(request()))
    await collect(QwenClient(hello()).create_chat(request()))
    assert a.usage.chat()["exhausted"] is True                          # B's answer did not clear it
    assert b.usage.chat()["exhausted"] is USAGE.chat()["exhausted"] is False


async def test_the_default_accounts_limit_does_not_stop_an_added_account(pair):
    USAGE.note_model_limit(ModelQuotaExhausted("limit", model="qwen4-max", recovers_at=time.time() + 3600))
    mine = hello()
    await collect(QwenClient(mine, account=pair[0]).create_chat(request()))
    assert len(mine.called("stream")) == 1


# -- projects, chats, model lists, account settings --------------------------------------------


def with_project(project_id: str) -> FakeTransport:
    return FakeTransport(json_routes={
        ("GET", "/api/v2/projects/"): {"success": True, "data": [{"id": project_id, "name": "work"}]},
        ("GET", f"/api/v2/projects/{project_id}/files"): {"success": True, "data": {"files": []}},
    })


async def test_a_project_name_is_each_accounts_own_project(pair):
    a, b = pair
    ref = ProjectRef("work", None, "default", True)
    ids = [await w.projects.ensure(ref, with_project(pid), token=None, account=w.id)
           for w, pid in ((DEFAULT_WEB, "id-0"), (a, "id-a"), (b, "id-b"))]
    assert ids == ["id-0", "id-a", "id-b"]
    assert [w.projects.id_of("work") for w in (DEFAULT_WEB, a, b)] == ids
    assert DEFAULT_WEB.projects.health()["id"] == "id-0"                # what /health shows is still the default's


async def test_identical_conversations_stay_in_their_own_chats(pair):
    a, b = pair
    first = [{"role": "user", "content": "q1"}]
    longer = [*first, {"role": "assistant", "content": "ok"}, {"role": "user", "content": "q2"}]
    for account in (DEFAULT_WEB, a, b):
        backend = FakeBackend()
        await collect(account.cache.chat(request(messages=first, account=account.id), backend))
        assert backend.requests[-1].followup is False                    # never a follow-up in another's chat
    for account in (b, DEFAULT_WEB, a):
        backend = FakeBackend()
        await collect(account.cache.chat(request(messages=longer, account=account.id), backend))
        assert backend.requests[-1].followup is True
    assert [len(w.cache) for w in (DEFAULT_WEB, a, b)] == [1, 1, 1]


async def test_every_chat_is_recorded_with_its_account_so_none_can_be_pruned_for_another(pair):
    a, b = pair
    # Not even a caller that forgot to name the account can record it as the default login's.
    for account, number in ((None, 1), (a, 2), (b, 3)):
        transport = hello()
        transport._chat_ids = iter([f"0000000{number}-0000-4000-8000-000000000000"])
        await collect(QwenClient(transport, account=account).create_chat(request()))
    owners = {r.account: r.id[:8] for r in CHATS.records()}
    assert owners == {None: "00000001", ID_A: "00000002", ID_B: "00000003"}
    assert [r.id[:8] for r in select(CHATS.records(), account=None)] == ["00000001"]
    assert [r.id[:8] for r in select(CHATS.records(), account=ID_B)] == ["00000003"]


async def test_model_lists_and_account_settings_are_kept_apart(pair):
    a, b = pair

    def models(name, size):
        return FakeTransport(json_routes={("GET", "/api/v2/models/"): {"data": [
            {"id": name, "info": {"meta": {"max_context_length": size}}}]}})

    await QwenClient(models("only-a", 200_000), account=a).fetch_models()
    await QwenClient(models("only-b", 300_000), account=b).fetch_models()
    assert (list(a.live.entries()), list(b.live.entries()), DEFAULT_WEB.live.entries()) == (["only-a"], ["only-b"], {})
    on = FakeTransport(json_routes={("GET", "/api/v2/users/user/settings"): {"success": True, "data": {
        "memory": {"enable_memory": True}}}})
    await a.switches.check(on)
    assert (a.switches.memory, b.switches.memory, DEFAULT_WEB.switches.memory) == ("on", "unknown", "unknown")
    assert isinstance(b.switches, AccountState)


async def test_closing_one_accounts_client_leaves_the_others_background_checks(pair):
    a, b = pair
    waiting = [asyncio.ensure_future(asyncio.sleep(30)) for _ in range(2)]
    a.projects._rechecks[(ID_A, "x")], b.projects._rechecks[(ID_B, "x")] = waiting
    await QwenClient(FakeTransport(), account=a).close()
    assert waiting[0].cancelled() and not waiting[1].done()
    waiting[1].cancel()


# -- pacing -----------------------------------------------------------------------------------


class Ticking(Clock):
    """A sleep moves the time itself: these tests await one send after the other."""

    async def sleep(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def two_gates():
    clock = Ticking()
    gates = [TurnLimiter(1, min_interval=1.0, newchat_jitter=0.0) for _ in range(2)]
    for gate in gates:
        gate.clock, gate.sleep = clock, clock.sleep
    ACROSS.clear()
    return clock, *gates


async def test_each_account_has_its_own_queue_and_pace_plus_a_small_common_gap(two_gates, monkeypatch):
    clock, a, b = two_gates
    monkeypatch.setattr(ACROSS, "_fixed", 0.25)
    start = clock()
    times = []
    for gate in (a, b, a, a):
        await gate.pace()
        times.append(round(clock() - start, 3))
    assert times == [0.0, 0.25, 1.0, 2.0]                                # B waits the gap, not A's interval
    await a.acquire()
    assert a.health()["active"] == 1 and b._free()                       # A's only slot is not B's


async def test_a_fast_account_cannot_starve_the_others(monkeypatch):
    clock, starts = Clock(), []
    gates = [TurnLimiter(4, min_interval=0.2, newchat_jitter=0.0) for _ in range(3)]
    for gate in gates:
        gate.clock, gate.sleep = clock, clock.sleep
    ACROSS.clear()
    monkeypatch.setattr(ACROSS, "_fixed", 0.5)                           # longer than an account's own interval

    async def send(name: str, gate: TurnLimiter, count: int, after: float) -> None:
        await clock.sleep(after)
        for _ in range(count):
            await gate.pace()
            starts.append((name, round(clock(), 3)))

    tasks = [asyncio.ensure_future(send(*args)) for args in (
        ("a", gates[0], 12, 0.0), ("b", gates[1], 1, 0.1), ("c", gates[2], 1, 0.15))]
    await clock.run(tasks)
    # In arrival order, each one gap after the last send of another account; then A alone, at its own pace.
    assert starts[:5] == [("a", 0.0), ("b", 0.5), ("c", 1.0), ("a", 1.5), ("a", 1.7)]


async def test_a_waiter_that_leaves_gives_its_place_to_the_next_account(monkeypatch):
    clock = Clock()
    gates = [TurnLimiter(4, min_interval=0.0, newchat_jitter=0.0) for _ in range(3)]
    for gate in gates:
        gate.clock, gate.sleep = clock, clock.sleep
    ACROSS.clear()
    monkeypatch.setattr(ACROSS, "_fixed", 0.5)
    await gates[0].pace()
    leaving, staying = [asyncio.ensure_future(gate.pace()) for gate in gates[1:]]
    await clock.settle()
    leaving.cancel()
    await clock.run([leaving, staying])
    assert leaving.cancelled() and clock() == 0.5


async def test_a_full_queue_holds_only_its_own_accounts_turns(pair):
    a, b = pair
    a.turns._fixed = 1
    await a.turns.acquire()
    held = hello()
    waiting = asyncio.ensure_future(collect(QwenClient(held, account=a).create_chat(request())))
    await until(lambda: a.turns.health()["queued"] == 1)
    for account in (b, None):
        await collect(QwenClient(hello(), account=account).create_chat(request()))
    assert not waiting.done() and held.called("stream") == []
    a.turns.release()
    async with asyncio.timeout(5):
        await waiting
    assert (a.turns.health()["active"], DEFAULT_WEB.turns.health()["active"]) == (0, 0)


async def test_the_gap_is_a_setting_and_never_slows_one_account_alone(two_gates, monkeypatch):
    clock, a, b = two_gates
    monkeypatch.setattr(ACROSS, "_fixed", None)
    a._fixed_interval = b._fixed_interval = 0.0
    set_settings(Settings(account_gap=3.0))
    start = clock()
    await a.pace()
    await a.pace()
    assert clock() == start
    await b.pace()
    assert clock() - start == 3.0
    set_settings(Settings(account_gap=0))
    await a.pace()
    assert clock() - start == 3.0
    assert Settings().account_gap == 0.5


# -- browsers --------------------------------------------------------------------------------------


@pytest.fixture
async def browsers(monkeypatch):
    """The default account and A and B, each with a Chrome already running and signed in."""
    fast_browsers(monkeypatch)

    async def no_launch(**kwargs):
        pytest.fail(f"launched a browser: {kwargs}")

    monkeypatch.setattr(cdp, "launch_chrome", no_launch)
    async with LoginChrome("main") as main, LoginChrome("a") as chrome_a, LoginChrome("b") as chrome_b:
        for chrome in (main, chrome_a, chrome_b):
            chrome.add_tab("https://chat.qwen.ai/")
            chrome.routes["/api/v2/x"] = Resp(text='{"ok": 1}')
        known = configure(browser_account(ID_A, "work", chrome_a.port), browser_account(ID_B, "home", chrome_b.port))
        a, b = (RUNTIMES.web(config) for config in known.browser)
        default = BrowserTransport(Settings(), port=main.port)
        yield SimpleNamespace(main=main, chrome_a=chrome_a, chrome_b=chrome_b, a=a, b=b, default=default,
                              ta=a.client().transport, tb=b.client().transport)
        await default.close()
        await RUNTIMES.close()


async def test_a_hard_block_stops_only_its_own_account(browsers):
    s = browsers
    assert await s.ta.fetch_json("/api/v2/x") == {"ok": 1}
    s.a.captcha.block(300, "300", page=s.ta._page)
    with pytest.raises(QwenBlocked):
        await s.ta.fetch_json("/api/v2/x")
    assert await s.tb.fetch_json("/api/v2/x") == await s.default.fetch_json("/api/v2/x") == {"ok": 1}
    assert len(s.chrome_a.requests("/api/v2/x")) == 1

    s.a.captcha.unblock()
    captcha.CAPTCHA.block(300, "300", page=s.default._page)
    assert await s.ta.fetch_json("/api/v2/x") == {"ok": 1}
    with pytest.raises(QwenBlocked):
        await s.default.fetch_json("/api/v2/x")


def silent(account) -> StallWatch:
    """A stream of ``account`` that has sent nothing for longer than its limit."""
    decoder = SimpleNamespace(empty_chunks=0, alternative_chunks=0, response_id=None)
    watch = StallWatch(10, decoder, SimpleNamespace(stalls=0), "chat", account)
    watch.last = timing.clock() - 100
    return watch


async def test_a_captcha_is_waited_for_and_counted_on_its_own_account(browsers, monkeypatch):
    s = browsers
    monkeypatch.setattr(captcha, "solve_attempts", lambda: 0)            # left to the person
    for transport in (s.ta, s.tb, s.default):
        await transport.start()
    s.chrome_a.tab().captcha = "slider"
    waiting = asyncio.ensure_future(captcha.wait_for_human(s.ta._page))
    await until(lambda: s.a.captcha.pending)
    assert s.ta._captcha_up() and not s.tb._captcha_up() and not s.default._captcha_up()
    silent(s.a).check()                                                  # its silence is the captcha's
    for other in (s.b, DEFAULT_WEB):
        with pytest.raises(UpstreamStalled):
            silent(other).check()
    s.chrome_a.tab().captcha = None
    await waiting
    assert (s.a.captcha.count, s.b.captcha.count, captcha.CAPTCHA.count) == (1, 0, 0)
    assert s.a.captcha.last_outcome == "solved" and s.b.captcha.last_outcome is None


async def test_one_account_never_joins_anothers_auto_solve(browsers, monkeypatch):
    s = browsers
    await s.ta.start()
    await s.tb.start()
    solving, gate = [], asyncio.Event()

    async def solve(page, attempts):
        solving.append(page)
        await gate.wait()
        return "solved" if page is s.ta._page else "failed"

    monkeypatch.setattr(captcha, "_solve", solve)
    tasks = [asyncio.ensure_future(captcha._auto_solve(page, 1)) for page in (s.ta._page, s.tb._page)]
    await until(lambda: len(solving) == 2)
    gate.set()
    assert await asyncio.gather(*tasks) == [True, False]


async def test_a_login_attempt_and_its_cooldown_belong_to_one_account(browsers, monkeypatch):
    s = browsers
    set_settings(Settings(auto_login="google"))
    pages, gate = [], asyncio.Event()

    async def attempt(page, method, base, headless, email, password):
        pages.append(page)
        await gate.wait()
        chrome = s.chrome_a if page.account is s.a else s.chrome_b
        chrome.tab().token = FRESH
        return Outcome("logged_in", method)

    monkeypatch.setattr(relogin, "_attempt", attempt)
    s.chrome_a.tab().token = s.chrome_b.tab().token = None
    tasks = [asyncio.ensure_future(t.fetch_json("/api/v2/x")) for t in (s.ta, s.tb)]
    await until(lambda: len(pages) == 2)                                 # B does not join A's attempt
    assert s.a.relogin.running and s.b.relogin.running and not RELOGIN.running
    gate.set()
    assert await asyncio.gather(*tasks) == [{"ok": 1}, {"ok": 1}]
    assert (s.a.relogin.attempts, s.b.relogin.attempts, RELOGIN.attempts) == (1, 1, 0)
    assert s.a.relogin.cooldown() > 0 and RELOGIN.cooldown() == 0
    assert (accounts.account_dir(ID_A) / "relogin_state.json").exists() and not ReloginState.path().exists()


async def test_the_default_accounts_password_is_never_used_for_an_added_account(browsers, monkeypatch):
    s = browsers
    set_settings(Settings(auto_login="password", login_email="main@example.com", login_password="secret-password"))

    async def attempt(*args):
        pytest.fail("the default account's password went to another account's tab")

    monkeypatch.setattr(relogin, "_attempt", attempt)
    s.chrome_a.tab().token = None
    with pytest.raises(AccountNotSignedIn, match=f"accounts login {ID_A}"):
        await s.ta.fetch_json("/api/v2/x")
    assert s.chrome_a.requests("/api/v2/x") == []                        # not sent as a guest either


# -- who is signed in ------------------------------------------------------------------------------


async def test_the_login_is_checked_once_per_token_and_kept(browsers):
    s = browsers
    for _ in range(3):
        await s.ta.fetch_json("/api/v2/x")
    assert s.chrome_a.asked() == 1 and accounts.known_login(ID_A)
    s.chrome_a.tab().token = "renewed"
    await s.ta.fetch_json("/api/v2/x")
    assert s.chrome_a.asked() == 2


@pytest.mark.parametrize(("says", "error", "words", "signed_in"), [
    ((200, REFUSED), AccountNotSignedIn, "no longer valid.*sign in again", False),
    ((401, {"detail": "401 Unauthorized"}), AccountNotSignedIn, "no longer valid", False),
    ((502, {}), LoginUnchecked, r"\(HTTP 502\).*may be fine", None),
    ((None, {}), LoginUnchecked, r"\(no answer\)", None),
    ((200, {"success": True, "data": {}}), LoginUnchecked, r"\(HTTP 200\)", None),
    ((200, {"success": True, "data": {"id": "u-1"}}), LoginUnchecked, r"\(HTTP 200, no email\)", None),
])
async def test_a_login_that_qwen_does_not_confirm_sends_nothing_and_says_why(browsers, says, error, words, signed_in):
    s = browsers
    s.chrome_a.tab().says = says
    with pytest.raises(error, match=words) as caught:
        await s.ta.fetch_json("/api/v2/x")
    assert isinstance(caught.value, AuthError) is (signed_in is False)      # else a client would ask for another sign-in
    assert s.chrome_a.requests("/api/v2/x") == [] and not accounts.known_login(ID_A)
    assert s.a.switches.logged_in is signed_in and s.a.switches.login_problem in caught.value.message
    s.chrome_a.tab().says = None
    assert await s.ta.fetch_json("/api/v2/x") == {"ok": 1}
    assert (s.a.switches.logged_in, s.a.switches.login_problem) == (True, None)


async def test_a_check_that_fails_for_the_default_account_too_is_told_once(browsers, caplog):
    s = browsers
    s.main.tab().says = s.chrome_a.tab().says = (200, REFUSED)
    for token in ("SECRET-1", "SECRET-2"):
        s.main.tab().token = token
        assert await s.default.fetch_json("/api/v2/x") == {"ok": 1}
    [warning] = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert "default account: Qwen says that the sign-in is no longer valid" in warning and "goes unnoticed" in warning
    assert "@" not in caplog.text and "SECRET" not in caplog.text
    with pytest.raises(AccountNotSignedIn, match="the same of the default account"):
        await s.ta.fetch_json("/api/v2/x")
    s.main.tab().says, s.main.tab().token = None, "renewed"
    await s.default.fetch_json("/api/v2/x")
    assert DEFAULT_WEB.switches.login_problem is None and accounts.known_login(accounts.DEFAULT)
    with pytest.raises(AccountNotSignedIn) as caught:
        await s.ta.fetch_json("/api/v2/x")
    assert "default account" not in caught.value.message


async def test_another_login_in_the_accounts_chrome_is_refused(browsers):
    s = browsers
    await s.ta.fetch_json("/api/v2/x")
    s.chrome_a.tab().email, s.chrome_a.tab().token = "stranger@example.com", "strangers-token"
    for _ in range(2):
        with pytest.raises(WrongLogin, match="different Qwen login") as caught:
            await s.ta.fetch_json("/api/v2/x")
        with pytest.raises(WrongLogin):
            await collect(s.ta.stream(completion_path("chat-0001"), {}))
    assert "stranger" not in caught.value.message
    assert len(s.chrome_a.requests("/api/v2/x")) == 1 and s.chrome_a.sent == []
    s.chrome_a.tab().email, s.chrome_a.tab().token = "a@example.com", "back-again"
    assert await s.ta.fetch_json("/api/v2/x") == {"ok": 1}


async def test_the_same_login_in_two_accounts_is_refused(browsers):
    s = browsers
    s.chrome_b.tab().email = "a@example.com"
    await s.ta.fetch_json("/api/v2/x")
    with pytest.raises(WrongLogin, match="same Qwen login as work"):
        await s.tb.fetch_json("/api/v2/x")
    assert await s.ta.logged_in() is True
    with pytest.raises(WrongLogin):
        await s.tb.logged_in(relogin=True)


async def test_the_default_login_in_an_added_account_is_refused_even_when_it_moves_there_later(browsers):
    s = browsers
    await s.default.fetch_json("/api/v2/x")
    await s.ta.fetch_json("/api/v2/x")
    s.main.tab().email, s.main.tab().token = "a@example.com", "switched"
    assert await s.default.fetch_json("/api/v2/x") == {"ok": 1}          # the default account is never refused
    with pytest.raises(WrongLogin, match="the default account"):
        await s.ta.fetch_json("/api/v2/x")
    assert s.chrome_a.asked() == 1                                       # Qwen was not asked again for it


async def test_a_failed_look_at_the_default_login_never_fails_its_request(browsers, monkeypatch):
    async def lost(page):
        raise ConnectionLost("the tab went away")

    monkeypatch.setattr(browser, "whose_login", lost)
    assert await browsers.default.logged_in() is True
    assert await browsers.default.fetch_json("/api/v2/x") == {"ok": 1}
    with pytest.raises(ConnectionLost):                                  # an added account is not used unchecked
        await browsers.ta.logged_in()


async def test_a_check_that_hangs_never_fails_the_default_accounts_request(browsers, monkeypatch, caplog):
    s = browsers
    monkeypatch.setattr(relogin, "_ASK_TIMEOUT", 0.1)
    s.main.tab().says = HANGS
    for _ in range(2):
        assert await s.default.fetch_json("/api/v2/x") == {"ok": 1}
        assert await s.default.logged_in() is True
    assert s.main.asked() == 1                                           # not again for this token
    [warning] = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert "default account: Qwen did not say who is signed in (no answer)" in warning


async def test_a_tab_that_hangs_at_the_check_is_left_to_the_default_accounts_request(browsers, monkeypatch):
    real = BrowserTransport._call

    async def call(self, page, name, args=None, *, timeout=30):
        if name == "token":
            raise UpstreamTimeout("Runtime.evaluate: no DevTools reply within 30 s")
        return await real(self, page, name, args, timeout=timeout)

    monkeypatch.setattr(BrowserTransport, "_call", call)
    assert await browsers.default.logged_in() is True
    with pytest.raises(UpstreamTimeout):
        await browsers.ta.logged_in()


async def test_without_accounts_the_default_tab_is_never_asked_who_it_is(browsers):
    configure()
    await browsers.default.fetch_json("/api/v2/x")
    assert browsers.main.asked() == 0 and not (accounts.account_dir(accounts.DEFAULT) / "login.json").exists()


async def test_the_default_accounts_request_goes_on_while_its_login_cannot_be_noted(browsers):
    async with logins_lock_held():
        worst, answer = await longest_stall(browsers.default.fetch_json("/api/v2/x"))
    assert answer == {"ok": 1} and worst < 0.5, f"the event loop stood still for {worst:.2f} s"


@pytest.mark.parametrize("who", ["default", "ta"])
async def test_a_cancelled_requests_login_check_ends_before_the_next_one_begins(browsers, monkeypatch, who):
    """Its thread goes on: writing after the next request's, it would record the login the tab had before."""
    s, transport = browsers, getattr(browsers, who)
    chrome = s.main if who == "default" else s.chrome_a
    name = "note_default_login" if who == "default" else "check_login"
    real, there, go_on, order = getattr(accounts, name), threading.Event(), threading.Event(), []

    def held(*args):
        order.append(args[-1])
        if len(order) == 1:
            there.set()
            assert go_on.wait(20)
        try:
            return real(*args)
        finally:
            order.append("end")

    monkeypatch.setattr(accounts, name, held)
    first = asyncio.ensure_future(transport.fetch_json("/api/v2/x"))
    assert await asyncio.to_thread(there.wait, 10)
    old = chrome.tab().email
    first.cancel()
    if who == "default":
        chrome.tab().email, chrome.tab().token = "newer@example.com", "renewed"
    second = asyncio.ensure_future(transport.fetch_json("/api/v2/x"))
    await asyncio.sleep(0.2)
    assert order == [old] and not second.done()
    go_on.set()
    assert await asyncio.wait_for(second, 10) == {"ok": 1}
    with pytest.raises(asyncio.CancelledError):
        await first
    assert order[1] == "end"
    account = accounts.DEFAULT if who == "default" else ID_A
    assert accounts.known_login(account) == accounts._fingerprint(account, chrome.tab().email)


async def test_a_login_learnt_while_another_is_checked_is_still_compared_with_it(browsers, monkeypatch):
    """The check runs in a thread: another account's login can be stored between its end and what is noted of it."""
    s = browsers
    await s.ta.fetch_json("/api/v2/x")
    s.chrome_a.tab().token = "renewed"
    real = accounts.check_login

    def check(account, email):
        version = real(account, email)
        if account.id == ID_A:
            accounts.note_default_login("a@example.com")              # the default account signs in as A meanwhile
        return version

    monkeypatch.setattr(accounts, "check_login", check)
    await s.ta.fetch_json("/api/v2/x")
    with pytest.raises(WrongLogin, match="the default account"):
        await s.ta.fetch_json("/api/v2/x")


# -- starting and closing Chrome ---------------------------------------------------------------------


async def test_chrome_starts_at_the_first_request_with_the_accounts_profile_and_only_ours_is_closed(monkeypatch):
    fast_browsers(monkeypatch)
    launched, ended = [], []

    async with LoginChrome("a") as chrome_a, LoginChrome("b") as chrome_b:
        by_port = {chrome_a.port: chrome_a, chrome_b.port: chrome_b}
        chrome_a.alive = False
        chrome_b.add_tab("https://chat.qwen.ai/")                        # already open: attached, not started
        known = configure(browser_account(ID_A, "work", chrome_a.port), browser_account(ID_B, "home", chrome_b.port))
        a, b = (RUNTIMES.web(config) for config in known.browser)

        async def launch(*, port, profile, headless, executable):
            launched.append((port, profile))
            by_port[port].alive = True
            return f"process {port}"

        monkeypatch.setattr(cdp, "launch_chrome", launch)
        monkeypatch.setattr(cdp, "_terminate", ended.append)
        a.client(), b.client()
        assert launched == []                                            # nothing before a request needs it
        await a.client().transport.start()
        await b.client().transport.start()
        assert launched == [(chrome_a.port, accounts.account_dir(ID_A) / "browser-profile")]
        await RUNTIMES.close()
        assert ended == [f"process {chrome_a.port}"]


def test_an_added_account_keeps_its_runtime_and_takes_a_new_label():
    known = configure(browser_account(ID_A, "work", 9223), code_account(CODE_A, "code", ID_A))
    first = RUNTIMES.choose("work")
    configure(browser_account(ID_A, "renamed", 9223), code_account(CODE_A, "code", ID_A))
    second = RUNTIMES.choose("renamed")
    assert first.web is second.web and first.code is second.code and second.web.label == "renamed"
    assert isinstance(second.web, WebAccount) and known
    # Linked, but nothing of it is used before Qwen said whose the Qwen Code login is.
    assert second.code._linked is second.web and second.code.route.web is not second.web
