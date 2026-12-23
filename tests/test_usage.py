"""Qwen usage and limits (usage.py): parsing each endpoint, one part failing, the cache, the host and path allowlist
of fetch_entitlement in both transports, the token never logged, and spending a reset card (409 included).

Everything runs against fakes: FakeUsage (a scripted Transport), test_b_browser's fake Chrome, a fake aiohttp
session. Nothing reaches Qwen, and no reset card is ever spent."""

from __future__ import annotations

import json
import logging
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from fakes import Call, FakeTransport
from qwen_proxy import usage as usage_mod
from qwen_proxy.browser import DEVICE_JS, LOCALE_JS, BrowserTransport
from qwen_proxy.contracts import ENTITLEMENT_CALLS, entitlement_url
from qwen_proxy.errors import AuthError, InvalidRequest, QuotaExhausted, UpstreamRejected
from qwen_proxy.http_transport import HttpTransport
from qwen_proxy.settings import Settings
from qwen_proxy.usage import (
    AGENT_ONLY,
    ResetConflict,
    UnknownResetCard,
    UsageState,
    parse_agent,
    parse_cards,
    parse_credits,
    parse_history,
    parse_plan,
    unwrap,
)
from test_b_browser import FakeChrome, FakeTab, Resp, fast

E = "https://sg-entitlement.qwen.com"
M = "https://sg-member.qwen.com"
TOKEN = "eyJhbGciOiJIUzI1NiJ9.eyJzZWNyZXQiOiJ5ZXMifQ.c2VjcmV0LXNpZ25hdHVyZQ"
RESET_AT = 1_893_456_000_000  # 2030-01-01 UTC, ms


def ok(data: Any) -> dict:
    return {"success": True, "httpCode": 200, "data": data, "errMsg": None}


def refused(message: str) -> dict:
    return {"success": False, "httpCode": 500, "data": None, "errMsg": message}


ANSWERS = {
    "/api/member/level/query": ok({"memberType": "go", "expireTime": RESET_AT, "subscribeStatus": 1}),
    "/api/entitlement/agent/usage": ok({"remainingPercent": 72.5, "resetAt": RESET_AT, "memberType": "lite",
                                        "lowCredits": {"agent": False, "deepresearch_normal": True,
                                                       "warnCredits": 50}}),
    "/api/entitlement/credits/query": ok({"creditsRemain": True}),
    "/api/entitlement/credits/credits/history": ok({
        "totalCredits": 1200, "subscriptionCredits": 1000, "bonusCredits": 200, "total": 2,
        "usageList": [{"id": 9, "title": "credits.dec.video", "date": RESET_AT, "state": "-", "amount": 30},
                      {"title": "Bonus", "amount": "50"}]}),
    "/api/entitlement/reset_card/remain": ok({"coupons": [{"grantId": "g-1", "resetPeriod": "7D", "gmtExpire": RESET_AT},
                                                          {"resetPeriod": "5H"}]}),
}


class FakeUsage(FakeTransport):
    """A Transport with fetch_entitlement: routes by URL path; an answer may be a dict, a callable or an exception."""

    def __init__(self, answers: dict | None = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.answers = dict(ANSWERS if answers is None else answers)

    async def locale(self) -> dict[str, str]:
        return {"la": "de-DE", "tz": "Europe/Berlin"}

    async def fetch_entitlement(self, method, url, payload=None, *, token=None):
        entitlement_url(method, url)  # as the real transports do
        self.calls.append(Call("fetch_entitlement", {"method": method, "url": url, "payload": payload, "token": token}))
        answer = self.answers.get(urlsplit(url).path, {"success": False, "status": 404, "raw": "no route", "body": None})
        if isinstance(answer, BaseException):
            raise answer
        return answer(method, url, payload) if callable(answer) else answer


def paths(fake: FakeUsage) -> list[str]:
    return sorted(urlsplit(c["url"]).path for c in fake.called("fetch_entitlement"))


# ---------------------------------------------------------------------------
# Parsing


def test_parse_agent_full_and_missing():
    agent = parse_agent(ANSWERS["/api/entitlement/agent/usage"]["data"])
    assert agent["remaining_percent"] == 72.5 and agent["low"] is False and agent["member_type"] == "lite"
    assert agent["resets_at"].startswith("2030-01-01") or agent["resets_at"].startswith("2029-12-31")
    assert agent["low_credits"] == {"agent": False, "deepresearch_normal": True}
    assert parse_agent({}) == {"remaining_percent": None, "resets_at": None, "member_type": None, "low": None,
                               "low_credits": None}
    assert parse_agent(None)["remaining_percent"] is None
    assert parse_agent({"remainingPercent": 140, "resetAt": "not a time"})["remaining_percent"] == 100.0
    assert parse_agent({"remainingPercent": True})["remaining_percent"] is None


def test_parse_credits_history_cards_plan():
    assert parse_credits({"creditsRemain": False}) == {"any_left": False}
    assert parse_credits({}) == {"any_left": None} and parse_credits("x") == {"any_left": None}
    history = parse_history(ANSWERS["/api/entitlement/credits/credits/history"]["data"])
    assert (history["total"], history["subscription"], history["bonus"]) == (1200, 1000, 200)
    assert [e["amount"] for e in history["history"]] == [-30, 50] and history["history"][0]["id"] == "9"
    assert history["history"][1]["date"] is None
    assert parse_history({}) == {"total": None, "subscription": None, "bonus": None, "history": []}
    cards = parse_cards(ANSWERS["/api/entitlement/reset_card/remain"]["data"])
    assert [c["id"] for c in cards] == ["g-1"] and cards[0]["period"] == "7D" and cards[0]["expires"]
    assert parse_cards({}) == [] and parse_cards({"coupons": "no"}) == []
    assert parse_cards({"coupons": [{"grantId": 5, "gmtExpire": "2030-01-01 00:00:00"}]}) == [
        {"id": "5", "period": None, "expires": "2030-01-01 00:00:00"}]
    assert parse_plan({"memberType": "go", "subscribeStatus": 1})["tier"] == "lite"
    assert parse_plan({"member_type": "PRO"})["tier"] == "pro"
    assert parse_plan({"memberType": "platinum"}) == {"tier": "free", "raw_tier": "platinum", "expires": None,
                                                      "status": None}
    assert parse_plan({}) == {"tier": "free", "raw_tier": None, "expires": None, "status": None}


def test_unwrap_envelope_transport_failure_and_bare_answers():
    assert unwrap(ok({"a": 1}), "x") == {"a": 1}
    with pytest.raises(UpstreamRejected, match="x: quota service down"):
        unwrap(refused("quota service down"), "x")
    with pytest.raises(UpstreamRejected, match="msg"):
        unwrap({"success": True, "httpCode": 200, "data": {}, "errMsg": "msg"}, "x")
    with pytest.raises(AuthError, match="HTTP 401"):
        unwrap({"success": False, "status": 401, "raw": "", "body": {"errMsg": "login"}}, "x")
    with pytest.raises(UpstreamRejected, match="HTTP 500: boom"):
        unwrap({"success": False, "status": 500, "raw": "boom", "body": None}, "x")
    assert unwrap({"creditsRemain": True}, "x") == {"creditsRemain": True}


# ---------------------------------------------------------------------------
# Reading: the summary, one part failing, the cache


async def test_read_sends_the_fe_query_and_builds_the_summary():
    fake = FakeUsage()
    summary = await UsageState().read(fake, "tok")
    assert paths(fake) == sorted(ANSWERS)
    for call in fake.called("fetch_entitlement"):
        query = parse_qs(urlsplit(call["url"]).query)
        assert {k: v[0] for k, v in query.items() if k not in ("pageNum", "pageSize")} == {
            "biz_id": "ai_qwen", "chat_client": "h5", "device": "pc", "fr": "pc", "pr": "qwen-i18n",
            "la": "de-DE", "tz": "Europe/Berlin", "wv": "0.3.65"}
        assert call["token"] == "tok" and call["payload"] is None
    member = next(c for c in fake.called("fetch_entitlement") if c["url"].startswith(M))
    assert member["method"] == "POST"
    assert summary["available"] is True and summary["errors"] == {}
    assert summary["plan"]["tier"] == "lite" and summary["plan"]["status"] == 1
    assert summary["agent"]["remaining_percent"] == 72.5 and summary["agent"]["low"] is False
    assert summary["credits"] == {"total": 1200, "subscription": 1000, "bonus": 200, "any_left": True,
                                  "history": summary["credits"]["history"]}
    assert len(summary["credits"]["history"]) == 2
    assert summary["reset_cards"] == [{"id": "g-1", "period": "7D", "expires": summary["reset_cards"][0]["expires"]}]
    assert summary["chat"] == {"exhausted": False, "recovers_at": None} and summary["updated_at"]


async def test_one_part_failing_leaves_the_others_and_keeps_its_last_value():
    fake = FakeUsage()
    state = UsageState()
    await state.read(fake)
    fake.answers["/api/entitlement/reset_card/remain"] = refused("cards are down")
    fake.answers["/api/entitlement/agent/usage"] = UpstreamRejected("timeout")
    summary = await state.read(fake, refresh=True)
    assert summary["available"] is True
    assert summary["errors"] == {"reset_cards": "cards are down", "agent": "timeout"}
    assert summary["plan"]["tier"] == "lite" and summary["credits"]["total"] == 1200
    # the last good read of a failing part is still shown
    assert summary["reset_cards"][0]["id"] == "g-1" and summary["agent"]["remaining_percent"] == 72.5


async def test_a_part_that_never_read_is_null_and_named_in_errors():
    fake = FakeUsage({**ANSWERS, "/api/entitlement/reset_card/remain": refused("no"),
                      "/api/entitlement/credits/query": refused("no"),
                      "/api/entitlement/credits/credits/history": refused("no")})
    summary = await UsageState().read(fake)
    assert summary["reset_cards"] is None and summary["credits"] is None
    assert set(summary["errors"]) == {"reset_cards", "credits", "credits_history"}
    assert summary["agent"] is not None


async def test_every_part_failing_is_not_available():
    fake = FakeUsage({})
    summary = await UsageState().read(fake)
    assert summary["available"] is False and set(summary["errors"]) == set(usage_mod.PARTS)
    assert summary["updated_at"] is None


async def test_reads_are_cached_three_minutes_and_refresh_reads_again():
    now = [1000.0]
    fake = FakeUsage()
    state = UsageState(clock=lambda: now[0])
    await state.read(fake)
    await state.read(fake)
    assert len(fake.called("fetch_entitlement")) == len(ANSWERS)
    now[0] += usage_mod.CACHE_SECONDS - 1
    await state.read(fake)
    assert len(fake.called("fetch_entitlement")) == len(ANSWERS)
    await state.read(fake, refresh=True)
    assert len(fake.called("fetch_entitlement")) == 2 * len(ANSWERS)
    now[0] += usage_mod.CACHE_SECONDS
    await state.read(fake)
    assert len(fake.called("fetch_entitlement")) == 3 * len(ANSWERS) and state.reads == 3


async def test_unavailable_without_a_way_to_reach_the_service():
    plain = FakeTransport()  # no fetch_entitlement
    summary = await UsageState().read(plain)
    assert summary["available"] is False and "cannot reach" in summary["errors"]["agent"]
    http = FakeUsage(kind="http")
    summary = await UsageState().read(http)  # browser-less and no API key
    assert summary["available"] is False and "QWEN_API_KEY" in summary["errors"]["plan"]
    assert http.called("fetch_entitlement") == []
    logged_out = FakeUsage(logged_in=False)
    summary = await UsageState().read(logged_out)
    assert "not logged in" in summary["errors"]["agent"] and logged_out.called("fetch_entitlement") == []
    assert (await UsageState().read(FakeUsage(kind="http"), "key-token"))["available"] is True


async def test_health_has_no_history_and_reads_nothing():
    fake = FakeUsage()
    state = UsageState()
    assert state.health()["available"] is None and fake.calls == []
    await state.read(fake)
    health = state.health()
    assert "history" not in health["credits"] and health["credits"]["total"] == 1200


async def test_the_token_is_never_logged(caplog):
    caplog.set_level(logging.DEBUG)
    fake = FakeUsage({**ANSWERS, "/api/entitlement/agent/usage": refused("bad"),
                      "/api/entitlement/reset_card/remain": AuthError("HTTP 401")})
    state = UsageState()
    await state.read(fake, TOKEN)
    fake.answers["/api/entitlement/reset_card/use"] = ok(None)
    fake.answers["/api/entitlement/reset_card/remain"] = ANSWERS["/api/entitlement/reset_card/remain"]
    await state.use_reset_card(fake, "g-1", TOKEN)
    assert caplog.records and all(TOKEN not in r.getMessage() for r in caplog.records)
    assert TOKEN not in json.dumps(state.summary())
    assert any("reset card g-1" in r.getMessage() and r.levelno == logging.WARNING for r in caplog.records)


# ---------------------------------------------------------------------------
# The chat limit


def test_chat_limit_is_recorded_and_clears():
    now = [1_000_000.0]
    state = UsageState(wall=lambda: now[0])
    state.note_chat_limit(QuotaExhausted("limit", recovers_at=now[0] + 600))
    chat = state.chat()
    assert chat["exhausted"] is True and chat["recovers_at"]
    now[0] += 601
    assert state.chat() == {"exhausted": False, "recovers_at": None}
    state.note_chat_limit(QuotaExhausted("limit"))
    assert state.chat() == {"exhausted": True, "recovers_at": None}
    state.note_chat_ok(state.chat_limited)
    assert state.chat()["exhausted"] is False


# ---------------------------------------------------------------------------
# Reset cards


async def test_reset_uses_the_listed_card_then_reads_again():
    fake = FakeUsage()
    fake.answers["/api/entitlement/reset_card/use"] = ok(None)
    result = await UsageState().use_reset_card(fake, "g-1", "tok")
    [use] = [c for c in fake.called("fetch_entitlement") if c["url"].split("?")[0].endswith("/use")]
    assert use["method"] == "POST" and use["payload"] == {"grantId": "g-1"} and use["token"] == "tok"
    assert result["ok"] is True and result["note"] == AGENT_ONLY and "weekly Agent limit only" in AGENT_ONLY
    # read before (the card must be listed) and after
    assert paths(fake).count("/api/entitlement/agent/usage") == 2


async def test_reset_refuses_an_unlisted_card_without_sending_it():
    fake = FakeUsage()
    with pytest.raises(UnknownResetCard, match="g-9"):
        await UsageState().use_reset_card(fake, "g-9")
    with pytest.raises(InvalidRequest):
        await UsageState().use_reset_card(fake, "../x")
    assert "/api/entitlement/reset_card/use" not in paths(fake)


@pytest.mark.parametrize("body, conflict", [
    ({"success": False, "httpCode": 409, "data": None, "errMsg": "already reset"}, True),
    ({"success": True, "httpCode": 409, "data": None, "errMsg": None}, False),
    (None, True),
])
async def test_reset_409_is_read_as_the_fe_reads_it(body, conflict):
    fake = FakeUsage()
    fake.answers["/api/entitlement/reset_card/use"] = {"success": False, "status": 409, "raw": "", "body": body}
    state = UsageState()
    if conflict:
        with pytest.raises(ResetConflict) as info:
            await state.use_reset_card(fake, "g-1")
        assert info.value.http_status == 409 and (body is None or "already reset" in info.value.message)
    else:
        assert (await state.use_reset_card(fake, "g-1"))["ok"] is True
    # the cards are read again either way, and the reset was sent once
    assert paths(fake).count("/api/entitlement/reset_card/remain") == 2
    assert paths(fake).count("/api/entitlement/reset_card/use") == 1


async def test_reset_failure_other_than_409_is_an_upstream_error():
    fake = FakeUsage()
    fake.answers["/api/entitlement/reset_card/use"] = refused("card expired")
    with pytest.raises(UpstreamRejected, match="card expired"):
        await UsageState().use_reset_card(fake, "g-1")


# ---------------------------------------------------------------------------
# The allowlist: only these two hosts, only these paths and methods


def test_every_listed_call_passes_and_nothing_else():
    for method, host, path in ENTITLEMENT_CALLS:
        url = f"https://{host}{path}?biz_id=ai_qwen&la=en-US&tz=Europe%2FBerlin&wv=0.3.65"
        assert entitlement_url(method, url) == url
    assert {h for _, h, _ in ENTITLEMENT_CALLS} == {"sg-entitlement.qwen.com", "sg-member.qwen.com"}


@pytest.mark.parametrize("method, url", [
    ("GET", "https://chat.qwen.ai/api/entitlement/agent/usage"),
    ("GET", "https://sg-entitlement.qwen.com.evil.example/api/entitlement/agent/usage"),
    ("GET", "https://evil.example/api/entitlement/agent/usage"),
    ("GET", "http://sg-entitlement.qwen.com/api/entitlement/agent/usage"),
    ("GET", "https://sg-entitlement.qwen.com:8443/api/entitlement/agent/usage"),
    ("GET", "https://user:pw@sg-entitlement.qwen.com/api/entitlement/agent/usage"),
    ("GET", "https://SG-ENTITLEMENT.qwen.com/api/entitlement/agent/usage"),
    ("GET", "https://sg-entitlement.qwen.com/api/entitlement/reset_card/history"),
    ("GET", "https://sg-entitlement.qwen.com/api/entitlement/agent/usage/"),
    ("GET", "https://sg-entitlement.qwen.com/api/entitlement/agent/usage/../../member/x"),
    ("GET", "https://sg-entitlement.qwen.com/api/entitlement/%61gent/usage"),
    ("GET", "https://sg-entitlement.qwen.com/api/entitlement/agent/usage#x"),
    ("GET", "https://sg-entitlement.qwen.com/api/entitlement/agent/usage?redirect=https://evil"),
    ("GET", "https://sg-entitlement.qwen.com/api/entitlement/agent/usage?la=en&la=de"),
    ("GET", "https://sg-entitlement.qwen.com\\@evil.example/api/entitlement/agent/usage"),
    ("GET", "https://sg-entitlement.qwen.com/api/entitlement/agent/usage\t"),
    ("GET", "https://sg-entitlement.qwen.com/api/entitlement/reset_card/use"),
    ("POST", "https://sg-entitlement.qwen.com/api/entitlement/agent/usage"),
    ("DELETE", "https://sg-entitlement.qwen.com/api/entitlement/reset_card/use"),
    ("POST", "https://sg-member.qwen.com/api/member/order/precreate"),
    ("POST", "https://sg-member.qwen.com/api/member/product/subscribe/cancel"),
    ("POST", "https://sg-entitlement.qwen.com/api/member/level/query"),
    ("GET", "/api/entitlement/agent/usage"),
])
def test_anything_else_is_refused(method, url):
    with pytest.raises(InvalidRequest, match="usage or reset-card"):
        entitlement_url(method, url)


@pytest.fixture
async def chrome():
    async with FakeChrome() as fake:
        fake.add_tab("https://chat.qwen.ai/c/abc")
        yield fake


@pytest.fixture
async def page_transport(chrome, monkeypatch):
    plain = FakeTab.evaluate

    def evaluate(self, expression):
        if expression == LOCALE_JS:
            return {"la": "fr-FR", "tz": "Europe/Paris"}
        if expression == DEVICE_JS:
            return "cna-device-1"
        return plain(self, expression)

    monkeypatch.setattr(FakeTab, "evaluate", evaluate)
    t = fast(BrowserTransport(Settings(), port=chrome.port))
    yield t
    await t.close()


async def test_browser_fetch_entitlement_runs_in_the_page_like_the_fe(chrome, page_transport):
    url = f"{M}/api/member/level/query?biz_id=ai_qwen"
    chrome.routes[url.split("?")[0]] = Resp(text=json.dumps(ok({"memberType": "pro"})))
    assert await page_transport.fetch_entitlement("POST", url) == ok({"memberType": "pro"})
    args = chrome.tab().started[-1]
    assert args["url"] == url and args["method"] == "POST" and args["credentials"] == "include"
    assert args["local_token"] is True and "body" not in args
    assert args["headers"] == {"Accept": "application/json", "Content-Type": "application/json",
                               "X-DeviceId": "cna-device-1"}
    use = f"{E}/api/entitlement/reset_card/use?wv=0.3.65"
    chrome.routes[use.split("?")[0]] = Resp(status=409, text=json.dumps({"success": False, "errMsg": "used"}))
    answer = await page_transport.fetch_entitlement("POST", use, {"grantId": "g"}, token="tok")
    assert answer == {"success": False, "status": 409, "raw": '{"success": false, "errMsg": "used"}',
                      "body": {"success": False, "errMsg": "used"}}
    args = chrome.tab().started[-1]
    assert json.loads(args["body"]) == {"grantId": "g"} and args["headers"]["Authorization"] == "Bearer tok"
    assert "X-DeviceId" not in args["headers"] and args["local_token"] is False
    assert await page_transport.locale() == {"la": "fr-FR", "tz": "Europe/Paris"}


async def test_browser_fetch_entitlement_refuses_before_the_page(chrome, page_transport):
    for method, url in (("GET", "https://chat.qwen.ai/api/v2/chats/"), ("DELETE", f"{E}/api/entitlement/agent/usage"),
                        ("POST", f"{M}/api/member/order/precreate"), ("GET", "https://evil.example/x")):
        with pytest.raises(InvalidRequest):
            await page_transport.fetch_entitlement(method, url)
    assert chrome.tab().started == []


async def test_usage_through_the_page(chrome, page_transport):
    for path, answer in ANSWERS.items():
        host = M if path.startswith("/api/member") else E
        chrome.routes[host + path] = Resp(text=json.dumps(answer))
    summary = await UsageState().read(page_transport)
    assert summary["errors"] == {} and summary["agent"]["remaining_percent"] == 72.5
    sent = chrome.tab().started
    assert len(sent) == len(ANSWERS) and all("la=fr-FR" in a["url"] and "tz=Europe%2FParis" in a["url"] for a in sent)
    assert all(a["url"].startswith((E + "/", M + "/")) for a in sent)


class _Session:
    """Enough of aiohttp.ClientSession for HttpTransport: records requests, answers one JSON body."""

    closed = False

    def __init__(self) -> None:
        self.sent: list[tuple[str, str, dict]] = []

    def get(self, url, **kwargs):
        return _Answer(200, "<html></html>")

    def request(self, method, url, **kwargs):
        self.sent.append((method, str(url), kwargs))
        return _Answer(200, json.dumps(ok({"creditsRemain": True})))

    async def close(self):
        self.closed = True


class _Answer:
    def __init__(self, status: int, text: str) -> None:
        self.status, self._text, self.headers = status, text, {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def text(self, errors="strict"):
        return self._text


async def test_http_fetch_entitlement_allowlist_and_token():
    session = _Session()
    transport = HttpTransport(Settings(browser=False), session_factory=lambda: session)
    url = f"{E}/api/entitlement/credits/query?la=en-US"
    assert await transport.fetch_entitlement("GET", url, token="key-token") == ok({"creditsRemain": True})
    [(method, sent, kwargs)] = session.sent
    assert (method, sent) == ("GET", url) and kwargs["headers"]["Authorization"] == "Bearer key-token"
    assert kwargs["allow_redirects"] is False and "X-DeviceId" not in kwargs["headers"]
    await transport.fetch_entitlement("POST", f"{M}/api/member/level/query", token="key-token")
    assert session.sent[-1][2]["headers"]["X-DeviceId"]
    with pytest.raises(AuthError):
        await transport.fetch_entitlement("GET", url)
    with pytest.raises(InvalidRequest):
        await transport.fetch_entitlement("GET", "https://chat.qwen.ai/api/v2/users/user/settings", token="t")
    assert len(session.sent) == 2
