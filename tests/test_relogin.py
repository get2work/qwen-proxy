"""Auto-login of the Chrome tab (relogin.py, QWEN_PROXY_AUTO_LOGIN).

Every flow runs the REAL relogin() in a headless Chrome of its own (own port and profile, never 9222) against
tests/fixtures/login/: a fake chat.qwen.ai served on 127.0.0.1 (the logged-out chat page, /auth with the site's
classes, the email/password form, "Continue with Google") and, on localhost, a different origin, fake Google pages
(a direct redirect back, an account chooser, a password page, a page that never finishes) and auth.qwen.ai with its CORS. Every DevTools
command of every session is recorded, so a test can show that nothing was typed. Skipped with no Chromium.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import hashlib
import http.server
import json
import logging
import os
import threading
import time
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

import aiohttp
import pytest

from fakes import auths
from qwen_proxy import cdp, notify, relogin
from qwen_proxy.cdp import CDPPage
from qwen_proxy.contracts import Login
from qwen_proxy.errors import ConnectionLost, TransportError, UpstreamTimeout
from qwen_proxy.relogin import Outcome, ReloginState, check_method, check_setup, method_of, remember, whose_login
from qwen_proxy.settings import Settings, set_settings
from test_captcha_solver import Chrome

FIXTURES = Path(__file__).parent / "fixtures" / "login"
USER = "user@example.com"
OTHER = "other@example.com"
PASSWORD = "pw-for-tests-only-7Qx!"          # a placeholder; the tests look for it in every log line
TYPING = {"Input.insertText", "Input.dispatchKeyEvent", "Input.imeSetComposition", "Input.insertText"}


def use(method: str = "google", *, email: str | None = None, password: str | None = None) -> Settings:
    settings = Settings()
    settings.auto_login = method          # declared by settings.py later; setattr works before and after
    settings.login_email = email
    settings.login_password = password
    set_settings(settings)
    return settings


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    for name, value in {"_FLOW_TIMEOUT": 8.0, "_PAGE_WAIT": 6.0, "_HAND_OFF_WAIT": 1.0, "_BEEP_EVERY": 0.05,
                        "_POLL": 0.05}.items():
        monkeypatch.setattr(relogin, name, value)
    monkeypatch.setattr(relogin, "RELOGIN", ReloginState())
    beeps: list[int] = []
    monkeypatch.setattr(notify, "beep", lambda: beeps.append(1))
    monkeypatch.setattr(notify, "_focus_os_window", lambda title, page: None)
    notify.set_focus(False)
    yield beeps
    notify.set_focus(None)


# -- settings (no browser) -----------------------------------------------------------------------


def test_the_method_is_off_by_default_and_checked():
    assert method_of(Settings()) == "off"
    for value, method in (("google", "google"), (" Password ", "password"), ("off", "off"), ("", "off"),
                          (None, "off"), ("nonsense", "off")):
        settings = Settings()
        settings.auto_login = value
        assert method_of(settings) == method, value
    for good in ("off", "google", "PASSWORD"):
        check_method(good)
    with pytest.raises(ValueError, match="off, google or password"):
        check_method("yes")


@pytest.mark.parametrize("email, password, missing", [
    (None, None, "QWEN_PROXY_LOGIN_EMAIL and QWEN_PROXY_LOGIN_PASSWORD are not set"),
    (USER, None, "QWEN_PROXY_LOGIN_PASSWORD is not set"),
    (None, PASSWORD, "QWEN_PROXY_LOGIN_EMAIL is not set"),
])
def test_missing_credentials_warn_at_startup(caplog, email, password, missing):
    settings = use("password", email=email, password=password)
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.relogin"):
        assert check_setup(settings) == missing
    assert f"QWEN_PROXY_AUTO_LOGIN=password: {missing}; qwen-proxy will not log in by itself" in caplog.text
    assert PASSWORD not in caplog.text
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.relogin"):
        assert check_setup(use("password", email=USER, password=PASSWORD)) is None
        assert check_setup(use("google")) is None and check_setup(use("off")) is None
    assert caplog.text == ""


def test_a_refusal_is_kept_on_disk_as_a_salted_fingerprint():
    ReloginState().refuse(USER, PASSWORD)
    later = ReloginState()                                            # a restart: nothing in memory
    assert later.refused(USER.upper(), PASSWORD)
    assert not later.refused(USER, PASSWORD + "2") and not later.refused(OTHER, PASSWORD)
    assert later.path() == Path(os.environ["QWEN_PROXY_CONFIG"]).parent / "relogin_state.json"
    saved = json.loads(later.path().read_text(encoding="utf-8"))
    text = json.dumps(saved)
    assert PASSWORD not in text and USER not in text
    assert hashlib.sha256(f"{USER}\0{PASSWORD}".encode()).hexdigest() not in text   # salted, not a bare hash
    assert [p.name for p in later.path().parent.iterdir() if p.name.endswith(".tmp")] == []


# -- the fake sites ---------------------------------------------------------------------------------


class _Site(http.server.ThreadingHTTPServer):
    scenario: dict
    signins: list
    asked: list                   # (host, path, headers) of every question whose login a token is
    qwen: str
    google: str

    def handle_error(self, request, client_address) -> None:
        pass  # Chrome drops keep-alive sockets when a page goes away


def CORS(site: _Site) -> dict[str, str]:  # noqa: N802
    """What auth.qwen.ai allows chat.qwen.ai's page."""
    return {"Access-Control-Allow-Origin": site.qwen, "Access-Control-Allow-Credentials": "true"}


class _Handler(http.server.SimpleHTTPRequestHandler):
    server: _Site

    def log_message(self, *args) -> None:
        pass

    def _send(self, status: int, ctype: str, body: str, headers: dict | None = None) -> None:
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def _json(self, status: int, value: dict) -> None:
        self._send(status, "application/json", json.dumps(value))

    def do_GET(self) -> None:  # noqa: N802
        site, path = self.server, urlsplit(self.path).path
        s = site.scenario
        if path == "/scenario.js":
            return self._send(200, "text/javascript", "window.SCENARIO = " + json.dumps(
                {**s, "qwen": site.qwen, "google": site.google}) + ";")
        if path in ("/", "/auth") or path.startswith("/c/"):
            self.path = "/qwen.html"
        elif path == "/oauth/google/login":
            back = f"{site.qwen}/auth#access_token=tok-{quote(s['accounts'][0])}"
            where = {"direct": back, "chooser": "/google/chooser", "password": "/google/password",
                     "stall": "/google/stall", "signup": f"{site.qwen}/auth#oauth_sub=s1&oauth_token=t1"}[s["google"]]
            return self._send(302, "text/plain", "", {"Location": where})
        elif path.startswith("/google/"):
            self.path = f"/{path.removeprefix('/google/')}.html"
        elif path.endswith("/auths/"):
            return self._auths(path)
        return super().do_GET()

    def _auths(self, path: str) -> None:
        site, host = self.server, self.headers["Host"].split(":")[0]
        site.asked.append((host, path, dict(self.headers)))
        time.sleep(site.scenario.get("slow", 0))
        auth = self.headers.get("Authorization", "")
        email = unquote(auth.removeprefix("Bearer tok-")) if auth.startswith("Bearer tok-") else None
        there = "https://auth.qwen.ai" if host == "localhost" else "https://chat.qwen.ai"
        status, body = site.scenario.get("auths") or auths(there + path, email)
        location = {"Location": f"{site.google}/elsewhere/auths/"} if status == 302 else {}
        return self._send(status, "application/json", body if isinstance(body, str) else json.dumps(body), CORS(site) | location)

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._send(200, "text/plain", "", CORS(self.server) | {
            "Access-Control-Allow-Headers": "authorization,source,version,timezone,x-request-id,x-request-origin,content-type"})

    def do_POST(self) -> None:  # noqa: N802
        site, path = self.server, urlsplit(self.path).path
        if path != "/api/v2/auths/signin":
            return self._json(404, {"success": False})
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        site.signins.append(body)
        s = site.scenario
        if body.get("email") == s.get("email") and body.get("password") == hashlib.sha256(
                str(s.get("password")).encode()).hexdigest():
            data = {"code": "NEED_CODE"} if s.get("code") else {"token": "tok-" + quote(body["email"]), "id": "u-1"}
        else:
            data = {"code": "Unauthorized", "message": "Incorrect email or password."}
        return self._json(200, {"success": True, "data": data})


@pytest.fixture(scope="module")
def server():
    site = _Site(("127.0.0.1", 0), functools.partial(_Handler, directory=str(FIXTURES)))
    port = site.server_address[1]
    site.qwen, site.google = f"http://127.0.0.1:{port}", f"http://localhost:{port}"
    threading.Thread(target=site.serve_forever, daemon=True).start()
    yield site
    site.shutdown()
    site.server_close()


@pytest.fixture
def site(server, monkeypatch):
    server.scenario = {"google": "direct", "accounts": [USER]}
    server.signins, server.asked = [], []
    assert "https://auth.qwen.ai/api/v2/auths/" in relogin._AUTH_JS
    monkeypatch.setattr(relogin, "_AUTH_JS", relogin._AUTH_JS.replace("https://auth.qwen.ai", server.google))
    return server


@pytest.fixture(scope="module")
def headless_chrome(tmp_path_factory):
    try:
        executable = cdp.find_browser(None)
    except TransportError:
        pytest.skip("no Chromium-based browser installed")
    browser = Chrome(executable, tmp_path_factory)
    yield browser
    browser.stop()


@pytest.fixture
def calls(monkeypatch):
    """(method, params, session url) of every DevTools command any session sends, relogin's popup sessions too."""
    seen: list[tuple[str, dict, str]] = []
    real = CDPPage.send

    async def send(self, method, params=None, *, timeout=30):
        seen.append((method, dict(params or {}), self.ws_url))
        return await real(self, method, params, timeout=timeout)

    monkeypatch.setattr(CDPPage, "send", send)
    return seen


async def _targets(port: int) -> list[dict]:
    async with aiohttp.ClientSession() as session:
        async with session.get(f"http://127.0.0.1:{port}/json/list") as resp:
            return [t for t in await resp.json(content_type=None) if t.get("type") == "page"]


async def _look(page: CDPPage, expression: str):
    result = await CDPPage.send(page, "Runtime.evaluate", {"expression": expression, "returnByValue": True})
    return (result.get("result") or {}).get("value")


@pytest.fixture
async def open_page(headless_chrome, site, calls):
    pages: list[CDPPage] = []

    async def opener(path: str = "/", *, token: str | None = None) -> CDPPage:
        port = await headless_chrome.port()
        async with aiohttp.ClientSession() as session:
            async with session.put(f"http://127.0.0.1:{port}/json/new?about:blank") as resp:
                target = await resp.json(content_type=None)
        page = await CDPPage.connect(target["webSocketDebuggerUrl"], _target=target)
        pages.append(page)
        await CDPPage.send(page, "Page.navigate", {"url": f"{site.qwen}/c/blank"})
        await _loaded(page)
        set_token = f"localStorage.setItem('token', {json.dumps(token)})" if token else "0"
        await _look(page, f"localStorage.clear(); {set_token}")
        await CDPPage.send(page, "Page.navigate", {"url": f"{site.qwen}{path}"})
        await _loaded(page)
        calls.clear()
        return page

    yield opener
    for page in pages:
        if not page.closed:
            with contextlib.suppress(Exception):
                await CDPPage.send(page, "Page.close", timeout=5)
        await page.close()
    port = await headless_chrome.port()
    for target in await _targets(port):             # popups a test left open
        if "127.0.0.1" in target.get("url", "") or "localhost" in target.get("url", ""):
            async with aiohttp.ClientSession() as session:
                with contextlib.suppress(Exception):
                    await session.get(f"http://127.0.0.1:{port}/json/close/{target['id']}")


async def _loaded(page: CDPPage) -> None:
    for _ in range(200):
        with contextlib.suppress(TransportError):
            if await _look(page, "document.readyState === 'complete' && !!document.getElementById('root') "
                                 "&& document.getElementById('root').childElementCount > 0"):
                return
        await asyncio.sleep(0.025)
    raise AssertionError("the fake page did not load")


def typed(calls) -> list[str]:
    return [method for method, _, _ in calls if method in TYPING]


def methods(calls) -> list[str]:
    return [method for method, _, _ in calls]


async def logged_in_as(page: CDPPage) -> str | None:
    token = await _look(page, "localStorage.getItem('token')")
    return unquote(token.removeprefix("tok-")) if token else None


# -- whose login it is --------------------------------------------------------------------------------


async def test_whose_login_it_is_is_asked_across_origins_with_the_sites_headers(open_page, site):
    page = await open_page("/", token="tok-" + quote(USER))
    await _look(page, "document.body.insertAdjacentHTML('beforeend', '<i title=\"/qwen-chat-fe/0.3.74/\"></i>')")
    login = await whose_login(page)
    assert login == Login("in", USER, 200) and USER not in repr(login)
    [(host, path, headers)] = site.asked
    sent = {name.lower(): value for name, value in headers.items()}
    assert (host, path) == ("localhost", "/api/v2/auths/") and sent["x-request-origin"] == sent["origin"] == site.qwen
    assert (sent["authorization"], sent["source"], sent["version"]) == ("Bearer tok-" + quote(USER), "web", "0.3.74")
    assert "GMT" in sent["timezone"] and "(" not in sent["timezone"] and len(sent["x-request-id"]) == 36


@pytest.mark.parametrize(("says", "login"), [
    (None, Login("over", status=200)),                                    # Unauthorized, inside an HTTP 200
    ((401, {"detail": "401 Unauthorized"}), Login("over", status=401)),
    ((200, {"id": "u-1", "email": USER}), Login("in", USER, 200)),        # not in `data`
    ((200, {"success": True, "data": {"id": "u-1"}}), Login("in", None, 200)),
    ((200, {"success": True, "data": None}), Login("unknown", status=200)),
    ((200, "<html>a challenge</html>"), Login("unknown", status=200)),
    ((200, "null"), Login("unknown", status=200)),
    ((502, "bad gateway"), Login("unknown", status=502)),
    ((302, ""), Login("unknown")),                                       # not followed: the token would go along
])
async def test_what_qwen_answers_is_told_apart(open_page, site, says, login):
    site.scenario["auths"] = says
    assert await whose_login(await open_page("/", token="a-dead-token")) == login
    assert [path for _, path, _ in site.asked] == ["/api/v2/auths/"]


@pytest.mark.parametrize("who", ["the page", "DevTools"])
async def test_a_question_that_hangs_ends_by_itself(open_page, site, monkeypatch, who):
    site.scenario["slow"] = 3
    page = await open_page("/", token="tok-" + quote(USER))
    if who == "the page":
        assert "timeout(13000)" in relogin._AUTH_JS
        monkeypatch.setattr(relogin, "_AUTH_JS", relogin._AUTH_JS.replace("timeout(13000)", "timeout(300)"))
    else:
        monkeypatch.setattr(relogin, "_ASK_TIMEOUT", 0.3)
    assert await whose_login(page) == Login("unknown") and site.asked


async def test_a_lost_tab_is_no_unknown_login():
    class Lost:
        async def evaluate(self, *args, **options):
            raise ConnectionLost("the tab went away")

    with pytest.raises(ConnectionLost):
        await whose_login(Lost())


@pytest.mark.parametrize("what", ["the page", "a command"])
async def test_a_chrome_that_hangs_is_left_to_a_person(open_page, site, monkeypatch, caplog, what):
    use("google")
    page, real = await open_page("/auth" if what == "the page" else "/c/blank"), CDPPage.send
    monkeypatch.setattr(relogin, "_PAGE_WAIT", 0.2)

    async def send(self, method, params=None, *, timeout=30):
        if method == "Page.navigate" if what == "a command" else "/*relogin*/" in str(params):
            raise UpstreamTimeout(f"{method}: no DevTools reply within {timeout:g} s")
        return await real(self, method, params, timeout=timeout)

    monkeypatch.setattr(CDPPage, "send", send)
    if what == "a command":
        monkeypatch.setattr(relogin, "_on_login_page", lambda state: False)
    outcome = await relogin.relogin(page, base=site.qwen)
    assert (outcome.result, outcome.method) == ("failed", "google") and "leaving it to a person" in caplog.text
    assert outcome.reason == ('no "Continue with Google" button on the Qwen login page' if what == "the page" else
                              "the browser failed: Page.navigate: no DevTools reply within 15 s")


async def test_without_a_token_nobody_is_asked(open_page, site):
    assert await whose_login(await open_page("/")) == Login("none") and site.asked == []


async def test_a_login_that_qwen_does_not_confirm_is_not_called_logged_in(open_page, site, caplog):
    use("google")
    site.scenario["auths"] = (502, "bad gateway")
    page = await open_page("/")
    outcome = await relogin.relogin(page, base=site.qwen)
    why = "Qwen did not say who is signed in (HTTP 502)"
    assert outcome == Outcome("failed", "google", f"the login could not be confirmed: {why}")
    assert f"no login to Qwen within 1 s: {why}" in caplog.text and USER not in caplog.text


# -- google -----------------------------------------------------------------------------------------


async def test_google_goes_straight_back_from_the_logged_out_chat_page(open_page, site, calls, fast):
    use("google")
    page = await open_page("/")
    outcome = await relogin.relogin(page, base=site.qwen)
    assert outcome == Outcome("logged_in", "google")
    assert outcome.ok and await logged_in_as(page) == USER and relogin.RELOGIN.email == USER
    assert typed(calls) == [] and "Page.navigate" not in methods(calls)   # the chat page's own "Log in" was clicked
    assert [p["type"] for m, p, _ in calls if m == "Input.dispatchMouseEvent" and p["type"] != "mouseMoved"] \
        == ["mousePressed", "mouseReleased"] * 2                           # "Log in", then "Continue with Google"
    assert fast == []


async def test_google_from_the_auth_page_itself(open_page, site, calls):
    use("google")
    page = await open_page("/auth")
    assert (await relogin.relogin(page, base=site.qwen)).result == "logged_in"
    assert await logged_in_as(page) == USER and typed(calls) == []


async def test_google_from_any_other_page_opens_the_login_page(open_page, site, calls):
    use("google")
    page = await open_page("/")
    await _look(page, "document.querySelector('.auth-buttons').remove()")   # no "Log in" button to click
    assert (await relogin.relogin(page, base=site.qwen)).result == "logged_in"
    assert [p["url"] for m, p, _ in calls if m == "Page.navigate"] == [f"{site.qwen}/auth"]


async def test_google_chooser_with_one_account_picks_it(open_page, site, calls):
    use("google")
    site.scenario = {"google": "chooser", "accounts": [USER]}
    page = await open_page("/auth")
    assert (await relogin.relogin(page, base=site.qwen)).result == "logged_in"
    assert await logged_in_as(page) == USER and typed(calls) == []


async def test_google_chooser_with_two_accounts_picks_the_last_qwen_account(open_page, site, calls):
    use("google")
    site.scenario = {"google": "chooser", "accounts": [OTHER, USER]}
    page = await open_page("/", token="tok-" + quote(USER))
    await remember(page)                             # what browser.py does while the tab is logged in
    assert relogin.RELOGIN.email == USER
    await _look(page, "localStorage.clear()")
    await CDPPage.send(page, "Page.reload")
    await _loaded(page)
    assert (await relogin.relogin(page, base=site.qwen)).result == "logged_in"
    assert await logged_in_as(page) == USER and typed(calls) == []


async def test_google_chooser_with_two_accounts_and_none_known_goes_to_the_person(open_page, site, calls, fast):
    use("google")
    site.scenario = {"google": "chooser", "accounts": [OTHER, USER]}
    page = await open_page("/auth")
    outcome = await relogin.relogin(page, base=site.qwen)
    assert outcome == Outcome("failed", "google", "Google offers 2 accounts and no Qwen account was seen yet")
    assert await logged_in_as(page) is None and typed(calls) == [] and fast


async def test_google_password_page_is_handed_off_with_nothing_typed(open_page, site, calls, fast, caplog):
    use("google", email=USER, password=PASSWORD)     # a Qwen password set must not change anything for Google
    site.scenario = {"google": "password", "accounts": [USER]}
    page = await open_page("/auth")
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.relogin"):
        outcome = await relogin.relogin(page, base=site.qwen)
    assert outcome == Outcome("failed", "google", "Google asks for a password")
    assert "auto-login: Google asks for a password; leaving it to a person" in caplog.text
    assert typed(calls) == [] and fast                                 # nothing sent to type, and the beep
    assert "/password" in await _look(page, "location.pathname") and await _look(page, "window.__keys") == []


async def test_after_a_hand_off_the_person_logs_in(open_page, site, monkeypatch, fast):
    monkeypatch.setattr(relogin, "_HAND_OFF_WAIT", 20.0)
    use("google")
    site.scenario = {"google": "password", "accounts": [USER]}
    page = await open_page("/auth")
    waiting = asyncio.ensure_future(relogin.relogin(page, base=site.qwen))
    for _ in range(400):
        if fast:
            break
        await asyncio.sleep(0.02)
    assert fast and not waiting.done()
    # The person types their password at Google; Google sends the tab back logged in.
    await CDPPage.send(page, "Page.navigate", {"url": f"{site.qwen}/auth#access_token=tok-{quote(USER)}"})
    outcome = await asyncio.wait_for(waiting, 15)
    assert outcome == Outcome("by_person", "google", "Google asks for a password") and outcome.ok
    assert relogin.RELOGIN.email == USER


async def test_a_google_step_that_never_ends_times_out_to_the_person(open_page, site, calls, monkeypatch, fast):
    monkeypatch.setattr(relogin, "_FLOW_TIMEOUT", 1.5)
    use("google")
    site.scenario = {"google": "stall", "accounts": [USER]}
    page = await open_page("/auth")
    outcome = await relogin.relogin(page, base=site.qwen)
    assert outcome.result == "failed" and outcome.reason == 'no login within 1.5 s of "Continue with Google"'
    assert typed(calls) == [] and fast


async def test_a_missing_google_button_goes_to_the_person(open_page, site, calls, monkeypatch):
    monkeypatch.setattr(relogin, "_PAGE_WAIT", 1.0)
    use("google")
    site.scenario = {"google": "direct", "accounts": [USER], "google_button": False}
    page = await open_page("/auth")
    outcome = await relogin.relogin(page, base=site.qwen)
    assert outcome == Outcome("failed", "google", 'no "Continue with Google" button on the Qwen login page')
    assert "Input.dispatchMouseEvent" not in methods(calls)


async def test_a_new_qwen_account_is_never_confirmed(open_page, site, calls):
    use("google")
    site.scenario = {"google": "signup", "accounts": [USER]}
    page = await open_page("/auth")
    outcome = await relogin.relogin(page, base=site.qwen)
    assert outcome.result == "failed" and "confirm a new Qwen account" in outcome.reason
    assert await _look(page, "!!document.querySelector('.qwenchat-auth-pc-callback-button')")


async def test_a_popup_is_driven_then_closed(open_page, site, calls, headless_chrome):
    use("google")
    site.scenario = {"google": "chooser", "accounts": [USER], "popup": True, "popup_stays": True}
    page = await open_page("/auth")
    assert (await relogin.relogin(page, base=site.qwen)).result == "logged_in"
    assert await logged_in_as(page) == USER and typed(calls) == []
    assert any(url != page.ws_url for m, _, url in calls if m == "Input.dispatchMouseEvent")   # clicked in the popup
    assert "Target.closeTarget" in methods(calls)
    left = [t for t in await _targets(await headless_chrome.port()) if t["id"] != page.target_id
            and ("localhost" in t.get("url", "") or "/auth" in t.get("url", ""))]
    assert left == []


async def test_the_second_logout_within_the_cooldown_makes_no_attempt(open_page, site, calls):
    use("google")
    page = await open_page("/")
    assert (await relogin.relogin(page, base=site.qwen)).result == "logged_in"
    await _look(page, "localStorage.clear()")
    calls.clear()
    outcome = await relogin.relogin(page, base=site.qwen)
    assert outcome.result == "cooldown" and not outcome.ok and calls == []
    assert relogin.RELOGIN.attempts == 1


async def test_callers_during_an_attempt_share_it(open_page, site):
    use("google")
    page = await open_page("/")
    first, second = await asyncio.gather(relogin.relogin(page, base=site.qwen), relogin.relogin(page, base=site.qwen))
    assert first == second == Outcome("logged_in", "google") and relogin.RELOGIN.attempts == 1


async def test_setting_off_makes_no_attempt(open_page, site, calls):
    set_settings(Settings())
    page = await open_page("/")
    assert await relogin.relogin(page, base=site.qwen) == Outcome("off")
    assert calls == [] and relogin.RELOGIN.attempts == 0


async def test_an_already_logged_in_tab_is_left_alone(open_page, site, calls):
    use("google")
    page = await open_page("/", token="tok-" + quote(USER))
    assert (await relogin.relogin(page, base=site.qwen)).result == "already"
    assert "Input.dispatchMouseEvent" not in methods(calls) and "Page.navigate" not in methods(calls)
    assert relogin.RELOGIN.cooldown() == 0 and ReloginState().cooldown() == 0   # in memory and in the file
    await _look(page, "localStorage.clear()")                                     # a real logout right after
    assert (await relogin.relogin(page, base=site.qwen)).result == "logged_in"


# -- password -----------------------------------------------------------------------------------------


async def test_password_login_fills_the_qwen_form_once(open_page, site, calls, fast):
    use("password", email=USER, password=PASSWORD)
    site.scenario = {"google": "direct", "accounts": [USER], "email": USER, "password": PASSWORD}
    page = await open_page("/")
    outcome = await relogin.relogin(page, base=site.qwen)
    assert outcome == Outcome("logged_in", "password") and await logged_in_as(page) == USER
    assert len(site.signins) == 1
    assert site.signins[0]["password"] == hashlib.sha256(PASSWORD.encode()).hexdigest()   # the page hashed it
    inserted = [(p.get("text"), url) for m, p, url in calls if m == "Input.insertText"]
    assert [text for text, _ in inserted] == [USER, PASSWORD] and {url for _, url in inserted} == {page.ws_url}
    assert typed(calls) == ["Input.insertText"] * 2 and fast == []


async def test_a_wrong_password_is_handed_off_once_and_never_sent_again(open_page, site, calls, monkeypatch, fast):
    use("password", email=USER, password=PASSWORD)
    site.scenario = {"google": "direct", "accounts": [USER], "email": USER, "password": "the-right-one"}
    page = await open_page("/auth")
    outcome = await relogin.relogin(page, base=site.qwen)
    assert outcome == Outcome("failed", "password", "Qwen refused the login: Incorrect email or password.")
    assert len(site.signins) == 1 and fast
    monkeypatch.setattr(relogin, "_COOLDOWN", 0.0)
    calls.clear()
    again = await relogin.relogin(page, base=site.qwen)
    assert again.result == "refused" and "QWEN_PROXY_LOGIN_PASSWORD" in again.reason
    assert len(site.signins) == 1 and typed(calls) == []
    monkeypatch.setattr(relogin, "RELOGIN", ReloginState())          # a restart, or another qwen-proxy
    assert (await relogin.relogin(page, base=site.qwen)).result == "refused"
    assert len(site.signins) == 1 and typed(calls) == []
    saved = relogin.RELOGIN.path().read_text(encoding="utf-8")
    assert PASSWORD not in saved and USER not in saved
    use("password", email=USER, password="the-right-one")              # a changed password is sent
    assert (await relogin.relogin(page, base=site.qwen)).result == "logged_in" and len(site.signins) == 2


async def test_a_verification_code_step_is_handed_off(open_page, site, calls, fast):
    use("password", email=USER, password=PASSWORD)
    site.scenario = {"google": "direct", "accounts": [USER], "email": USER, "password": PASSWORD, "code": True}
    page = await open_page("/auth")
    outcome = await relogin.relogin(page, base=site.qwen)
    assert outcome == Outcome("failed", "password", "Qwen asks for a verification code")
    assert len(site.signins) == 1 and fast and await logged_in_as(page) is None


async def test_missing_credentials_make_no_attempt(open_page, site, calls, caplog):
    use("password", email=USER)
    page = await open_page("/auth")
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.relogin"):
        outcome = await relogin.relogin(page, base=site.qwen)
    assert outcome == Outcome("no_credentials", "password", "QWEN_PROXY_LOGIN_PASSWORD is not set")
    assert calls == [] and site.signins == [] and relogin.RELOGIN.attempts == 0
    assert "QWEN_PROXY_LOGIN_PASSWORD is not set" in caplog.text


async def test_the_password_is_in_no_log_line(open_page, site, calls, monkeypatch, caplog):
    root = logging.getLogger()
    monkeypatch.setattr(root, "level", logging.DEBUG)
    use("password", email=USER, password=PASSWORD)
    texts: list[str] = []
    with caplog.at_level(logging.DEBUG):
        for right, code in ((PASSWORD, False), ("the-right-one", False), (PASSWORD, True)):
            monkeypatch.setattr(relogin, "RELOGIN", ReloginState())
            relogin.RELOGIN.path().unlink(missing_ok=True)             # the refusal and cooldown are kept on disk
            site.scenario = {"google": "direct", "accounts": [USER], "email": USER, "password": right, "code": code}
            page = await open_page("/auth")
            outcome = await relogin.relogin(page, base=site.qwen)
            texts += [repr(outcome), json.dumps(relogin.RELOGIN.snapshot()), str(outcome.reason)]
    assert len(site.signins) == 3 and caplog.records
    logged = "\n".join(r.getMessage() for r in caplog.records) + caplog.text
    found = [i for i, text in enumerate([logged, *texts]) if PASSWORD in text]
    assert found == [], "the password was found in a log line or an outcome (indexes only, not the text)"
