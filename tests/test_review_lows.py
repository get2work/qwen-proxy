"""Reviewer lows on the usage commit (4947217): the entitlement fetch never follows a redirect, recovery_time in
its three forms, update_member true or false is the chat limit (FE 0.3.65 checks typeof === "boolean"; the live per-model
limit came with false, see test_model_limit.py), and a bad QWEN_PROXY_UPDATE_REPO says so."""

from __future__ import annotations

import json
import time

import pytest

from qwen_proxy.errors import QuotaExhausted, TransportError
from qwen_proxy.settings import Settings
from qwen_proxy.sse import ChunkDecoder, quota_error, recovery_epoch
from test_updates import GitHub, state
from test_usage import E, chrome, ok, page_transport  # noqa: F401  (fixtures)
from test_b_browser import Resp


# ---------------------------------------------------------------------------
# fetch_entitlement: redirect "error"


async def test_the_in_page_entitlement_fetch_refuses_redirects(chrome, page_transport):
    usage = f"{E}/api/entitlement/agent/usage"
    chrome.routes[usage] = Resp(text=json.dumps(ok({"x": 1})))
    await page_transport.fetch_entitlement("GET", usage)
    use = f"{E}/api/entitlement/reset_card/use"
    # What the page's fetch() reports when redirect: "error" meets a 3xx: no status, a TypeError.
    chrome.routes[use] = Resp(status=0, text="", err="TypeError: Failed to fetch")
    with pytest.raises(TransportError, match="in-page fetch"):
        await page_transport.fetch_entitlement("POST", use, {"grantId": "g"}, token="tok")
    sent = chrome.tab().started
    assert [a["redirect"] for a in sent] == ["error", "error"]
    assert len([a for a in sent if a["url"].startswith(use)]) == 1  # never sent twice


# ---------------------------------------------------------------------------
# recovery_time


NOW = 1_800_000_000.0  # 2027-01-15


@pytest.mark.parametrize(("value", "expected"), [
    (90, NOW + 90),                              # seconds from now
    (1_800_003_600, 1_800_003_600.0),            # epoch seconds
    (1_800_007_200_000, 1_800_007_200.0),        # epoch ms (Qwen's usual form)
    (1_700_000_000_000, NOW + 3600),             # epoch ms in the past: never a past date
    (1_700_000_000, NOW + 3600),                 # epoch seconds in the past
    (0, None), (-5, None), (None, None), ("soon", None), (True, None),
])
def test_recovery_time_forms(value, expected):
    assert recovery_epoch(value, NOW) == expected


def test_a_small_recovery_time_is_not_a_1970_date():
    before = time.time()
    error = quota_error("back at {time}", 120)
    assert isinstance(error, QuotaExhausted) and before + 120 <= error.recovers_at <= time.time() + 120
    assert "1970" not in error.message and time.strftime("%Y") in error.message


# ---------------------------------------------------------------------------
# update_member


def _member(flag) -> dict:
    return {"response_id": "r", "choices": [{"index": 0, "delta": {
        "phase": "answer", "content": "Hello there", "extra": {"update_member": flag}}}]}


@pytest.mark.parametrize("flag", [False, True])
def test_a_boolean_update_member_is_the_chat_limit(flag):
    with pytest.raises(QuotaExhausted):
        ChunkDecoder().feed(_member(flag))


@pytest.mark.parametrize("flag", [None, "false", 0])
def test_update_member_that_is_not_a_boolean_is_an_answer(flag):
    events = ChunkDecoder().feed(_member(flag))
    assert [e.text for e in events] == ["Hello there"]


# ---------------------------------------------------------------------------
# QWEN_PROXY_UPDATE_REPO


async def test_a_bad_update_repo_is_named_not_blamed_on_github():
    github = GitHub()
    status = await state(github).check(Settings(update_repo="https://gitlab.com/a/b"), force=True)
    assert status["error"].startswith("invalid QWEN_PROXY_UPDATE_REPO: ") and "github.com/OWNER/NAME" in status["error"]
    assert "could not reach GitHub" not in status["error"] and github.asked == []
