"""QWEN_PROXY_AUTO_LOGIN wired into BrowserTransport (browser.py _check_login, renew_login, logged_in, the activity
tick) and into the server (settings, /health, dashboard, log masking).

The browser parts run the real BrowserTransport against test_b_browser's fake DevTools page and the real
relogin.relogin() (setting, shared attempt, cooldown); only relogin._attempt, the part that drives Qwen's and
Google's login pages, is replaced: tests/test_relogin.py runs that one in a real headless Chrome.
"""

from __future__ import annotations

import asyncio
import logging

import pytest

from qwen_proxy import relogin as relogin_mod
from qwen_proxy import settings_store
from qwen_proxy.browser import BrowserTransport
from qwen_proxy.errors import AuthError, ConfigError, KeyExpired
from qwen_proxy.relogin import RELOGIN, Outcome
from qwen_proxy.settings import Settings, load_settings, set_settings
from test_b_browser import FakeChrome, FakeTab, Resp, quiet_captcha  # noqa: F401 (autouse fixture)
from test_dashboard_api import fresh_state, serve, token_of  # noqa: F401 (autouse fixture)
from test_fewer_challenges import run_ticks, transport_for

FRESH = "eyJhbGciOiJIUzI1NiJ9.eyJleHAiOjk5OTk5OTk5OTl9.c2ln"   # exp 9999999999
EXPIRED = "eyJhbGciOiJIUzI1NiJ9.eyJleHAiOjF9.c2ln"               # exp 1
EMAIL = "someone@example.com"
PASSWORD = "Tr0ub4dor-correct-horse-battery"


class Attempts:
    """Stands in for relogin._attempt: records each attempt; ``ok`` logs the fake tab in; ``gate`` holds it."""

    def __init__(self, tab: FakeTab, *, ok: bool = True) -> None:
        self.tab = tab
        self.ok = ok
        self.calls: list[tuple[str, str, str]] = []
        self.started = asyncio.Event()
        self.gate: asyncio.Event | None = None

    async def __call__(self, page, method, base, headless, email, password) -> Outcome:
        self.calls.append((method, email, password))
        self.started.set()
        if self.gate is not None:
            await self.gate.wait()
        if not self.ok:
            return Outcome("failed", method, "Google asks for a password")
        self.tab.token = FRESH
        return Outcome("logged_in", method)


@pytest.fixture
async def chrome():
    async with FakeChrome() as fake:
        fake.add_tab("https://chat.qwen.ai/c/abc")
        yield fake


@pytest.fixture
async def transport(chrome):
    t = transport_for(chrome)
    yield t
    await t.close()


def use(method: str, **extra) -> None:
    set_settings(Settings(auto_login=method, **extra))


def attempts(chrome: FakeChrome, monkeypatch, *, ok: bool = True) -> Attempts:
    fake = Attempts(chrome.tab(), ok=ok)
    monkeypatch.setattr(relogin_mod, "_attempt", fake)
    return fake


def stale(t: BrowserTransport) -> None:
    """What an earlier failed renewal left: within _RENEW_EVERY it would be raised again without asking."""
    t._renewed_at, t._renew_failed = 1.0, AuthError("the earlier renewal failed")


def seen_tokens(chrome: FakeChrome, path: str = "/api/v2/x") -> list:
    """The tab's login at the moment each request to ``path`` started."""
    seen: list = []

    def route(args):
        seen.append(chrome.tab().token)
        return Resp(text='{"success": true}')

    chrome.routes[path] = route
    return seen


# -- 1 and 2. a logged-out tab: off does nothing, google logs it back in once ------------------------------


@pytest.mark.parametrize("method", ["off", "google"])
async def test_renew_login_on_a_logged_out_tab(chrome, transport, monkeypatch, method):
    use(method)
    fake = attempts(chrome, monkeypatch)
    chrome.tab().token = None
    await transport.start()
    stale(transport)
    renewed = await transport.renew_login()
    if method == "off":
        assert renewed is False and fake.calls == [] and RELOGIN.attempts == 0
        assert transport._renew_failed is not None and transport._renewed_at == 1.0
    else:
        assert renewed is True and [c[0] for c in fake.calls] == ["google"] and RELOGIN.attempts == 1
        assert transport._renew_failed is None and transport._renewed_at is None
        assert chrome.tab().token == FRESH


@pytest.mark.parametrize("method", ["off", "google"])
async def test_a_request_on_a_logged_out_tab(chrome, transport, monkeypatch, method):
    use(method)
    fake = attempts(chrome, monkeypatch)
    chrome.tab().token = None
    seen = seen_tokens(chrome)
    await transport.start()
    stale(transport)
    assert await transport.fetch_json("/api/v2/x") == {"success": True}
    if method == "off":
        assert fake.calls == [] and seen == [None]                   # sent as before: as a guest
        assert transport._renew_failed is not None
    else:
        assert [c[0] for c in fake.calls] == ["google"] and seen == [FRESH]  # logged in BEFORE it was sent
        assert transport._renew_failed is None and transport._renewed_at is None


@pytest.mark.parametrize("method", ["off", "google"])
async def test_logged_in_on_a_logged_out_tab(chrome, transport, monkeypatch, method):
    use(method)
    fake = attempts(chrome, monkeypatch)
    chrome.tab().token = None
    await transport.start()
    stale(transport)
    assert await transport.logged_in() is False and fake.calls == []   # only asked: never logs in
    answer = await transport.logged_in(relogin=True)
    if method == "off":
        assert answer is False and fake.calls == []
    else:
        assert answer is True and [c[0] for c in fake.calls] == ["google"]
        assert transport._renew_failed is None


async def test_callers_at_once_share_one_attempt_and_a_later_logout_meets_the_cooldown(chrome, transport, monkeypatch):
    use("google")
    fake = attempts(chrome, monkeypatch)
    fake.gate = asyncio.Event()
    chrome.tab().token = None
    seen = seen_tokens(chrome)
    await transport.start()
    calls = asyncio.gather(transport.logged_in(relogin=True), transport.renew_login(), transport.fetch_json("/api/v2/x"))
    await asyncio.wait_for(fake.started.wait(), 5)
    await asyncio.sleep(0.05)
    fake.gate.set()
    assert await asyncio.wait_for(calls, 5) == [True, True, {"success": True}]
    assert len(fake.calls) == 1 and seen == [FRESH]
    RELOGIN._ended = RELOGIN._clock()                                # what the real _attempt sets when it ends
    chrome.tab().token = None                                        # logged out again within 10 min
    assert await transport.logged_in(relogin=True) is False and len(fake.calls) == 1
    assert RELOGIN.cooldown() > 0 and RELOGIN.attempts == 1


# -- 3. Qwen refuses the renewal (the login is over) ---------------------------------------------------------


async def test_a_refused_renewal_logs_back_in(chrome, transport, monkeypatch):
    use("google")
    fake = attempts(chrome, monkeypatch)
    chrome.tab().token = EXPIRED                                     # the fake refresh answers success: false
    assert await transport.renew_login() is True
    assert [c[0] for c in fake.calls] == ["google"] and chrome.tab().token == FRESH
    assert transport._renew_failed is None and transport._renewed_at is None


async def test_a_refused_renewal_is_raised_when_the_login_fails(chrome, transport, monkeypatch):
    use("google")
    fake = attempts(chrome, monkeypatch, ok=False)
    chrome.tab().token = EXPIRED
    with pytest.raises(KeyExpired):
        await transport.renew_login()
    assert [c[0] for c in fake.calls] == ["google"]
    assert isinstance(transport._renew_failed, KeyExpired)            # kept: the next 30 s raise it again


async def test_a_refused_renewal_before_a_request_logs_back_in(chrome, transport, monkeypatch):
    use("google")
    fake = attempts(chrome, monkeypatch)
    chrome.tab().token = EXPIRED
    seen = seen_tokens(chrome)
    assert await transport.fetch_json("/api/v2/x") == {"success": True}
    assert [c[0] for c in fake.calls] == ["google"] and seen == [FRESH]


async def test_a_refused_renewal_before_a_request_is_raised_when_the_login_fails(chrome, transport, monkeypatch):
    use("google")
    fake = attempts(chrome, monkeypatch, ok=False)
    chrome.tab().token = EXPIRED
    seen = seen_tokens(chrome)
    with pytest.raises(KeyExpired):
        await transport.fetch_json("/api/v2/x")
    assert [c[0] for c in fake.calls] == ["google"] and seen == []


# -- 4. the activity tick keeps off the tab while it logs in --------------------------------------------------


async def test_the_tick_waits_while_the_tab_logs_in_even_after_the_caller_gave_up(chrome, monkeypatch):
    t, clock, seen = await run_ticks(chrome, {"activity": 6}, 1)
    try:
        use("google")
        fake = attempts(chrome, monkeypatch)
        fake.gate = asyncio.Event()
        chrome.tab().token = None
        asking = asyncio.ensure_future(t.logged_in(relogin=True))
        await asyncio.wait_for(fake.started.wait(), 5)
        before, mouse = len(seen), chrome.tab().mouse
        await clock.reach(clock.now + 120)
        assert len(seen) == before
        asking.cancel()                                              # the request gave up; the login goes on
        with pytest.raises(asyncio.CancelledError):
            await asking
        assert RELOGIN.running
        await clock.reach(clock.now + 120)
        assert len(seen) == before and chrome.tab().mouse - mouse <= 8  # at most the end of a movement begun before
        fake.gate.set()
        async with asyncio.timeout(5):
            while RELOGIN.running:
                await asyncio.sleep(0.005)
        await clock.reach(clock.now + 60)
        assert len(seen) > before
    finally:
        await t.close()


# -- 5. the password and email stay secret ---------------------------------------------------------------------


def test_the_settings_exist_with_their_defaults_and_bad_values(monkeypatch):
    assert (Settings().auto_login, Settings().login_email, Settings().login_password) == ("off", None, None)
    assert PASSWORD not in repr(Settings(login_email=EMAIL, login_password=PASSWORD))
    assert EMAIL not in repr(Settings(login_email=EMAIL, login_password=PASSWORD))
    with pytest.raises(ConfigError, match="QWEN_PROXY_AUTO_LOGIN: must be off, google or password"):
        settings_store.set_value("QWEN_PROXY_AUTO_LOGIN", "github")
    monkeypatch.setenv("QWEN_PROXY_LOGIN_PASSWORD", PASSWORD)
    monkeypatch.setenv("QWEN_PROXY_AUTO_LOGIN", "google")
    assert (load_settings().auto_login, load_settings().login_password) == ("google", PASSWORD)
    monkeypatch.setenv("QWEN_PROXY_AUTO_LOGIN", "github")
    assert load_settings().auto_login == "off"                       # soft: logged, the default used
    assert settings_store.mask("QWEN_PROXY_LOGIN_PASSWORD", PASSWORD) == "***"
    assert settings_store.mask("QWEN_PROXY_LOGIN_EMAIL", EMAIL) == "***" + EMAIL[-4:]


async def test_a_password_login_never_logs_the_password(chrome, transport, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    use("password", login_email=EMAIL, login_password=PASSWORD)
    fake = attempts(chrome, monkeypatch)
    chrome.tab().token = None
    assert await transport.logged_in(relogin=True) is True
    assert fake.calls == [("password", EMAIL, PASSWORD)]
    assert PASSWORD not in caplog.text


def test_the_password_and_email_are_masked_in_logs_health_and_the_dashboard(caplog):
    caplog.set_level(logging.INFO)
    later = PASSWORD[::-1] + "-changed"
    with serve(Settings(auto_login="password", login_email=EMAIL, login_password=PASSWORD)) as http:
        log = logging.getLogger("qwen_proxy.test")
        log.warning("an error that quotes %s / %s", EMAIL, PASSWORD)        # set_secrets at start (app.py)
        saved = http.post("/ui/api/settings", headers=token_of(http),
                          json={"key": "QWEN_PROXY_LOGIN_PASSWORD", "value": later})
        log.warning("another that quotes %s", later)                          # set_secrets on a live change
        texts = {p: http.get(p).text for p in ("/health", "/ui/api/status", "/ui/api/settings", "/ui/api/logs")}
        health = http.get("/health").json()
        groups = http.get("/ui/api/settings").json()["groups"]
    assert saved.status_code == 200 and saved.json()["applied"] is True
    for path, text in texts.items():
        assert PASSWORD not in text and later not in text and EMAIL not in text, path
    assert texts["/ui/api/logs"].count("[redacted]") >= 3
    assert health["login"] == {"method": "password", "attempts": 0, "last": None, "reason": None, "cooldown": 0.0,
                               "running": False, "waiting": None}
    login = next(g for g in groups if g["name"] == "Login")["settings"]
    rows = {r["key"]: r for r in login}
    assert list(rows) == ["QWEN_API_KEY", "QWEN_TOKEN", "QWEN_PROXY_AUTO_LOGIN", "QWEN_PROXY_LOGIN_EMAIL",
                          "QWEN_PROXY_LOGIN_PASSWORD"]
    assert rows["QWEN_PROXY_AUTO_LOGIN"]["value"] == "password"
    assert (rows["QWEN_PROXY_LOGIN_PASSWORD"]["value"], rows["QWEN_PROXY_LOGIN_PASSWORD"]["kind"]) == ("set", "secret")
    assert rows["QWEN_PROXY_LOGIN_EMAIL"]["value"] == "set"
    assert not any(g["name"] == "Other" for g in groups)


def test_start_warns_when_password_lacks_credentials(monkeypatch, caplog):
    from qwen_proxy.server import app as app_mod

    class Transport:
        kind = "browser"

        async def start(self):
            pass

        async def logged_in(self):
            return False

    class Backend:
        transport = Transport()

    async def backend():
        return Backend()

    monkeypatch.setattr(app_mod, "_default_backend", backend)
    use("password", login_email=EMAIL)
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.relogin"):
        asyncio.run(app_mod._start_browser())
    assert "QWEN_PROXY_AUTO_LOGIN=password: QWEN_PROXY_LOGIN_PASSWORD is not set" in caplog.text


def test_a_short_password_is_masked_too(caplog):
    caplog.set_level(logging.INFO)
    short = "Pw7!abc"                                                # 7 characters
    with serve(Settings(auto_login="password", login_email=EMAIL, login_password=short)) as http:
        logging.getLogger("qwen_proxy.test").warning("an error that quotes %s", short)
        logs = http.get("/ui/api/logs").text
    assert short not in logs and "quotes [redacted]" in logs


# -- 6. read-only callers only ask; a new chat logs back in ----------------------------------------------------


async def test_read_only_callers_make_no_attempt_and_a_new_chat_does(chrome, transport, monkeypatch):
    from qwen_proxy import account
    from qwen_proxy.client import QwenClient
    from qwen_proxy.server import app as app_mod
    from qwen_proxy.server import dashboard
    from qwen_proxy.usage import USAGE

    settings = Settings(auto_login="password", login_email=EMAIL, login_password=PASSWORD)
    set_settings(settings)
    fake = attempts(chrome, monkeypatch)
    chrome.tab().token = None
    client = QwenClient(transport, settings=settings)

    async def backend():
        return client

    monkeypatch.setattr(app_mod, "_default_backend", backend)
    monkeypatch.setattr(account, "CHECK_EVERY", 0)
    assert await QwenClient(transport, settings=settings).logged_in(None) is False   # qwen-proxy doctor (cli.py)
    assert (await USAGE.read(transport, None, refresh=True))["available"] is False   # qwen-proxy usage, /v1/usage
    await dashboard._recheck(settings, backend)                                      # the dashboard's recheck
    assert account.ACCOUNT.logged_in is False
    await app_mod._start_browser()                                                    # startup
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(app_mod._watch_account(), 0.3)                         # the hourly account check
    assert fake.calls == [] and RELOGIN.attempts == 0
    assert await client._chat_mode(None) == "normal"                                  # before a new chat is created
    assert fake.calls == [("password", EMAIL, PASSWORD)] and chrome.tab().token == FRESH


# -- 7. the cooldown holds across processes; "already" starts none -----------------------------------------------


async def test_the_cooldown_outlives_a_restart(chrome, transport, monkeypatch):
    use("google")
    fake = attempts(chrome, monkeypatch)
    chrome.tab().token = None
    assert await transport.renew_login() is True and len(fake.calls) == 1
    RELOGIN.clear()                                                  # a restart, or another qwen-proxy: memory empty
    chrome.tab().token = None
    assert RELOGIN.cooldown() > 590
    assert await transport.renew_login() is False and len(fake.calls) == 1
    assert RELOGIN.attempts == 0                                     # it never started one
    monkeypatch.setattr(relogin_mod, "_COOLDOWN", 0.0)
    assert await transport.renew_login() is True and len(fake.calls) == 2


async def test_an_already_outcome_starts_no_cooldown(chrome, transport, monkeypatch):
    use("google")
    fake = attempts(chrome, monkeypatch)
    real = fake.__call__

    async def already(*args):
        fake.calls.append(args[1:2])
        return Outcome("already", args[1])

    monkeypatch.setattr(relogin_mod, "_attempt", already)
    chrome.tab().token = None
    assert await transport.renew_login() is True and RELOGIN.last == Outcome("already", "google")
    assert RELOGIN.cooldown() == 0
    RELOGIN.clear()
    assert RELOGIN.cooldown() == 0                                   # nor in the file
    monkeypatch.setattr(relogin_mod, "_attempt", real)
    assert await transport.renew_login() is True and len(fake.calls) == 2   # a real logout right after gets one
