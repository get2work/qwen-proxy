"""The limits an account is remembered to have (usage.py), as a choice between accounts needs them: a chat limit is one
however Qwen says it, only a turn sent after the last refusal ends it, a limit without a reset time ends too, looking at
one costs no probe, and a caller's own API key says nothing about the account. create_app + QwenClient over FakeQwen and,
for chats/new in browser mode, the real BrowserTransport on test_b_browser's FakeChrome."""

from __future__ import annotations

import asyncio
import json
import time

import pytest

from conftest import _reset_process_state
from qwen_proxy import captcha
from qwen_proxy.browser import BrowserTransport
from qwen_proxy.client import QwenClient
from qwen_proxy.errors import ModelQuotaExhausted, QuotaExhausted, UploadQuotaExhausted
from qwen_proxy.settings import Settings, set_settings
from qwen_proxy.usage import MODEL_PROBE_SECONDS, USAGE, UsageState
from test_b_browser import Resp, chrome, fast, quiet_captcha  # noqa: F401  (fixtures)
from test_code_wiring import post
from test_integration_chat import FakeQwen, fresh_state, jwt, qwen_sse, serve  # noqa: F401  (autouse fixture)
from test_model_limit import SENTENCE, captured, error_frame, soon_ms

BOTH = pytest.mark.parametrize("stream", [False, True], ids=["whole", "stream"])
CHAT_LIMIT = "You have reached the limit. Try again at {time}."


def ask(text: str = "hi", *, stream: bool = False, **body) -> dict:
    return {"model": "qwen4-max", "stream": stream, "messages": [{"role": "user", "content": text}], **body}


def chat_limit(recovery_ms: int | None) -> str:
    return error_frame(recovery_ms or 0).replace(json.dumps(SENTENCE)[1:-1], CHAT_LIMIT)


@pytest.fixture(autouse=True)
def quick():
    set_settings(Settings(chat_title="", update_check=False))


# -- chats/new in browser mode -------------------------------------------------------------------


@BOTH
@pytest.mark.parametrize("status", [200, 429])
@pytest.mark.parametrize(("said", "code"), [(CHAT_LIMIT, "quota_exhausted"), (SENTENCE, "model_quota_exhausted")])
async def test_a_limit_answered_by_chats_new_is_that_limit(chrome, stream, status, said, code):  # noqa: F811
    backups = "qwen3.8-max" if code == "quota_exhausted" else ""  # a model's limit is what a backup is for
    set_settings(Settings(chat_title="", update_check=False, fallback_models=backups))
    ms = soon_ms()
    body = {"success": False, "data": {"code": "quota_exhausted", "details": said, "recovery_time": ms}}
    chrome.routes["/api/v2/chats/new"] = Resp(status=status, text=json.dumps(body))
    backend = QwenClient(fast(BrowserTransport(Settings(), port=chrome.port)))
    try:
        answer = await post(backend, ask(stream=stream))
    finally:
        await backend.close()
    assert (answer.status_code, answer.json()["error"]["code"]) == (429, code), answer.text
    assert int(answer.headers["Retry-After"]) > 0
    made = [json.loads(a["body"])["models"] for a in chrome.tab().started if a["url"].endswith("/chats/new")]
    assert made == [["qwen4-max"]]
    assert USAGE.chat()["exhausted"] is (code == "quota_exhausted") and bool(USAGE.models()) is (code != "quota_exhausted")


# -- which turn ends a limit ------------------------------------------------------------------------


class Slow(FakeQwen):
    """The first turn answers only when told to; the others at once."""

    def __init__(self, *replies) -> None:
        super().__init__(*replies)
        self.waiting, self.go = asyncio.Event(), asyncio.Event()

    async def stream(self, path, payload, *, token=None):
        first = not self.called("stream")
        async for chunk in super().stream(path, payload, token=token):
            if first and not self.go.is_set():
                self.waiting.set()
                await self.go.wait()
            yield chunk


@BOTH
@pytest.mark.parametrize(("limit", "code"), [(chat_limit, "quota_exhausted"), (captured, "model_quota_exhausted")])
async def test_a_turn_sent_before_the_refusal_does_not_end_the_limit_and_one_sent_after_does(stream, limit, code, monkeypatch):
    qwen = Slow(qwen_sse("early"), limit(soon_ms()), qwen_sse("late", rid="r3"))
    backend = QwenClient(qwen)
    early = asyncio.ensure_future(post(backend, ask("one", stream=stream)))
    await asyncio.wait_for(qwen.waiting.wait(), 5)
    assert (await post(backend, ask("two", stream=stream))).json()["error"]["code"] == code
    qwen.go.set()
    assert "early" in (await early).text
    summary = USAGE.summary()
    assert (summary["chat"]["exhausted"], len(summary["models"])) == ((True, 0) if code == "quota_exhausted" else (False, 1))
    now = time.time() + MODEL_PROBE_SECONDS + 1
    monkeypatch.setattr(USAGE, "_wall", lambda: now)  # the probe of a limited model
    assert "late" in (await post(backend, ask("three", stream=stream))).text
    assert USAGE.summary()["chat"]["exhausted"] is False and USAGE.models() == []


def test_a_chat_limit_without_a_reset_time_ends_after_a_day():
    now = [1_000_000.0]
    state = UsageState(wall=lambda: now[0])
    state.note_chat_limit(QuotaExhausted("limit"))
    now[0] += 86399
    assert state.chat() == {"exhausted": True, "recovers_at": None}
    now[0] += 1
    assert state.chat()["exhausted"] is False and state.chat_limit() is None


@BOTH
def test_a_callers_own_key_neither_sets_nor_ends_the_accounts_limits(stream):
    ms = soon_ms()
    qwen = FakeQwen(captured(ms), chat_limit(ms), qwen_sse("mine"), captured(ms), qwen_sse("theirs", rid="r2"))
    headers = {"Authorization": f"Bearer {jwt(tag='caller')}"}
    with serve(qwen) as http:
        def turn(text, **more):
            return http.post("/v1/chat/completions", json=ask(text, stream=stream), **more).status_code

        assert [turn("a", headers=headers), turn("b", headers=headers)] == [429, 429]
        assert USAGE.models() == [] and USAGE.chat()["exhausted"] is False
        assert turn("c") == 200
        assert turn("d") == 429
        assert turn("e", headers=headers) == 200  # another login: the account's limit does not stop it, nor end by it
        assert turn("f") == 429
    assert len(qwen.called("stream")) == 5 and len(USAGE.models()) == 1


# -- a look costs nothing -------------------------------------------------------------------------------


def limited(now: list[float]) -> UsageState:
    state, back = UsageState(wall=lambda: now[0]), now[0] + 7200
    state.note_model_limit(ModelQuotaExhausted("model", model="qwen4-max", recovers_at=back, said="so"))
    state.note_chat_limit(QuotaExhausted("chat", recovers_at=back))
    state.note_upload_limit(UploadQuotaExhausted("upload", recovers_at=back, said="so"))
    return state


def test_looking_at_a_limit_leaves_its_probe():
    now = [1_000_000.0]
    state = limited(now)

    def looks() -> list:
        return [state.limit_of("qwen4-max-thinking@p"), state.chat_limit(), state.limit_of_uploads()]

    assert [(type(e), e.recovers_at) for e in looks()] == [
        (kind, now[0] + 7200) for kind in (ModelQuotaExhausted, QuotaExhausted, UploadQuotaExhausted)]
    assert state.limit_of("qwen3.8-max") is None and looks()[0].model == "qwen4-max"
    now[0] += MODEL_PROBE_SECONDS
    for _ in range(3):
        assert looks() == [None] * 3  # a turn sent now finds out
    assert state.model_limit("qwen4-max") is None and state.upload_limit() is None  # the probes are still there
    assert state.model_limit("qwen4-max") is not None and state.upload_limit() is not None  # and used up now
    assert looks()[0] is not None and looks()[2] is not None
    assert state.chat()["exhausted"] is True and len(state.models()) == 1
    now[0] += 7200
    assert looks() == [None] * 3 and state.chat()["exhausted"] is False


# -- between tests ----------------------------------------------------------------------------------------


def test_the_captcha_count_of_one_test_is_not_the_next_ones():
    captcha.CAPTCHA.begin()
    captcha.CAPTCHA.end("solved")
    _reset_process_state()
    assert captcha.CAPTCHA.count == 0
