"""Review-5 and live-test-4 fixes: the branch switch, rejected follow-ups, the send cap, reuse caps,
early closes, soft settings, the chat log guard, ``/v1/models/x@`` and the account memory check.

End to end through the real app, chat cache and QwenClient where it matters, faked only at the Transport.
"""

from __future__ import annotations

import asyncio
import logging
import time

import pytest

from fakes import FakeTransport
from qwen_proxy import cli
from qwen_proxy import client as client_mod
from qwen_proxy.account import (
    ACCOUNT,
    CONFIG_PATH,
    MEMORY_WARNING,
    SETTINGS_PATH,
    AccountState,
    read_switches,
    read_tools,
)
from qwen_proxy.chat_cache import CACHE
from qwen_proxy.client import QwenClient
from qwen_proxy.concurrency import TURNS
from qwen_proxy.contracts import ChatRequest, ContentEvent
from qwen_proxy.errors import AuthError, CaptchaRequired, QwenError, RateLimited, UpstreamRejected
from qwen_proxy.fallback import MAX_SENDS, is_client_rejection, is_rejection
from qwen_proxy.model_info import LIVE, overrides_from, reuse_limit
from qwen_proxy.models import FALLBACK_MODELS
from qwen_proxy.settings import Settings, check_settings, load_settings, set_settings
from test_backup_models import LIVE as LIVE_MODELS
from test_integration_chat import FakeQwen, fresh_state, qwen_sse, serve  # noqa: F401

REFUSAL = "I'm sorry, but I can't help with that."
LONG = "Here is a complete answer. " * 12  # past REFUSAL_HOLD_CHARS
U = [{"role": "user", "content": "hi"}]
BAD = "Qwen rejected the request: Bad_Request: bad parent"


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(QwenClient, "retry_delay", 0.0)


def ask(http, messages, **body):
    return http.post("/v1/chat/completions", json={"messages": messages, **body})


def sends(qwen) -> list[dict]:
    return [s["payload"] for s in qwen.called("stream")]


def where(qwen) -> list[tuple[str, str]]:
    return [(p["chat_id"], p["messages"][0]["user_action"]) for p in sends(qwen)]


def content(response) -> str:
    return response.json()["choices"][0]["message"]["content"]


# ---------------------------------------------------------------------------
# 1. Branching is switched off only by bad-request rejections in a row, and comes back


def test_rejection_shapes():
    assert is_client_rejection(UpstreamRejected(BAD, status=400))
    assert is_client_rejection(UpstreamRejected("Qwen rejected the request: Bad_Request: x"))
    for passing in (UpstreamRejected("Qwen rejected the request: internal_error: please try again later"),
                    UpstreamRejected("HTTP 503: busy", status=503), UpstreamRejected("chat is in violation state"),
                    QwenError("HTTP 500: oops", status=500), RateLimited("429", status=429)):
        assert not is_client_rejection(passing), passing
    assert is_rejection(UpstreamRejected("HTTP 403: x", status=403)) and is_rejection(QwenError("HTTP 500", status=500))
    for other in (AuthError("401", status=401), CaptchaRequired("c"), RateLimited("429"), QwenError("no status")):
        assert not is_rejection(other), other


def test_three_bad_request_branches_in_a_row_switch_branching_off_for_ten_minutes(caplog):
    set_settings(Settings())  # no backups, one same-model retry
    rejected = UpstreamRejected(BAD, status=400)
    script = []
    for n in range(3):
        script += [qwen_sse(REFUSAL, rid=f"r{n}a"), rejected, qwen_sse(f"ok {n}", rid=f"r{n}b")]
    script += [qwen_sse(REFUSAL, rid="r3a"), qwen_sse("ok 3", rid="r3b")]
    qwen = FakeQwen(*script)
    with serve(qwen) as http, caplog.at_level(logging.WARNING, logger="qwen_proxy.client"):
        for n in range(3):
            assert content(ask(http, [{"role": "user", "content": f"q{n}"}])) == f"ok {n}"
            assert client_mod.REFUSALS.undo_in_chat is (n < 2)
        assert content(ask(http, [{"role": "user", "content": "q3"}])) == "ok 3"
        health = http.get("/health").json()["refusals"]
    # Each rejected branch moved its turn once to a new chat; the fourth refusal went straight to one.
    assert where(qwen) == [("chat-0001", "chat"), ("chat-0001", "edit"), ("chat-0002", "chat"),
                           ("chat-0003", "chat"), ("chat-0003", "edit"), ("chat-0004", "chat"),
                           ("chat-0005", "chat"), ("chat-0005", "edit"), ("chat-0006", "chat"),
                           ("chat-0007", "chat"), ("chat-0008", "chat")]
    assert health["undo_in_chat"] is False and health["branch_rejected"] == 3 and 590 <= health["undo_back_in"] <= 600
    assert caplog.text.count("edit-style branches in a row") == 1
    # Ten minutes later branching is back.
    client_mod.REFUSALS.branch_off_until = time.monotonic() - 1
    assert client_mod.REFUSALS.undo_in_chat is True and client_mod.REFUSALS.branch_rejected == 0


def test_passing_rejections_never_switch_branching_off():
    set_settings(Settings(fallback_models="qwen3.7-max"))
    transient = UpstreamRejected("Qwen rejected the request: internal_error: please try again later")
    qwen = FakeQwen(transient, transient, qwen_sse("fine"),
                    qwen_sse(REFUSAL, rid="r2"), transient, qwen_sse("fine again", rid="r3"),
                    qwen_sse(REFUSAL, rid="r4"), transient, qwen_sse("third", rid="r5"))
    with serve(qwen) as http:
        assert content(ask(http, U)) == "fine"
        assert content(ask(http, [{"role": "user", "content": "b"}])) == "fine again"
        assert content(ask(http, [{"role": "user", "content": "c"}])) == "third"
    assert client_mod.REFUSALS.undo_in_chat is True and client_mod.REFUSALS.branch_rejected == 0


def test_an_accepted_branch_resets_the_count():
    set_settings(Settings())
    rejected = UpstreamRejected(BAD, status=400)
    qwen = FakeQwen(qwen_sse(REFUSAL), rejected, qwen_sse("a", rid="r2"),
                    qwen_sse(REFUSAL, rid="r3"), rejected, qwen_sse("b", rid="r4"),
                    qwen_sse(REFUSAL, rid="r5"), qwen_sse("c", rid="r6"))   # this branch is accepted
    with serve(qwen) as http:
        for n in range(3):
            ask(http, [{"role": "user", "content": f"q{n}"}])
    assert where(qwen)[-1] == ("chat-0005", "edit")
    assert client_mod.REFUSALS.branch_rejected == 0 and client_mod.REFUSALS.undo_in_chat


def test_a_rejected_branch_after_a_moved_follow_up_still_gets_a_new_chat():
    set_settings(Settings())
    rejected = UpstreamRejected(BAD, status=400)
    qwen = FakeQwen(qwen_sse("Hello.", rid="r1"), rejected, qwen_sse(REFUSAL, rid="r2"), rejected,
                    qwen_sse("fine", rid="r3"))
    history = list(U)
    with serve(qwen) as http:
        ask(http, history)
        history += [{"role": "assistant", "content": "Hello."}, {"role": "user", "content": "more"}]
        response = ask(http, history)
    assert response.status_code == 200 and content(response) == "fine"
    assert where(qwen) == [("chat-0001", "chat"), ("chat-0001", "chat"), ("chat-0002", "chat"),
                           ("chat-0002", "edit"), ("chat-0003", "chat")]
    assert "[User]\nhi" in sends(qwen)[-1]["messages"][0]["content"]


# ---------------------------------------------------------------------------
# 2. Any rejection of a follow-up moves it once, and the rejected chat is forgotten


@pytest.mark.parametrize("rejection", [
    UpstreamRejected(BAD),
    UpstreamRejected("HTTP 403: chat not found", status=403),
    UpstreamRejected("Qwen rejected the request: Bad_Request: chat is in violation state"),
    QwenError("HTTP 500: oops", status=500),
])
def test_a_rejected_follow_up_moves_to_a_new_chat(rejection):
    set_settings(Settings())
    qwen = FakeQwen(qwen_sse("Hello.", rid="r1"), rejection, qwen_sse("ok2", rid="r2"), qwen_sse("ok3", rid="r3"))
    history = list(U)
    with serve(qwen) as http:
        ask(http, history)
        history += [{"role": "assistant", "content": "Hello."}, {"role": "user", "content": "more"}]
        second = ask(http, history)
        history += [{"role": "assistant", "content": "ok2"}, {"role": "user", "content": "and more"}]
        third = ask(http, history)
    assert second.status_code == 200 and content(second) == "ok2" and content(third) == "ok3"
    assert [p["chat_id"] for p in sends(qwen)] == ["chat-0001", "chat-0001", "chat-0002", "chat-0002"]
    assert sends(qwen)[3]["parent_id"] == "r2"   # the conversation goes on in the new chat


def test_a_follow_up_whose_move_also_fails_does_not_leave_the_conversation_stuck():
    set_settings(Settings())
    qwen = FakeQwen(qwen_sse("Hello.", rid="r1"), UpstreamRejected("HTTP 403: chat not found", status=403),
                    QwenError("HTTP 500: oops", status=500), qwen_sse("back", rid="r2"))
    history = list(U)
    with serve(qwen) as http:
        ask(http, history)
        history += [{"role": "assistant", "content": "Hello."}, {"role": "user", "content": "more"}]
        failed = ask(http, history)
        assert http.get("/health").json()["chat_reuse"]["cached_chats"] == 0
        again = ask(http, history)   # the client retries the same turn
    assert failed.status_code == 502 and again.status_code == 200 and content(again) == "back"
    # The retry is a new chat with the whole history, not another follow-up into the dead chat-0001.
    assert [p["chat_id"] for p in sends(qwen)] == ["chat-0001", "chat-0001", "chat-0002", "chat-0003"]
    assert "[User]\nhi" in sends(qwen)[-1]["messages"][0]["content"]


@pytest.mark.parametrize(("error", "status"), [(CaptchaRequired("captcha"), 503), (RateLimited("429"), 429)])
def test_a_captcha_or_rate_limit_is_not_a_rejection_and_keeps_the_chat(error, status):
    set_settings(Settings())
    errors = [error] * (3 if isinstance(error, RateLimited) else 1)
    qwen = FakeQwen(qwen_sse("Hello.", rid="r1"), *errors, qwen_sse("later", rid="r2"))
    history = list(U)
    with serve(qwen) as http:
        ask(http, history)
        history += [{"role": "assistant", "content": "Hello."}, {"role": "user", "content": "more"}]
        assert ask(http, history).status_code == status
        assert content(ask(http, history)) == "later"
    assert {p["chat_id"] for p in sends(qwen)} == {"chat-0001"}


# ---------------------------------------------------------------------------
# 4. At most MAX_SENDS sends per request


def test_endless_429s_with_five_backups_stop_at_the_cap(caplog):
    set_settings(Settings(fallback_models="m1,m2,m3,m4,m5"))
    qwen = FakeQwen(*[RateLimited("429")] * 60)
    with serve(qwen) as http, caplog.at_level(logging.WARNING, logger="qwen_proxy.client"):
        response = ask(http, U)
    assert response.status_code == 429 and len(sends(qwen)) == MAX_SENDS == 8
    assert "Gave up after 8 sends" in caplog.text


def test_the_last_allowed_send_returns_even_a_refusal():
    set_settings(Settings(fallback_models="m1,m2,m3,m4,m5"))
    qwen = FakeQwen(*[RateLimited("429")] * 7, qwen_sse(REFUSAL), qwen_sse("never"))
    with serve(qwen) as http:
        response = ask(http, U)
    assert response.status_code == 200 and content(response) == REFUSAL and len(sends(qwen)) == 8


def test_the_401_re_run_shares_the_cap():
    set_settings(Settings(fallback_models="m1,m2,m3,m4,m5"))
    qwen = FakeQwen(*[RateLimited("429")] * 7, AuthError("401", status=401), *[RateLimited("429")] * 20, renew=True)
    with serve(qwen) as http:
        response = ask(http, U)
    assert response.status_code == 401 and len(sends(qwen)) == 8
    assert qwen.called("renew_login") == [{}]


def test_refusal_retries_backups_and_429s_together_stop_at_the_cap():
    set_settings(Settings(fallback_models="m1,m2,m3,m4,m5", refusal_retries=3))
    r429 = RateLimited("429")
    qwen = FakeQwen(*([r429, r429, qwen_sse(REFUSAL)] * 3 + [r429] * 60))
    with serve(qwen) as http:
        response = ask(http, U)
    assert response.status_code == 429 and len(sends(qwen)) == 8


# ---------------------------------------------------------------------------
# 3. Reuse caps


def test_reuse_caps_without_a_live_list():
    settings = Settings()
    caps = {m: reuse_limit(m, None, overrides=overrides_from(settings)) for m in FALLBACK_MODELS}
    assert caps["qwen3.5-plus"] == caps["qwen3-coder-plus"] == 400_000           # unknown window
    assert caps["qwen3.5-omni-plus"] == 2 * (262_144 - 65_536 - 82_000)        # built-in numbers
    assert caps["qwen4-max"] == 2 * (1_000_000 - 131_072 - 82_000)
    assert min(caps.values()) >= 100_000
    assert reuse_limit("tiny", None, overrides={"tiny": 120_000}) == 100_000    # the floor


async def test_startup_reads_the_live_model_list_and_the_account(monkeypatch, caplog):
    from qwen_proxy.server import app as app_mod

    set_settings(Settings())
    transport = FakeTransport(json_routes={
        ("GET", "/api/v2/models/"): LIVE_MODELS,
        ("GET", SETTINGS_PATH): {"success": True, "data": {
            "memory": {"enable_memory": True, "enable_history_memory": True},
            "personalization": {"instruction": "Answer in French.", "enable_for_new_chat": True}}},
    })
    backend = QwenClient(transport)

    async def get_backend():
        return backend

    monkeypatch.setattr(app_mod, "_default_backend", get_backend)
    with caplog.at_level(logging.INFO):
        await app_mod._start_browser()
    assert LIVE.entry("qwen3.5-omni-plus") is not None
    assert ACCOUNT.health() == {"memory": "on", "custom_instruction": "on", "tools_on": None}
    assert [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING] == [MEMORY_WARNING]
    assert {(c.args["method"], c.args["path"]) for c in transport.calls} == {
        ("GET", "/api/v2/models/"), ("GET", SETTINGS_PATH), ("GET", CONFIG_PATH)}


async def test_startup_reads_that_fail_are_only_logged(monkeypatch, caplog):
    from qwen_proxy.server import app as app_mod

    set_settings(Settings())
    backend = QwenClient(FakeTransport())   # every GET answers 404

    async def get_backend():
        return backend

    monkeypatch.setattr(app_mod, "_default_backend", get_backend)
    with caplog.at_level(logging.INFO):
        await app_mod._start_browser()
    assert "could not read the live model list at start" in caplog.text
    assert ACCOUNT.health() == {"memory": "unknown", "custom_instruction": "unknown", "tools_on": None}
    assert not LIVE.entries()


# ---------------------------------------------------------------------------
# 5. A consumer that stops early frees the concurrency slot at once


@pytest.mark.parametrize("reuse", [True, False])
async def test_closing_the_cache_stream_early_frees_the_slot(reuse):
    set_settings(Settings(max_concurrent=1, reuse_chats=reuse))
    backend = QwenClient(FakeQwen(qwen_sse(LONG, LONG)))
    events = CACHE.chat(ChatRequest(model="qwen4-max", messages=list(U)), backend)
    async for event in events:
        if isinstance(event, ContentEvent):
            break
    assert TURNS.active == 1
    await events.aclose()
    assert TURNS.active == 0


async def test_closing_a_reused_follow_up_early_frees_the_slot():
    set_settings(Settings(max_concurrent=1))
    backend = QwenClient(FakeQwen(qwen_sse("Hello.", rid="r1"), qwen_sse(LONG, LONG, rid="r2")))
    async for _ in CACHE.chat(ChatRequest(model="qwen4-max", messages=list(U)), backend):
        pass
    history = [*U, {"role": "assistant", "content": "Hello."}, {"role": "user", "content": "more"}]
    events = CACHE.chat(ChatRequest(model="qwen4-max", messages=history), backend)
    async for event in events:
        if isinstance(event, ContentEvent):
            break
    assert CACHE.reused == 1 and TURNS.active == 1
    await events.aclose()
    assert TURNS.active == 0


# ---------------------------------------------------------------------------
# 6. Soft settings


@pytest.mark.parametrize(("key", "value", "attr", "default"), [
    ("QWEN_PROXY_MAX_CONCURRENT", "abc", "max_concurrent", 4),
    ("QWEN_PROXY_MAX_CONCURRENT", "-3", "max_concurrent", 4),
    ("QWEN_PROXY_REFUSAL_RETRIES", "x", "refusal_retries", 1),
    ("QWEN_PROXY_REFUSAL_RETRIES", "-7", "refusal_retries", 1),
    ("QWEN_PROXY_REFUSAL_UNDO", "maybe", "refusal_undo", True),
])
def test_a_bad_value_is_logged_and_the_default_used(tmp_path, caplog, key, value, attr, default):
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.settings"):
        settings = load_settings(environ={key: value}, cwd=tmp_path, config_path=tmp_path / "none.env")
    assert getattr(settings, attr) == default and settings.source_of(key) == "default"
    assert key in caplog.text and "using the default" in caplog.text
    assert check_settings(settings) == []


@pytest.mark.parametrize(("key", "value"), [
    ("QWEN_PROXY_MAX_CONCURRENT", "abc"), ("QWEN_PROXY_REFUSAL_RETRIES", "-1"), ("QWEN_PROXY_REFUSAL_UNDO", "maybe"),
])
def test_config_set_still_refuses_them(capsys, key, value):
    assert cli.main(["config", "set", key, value]) == 1
    assert key in capsys.readouterr().err


def test_a_negative_limit_set_in_code_becomes_the_default_not_unlimited():
    settings = Settings(max_concurrent=-2, refusal_retries=-1)
    assert len(check_settings(settings)) == 2
    assert (settings.max_concurrent, settings.refusal_retries) == (4, 1)


# ---------------------------------------------------------------------------
# 7. /v1/models/<id>@


def test_a_model_id_with_an_empty_project_is_not_found():
    set_settings(Settings())
    with serve(FakeQwen(json_routes={("GET", "/api/v2/models/"): LIVE_MODELS})) as http:
        assert http.get("/v1/models/qwen4-max@").status_code == 404
        assert http.get("/v1/models/qwen4-max@p").status_code == 200


# ---------------------------------------------------------------------------
# Account memory and custom instructions


@pytest.mark.parametrize(("answer", "expected"), [
    ({"success": True, "data": {"memory": {"enable_memory": True}, "personalization": {"enable_for_new_chat": True,
                                                                                         "instruction": "Be terse."}}},
     {"memory": "on", "custom_instruction": "on"}),
    ({"success": True, "data": {"memory": {"enable_memory": False, "enable_history_memory": True},
                                "personalization": {"enable_for_new_chat": False, "instruction": "x"}}},
     {"memory": "off", "custom_instruction": "off"}),
    ({"success": True, "data": {"personalization": {"enable_for_new_chat": True, "instruction": ""}}},
     {"memory": "unknown", "custom_instruction": "off"}),     # switched on with nothing to apply
    ({"success": True, "data": {"memory": {"enable_memory": "yes"}, "personalization": {"enable_for_new_chat": True}}},
     {"memory": "unknown", "custom_instruction": "on"}),
    ({"success": False, "status": 401}, {"memory": "unknown", "custom_instruction": "unknown"}),
    ({"success": True, "data": []}, {"memory": "unknown", "custom_instruction": "unknown"}),
])
def test_read_switches(answer, expected):
    assert read_switches(answer) == expected


async def test_the_account_is_read_at_most_hourly_and_warned_about_once(caplog):
    now = [1000.0]
    on = {"success": True, "data": {"memory": {"enable_memory": True}}}
    off = {"success": True, "data": {"memory": {"enable_memory": False}}}
    answers = [on, on, off, on]
    transport = FakeTransport(json_routes={("GET", SETTINGS_PATH): lambda payload, token: answers.pop(0)})
    state = AccountState(clock=lambda: now[0])
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.account"):
        await state.check(transport)
        await state.check(transport)                # too soon: no GET
        assert [c.args["path"] for c in transport.calls] == [SETTINGS_PATH, CONFIG_PATH] and state.memory == "on"
        for _ in range(3):
            now[0] += 3600
            await state.check(transport)
    assert [c.args["path"] for c in transport.calls].count(SETTINGS_PATH) == 4
    assert {c.args["method"] for c in transport.calls} == {"GET"}
    # Warned when first seen on, and again only after it had been off.
    assert caplog.text.count("Qwen account memory is ON") == 2 and state.memory == "on"


async def test_the_account_check_never_changes_the_settings_and_never_raises():
    def broken(payload, token):
        raise QwenError("HTTP 500", status=500)

    transport = FakeTransport(json_routes={("GET", SETTINGS_PATH): broken})
    state = AccountState()
    await state.check(transport)
    assert [(c.args["method"], c.args["path"]) for c in transport.calls] == [("GET", SETTINGS_PATH)]
    assert state.health() == {"memory": "unknown", "custom_instruction": "unknown", "tools_on": None}


def test_health_shows_the_account():
    set_settings(Settings())
    ACCOUNT.memory, ACCOUNT.custom_instruction = "on", "off"
    with serve(FakeQwen()) as http:
        assert http.get("/health").json()["account"] == {"memory": "on", "custom_instruction": "off", "tools_on": None}


async def test_the_hourly_watch_reads_the_account_again(monkeypatch):
    from qwen_proxy.server import app as app_mod

    transport = FakeTransport(json_routes={("GET", SETTINGS_PATH): {"success": True, "data": {
        "memory": {"enable_memory": False}}}})
    backend = QwenClient(transport)

    async def get_backend():
        return backend

    real_sleep = asyncio.sleep
    naps: list[float] = []

    async def sleep(seconds):
        naps.append(seconds)
        if len(naps) > 2:
            raise asyncio.CancelledError
        await real_sleep(0)

    monkeypatch.setattr(app_mod, "_default_backend", get_backend)
    monkeypatch.setattr(app_mod.asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        await app_mod._watch_account()
    assert naps == [3600.0] * 3 and ACCOUNT.memory == "off"
    # One read per hour (settings, then the tool labels), never a write.
    assert [(c.args["method"], c.args["path"]) for c in transport.calls] == [("GET", SETTINGS_PATH), ("GET", CONFIG_PATH)] * 2


# ---------------------------------------------------------------------------
# Qwen's own words on a refused refresh decide "revoked"


def test_refusal_details_are_read_from_either_shape():
    from qwen_proxy.apikey import refusal_details, refusal_text

    revoked = {"success": False, "data": {"code": "Unauthorized", "details": "Token is revoked, please login again."}}
    assert refusal_details(revoked) == {"code": "Unauthorized", "details": "Token is revoked, please login again."}
    assert refusal_details({"error": {"code": "x", "message": "y"}}) == {"code": "x", "details": "y"}
    assert refusal_details({}) is None and refusal_details("html") is None and refusal_text(None) == ""
    assert refusal_text(refusal_details(revoked)) == ": Unauthorized: Token is revoked, please login again."


class Refusing(FakeTransport):
    def __init__(self, status, details):
        super().__init__()
        self.status, self.details = status, details

    async def refresh_tokens(self, refresh_token):
        from qwen_proxy.errors import KeyExpired

        raise KeyExpired("Qwen refused the refresh token", status=self.status, details=self.details)


@pytest.mark.parametrize(("status", "details", "revoked"), [
    (500, {"code": "Unauthorized", "details": "Token is revoked, please login again."}, True),   # Qwen said so
    (200, {"code": "Unauthorized", "details": "Token is invalid"}, False),                        # Qwen said otherwise
    (200, None, True),                                                                            # no words: the old guess
])
async def test_qwens_words_decide_revoked(status, details, revoked):
    from qwen_proxy import apikey
    from qwen_proxy.errors import KeyExpired, KeyRevoked
    from test_fix_live3_key_revoked import key

    now = time.time()
    with pytest.raises(KeyExpired) as caught:
        await apikey.KeyStore().access_token(key(now + 900, now + 86400), Refusing(status, details), force_refresh=True)
    assert isinstance(caught.value, KeyRevoked) is revoked


async def test_http_transport_passes_qwens_words_through(monkeypatch):
    from aiohttp import web

    from qwen_proxy.errors import KeyExpired
    from qwen_proxy.http_transport import HttpTransport

    async def handler(request):
        return web.json_response({"success": False, "data": {"code": "Unauthorized", "details": "Token is revoked"}})

    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    base = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"

    async def no_waf():
        return {}

    transport = HttpTransport(base_url=base, refresh_url=base + "/api/v2/auths/refresh", waf_headers=no_waf)
    try:
        with pytest.raises(KeyExpired) as caught:
            await transport.refresh_tokens("r")
    finally:
        await transport.close()
        await runner.cleanup()
    assert caught.value.details == {"code": "Unauthorized", "details": "Token is revoked"}
    assert "HTTP 200: Unauthorized: Token is revoked)" in caught.value.message


def test_browser_refresh_result_passes_qwens_words_through():
    import json as _json

    from qwen_proxy.browser import _refresh_result
    from qwen_proxy.errors import KeyExpired

    state = {"status": 200, "text": _json.dumps({"success": False, "data": {"code": "Unauthorized",
                                                                             "details": "Token is revoked"}})}
    with pytest.raises(KeyExpired) as caught:
        _refresh_result(state, "r", "refused (HTTP {status}); get a new key")
    assert caught.value.details == {"code": "Unauthorized", "details": "Token is revoked"}
    assert caught.value.message == "refused (HTTP 200: Unauthorized: Token is revoked); get a new key"


# ---------------------------------------------------------------------------
# Built-in tools and `qwen-proxy doctor`

TOOL_CONFIG = {"success": True, "data": {"tools_enabled": {
    "code_interpreter": {"label": "Code interpreter", "description": "", "enabled_by_default": True},
    "web_search": {"label": "Web search", "description": "", "enabled_by_default": True},
    "image_gen": {"label": "Image generation", "description": "", "enabled_by_default": False},
    "memory_retrieve": {"label": "Retrieve historical memory", "description": "", "enabled_by_default": False},
}}}


def account_routes(memory: bool, custom: bool, tools: dict) -> dict:
    return {
        ("GET", SETTINGS_PATH): {"success": True, "data": {
            "memory": {"enable_memory": memory, "enable_history_memory": memory},
            "personalization": {"enable_for_new_chat": custom, "instruction": "Be brief."},
            "tools_enabled": tools}},
        ("GET", CONFIG_PATH): TOOL_CONFIG,
    }


def test_read_tools_uses_the_defaults_for_untouched_switches_and_the_labels():
    settings = account_routes(False, False, {"web_search": False, "memory_retrieve": True})[("GET", SETTINGS_PATH)]
    assert read_tools(settings, TOOL_CONFIG) == [("code_interpreter", "Code interpreter"),
                                                  ("memory_retrieve", "Retrieve historical memory")]
    # Without the config: the user's own switches, by key.
    assert read_tools(settings, {"success": False}) == [("memory_retrieve", "memory_retrieve")]
    assert read_tools({"success": True, "data": {}}, None) is None
    assert read_tools({"success": False, "status": 401}, TOOL_CONFIG) is None
    odd = {"success": True, "data": {"tools_enabled": {"x": "yes", "y": True}}}
    assert read_tools(odd, {"success": True, "data": {"tools_enabled": ["not", "a", "map"]}}) == [("y", "y")]


async def test_built_in_tools_other_than_images_and_search_are_warned_about_once(caplog):
    transport = FakeTransport(json_routes=account_routes(False, False, {"code_interpreter": True,
                                                                        "image_gen": True}))
    state = AccountState()
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.account"):
        await state.check(transport)
        await state.check(transport, force=True)
    assert state.tools_on == ["Code interpreter", "Web search", "Image generation"]
    assert state.risky_tools == ["Code interpreter"]
    assert caplog.text.count("Qwen built-in tools are ON (Code interpreter): they can override the tools your "
                             "client sends. See README: Recommended Qwen account settings.") == 1
    assert state.health()["tools_on"] == ["Code interpreter", "Web search", "Image generation"]


async def test_only_images_and_search_on_is_no_warning(caplog):
    transport = FakeTransport(json_routes=account_routes(False, False, {"code_interpreter": False, "image_gen": True}))
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.account"):
        await AccountState().check(transport)
    assert "built-in tools" not in caplog.text


@pytest.fixture
def doctor_transport(monkeypatch):
    def install(transport):
        monkeypatch.setattr(client_mod, "make_transport", lambda settings: transport)
        return transport
    return install


def test_doctor_all_as_recommended(doctor_transport, capsys):
    transport = doctor_transport(FakeTransport(json_routes=account_routes(False, False, {
        "code_interpreter": False, "web_search": True})))
    assert cli.main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert "ok  logged in (the browser's login)" in out and "ok  account memory: off" in out
    assert "ok  built-in tools: Web search (allowed)" in out and "all as recommended" in out
    assert transport.started and transport.closed
    assert {c.args["method"] for c in transport.calls if c.method == "fetch_json"} == {"GET"}


def test_doctor_names_what_is_not_as_recommended(doctor_transport, capsys):
    doctor_transport(FakeTransport(json_routes=account_routes(True, True, {"memory_retrieve": True})))
    assert cli.main(["doctor"]) == 1
    out = capsys.readouterr().out
    assert "NO  account memory: on" in out and "NO  custom instruction for new chats: on" in out
    assert "NO  built-in tools on: Code interpreter, Retrieve historical memory" in out
    assert "Recommended Qwen account settings" in out


def test_doctor_not_logged_in(doctor_transport, capsys):
    transport = doctor_transport(FakeTransport(logged_in=False))
    assert cli.main(["doctor"]) == 1
    assert "NO  not logged in" in capsys.readouterr().out
    assert transport.called("fetch_json") == []   # nothing to read without a login
