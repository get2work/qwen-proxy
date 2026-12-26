"""The record of sends, limits and uploads (send_log.py, ``sends.db``), through create_app + QwenClient over FakeQwen, the
real Qwen Code route over FakeQwenCode and, for what only the browser transport does, test_b_browser's FakeChrome: every
kind of send is one row, a limit is one row from its first refusal to the first answer after it, and nothing of a
conversation reaches the file. Two processes, a killed one, a full disk and a damaged file are real SQLite and real files.
Not shown by the fakes: which of these sends the real Qwen counts toward a limit."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
import stat
import struct
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

import httpx
import pytest

from account_fakes import CODE_A, ID_A, ID_B, local, longest_stall
from code_fakes import TOOL_EVENTS, answer_events, json_of, sse_bytes, stream_of
from fakes import Call
from qwen_proxy import captcha, cli, send_log, settings as settings_mod
from qwen_proxy.apikey import account_id
from qwen_proxy.browser import BrowserTransport
from qwen_proxy.client import QwenClient
from qwen_proxy.contracts import TokenPair
from qwen_proxy.errors import (
    AuthError,
    CaptchaRequired,
    ModelQuotaExhausted,
    QuotaExhausted,
    QwenBlocked,
    RateLimited,
    UploadQuotaExhausted,
    UpstreamRejected,
    UpstreamTimeout,
)
from qwen_proxy.send_log import SENDS, SendLog
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import Settings, get_settings, set_settings
from qwen_proxy.usage import MODEL_PROBE_SECONDS, USAGE
from test_accounts_server import ask as ask_as, code as code_accounts, world  # noqa: F401  (fixtures)
from test_b_browser import CHALLENGE, Resp, chrome, fast, quiet_captcha, sse  # noqa: F401  (fixtures)
from test_code_cache import MARK  # noqa: F401
from test_code_empty import empty_raw
from test_code_router import call_then_leave, held_open
from test_code_wiring import QUOTA, code, fake, post  # noqa: F401  (fixtures)
from test_file_parts import PDF, PNG, STS, ask as attached, data_url, file_part, file_qwen, fresh, sts  # noqa: F401
from test_integration_chat import LOOKUP, FakeQwen, frames, jwt, project_routes, qwen_sse, serve
from test_model_limit import after, bare, captured
from test_rollover_wiring import CAP, RollQwen, cross_the_cap
from test_stall_guard import StallQwen, clock, reply, stalled  # noqa: F401  (fixture)
from test_upload_limit import Uploads, no_network, refusal  # noqa: F401  (autouse fixture)

CHAT = "/v1/chat/completions"
HI = [{"role": "user", "content": "hi"}]
BOTH = pytest.mark.parametrize("stream", [False, True], ids=["whole", "stream"])
HOUR = 3600.0


def rows(table: str = "sends", path: Path | None = None) -> list[dict]:
    assert SENDS.flush()
    path = path or SENDS.path
    if not path.exists():
        return []
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY t, rowid")]


def brief(*names: str) -> list[tuple]:
    return [tuple(row[name] for name in names or ("kind", "accepted", "outcome")) for row in rows()]


def ask(http, messages=None, *, stream=False, model="qwen4-max", **body):
    return http.post(CHAT, json={"model": model, "stream": stream, "messages": messages or HI, **body})


class Clock:
    """The record's and the usage state's wall clock, moved by hand."""

    def __init__(self) -> None:
        self.now = time.time()

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def wall(monkeypatch) -> Clock:
    moved = Clock()
    monkeypatch.setattr(SENDS, "clock", moved)
    monkeypatch.setattr(USAGE, "_wall", moved)
    monkeypatch.setattr(SENDS, "_next_prune", {})
    return moved


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(QwenClient, "retry_delay", 0.0)
    monkeypatch.setattr(SendLog.flush, "__defaults__", (60.0,))  # a busy disk can need more than the usual 10 s
    monkeypatch.setattr(captcha, "CAPTCHA", captcha.CaptchaState())
    set_settings(Settings(chat_title="", update_check=False))


# -- 1. each kind of send, once -----------------------------------------------------------------


@BOTH
def test_a_turn_is_one_row_with_what_qwen_reported(stream, wall):
    set_settings(Settings(update_check=False, project_header=True, projects_allowed=("alpha",)))  # titles on: no send
    chunk = {"response_id": "resp-1", "usage": {"input_tokens": 901, "output_tokens": 55, "total_tokens": 956,
                                                "output_tokens_details": {"reasoning_tokens": 40},
                                                "prompt_tokens_details": {"cached_tokens": 0}}}
    answer = qwen_sse("Hello").removesuffix("data: [DONE]\n\n") + f"data: {json.dumps(chunk)}\n\n"
    qwen = FakeQwen(answer, json_routes=project_routes([]))
    with serve(qwen) as http:
        assert ask(http, stream=stream, model="qwen4-max-thinking@alpha").status_code == 200
        request = http.get("/ui/api/requests").json()["requests"][0]
    [row] = rows()
    assert {k: v for k, v in row.items() if k != "id"} == {
        "t": wall.now, "account": "default", "route": "web", "model": "qwen4-max", "asked": "qwen4-max", "kind": "turn",
        "chat_type": "t2t", "new_chat": 1, "accepted": 1, "outcome": "ok", "prompt": 901, "completion": 55, "cached": 0,
        "reasoning": 40, "chars": len(qwen.prompts()[0]), "project": "alpha", "request": request["id"]}
    assert rows("limits") == rows("uploads") == []


def test_tokens_qwen_did_not_report_are_null_and_never_zero():
    with serve(FakeQwen(qwen_sse("one").replace('"usage"', '"nothing"'))) as http:
        assert ask(http).json()["usage"]["prompt_tokens"] == 0  # what the client is told
    [row] = rows()
    assert [row[k] for k in ("prompt", "completion", "cached", "reasoning")] == [None] * 4 and row["outcome"] == "ok"


def test_a_follow_up_and_the_turn_qwen_rejects_in_its_chat():
    qwen = FakeQwen(qwen_sse("one"), UpstreamRejected("chat gone"), qwen_sse("two", rid="r2"))
    with serve(qwen) as http:
        ask(http)
        assert ask(http, [*HI, {"role": "assistant", "content": "one"}, *HI]).status_code == 200
    assert brief("kind", "new_chat", "accepted", "outcome") == [
        ("turn", 1, 1, "ok"), ("turn", 0, 0, "upstream_error"), ("retry", 1, 1, "ok")]
    assert len({row["request"] for row in rows()}) == 2


@BOTH
def test_a_429_then_an_answer_is_a_retry_and_no_limit(stream):
    qwen = FakeQwen(RateLimited("slow down", status=429), qwen_sse("ok"))
    with serve(qwen) as http:
        assert ask(http, stream=stream).status_code == 200
    assert brief() == [("turn", 0, "rate_limit_exceeded"), ("retry", 1, "ok")] and rows("limits") == []


@BOTH
def test_a_backup_model_keeps_the_model_that_was_asked_for(stream):
    get_settings().fallback_models = "qwen3.8-max"
    with serve(FakeQwen(UpstreamRejected("no"), qwen_sse("ok"))) as http:
        assert ask(http, stream=stream).status_code == 200
    assert brief("kind", "model", "asked", "accepted") == [("turn", "qwen4-max", "qwen4-max", 0),
                                                           ("backup", "qwen3.8-max", "qwen4-max", 1)]


@BOTH
def test_a_refused_answer_was_accepted_and_is_asked_again(stream):
    qwen = FakeQwen(qwen_sse("I'm sorry, but I can't help with that."), qwen_sse("Sure.", rid="r2"))
    with serve(qwen) as http:
        assert "Sure." in ask(http, stream=stream).text
    assert brief() == [("turn", 1, "refusal"), ("retry", 1, "ok")] and rows()[0]["prompt"] == 3


def test_the_run_after_a_renewed_login_and_an_empty_reply():
    with serve(FakeQwen(AuthError("401", status=401), qwen_sse("ok"), "data: [DONE]\n\n", renew=True)) as http:
        assert ask(http).status_code == 200
        assert ask(http, [{"role": "user", "content": "again"}]).status_code == 502
    assert brief() == [("turn", 0, "invalid_api_key"), ("retry", 1, "ok"), ("turn", None, "empty_reply")]


@BOTH
async def test_a_stalled_turn_and_its_resend(clock, stream):  # noqa: F811
    set_settings(Settings(chat_title="", update_check=False))
    qwen = StallQwen(clock, stalled(), reply())
    assert (await post(QwenClient(qwen), {"messages": HI, "stream": stream})).status_code == 200
    assert brief() == [("turn", None, "stalled"), ("retry", 1, "ok")]


@BOTH
def test_a_rollover_asks_for_a_summary_first(stream):
    set_settings(Settings(chat_title="", update_check=False, reuse_max_chars=CAP))
    qwen = RollQwen()
    with serve(qwen) as http:
        cross_the_cap(http)
    assert brief("kind", "new_chat", "outcome") == [("turn", 1, "ok"), ("summary", 0, "ok"), ("turn", 1, "ok")]


def test_images_videos_speech_and_completions():
    def media(phase, url):
        chunks = [{"response_id": "r", "choices": [{"index": 0, "delta": {"phase": phase, "status": s, "content": c}}]}
                  for s, c in (("typing", url), ("finished", ""))]
        return "".join(f"data: {json.dumps(c)}\n\n" for c in chunks)

    audio = f"data: {json.dumps({'choices': [{'index': 0, 'delta': {'tts': 'AQAC'}}]})}\n\n"
    qwen = FakeQwen(media("image_gen", "https://cdn.qwen/i.png"), media("video_gen", "https://cdn.qwen/v.mp4"),
                    qwen_sse("Say it"), audio, qwen_sse("done"))
    with serve(qwen) as http:
        for path, body in (("/v1/images/generations", {"prompt": "a cat"}), ("/v1/videos/generations", {"prompt": "a cat"}),
                           ("/v1/audio/speech", {"input": "Say it"}), ("/v1/completions", {"prompt": "go"})):
            assert http.post(path, json=body).status_code == 200, path
    assert brief("kind", "chat_type", "model", "outcome") == [
        ("turn", "t2i", "qwen4-max", "ok"), ("turn", "t2v", "qwen4-max", "ok"), ("speech", "t2t", "qwen4-max", "ok"),
        ("voice", "tts", None, "ok"), ("turn", "t2t", "qwen4-max", "ok")]
    assert rows()[0]["prompt"] is None and len(rows()) == len(qwen.called("stream"))


class Waiting(FakeQwen):
    """Streams ``first``, then waits until the proxy gives up."""

    def __init__(self, first: str) -> None:
        super().__init__()
        self.first, self.started = first, asyncio.Event()

    async def stream(self, path, payload, *, token=None):
        self.calls.append(Call("stream", {"path": path, "payload": payload, "token": token}))
        yield self.first
        self.started.set()
        await asyncio.sleep(30)


@BOTH
@pytest.mark.parametrize("answering", [True, False])
async def test_a_client_that_leaves(stream, answering):
    created = f"data: {json.dumps({'response.created': {'response_id': 'r', 'response_index': 0}})}\n\n"
    qwen, leave = Waiting(qwen_sse("Hel").removesuffix("data: [DONE]\n\n") if answering else created), asyncio.Event()
    backend = QwenClient(qwen)
    call = asyncio.ensure_future(call_then_leave(create_app(backend_factory=lambda: backend),
                                                 {"messages": HI, "stream": stream}, leave))
    await asyncio.wait_for(qwen.started.wait(), 5)
    [open_row] = await asyncio.to_thread(rows)
    assert (open_row["outcome"], open_row["accepted"]) == (None, None)  # a process killed now would leave this
    leave.set()
    await asyncio.wait({call}, timeout=5)
    assert call.done() and (call.cancelled() or call.exception() is None)
    [row] = await asyncio.to_thread(rows)
    assert (row["id"], row["outcome"]) == (open_row["id"], "cancelled")
    assert (row["accepted"], row["prompt"]) == ((1, 3) if answering else (None, None))


async def through_the_browser(chrome, messages=HI) -> httpx.Response:  # noqa: F811
    chrome.routes["/api/v2/chats/new"] = Resp(text=json.dumps({"success": True, "data": {"id": "chat-0001"}}))
    backend = QwenClient(fast(BrowserTransport(Settings(), port=chrome.port)))
    try:
        return await post(backend, {"messages": messages})
    finally:
        await backend.close()


async def test_the_browsers_second_post_after_a_captcha_is_a_send_too(chrome):  # noqa: F811
    tab = chrome.tab()
    answers = [Resp(ct="text/html", chunks=[CHALLENGE]), Resp(ct="text/event-stream", chunks=[qwen_sse("ok")])]

    def route(args):
        if len(answers) == 2:
            tab.captcha, tab.solve_after = "slider", 2
        return answers.pop(0)

    chrome.routes["/api/v2/chat/completions"] = route
    assert (await through_the_browser(chrome)).status_code == 200
    assert brief() == [("turn", 0, "captcha_required"), ("resend", 1, "ok")]
    [limit] = rows("limits")
    assert limit["kind"] == "captcha" and limit["ended"] is not None


async def test_a_turn_the_browser_loses_with_its_page(chrome):  # noqa: F811
    tab = chrome.tab()

    async def reload():
        tab.live.clear()

    answers = [Resp(stall=True, on_start=reload), Resp(ct="text/event-stream", chunks=[qwen_sse("ok")])]
    chrome.routes["/api/v2/chat/completions"] = lambda args: answers.pop(0)
    assert (await through_the_browser(chrome)).status_code == 200
    assert brief() == [("turn", None, "upstream_error"), ("resend", 1, "ok")] and rows("limits") == []


async def test_a_turn_a_hard_block_keeps_back_is_no_send(chrome):  # noqa: F811
    def block(args):
        captcha.CAPTCHA.block(300, "300")
        return Resp(text=json.dumps({"success": True, "data": {"id": "chat-0001"}}))

    backend = QwenClient(fast(BrowserTransport(Settings(), port=chrome.port)))
    chrome.routes["/api/v2/chats/new"] = block
    try:
        assert (await post(backend, {"messages": HI})).json()["error"]["code"] == "qwen_blocked"
        assert (await post(backend, {"messages": HI})).status_code == 503  # now refused at the chat's creation
    finally:
        await backend.close()
    assert rows() == [] and [a["url"] for a in chrome.tab().started if "completions" in a["url"]] == []
    [limit] = rows("limits")
    assert (limit["kind"], limit["recovers_at"], limit["ended"]) == ("block", None, None)  # its end is only our guess


# -- 2. the Qwen Code route ------------------------------------------------------------------------


@BOTH
async def test_a_qwen_code_turn(fake, code, stream):  # noqa: F811
    get_settings().code_mode = "explicit"
    events = answer_events()
    events[-1]["usage"] |= {"prompt_tokens_details": {"cached_tokens": 4}, "completion_tokens_details": {"reasoning_tokens": 1}}
    fake.chat = [stream_of(sse_bytes(events))]
    sent = await post(QwenClient(FakeQwen()), {"model": "code/qwen4-max", "messages": HI, "stream": stream})
    assert sent.status_code == 200
    [row] = rows()
    assert {k: v for k, v in row.items() if k not in ("id", "t", "request")} == {
        "account": "default", "route": "code", "model": "qwen4-max", "asked": "qwen4-max", "kind": "turn", "chat_type": "t2t",
        "new_chat": None, "accepted": 1, "outcome": "ok", "prompt": 5, "completion": 1, "cached": 4, "reasoning": 1,
        "chars": 2, "project": None}


@BOTH
async def test_empty_qwen_code_replies_then_the_web(fake, code, stream):  # noqa: F811
    get_settings().code_mode = "prefer"
    fake.chat = [stream_of(empty_raw()), stream_of(empty_raw())]
    web = QwenClient(FakeQwen(qwen_sse("from the web")))
    assert "from the web" in (await post(web, {"model": "qwen4-max", "messages": HI, "stream": stream})).text
    assert brief("route", "kind", "accepted", "outcome", "prompt") == [
        ("code", "turn", 1, "empty_reply", 300), ("code", "retry", 1, "empty_reply", 300), ("web", "backup", 1, "ok", 3)]


@BOTH
async def test_qwen_codes_weekly_quota_is_one_limit_until_it_answers(fake, code, stream, wall):  # noqa: F811
    get_settings().code_mode = "explicit"
    body = {"model": "code/qwen4-max", "messages": HI, "stream": stream}
    fake.chat = [json_of(QUOTA, 402), json_of(QUOTA, 402), stream_of(sse_bytes(answer_events()))]
    web = QwenClient(FakeQwen())
    for _ in range(3):
        wall.now += 60
        await post(web, body)
    assert brief("accepted", "outcome") == [(0, "insufficient_quota")] * 2 + [(1, "ok")]
    [limit] = rows("limits")
    assert limit == {"id": 1, "t": wall.now - 120, "account": "default", "route": "code", "model": None, "kind": "code_quota",
                     "recovers_at": 1_800_003_600, "seen": wall.now - 60, "ended": wall.now}


async def test_qwen_codes_rate_limit_carries_its_retry_after(fake, code, wall):  # noqa: F811
    get_settings().code_mode = "explicit"
    fake.chat = [json_of({"error": {"code": "rate_limit_exceeded", "message": "slow"}}, 429, {"Retry-After": "30"})]
    await post(QwenClient(FakeQwen()), {"model": "code/qwen4-max", "messages": HI})
    assert [(r["kind"], r["recovers_at"]) for r in rows("limits")] == [("code_rate", wall.now + 30)]


async def test_what_the_gateway_client_posts_again(fake, code):  # noqa: F811
    get_settings().code_mode = "explicit"
    fake.access.clear()  # the token is no longer accepted: a 401, a refresh and a second post
    fake.chat = [json_of({"error": {"code": "bad", "message": "cache_control is not allowed"}}, 400),
                 stream_of(sse_bytes(answer_events()))]
    reply_ = await post(QwenClient(FakeQwen()), {"model": "code/qwen4-max", "messages": HI, "stream": True})
    assert reply_.status_code == 200
    posts = [r for r in fake.requests if r["path"].endswith("/chat/completions")]
    assert brief() == [("turn", 0, "code_auth_error"), ("resend", 0, "invalid_request"), ("resend", 1, "ok")]
    assert len(rows()) == len(posts) == 3


@BOTH
async def test_a_qwen_code_client_that_leaves_and_a_broken_stream(fake, code, stream):  # noqa: F811
    get_settings().code_mode = "explicit"
    started, closed, leave = asyncio.Event(), asyncio.Event(), asyncio.Event()
    late = b"data:" + json.dumps(QUOTA).encode() + b"\n\n"
    first = sse_bytes(TOOL_EVENTS[:1]).removesuffix(b"data: [DONE]\n\n")
    fake.chat = [held_open(first, started, closed),
                 stream_of(sse_bytes(TOOL_EVENTS[:3]).removesuffix(b"data: [DONE]\n\n")),
                 stream_of(sse_bytes(TOOL_EVENTS[:3]).removesuffix(b"data: [DONE]\n\n") + late)]
    app = create_app(backend_factory=lambda: QwenClient(FakeQwen()))
    body = {"model": "code/qwen4-max", "messages": HI, "stream": stream}
    call = asyncio.ensure_future(call_then_leave(app, body, leave))
    await asyncio.wait_for(started.wait(), 5)
    await asyncio.sleep(0.05)
    leave.set()
    await asyncio.wait({call}, timeout=5)
    await asyncio.wait_for(closed.wait(), 5)
    for _ in range(2):
        await post(QwenClient(FakeQwen()), body)
    assert brief("accepted", "outcome") == [(1, "cancelled"), (1, "upstream_error"), (1, "insufficient_quota")]
    assert [r["ended"] for r in rows("limits")] == [None]


async def test_without_a_qwen_code_login_nothing_goes_out(fake, code):  # noqa: F811
    get_settings().code_mode = "explicit"
    code.auth.clear()
    assert (await post(QwenClient(FakeQwen()), {"model": "code/qwen4-max", "messages": HI})).status_code == 401
    assert rows() == [] and fake.chat_bodies == []


# -- 3. limits are episodes ----------------------------------------------------------------------------


@BOTH
def test_a_limit_its_probe_a_restart_and_the_first_answer_after_it_are_one_episode(stream, wall):
    start, back = wall.now, int(wall.now + 3 * HOUR)
    qwen = FakeQwen(captured(back * 1000), captured(back * 1000), captured(back * 1000), qwen_sse("another"), qwen_sse("back"))
    with serve(qwen) as http:
        def turn(text, model="qwen4-max"):
            return ask(http, [{"role": "user", "content": text}], stream=stream, model=model).status_code

        assert turn("one") == 429
        assert turn("two") == 429 and len(rows()) == 1  # remembered: not sent, so no row
        wall.now += MODEL_PROBE_SECONDS + 1
        assert turn("probe") == 429 and len(rows()) == 2
        USAGE.clear()  # a restart forgets the limit, so the next turn is sent and refused
        wall.now += 60
        assert turn("three") == 429
        assert turn("four", "qwen3.8-max") == 200  # another model says nothing about this one
        [limit] = rows("limits")
        assert limit == {"id": 1, "t": start, "account": "default", "route": "web", "model": "qwen4-max", "kind": "model",
                         "recovers_at": back, "seen": wall.now, "ended": None}
        wall.now = back + 60.0
        assert turn("five") == 200
    [limit] = rows("limits")
    assert (limit["t"], limit["ended"]) == (start, wall.now)
    assert [r["accepted"] for r in rows() if r["model"] == "qwen4-max"] == [0, 0, 0, 1]


@BOTH
def test_the_limits_sentence_as_an_answer_is_a_refusal_and_after_an_answer_is_not(stream, wall):
    back = int((wall.now + HOUR) * 1000)
    with serve(FakeQwen(bare(), after("text", back))) as http:
        ask(http, stream=stream)
        USAGE.clear()
        ask(http, stream=True)
    assert brief("accepted", "outcome") == [(0, "model_quota_exhausted"), (1, "model_quota_exhausted")]
    assert [r["ended"] for r in rows("limits")] == [None]


def test_the_accounts_chat_limit_met_when_the_chat_is_created(wall):
    class Limited(FakeQwen):
        async def create_chat(self, **kwargs):
            raise QuotaExhausted("limit", recovers_at=wall.now + HOUR)

    with serve(Limited()) as http:
        assert ask(http).status_code == 429
    assert rows() == []  # no message went out
    assert [(r["kind"], r["model"], r["recovers_at"]) for r in rows("limits")] == [("chat", None, wall.now + HOUR)]


def record_of(tmp_path, wall) -> SendLog:
    return SendLog(tmp_path / "sends.db", clock=wall)


def send(record: SendLog, how="ok", *, usage=None, account="default", model="qwen4-max", **more) -> None:
    one = record.send(account=account, route=more.pop("route", "web"), model=model, asked=model, **more)
    one.begin()
    one.end(how, usage=usage)


def limited(wall, hours: float | None = 5.0) -> ModelQuotaExhausted:
    return ModelQuotaExhausted("x", recovers_at=None if hours is None else wall.now + hours * HOUR)


def test_a_file_that_is_just_being_made_holds_nothing_yet(tmp_path, wall):
    """A reader in another process sees it so for a moment, or for longer on a slow disk."""
    record = record_of(tmp_path, wall)
    with closing(sqlite3.connect(record.path, isolation_level=None)) as db:
        db.execute("PRAGMA auto_vacuum = INCREMENTAL")                                # what _open does first
    assert record.path.stat().st_size and record.report(1)["accounts"] == [] and record.estimates()["rows"] == []
    send(record)
    assert record.flush(60) and [a["account"] for a in record.report(1)["accounts"]] == ["default"]
    with closing(sqlite3.connect(other := tmp_path / "other.db", isolation_level=None)) as db:
        db.execute("CREATE TABLE somebody_elses (x)")
    with pytest.raises(settings_mod.ConfigError, match="another version of qwen-proxy .format 0."):
        SendLog(other, clock=wall).report(1)


def limits(record: SendLog) -> list[tuple]:
    assert record.flush()
    return [(r["t"], r["seen"], r["ended"]) for r in rows("limits", record.path)]


@BOTH
def test_callers_with_keys_of_their_own_have_no_limits_in_the_record(stream):
    back = int((time.time() + HOUR) * 1000)
    with serve(FakeQwen(captured(back), qwen_sse("fine"))) as http:
        for tag, status in (("one", 429), ("two", 200)):
            answer = http.post(CHAT, headers={"Authorization": f"Bearer {jwt(tag=tag)}"}, json={"stream": stream, "messages": HI})
            assert answer.status_code == status
    assert brief("account", "outcome") == [("api-key", "model_quota_exhausted"), ("api-key", "ok")] and rows("limits") == []


def test_reading_a_reply_aloud_does_not_end_the_chat_limit(wall):
    """The repeat turn goes through, then another turn meets the limit before the audio comes."""
    audio = f"data: {json.dumps({'choices': [{'index': 0, 'delta': {'tts': 'AQAC'}}]})}\n\n"

    class Limited(FakeQwen):
        async def stream(self, path, payload, *, token=None):
            if "tts" in path:
                for error in (QuotaExhausted("limit"), CaptchaRequired("solve it")):
                    SENDS.limit(error, account="default")
            async for chunk in super().stream(path, payload, token=token):
                yield chunk

    with serve(Limited(qwen_sse("Say it"), audio)) as http:
        assert http.post("/v1/audio/speech", json={"input": "Say it"}).status_code == 200
    assert brief("kind", "outcome") == [("speech", "ok"), ("voice", "ok")]
    assert [(r["kind"], r["ended"] is None) for r in rows("limits")] == [("chat", True), ("captcha", False)]


@pytest.mark.parametrize("back", [2 * HOUR, 90 * 86400.0])
def test_a_clock_set_back_does_not_leave_a_limit_open(tmp_path, wall, back):
    record = record_of(tmp_path, wall)
    send(record, limited(wall))
    wall.now -= back
    wrong = wall.now
    send(record)
    assert [ended for _, _, ended in limits(record)] == [wrong]
    wall.now += 60
    send(record, limited(wall))
    assert record.periods("default", "web", "qwen4-max")[0]["sends"] == 1  # the answer after the change is in the period
    # Refused again after the clock went back: only a turn begun after that ends it.
    record = SendLog(tmp_path / "again.db", clock=wall)
    wall.now += back
    send(record, limited(wall))
    wall.now -= back
    early = record.send(account="default", route="web", model="qwen4-max", asked="qwen4-max")
    early.begin()
    wall.now += 10
    send(record, limited(wall))
    early.end()
    assert [ended for _, _, ended in limits(record)] == [None]
    wall.now += 10
    send(record)
    assert [ended for _, _, ended in limits(record)] == [wall.now]


def test_a_refusal_another_process_wrote_first_is_not_taken_for_a_changed_clock(tmp_path, wall):
    """Its writer can be up to 30 s ahead of this one's."""
    record = record_of(tmp_path, wall)
    under_way = record.send(account="default", route="web", model="qwen4-max", asked="qwen4-max")
    under_way.begin()
    other = SendLog(record.path, clock=lambda: wall.now + 30)
    send(other, limited(wall))
    assert other.flush()
    under_way.end()
    assert [ended for _, _, ended in limits(record)] == [None]


def test_an_answer_that_was_under_way_does_not_end_a_limit(tmp_path, wall):
    record, start = record_of(tmp_path, wall), wall.now
    early = record.send(account="default", route="web", model="qwen4-max", asked="qwen4-max")
    early.begin()
    wall.now += 10
    send(record, limited(wall))
    early.end()
    assert limits(record) == [(start + 10, start + 10, None)]
    wall.now += 10
    send(record, limited(wall))
    assert len(limits(record)) == 1
    send(record, account=ID_A)
    send(record, route="code")
    assert limits(record)[0][2] is None
    wall.now += 10
    send(record)
    assert limits(record) == [(start + 10, start + 20, start + 30)]
    wall.now += 10
    send(record, limited(wall))
    assert len(limits(record)) == 2


@pytest.mark.parametrize(("hours", "same", "new"), [(5.0, 5.9, 6.1), (None, 24.9, 25.1)])
def test_a_refusal_long_after_the_end_qwen_gave_is_another_limit(tmp_path, wall, hours, same, new):
    start = wall.now
    for name, later, count in (("a", same, 1), ("b", new, 2)):
        record, wall.now = SendLog(tmp_path / name, clock=wall), start
        send(record, limited(wall, hours))
        wall.now += later * HOUR
        send(record, limited(wall, None))
        assert len(limits(record)) == count
    wall.now += 60
    send(record)
    assert [ended for _, _, ended in limits(record)] == [None, wall.now]  # when the first one ended was never seen


@pytest.mark.parametrize(("exc", "kind"), [
    (CaptchaRequired("solve it"), "captcha"), (QwenBlocked("blocked", retry_after=300, retry_at=9e9), "block"),
    (UpstreamTimeout("silent"), None)])
def test_captchas_and_blocks_are_limits_and_a_timeout_is_not(exc, kind):
    with serve(FakeQwen(exc, qwen_sse("ok"))) as http:
        assert ask(http).status_code >= 500
        assert ask(http).status_code == 200
    assert [(r["kind"], r["recovers_at"], r["ended"] is not None) for r in rows("limits")] == ([(kind, None, True)] if kind else [])
    assert brief("accepted")[0] == ((0,) if kind else (None,))


# -- 4. uploads ---------------------------------------------------------------------------------------


@BOTH
def test_each_upload_is_a_row_and_the_daily_limit_one_episode(stream, wall):
    qwen, start = file_qwen(*[qwen_sse("ok", rid=f"r{n}") for n in range(4)]), wall.now
    uploads = qwen.json_routes[STS] = Uploads(1)
    with serve(qwen) as http:
        def turn(name):
            return ask(http, attached(file_part(name)), stream=stream).status_code

        assert turn("a.pdf") == 200
        wall.now += 60
        assert turn("b.pdf") == 429
        assert turn("c.pdf") == 429 and len(rows("uploads")) == 2  # remembered: Qwen is not asked
        USAGE.clear()
        wall.now += 60
        assert turn("d.pdf") == 429
        [limit] = rows("limits")
        assert (limit["kind"], limit["t"], limit["seen"], limit["ended"]) == ("upload", start + 60, wall.now, None)
        assert abs(limit["recovers_at"] - time.time() - 5 * HOUR) < 60
        uploads.left = None
        wall.now += 6 * HOUR
        assert turn("e.pdf") == 200
    assert [(r["account"], r["size"], r["accepted"], r["outcome"]) for r in rows("uploads")] == [
        ("default", len(PDF), 1, "ok"), *[("default", len(PDF), 0, "upload_quota_exhausted")] * 2, ("default", len(PDF), 1, "ok")]
    assert [r["ended"] for r in rows("limits")] == [wall.now]
    assert [r["kind"] for r in rows()] == ["turn", "turn"]


def test_an_upload_that_breaks_and_the_other_ways_in():
    qwen = file_qwen(qwen_sse("ok"))
    real, broken = qwen.send_raw, [UpstreamTimeout("silent")]

    async def send_raw(*args, **kwargs):
        if broken:
            raise broken.pop()
        return await real(*args, **kwargs)

    qwen.send_raw = send_raw
    big = [{"role": "user", "content": "go"}, {"role": "tool", "tool_call_id": "c", "content": "line " * 8000}]
    with serve(qwen) as http:
        http.post("/v1/images/edits", json={"prompt": "x", "image": data_url(PNG, "image/png")})
        assert ask(http, big).status_code == 200
        ask(http, [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "https://127.0.0.1/x.png"}}]}])
    assert [(r["size"], r["accepted"], r["outcome"]) for r in rows("uploads")] == [
        (len(PNG), None, "upstream_timeout"), (40_000, 1, "ok")]  # the last was refused before Qwen was asked


def test_the_limit_can_come_from_parsing():
    qwen = file_qwen()
    qwen.json_routes[("POST", "/api/v2/files/parse")] = refusal()
    with serve(qwen) as http:
        assert ask(http, attached(file_part())).status_code == 429
    assert [r["accepted"] for r in rows("uploads")] == [1] and [r["kind"] for r in rows("limits")] == ["upload"]


# -- 5. whose --------------------------------------------------------------------------------------------


async def test_every_account_has_its_own_rows(world, code_accounts):  # noqa: F811
    for name, more in (("work", {}), ("home", {}), (None, {}), ("code work", {"model": "code/qwen4-max"})):
        assert (await ask_as(world.http, name, **more)).status_code == 200
    world.a.routes["/api/v2/chat/completions"] = Resp(ct="text/event-stream", chunks=[captured(int((time.time() + HOUR) * 1000))])
    fresh_ = [{"role": "user", "content": "another"}]
    assert (await ask_as(world.http, "work", messages=fresh_)).status_code == 429
    assert (await ask_as(world.http, "home", messages=fresh_)).status_code == 200
    assert brief("account", "route", "outcome") == [
        (ID_A, "web", "ok"), (ID_B, "web", "ok"), ("default", "web", "ok"), (CODE_A, "code", "ok"),
        (ID_A, "web", "model_quota_exhausted"), (ID_B, "web", "ok")]
    assert [(r["account"], r["ended"]) for r in rows("limits")] == [(ID_A, None)]
    report = (await world.http.get("/ui/api/usage/history")).json()
    assert [(a["account"], a["label"]) for a in report["accounts"]] == [
        ("default", None), (ID_A, "work"), (ID_B, "home"), (CODE_A, "code work")]


@BOTH
def test_a_callers_own_key_is_never_the_account_and_never_written(stream):
    key, back = jwt(tag="caller"), int((time.time() + HOUR) * 1000)
    qwen = file_qwen(qwen_sse("ok"), captured(back), qwen_sse("mine"))
    headers = {"Authorization": f"Bearer {key}"}
    with serve(qwen) as http:
        for text in ("one", "two"):
            http.post(CHAT, headers=headers, json={"stream": stream, "messages": attached(file_part(f"{text}.pdf"))})
        USAGE.clear()
        assert ask(http, stream=stream).status_code == 200
    assert brief("account") == [("api-key",), ("api-key",), ("default",)]
    assert {r["account"] for r in rows("uploads")} == {"api-key"}
    assert rows("limits") == []  # one name for many logins: one caller's answer would end another's limit
    raw = SENDS.path.read_bytes()
    assert all(secret.encode() not in raw for secret in (key, account_id(key), account_id(key)[:12]))


async def test_the_configured_key_is_the_default_account_also_while_its_token_changes(monkeypatch):
    old, new = jwt(tag="old"), jwt(tag="new")
    set_settings(Settings(chat_title="", update_check=False, api_key=f"{old}|refresh-1"))
    qwen = file_qwen(qwen_sse("ok"))
    qwen.refresh = {"refresh-1": TokenPair(new)}
    client = QwenClient(qwen)
    from qwen_proxy import apikey

    pair = await apikey.KEYS.access_token(f"{old}|refresh-1", qwen)
    await apikey.KEYS.access_token(f"{old}|refresh-1", qwen, force_refresh=True)  # as the background refresh does
    assert [client._owner(token) for token in (pair.access, new, jwt(tag="caller"), None)] == [
        "default", "default", "api-key", "default"]


# -- 6. the disk -----------------------------------------------------------------------------------------


def warnings(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "qwen_proxy.send_log" and r.levelno >= logging.WARNING]


def full(monkeypatch, path):
    real = send_log._connect

    def connect(path):
        db = real(path)
        db.execute("PRAGMA max_page_count = 2")
        return db

    monkeypatch.setattr(send_log, "_connect", connect)
    return lambda: monkeypatch.setattr(send_log, "_connect", real)


def read_only(monkeypatch, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    os.chmod(path, stat.S_IREAD)
    return lambda: os.chmod(path, stat.S_IREAD | stat.S_IWRITE)


def no_folder(monkeypatch, path):
    path.parent.parent.mkdir(parents=True, exist_ok=True)
    path.parent.write_text("a file where the folder should be")
    return path.parent.unlink


@pytest.mark.parametrize(("breaks", "why"), [(full, "full"), (read_only, ""), (no_folder, "")])
async def test_a_disk_that_takes_nothing_fails_no_request_and_warns_once(breaks, why, monkeypatch, tmp_path, caplog):
    monkeypatch.setenv("QWEN_PROXY_CONFIG", str(tmp_path / "config" / "config.env"))
    monkeypatch.setattr("qwen_proxy.chat_log.CHATS.add", lambda record: None)  # it warns of its own
    repair = breaks(monkeypatch, SENDS.path)
    backend = QwenClient(FakeQwen(*[qwen_sse("ok") for _ in range(4)]))
    try:
        for text in ("a", "b", "c"):
            assert (await post(backend, {"messages": [{"role": "user", "content": text}]})).status_code == 200
        assert SENDS.flush()
        [warning] = warnings(caplog)
        assert str(SENDS.path) in warning and why in warning and "not recorded until that works" in warning
    finally:
        repair()
    assert (await post(backend, {"messages": [{"role": "user", "content": "d"}]})).status_code == 200
    assert brief("outcome") == [("ok",)] and len(warnings(caplog)) == 1


@pytest.mark.parametrize("damage", ["text", "torn pages", "cut short", "older format", "another program's"])
def test_a_file_that_cannot_be_used_is_set_aside(damage, tmp_path, wall, caplog):
    record = record_of(tmp_path, wall)
    path = record.path
    if damage == "text":
        path.write_bytes(b"not a database " * 400)
    elif damage == "another program's":
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE notes (text)")
    else:
        for _ in range(200):
            send(record)
        assert record.flush()
        if damage == "torn pages":
            raw = path.read_bytes()
            path.write_bytes(raw[:4096] + b"\xff" * (len(raw) - 4096))
        elif damage == "cut short":  # SQLite takes what is missing for zeros
            os.truncate(path, path.stat().st_size - 2)
        else:
            with closing(sqlite3.connect(path)) as db:
                db.execute("PRAGMA user_version = -1")
    before = path.read_bytes()
    send(record)
    assert record.flush() and len(rows(path=path)) == 1
    [aside] = [p for p in tmp_path.iterdir() if p.name.startswith("sends.db.corrupt-")]
    assert aside.read_bytes() == before and aside.name in warnings(caplog)[0] and len(warnings(caplog)) == 1


def ends_with(byte: bytes, tmp_path, wall) -> SendLog:
    """A record whose file ends with ``byte``: the last page is the index of the uploads' times."""
    record = record_of(tmp_path, wall)
    for _ in range(3):
        send(record)
    record.limit(limited(wall), account="default", model="qwen4-max")
    record.upload("default", struct.unpack(">d", struct.pack(">d", wall.now)[:-1] + byte)[0], 5)
    assert record.flush() and record.path.read_bytes().endswith(byte)
    return record


def cut(path: Path) -> None:
    """As every look at the file did before O_BINARY; only Windows has such a mode."""
    size = path.stat().st_size
    if os.name == "nt":
        os.close(os.open(path, os.O_RDWR | os.O_CREAT, 0o600))
    else:
        os.truncate(path, size - 1)
    assert path.stat().st_size == size - 1


def everything(path: Path) -> dict[str, list[dict]]:
    return {table: rows(table, path) for table in ("sends", "limits", "uploads")}


def test_a_file_that_lost_its_last_byte_to_text_mode_is_mended_and_loses_nothing(tmp_path, wall, caplog):
    path = ends_with(b"\x1a", tmp_path, wall).path
    before, whole = everything(path), path.read_bytes()
    cut(path)
    later = record_of(tmp_path, wall)
    later.upload("default", wall.now, 7)
    assert later.flush()
    after = everything(path)
    new = [row for row in after["uploads"] if row["size"] == 7]
    assert len(new) == 1 and after | {"uploads": [r for r in after["uploads"] if r["size"] != 7]} == before
    [aside] = [p for p in tmp_path.iterdir() if p.name.startswith("sends.db.") and p.suffix != ".lock"]
    assert aside.name.startswith("sends.db.corrupt-") and aside.read_bytes() == whole[:-1]
    [warning] = warnings(caplog)
    assert aside.name in warning and "nothing is lost" in warning


def test_a_last_byte_that_was_another_one_is_not_made_up(tmp_path, wall, caplog):
    path = ends_with(b"\x1b", tmp_path, wall).path
    os.truncate(path, path.stat().st_size - 1)
    before, later = path.read_bytes(), record_of(tmp_path, wall)
    send(later)
    assert later.flush() and "moved it to" in warnings(caplog)[0]
    [aside] = [p for p in tmp_path.iterdir() if p.name.startswith("sends.db.") and p.suffix != ".lock"]
    assert aside.read_bytes() == before and rows("limits", path) == []


def test_a_file_that_cannot_be_mended_now_is_mended_at_a_later_write(tmp_path, wall, monkeypatch, caplog):
    path = ends_with(b"\x1a", tmp_path, wall).path
    cut(path)
    real = os.replace

    def held(source, to):
        monkeypatch.setattr(send_log.os, "replace", real)
        raise PermissionError("somebody reads the file")  # Windows, while `usage history` runs

    monkeypatch.setattr(send_log.os, "replace", held)
    later = record_of(tmp_path, wall)
    for _ in range(2):
        send(later)
        assert later.flush()
    assert len(rows(path=path)) == 4 and len(rows("limits", path)) == 1
    left = [p.name for p in tmp_path.iterdir() if p.name.startswith("sends.db.") and p.suffix != ".lock"]
    assert len(left) == 1 and left[0].startswith("sends.db.corrupt-")


def test_a_file_that_is_there_is_never_opened_beside_sqlite(tmp_path, wall, monkeypatch):
    """On POSIX, closing such a handle would drop the locks of a thread that reads the record meanwhile."""
    record, made, real = record_of(tmp_path, wall), [], os.open
    monkeypatch.setattr(send_log.os, "open", lambda path, *args: (made.append(Path(path).exists()), real(path, *args))[1])
    for _ in range(3):
        send(record)
        assert record.flush()
    assert made == [False] and len(rows(path=record.path)) == 3


@pytest.mark.parametrize("other", ["made it", "is making it"])
def test_a_file_another_process_makes_at_the_same_moment_is_used(tmp_path, wall, monkeypatch, other, caplog):
    record, real = record_of(tmp_path, wall), os.open

    def late(path, *args):
        monkeypatch.setattr(send_log.os, "open", real)
        if other == "made it":
            with closing(send_log._open(Path(path))) as db:
                db.execute("COMMIT")
        else:
            Path(path).touch()
        return real(path, *args)

    monkeypatch.setattr(send_log.os, "open", late)
    send(record)
    assert record.flush() and len(rows(path=record.path)) == 1 and warnings(caplog) == []


def test_a_file_of_a_newer_version_is_left_alone(tmp_path, wall, caplog):
    record = record_of(tmp_path, wall)
    send(record)
    assert record.flush()
    with closing(sqlite3.connect(record.path)) as db:
        db.execute("PRAGMA user_version = 99")
    before = record.path.read_bytes()
    send(record)
    assert record.flush() and record.path.read_bytes() == before and "newer" in warnings(caplog)[0]
    with pytest.raises(settings_mod.ConfigError, match="format 99"):
        record.report(30)


def test_opening_the_file_never_cuts_its_last_byte(tmp_path):
    path = tmp_path / "sends.db"
    path.write_bytes(b"\0" * 4095 + b"\x1a")  # Windows ends a text file at 0x1A
    with pytest.raises(sqlite3.DatabaseError):  # no database, but opened as one
        send_log._open(path)
    assert path.stat().st_size == 4096


_WRITER = """
import sys
from pathlib import Path
from qwen_proxy.errors import ModelQuotaExhausted
from qwen_proxy.send_log import SendLog
record = SendLog(Path(sys.argv[1]))
print("ready", flush=True); sys.stdin.readline()
for n in range(100):
    send = record.send(account=sys.argv[2], route="web", model="qwen4-max", asked="qwen4-max")
    send.begin()
    send.end(ModelQuotaExhausted("x"))
    record.limit(ModelQuotaExhausted("x"), account="shared", model="qwen4-max")
assert record.flush(60)
"""


def start(code: str, *args) -> subprocess.Popen:
    child = subprocess.Popen([sys.executable, "-B", "-c", code, *map(str, args)], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    assert child.stdout.readline().strip() == "ready", child.communicate()[1]
    return child


def test_two_processes_write_every_row_and_one_episode(tmp_path):
    children = [start(_WRITER, tmp_path / "sends.db", name) for name in ("a", "b")]
    for child in children:
        child.stdin.write("\n")
        child.stdin.flush()
    for child in children:
        assert (child.communicate(timeout=120)[1], child.returncode) == ("", 0)
    written = rows(path=tmp_path / "sends.db")
    assert [sum(r["account"] == name for r in written) for name in ("a", "b")] == [100, 100]
    assert all(r["outcome"] == "model_quota_exhausted" for r in written)
    assert sorted(r["account"] for r in rows("limits", tmp_path / "sends.db")) == ["a", "b", "shared"]


_KILLED = """
import sys
from pathlib import Path
from qwen_proxy import send_log
db = send_log._open(Path(sys.argv[1]))
db.execute("PRAGMA cache_size = 1")
for n in range(5000):
    db.execute("INSERT INTO sends (id, t, account, route, kind) VALUES (?, 1, 'half', 'web', 'turn')", (str(n),))
print("ready", flush=True); sys.stdin.readline()
"""


def test_a_process_killed_in_the_middle_of_a_write_leaves_the_rows_before_it(tmp_path, wall, caplog):
    record = record_of(tmp_path, wall)
    send(record)
    assert record.flush()
    child = start(_KILLED, record.path)
    assert record.path.stat().st_size > 100_000 and (tmp_path / "sends.db-journal").exists()  # pages of it are on disk
    child.kill()
    child.communicate()
    send(record)
    assert record.flush() and [r["account"] for r in rows(path=record.path)] == ["default"] * 2 and warnings(caplog) == []


@pytest.mark.parametrize("lock", ["IMMEDIATE", "EXCLUSIVE"])
async def test_a_locked_file_never_holds_up_a_request(lock, caplog):
    backend = QwenClient(FakeQwen(qwen_sse("one"), qwen_sse("two", rid="r2")))
    app = create_app(backend_factory=lambda: backend)
    async with local(app) as client:
        assert (await client.post(CHAT, json={"messages": HI})).status_code == 200
        await asyncio.to_thread(SENDS.flush)
        body = {"messages": [{"role": "user", "content": "again"}]}
        with closing(sqlite3.connect(SENDS.path, isolation_level=None)) as other:
            other.execute(f"BEGIN {lock}")
            began = time.monotonic()
            worst, answer = await longest_stall(client.post(CHAT, json=body))
            assert answer.status_code == 200 and time.monotonic() - began < 2 and worst < 0.5
            await asyncio.sleep(0.1)
            other.execute("COMMIT")
    assert len(await asyncio.to_thread(rows)) == 2 and warnings(caplog) == []


def test_recording_takes_no_time_of_the_request():
    count, began = 1000, time.perf_counter()
    for _ in range(count):
        send(SENDS)
    each = (time.perf_counter() - began) / count
    assert SENDS.flush(60) and len(rows()) == count
    assert each < 0.001, f"{each * 1e6:.0f} us per send"


def test_a_disk_that_hangs_costs_rows_but_no_memory(monkeypatch, wall, tmp_path, caplog):
    import threading

    monkeypatch.setattr(send_log, "MAX_WAITING", 5)
    record, go = record_of(tmp_path, wall), threading.Event()
    real = record._write
    monkeypatch.setattr(record, "_write", lambda *a: (go.wait(10), real(*a)))
    for _ in range(20):
        send(record)
    assert record._waiting.qsize() == 5 and "too slow" in warnings(caplog)[0]
    go.set()
    assert record.flush()


@pytest.mark.skipif(os.name == "nt", reason="Windows files take their rights from the user's folder")
def test_only_its_owner_can_read_the_file():
    send(SENDS)
    assert SENDS.flush() and stat.S_IMODE(SENDS.path.stat().st_mode) == 0o600


def test_nothing_is_written_to_the_real_folder_under_pytest(tmp_path, monkeypatch, caplog):
    from qwen_proxy import chat_log

    monkeypatch.setattr(chat_log, "_REAL_DIRS", (tmp_path,))
    record = SendLog(tmp_path / "sends.db")
    send(record)
    assert record.flush() and not record.path.exists() and "leaked the real home" in warnings(caplog)[0]


# -- 7. how long, how much, off --------------------------------------------------------------------------------


def test_old_rows_go_after_the_days_kept(tmp_path, wall):
    record = record_of(tmp_path, wall)
    assert send_log.KEEP_DAYS >= 90
    for age in (send_log.KEEP_DAYS + 1, send_log.KEEP_DAYS - 1, 0):
        wall.now = time.time() - age * 86400
        send(record, limited(wall))
        record.upload("default", wall.now, 5)
        assert record.flush()
        record._next_prune.clear()
    assert [len(rows(table, record.path)) for table in ("sends", "limits", "uploads")] == [2, 2, 2]


def test_over_its_size_the_oldest_rows_go_and_the_file_shrinks(tmp_path, wall, monkeypatch):
    record = record_of(tmp_path, wall)
    for _ in range(1000):
        wall.now += 1
        send(record)
    assert record.flush(60)
    size, first = record.path.stat().st_size, rows(path=record.path)[0]["t"]
    monkeypatch.setattr(send_log, "MAX_BYTES", size // 2)
    wall.now += send_log._PRUNE_EVERY
    send(record)
    assert record.flush()
    left = rows(path=record.path)
    assert 740 < len(left) < 760 and left[0]["t"] > first + 240 and left[-1]["t"] == wall.now
    assert record.path.stat().st_size < size * 0.9


def test_over_its_size_a_limit_that_still_holds_stays_and_ends_as_usual(tmp_path, wall, monkeypatch):
    record, began = record_of(tmp_path, wall), wall.now
    for model in ("over", "twice", "twice", "holds"):
        send(record, limited(wall, 200.0), model=model)
        if model == "over":
            wall.now += 1
            send(record, model=model)
        if model == "twice":
            wall.now += 300 * HOUR  # the next one is another limit
    held = wall.now
    for _ in range(1000):
        wall.now += 1
        send(record, model="another")
    assert record.flush(60)
    monkeypatch.setattr(send_log, "MAX_BYTES", record.path.stat().st_size // 2)
    wall.now += send_log._PRUNE_EVERY
    send(record, model="another")
    assert record.flush() and rows(path=record.path)[0]["t"] > held
    left = rows("limits", record.path)
    assert [(r["model"], r["ended"]) for r in left] == [("twice", None), ("holds", None)] and left[0]["t"] > began
    send(record, limited(wall, 200.0), model="holds")
    assert len(limits(record)) == 2  # still the same one
    wall.now += 1
    send(record, model="holds")
    assert limits(record)[-1][2] == wall.now
    wall.now += (send_log.KEEP_DAYS + 1) * 86400
    record._next_prune.clear()
    send(record)
    assert limits(record) == []  # held or not, its days are over


@BOTH
def test_off_leaves_no_file(stream):
    get_settings().send_log = False
    qwen = file_qwen(captured(int((time.time() + HOUR) * 1000)), qwen_sse("ok"))
    with serve(qwen) as http:
        assert ask(http, attached(file_part()), stream=stream).status_code == 429
        assert ask(http, model="qwen3.8-max", stream=stream).status_code == 200
        assert http.get("/ui/api/usage/history").json() | {"since": 0, "path": 0} == {
            "since": 0, "days": 30, "path": 0, "accounts": [], "recording": False}
    assert SENDS.flush() and [p.name for p in SENDS.path.parent.iterdir() if p.name.startswith("sends")] == []


def test_the_setting_is_on_by_default():
    spec = settings_mod.SPECS_BY_KEY["QWEN_PROXY_SEND_LOG"]
    assert spec.default is True and Settings().send_log is True and spec.soft


# -- 8. nothing of a conversation -----------------------------------------------------------------------------------


@BOTH
async def test_no_text_name_or_secret_of_a_conversation_is_in_the_file(fake, code, stream):  # noqa: F811
    words = ["VERMILION-SYSTEM", "CERULEAN-QUESTION", "OCHRE-ANSWER", "UMBER-THOUGHT", "SIENNA-ARGUMENT", "MAUVE-RESULT",
             "TEAL-FILENAME", "SECRET-PDF-BODY", "INDIGO-ERROR", "jane.doe@example.com", "https://cdn.example/", "CRIMSON MODEL"]
    get_settings().code_mode, get_settings().chat_title = "explicit", "{first}"
    key = jwt(tag="caller")
    call = json.dumps({"tool_calls": [{"name": "lookup", "arguments": {"q": "SIENNA-ARGUMENT"}}]})
    messages = [{"role": "system", "content": "VERMILION-SYSTEM jane.doe@example.com"},
                *attached(file_part("TEAL-FILENAME.pdf")), {"role": "user", "content": "CERULEAN-QUESTION https://cdn.example/x"}]
    qwen = file_qwen(qwen_sse(call, think="UMBER-THOUGHT"), qwen_sse("OCHRE-ANSWER", rid="r2"),
                     UpstreamRejected("INDIGO-ERROR", details="INDIGO-ERROR"), RateLimited("INDIGO-ERROR"),
                     qwen_sse("OCHRE-ANSWER"), qwen_sse("OCHRE-ANSWER"))
    titles = []
    qwen.json_routes[("POST", "/api/v2/chats/chat-0001")] = lambda payload, token: (titles.append(payload), {"success": True})[1]
    fake.chat = [json_of({"error": {"code": "INDIGO-ERROR", "message": "INDIGO-ERROR"}}, 400),
                 stream_of(sse_bytes(answer_events("OCHRE-ANSWER")))]
    web = QwenClient(qwen)
    body = {"messages": messages, "tools": [LOOKUP], "stream": stream}
    first = await post(web, body)
    assert "SIENNA-ARGUMENT" in first.text
    calls = [{"id": "c1", "type": "function", "function": {"name": "lookup", "arguments": '{"q": "SIENNA-ARGUMENT"}'}}]
    more = [*messages, {"role": "assistant", "content": None, "tool_calls": calls},
            {"role": "tool", "tool_call_id": "c1", "content": "MAUVE-RESULT " * 4000}]
    assert "OCHRE-ANSWER" in (await post(web, body | {"messages": more})).text
    for asked in ("CERULEAN-QUESTION 2", "CERULEAN-QUESTION 3"):
        await post(web, {"messages": [{"role": "user", "content": asked}], "stream": stream})
    await post(web, {"model": "CRIMSON MODEL", "messages": HI, "stream": stream}, headers={"Authorization": f"Bearer {key}"})
    for _ in range(2):
        await post(web, {"model": "code/qwen4-max", "messages": messages[:1] + HI, "stream": stream})
    assert len(await asyncio.to_thread(rows)) >= 7 and len(await asyncio.to_thread(rows, "uploads")) >= 2
    tokens = [key, account_id(key), *fake.issued, "chat-0001", "resp-1", "report.pdf", "lookup"]
    for path in SENDS.path.parent.glob("sends*"):
        raw = path.read_bytes().lower()
        found = [w for w in words + tokens for form in ("utf-8", "utf-16-le") if w.lower().encode(form) in raw]
        assert found == [], path.name
    assert {r["model"] for r in await asyncio.to_thread(rows)} == {"qwen4-max", "(other)"}


# -- 9. reading it ------------------------------------------------------------------------------------------------------


def usage(prompt: int, completion: int, **more) -> dict:
    return {"input_tokens": prompt, "output_tokens": completion, **more}


def two_periods(record: SendLog, wall: Clock) -> list[float]:
    """Limit, 3 sends, limit, 2 sends (one cancelled), limit, 1 send; and sends that belong to none of it."""
    marks = []

    def limit():
        wall.now += 60
        send(record, limited(wall))
        marks.append(wall.now)

    send(record, usage=usage(7, 7))
    limit()
    for n in (1, 2, 3):
        wall.now += HOUR
        send(record, usage=usage(1000 * n, 10, prompt_tokens_details={"cached_tokens": 5}))
        send(record, usage=usage(9, 9), model="qwen3.8-max")
        send(record, usage=usage(9, 9), account=ID_A)
        send(record, usage=usage(9, 9), route="code")
    limit()
    wall.now += HOUR
    send(record, usage=usage(500, 10))
    send(record, asyncio.CancelledError())
    limit()
    wall.now += HOUR
    send(record, usage=usage(40, 4))
    return marks


def test_the_periods_between_limits_and_the_totals(tmp_path, wall):
    record, began = record_of(tmp_path, wall), wall.now
    first, second, third = two_periods(record, wall)
    one, two = record.periods("default", "web", "qwen4-max")
    names = ("sends", "refused", "prompt_tokens", "completion_tokens", "cached_tokens", "tokens_complete", "tokens_unknown")
    assert [one[n] for n in names] == [3, 2, 6000, 30, 15, True, 0]
    assert [two[n] for n in names] == [2, 2, 500, 10, None, False, 1] and two["unsure"] == 1
    assert (one["start"], one["end"], one["start_seen"]) == (send_log._iso(first + HOUR), send_log._iso(second), True)
    assert (two["start"], two["end"]) == (send_log._iso(second + HOUR), send_log._iso(third))
    everything = record.totals("default", "web", "qwen4-max")
    assert (everything["sends"], everything["prompt_tokens"], everything["refused"]) == (7, 6547, 3)
    assert record.totals("default", "web", "qwen4-max", since=third + 1)["prompt_tokens"] == 40
    assert record.totals("default", "web")["sends"] == 10 and record.totals(ID_A, "web")["prompt_tokens"] == 27
    nothing = record.totals("nobody", "web", since=began)
    assert (nothing["sends"], nothing["prompt_tokens"], nothing["last"]) == (0, None, None)
    assert record.periods("default", "web") == record.periods("default", "code") == record.periods(ID_A, "web", "qwen4-max") == []


def test_periods_of_the_accounts_chat_limit_and_of_the_weekly_quota(tmp_path, wall):
    record = record_of(tmp_path, wall)
    for _ in range(2):
        send(record, QuotaExhausted("x"))
        send(record, QuotaExhausted("x"), route="code")
        for model in ("qwen4-max", "qwen3.8-max"):
            wall.now += HOUR
            send(record, usage=usage(10, 1), model=model)
            send(record, usage=usage(20, 1), model=model, route="code")
    assert [p["prompt_tokens"] for p in record.periods("default", "web")] == [20]
    assert [p["prompt_tokens"] for p in record.periods("default", "code")] == [40]


def test_the_command_prints_it_in_plain_english_and_as_json(wall, capsys):
    two_periods(SENDS, wall)
    SENDS.upload("default", wall.now, 2_000_000)
    SENDS.upload("default", wall.now, 10, UploadQuotaExhausted("x", recovers_at=wall.now + 5 * HOUR))
    send(SENDS, account="api-key")
    assert cli.main(["usage", "history"]) == 0
    out = capsys.readouterr().out
    assert "\n\ndefault account\n" in out
    assert "  web chat, qwen4-max: 7 sends, 7k prompt and 51 completion tokens (without all tokens of 1 send), 3 refused" in out
    assert "share of its limit used: not enough data yet" in out and "%" not in out
    assert "qwen4-max limit: met 3 times" in out and out.count("to the limit at") == 2
    assert "since the last one: 1 send, 40 prompt and 4 completion tokens" in out
    assert "file uploads: 1 accepted (2.0 MB), 1 refused" in out and "as Qwen said" in out
    assert f"account (removed) ({ID_A})" in out and "callers with an API key of their own" in out
    assert cli.main(["usage", "history", "--days", "7", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report == json.loads(json.dumps(SENDS.report(7))) and report["accounts"][0]["limits"][0]["periods"]
    assert cli.main(["usage", "history", "--days", "0"]) == 2


def test_the_command_without_a_record_and_with_a_broken_one(capsys):
    assert cli.main(["usage", "history"]) == 0 and "Nothing is recorded yet." in capsys.readouterr().out
    assert not SENDS.path.exists()
    SENDS.path.parent.mkdir(parents=True, exist_ok=True)
    SENDS.path.write_bytes(b"not a database " * 100)
    assert cli.main(["usage", "history"]) == 1 and "cannot be read" in capsys.readouterr().err


def test_the_dashboard_serves_the_same_report():
    with serve(FakeQwen(qwen_sse("ok"))) as http:
        ask(http)
        report = http.get("/ui/api/usage/history?days=7").json()
        assert http.get("/ui/api/usage/history?days=0").status_code == 400
    [account] = report["accounts"]
    assert report["days"] == 7 and account["models"][0]["sends"] == 1 and account["limits"] == []
