"""Qwen's daily file-upload limit (upload._limit_error, UsageState.upload_limit, client._attach_parts), through create_app +
QwenClient over the fake Qwen with the refusal seen live on 2026-12-23. Large tool results and text files then go into
the prompt as text, shortened with a note when the model's size asks for it; an image, PDF or Office file of the newest
user message is a 429 upload_quota_exhausted with Retry-After and no backup model, an older one is named with a note;
the limit is remembered per account and probed; another "RateLimited" is a short rate limit. Not shown by the fakes:
what the real Qwen does with prompts this long, and whether chat has a limit of its own at that moment."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import socket
import time

import pytest

from account_fakes import ID_A, ID_B, browser_account, configure, local
from qwen_proxy import apikey, client as client_mod, model_info, upload
from qwen_proxy.account_runtime import RUNTIMES
from qwen_proxy.attachments import inline_text
from qwen_proxy.chat_cache import CACHE
from qwen_proxy.client import LARGE_RESULT_PREVIEW, QwenClient
from qwen_proxy.contracts import ChatRequest
from qwen_proxy.errors import QwenError, UploadQuotaExhausted, iso_time
from qwen_proxy.model_info import prompt_chars
from qwen_proxy.payload import build_prompt
from qwen_proxy.server import eventlog
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import Settings, set_settings
from qwen_proxy.usage import MODEL_PROBE_SECONDS, USAGE, UsageState
from test_file_parts import (  # noqa: F401  (fresh: autouse fixture)
    ASK,
    LOOKUP,
    PARSE,
    PDF,
    PNG,
    STS,
    TEXT,
    Parsing,
    answer_of,
    ask,
    asked,
    data_url,
    file_part,
    file_qwen,
    fresh,
    offloaded,
    prompt_of,
    puts,
    sent_files,
    sts,
    text_part,
    tool_turns,
)
from test_code_wiring import last_row
from test_integration_chat import frames, jwt, qwen_sse, serve
from test_stall_guard import committed  # noqa: F401 (fixture)

CHAT = "/v1/chat/completions"
IMAGE = {"type": "image_url", "image_url": {"url": data_url(PNG, "image/png")}}
GO = {"role": "user", "content": "go"}
BOTH = pytest.mark.parametrize("stream", [False, True], ids=["whole", "stream"])


def refusal(num=5, **more) -> dict:
    """The answer of getstsToken on 2026-12-23, 14:04 and 14:09 local time (``num`` 5 both times)."""
    data = {"code": "RateLimited", "details": "You've reached the upper limit for today's usage. Please try again tomorrow.",
            "template": "You have reached the daily usage limit. Please wait {{num}} hours before trying again.",
            "num": num, **more}
    return {"success": False, "request_id": "r-1", "data": {k: v for k, v in data.items() if v is not ...}}


class Uploads:
    """getstsToken: refuses while ``left`` is 0, else grants and counts down (None: no limit)."""

    def __init__(self, left: int | None = 0, answer: dict | None = None) -> None:
        self.left = left
        self.answer = answer or refusal()

    def __call__(self, payload, token):
        if self.left == 0:
            return self.answer
        if self.left is not None:
            self.left -= 1
        return sts(payload, token)


def limited_qwen(*replies, uploads: Uploads | None = None):
    qwen = file_qwen(*replies)
    qwen.json_routes[STS] = uploads or Uploads()
    return qwen


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    real = socket.getaddrinfo

    def only_loopback(host, *args, **kwargs):
        if host not in (None, "", "127.0.0.1", "localhost", "::1"):
            pytest.fail(f"looked up {host}")
        return real(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", only_loopback)


def post(http, messages, *, stream=False, model="qwen4-max", tools=True, **body):
    return http.post(CHAT, json={"model": model, "stream": stream, "messages": messages,
                                 **({"tools": LOOKUP} if tools else {}), **body})


def plain(messages, model="qwen4-max") -> str:
    """The prompt when nothing is uploaded: every message whole."""
    return build_prompt(ChatRequest(model=model, messages=messages, tools=LOOKUP))


def assert_upload_limited(response, hours: float | None = 5) -> dict:
    assert response.status_code == 429, response.text
    error = response.json()["error"]
    assert (error["code"], error["type"]) == ("upload_quota_exhausted", "rate_limit_error")
    assert "file-upload limit" in error["message"] and "text chat may still work" in error["message"]
    wait = int(response.headers["Retry-After"])
    if hours is None:
        assert error["recovers_at"] is None and wait == MODEL_PROBE_SECONDS
    else:
        assert hours * 3600 - 60 <= wait <= hours * 3600
        assert abs(time.mktime(time.strptime(error["recovers_at"][:19], "%Y-%m-%dT%H:%M:%S"))
                   - time.time() - hours * 3600) < 60
    return error


def warnings(caplog) -> list[str]:
    # The fake has no route for chat titles, which is a warning of its own, and so is a disk that is slow at the shutdown.
    return [m for m in (r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING)
            if "chat title" not in m and "title of chat" not in m and "are not UUIDs" not in m
            and "not on disk yet" not in m]


# -- 1. large tool results --------------------------------------------------------------------


@BOTH
def test_a_large_tool_result_is_answered_with_its_full_text_in_the_prompt(stream, caplog):
    messages = [GO, *tool_turns(1)]
    qwen = limited_qwen(qwen_sse("Read it."))
    with caplog.at_level(logging.INFO), serve(qwen) as http:
        assert answer_of(post(http, messages, stream=stream), stream=stream) == "Read it."
        health = http.get("/health").json()["usage"]
        assert http.get("/ui/api/usage").json()["uploads"] == health["uploads"]
    assert prompt_of(qwen) == plain(messages) and messages[2]["content"] in prompt_of(qwen)
    assert sent_files(qwen) == [] and puts(qwen) == [] and len(asked(qwen, STS)) == 1
    back = USAGE.upload["recovers_at"]
    assert abs(back - time.time() - 5 * 3600) < 60
    assert health["uploads"] == {"exhausted": True, "recovers_at": iso_time(back), "message": refusal()["data"]["details"],
                                 "seen_at": iso_time(USAGE.upload["seen_at"])}
    assert health["chat"]["exhausted"] is False and health["models"] == []  # neither chat nor a model is limited
    row = last_row()
    assert row["error"] is None and row["timing"]["uploads"] == 0
    assert row["upload_limit"] == {"daily": True, "recovers_at": iso_time(back), "inlined": 1, "uploads": 0}
    [warning] = warnings(caplog)
    assert "file-upload limit" in warning
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "upload limit (1 as text)" in logged and "RESULT-0" not in logged


def test_after_one_refusal_the_other_results_of_the_turn_are_not_tried():
    messages = [GO, *tool_turns(4)]
    qwen = limited_qwen(qwen_sse("ok"))
    with serve(qwen) as http:
        assert answer_of(post(http, messages), stream=False) == "ok"
    assert prompt_of(qwen) == plain(messages) and len(asked(qwen, STS)) == 1
    assert last_row()["upload_limit"]["inlined"] == 4


def test_a_refusal_part_way_keeps_the_files_already_uploaded_and_sends_nothing_twice():
    messages = [GO, *tool_turns(4)]
    qwen = limited_qwen(qwen_sse("ok"), uploads=Uploads(2))
    with serve(qwen) as http:
        assert answer_of(post(http, messages), stream=False) == "ok"
    assert [f["name"] for f in sent_files(qwen)] == ["tool-result-c0.txt", "tool-result-c1.txt"]
    assert puts(qwen) == [messages[2]["content"].encode(), messages[4]["content"].encode()]
    assert prompt_of(qwen) == plain(offloaded(messages[:5]) + messages[5:])
    row = last_row()
    assert row["timing"]["uploads"] == 2 and row["upload_limit"]["inlined"] == 2 and row["upload_limit"]["uploads"] == 2


# -- 2. the size of one prompt -------------------------------------------------------------------

SMALL = "qwen3.5-omni-plus"  # 262,144 tokens: 229,216 characters under model_info.reuse_limit
SMALL_CAP = model_info.reuse_limit(SMALL, None)


TYPED = {"role": "user", "content": "QUESTION " + "word " * 48_000}  # 240,000 characters: over SMALL_CAP by itself
SAID = {"role": "assistant", "content": "a"}


def results(*sizes: int) -> list[dict]:
    out = tool_turns(len(sizes))
    for n, size in enumerate(sizes):
        out[2 * n + 1]["content"] = (f"RESULT-{n} " + "line " * size)[:size]
    return out


def note(left: int, whole: int, what: str = "result") -> str:
    return (f"\n\u2026[qwen-proxy left out the last {left} of this {what}'s {whole} characters: Qwen takes no more file "
            "uploads for now, and the conversation is too long to send whole as text]")


def cuts(prompt: str) -> list[int]:
    return [int(n) for n in re.findall(r"left out the last (\d+) of", prompt)]


def preview(message: dict) -> str:
    return message["content"][:LARGE_RESULT_PREVIEW] + note(len(message["content"]) - LARGE_RESULT_PREVIEW, len(message["content"]))


def test_over_the_models_size_the_oldest_results_are_shortened_and_say_so(caplog):
    question = {"role": "user", "content": "QUESTION " + "why " * 10_000}
    messages = [question, *results(60_000, 60_000, 60_000, 60_000)]
    qwen = limited_qwen(qwen_sse("ok"))
    with caplog.at_level(logging.INFO), serve(qwen) as http:
        assert answer_of(post(http, messages, model=SMALL), stream=False) == "ok"
    prompt = prompt_of(qwen)
    for whole in (question, messages[4], messages[6], messages[8]):
        assert whole["content"] in prompt
    [left] = cuts(prompt)
    assert messages[2]["content"][:60_000 - left] + note(left, 60_000) in prompt
    assert 50_000 < left < 58_000  # what is over the cap, not the whole result
    row = last_row()["upload_limit"]
    assert (row["inlined"], row["shortened"], row["left_out_chars"]) == (4, 1, left)
    assert SMALL_CAP - 1000 < prompt_chars(prompt) <= SMALL_CAP
    assert len(warnings(caplog)) == 1


def test_several_old_results_are_shortened_oldest_first_down_to_the_preview():
    messages = [GO, *results(100_000, 100_000, 100_000, 100_000)]
    qwen = limited_qwen(qwen_sse("ok"))
    with serve(qwen) as http:
        assert answer_of(post(http, messages, model=SMALL), stream=False) == "ok"
    prompt = prompt_of(qwen)
    assert preview(messages[2]) in prompt and len(cuts(prompt)) == last_row()["upload_limit"]["shortened"] == 2
    assert messages[6]["content"] in prompt and messages[8]["content"] in prompt


@BOTH
def test_the_newest_results_are_shortened_too_once_everything_old_is(stream):
    messages = [GO, *results(50_000, 240_000)]
    qwen = limited_qwen(qwen_sse("ok"))
    with serve(qwen) as http:
        assert answer_of(post(http, messages, model=SMALL, stream=stream), stream=stream) == "ok"
    prompt = prompt_of(qwen)
    left = cuts(prompt)[1]
    assert preview(messages[2]) in prompt
    assert messages[4]["content"][:240_000 - left] + note(left, 240_000) in prompt and left < 40_000
    assert SMALL_CAP - 1000 < prompt_chars(prompt) <= SMALL_CAP


# What the typed text comes with, when it is over the model's size by itself. With uploads allowed each of them goes out.
OVER = {
    "newest result": [TYPED, *results(31_000)],
    "old small text file": [{"role": "user", "content": [ASK, text_part()]}, SAID, TYPED],
    "old result, newest small text file": [TYPED, *results(31_000), SAID, {"role": "user", "content": [ASK, text_part()]}],
}


@BOTH
@pytest.mark.parametrize("case", list(OVER))
def test_typed_text_over_the_models_size_goes_out_as_it_does_with_uploads(case, stream):
    messages = OVER[case]
    qwen = limited_qwen(qwen_sse("ok"))
    with serve(qwen) as http:
        assert answer_of(post(http, messages, model=SMALL, stream=stream), stream=stream) == "ok"
    prompt = prompt_of(qwen)
    assert TYPED["content"] in prompt
    assert ("result" in case) == (preview(messages[2]) in prompt)
    assert ("text file" in case) == (inline_text("notes.md", TEXT.decode()) in prompt)


@pytest.mark.parametrize("before", [[], [TYPED, SAID]], ids=["alone", "after a long history"])
def test_a_text_file_of_the_newest_message_that_does_not_fit_is_the_429_and_says_why(before):
    qwen = limited_qwen()
    with serve(qwen) as http:
        error = assert_upload_limited(post(http, [*before, *ask(text_part("big.txt", b"word " * 60_000))], model=SMALL))
    assert "big.txt (300000 characters) would have to go as text" in error["message"]
    assert str(SMALL_CAP) in error["message"] and SMALL in error["message"]
    assert qwen.called("create_chat") == [] and qwen.called("stream") == []


def test_an_older_text_file_that_does_not_fit_is_shortened_with_a_note():
    messages = [*ask(text_part("big.txt", b"word " * 60_000)), SAID, GO]
    qwen = limited_qwen(qwen_sse("ok"))
    with serve(qwen) as http:
        assert answer_of(post(http, messages, model=SMALL), stream=False) == "ok"
    prompt = prompt_of(qwen)
    [left] = cuts(prompt)
    assert "File big.txt:" in prompt and note(left, 300_000, "file") in prompt
    assert SMALL_CAP - 1000 < prompt_chars(prompt) <= SMALL_CAP and last_row()["upload_limit"]["shortened"] == 1


@pytest.mark.parametrize("size", [300_000, 2_100])
def test_an_older_text_file_never_refuses_typed_text_and_is_cut_only_when_that_saves_something(size):
    text = ("word " * size)[:size]
    qwen = limited_qwen(qwen_sse("ok"))
    with serve(qwen) as http:
        assert answer_of(post(http, [*ask(text_part("old.txt", text.encode())), SAID, TYPED], model=SMALL), stream=False) == "ok"
    prompt = prompt_of(qwen)
    assert TYPED["content"] in prompt
    assert cuts(prompt) == ([size - LARGE_RESULT_PREVIEW] if size > 30_000 else [])
    assert (inline_text("old.txt", text) in prompt) == (size < 30_000)


def test_the_notes_are_there_in_the_user_prompt_style_too():
    set_settings(Settings(prompt_style="user"))
    messages = [{"role": "user", "content": [ASK, IMAGE]}, SAID, {"role": "user", "content": "go"}, *results(240_000)]
    qwen = limited_qwen(qwen_sse("ok"))
    with serve(qwen) as http:
        assert answer_of(post(http, messages, model=SMALL), stream=False) == "ok"
    prompt = prompt_of(qwen)
    [left] = cuts(prompt)
    assert note(left, 240_000).strip() in prompt and "Image image-1.png was attached here; it is missing" in prompt
    assert prompt_chars(prompt) <= SMALL_CAP


DENSE = {"indented code": ("        " * 3 + "return value\n") * 12_000, "Chinese": "\u6f22" * 110_000, "hex": "3fa9c0de" * 14_000,
         "hex dump": "3f a9 c0 de " * 14_000, "base64": "QmFzZTY0IHRleHQ+" * 7_000}


@pytest.mark.parametrize("kind", list(DENSE))
def test_what_is_really_sent_is_counted_and_dense_text_double(kind):
    messages = [GO, *results(1, 1)]
    messages[2]["content"] = messages[4]["content"] = DENSE[kind]
    qwen = limited_qwen(qwen_sse("ok"))
    with serve(qwen) as http:
        assert answer_of(post(http, messages, model=SMALL), stream=False) == "ok"
    prompt = prompt_of(qwen)
    assert cuts(prompt) and prompt_chars(prompt) <= SMALL_CAP and len(prompt) <= SMALL_CAP
    if kind in ("Chinese", "hex", "base64"):  # about a token each; the tool instructions around them are prose
        assert abs(len(prompt) - SMALL_CAP / 2) < 3000


def test_prompt_chars_counts_dense_text_double_and_in_linear_time():
    prose = "The quick brown fox, in 2 lines:\n" * 3
    assert prompt_chars("") == 0 and len(prose) <= prompt_chars(prose) <= len(prose) + 3
    for dense in ("\u6f22\u5b57" * 50, "0123456789" * 20, "deadbeef0" * 20, "QUJD" * 20):
        assert prompt_chars(dense) == 2 * len(dense), dense[:20]
    started = time.perf_counter()
    for long in ("a" * 1_000_000, "ab1" * 300_000, "a" * 39 + " ", ("a" * 39 + " ") * 25_000, " " * 1_000_000):
        prompt_chars(long)
    assert time.perf_counter() - started < 5


def test_a_history_that_is_too_long_without_any_upload_goes_as_it_did():
    messages = [TYPED, *results(40_000), SAID, GO]
    qwen = limited_qwen(qwen_sse("ok"))
    with serve(qwen) as http:
        assert answer_of(post(http, messages, model=SMALL), stream=False) == "ok"
    assert TYPED["content"] in prompt_of(qwen) and preview(messages[2]) in prompt_of(qwen)


def test_a_smaller_backup_model_gets_the_history_cut_to_its_own_size():
    """The chain here is the chat's own failure, not the upload limit's."""
    set_settings(Settings(fallback_models=SMALL))
    messages = [GO, *results(150_000, 150_000)]
    qwen = limited_qwen(QwenError("HTTP 500: internal", status=500), qwen_sse("from the backup"))
    with serve(qwen) as http:
        assert answer_of(post(http, messages), stream=False) == "from the backup"
    first, second = prompt_of(qwen, 0), prompt_of(qwen, 1)
    assert first == plain(messages)
    assert messages[4]["content"] in second and messages[2]["content"] not in second and "of this result's 150000" in second


# -- 3. what cannot go as text -----------------------------------------------------------------------

BINARY = {"image": IMAGE, "pdf": file_part(), "word": file_part("plan.docx", b"PK\x03\x04docx", "")}


@BOTH
@pytest.mark.parametrize("kind", list(BINARY))
def test_a_file_that_is_not_text_is_a_429_with_retry_after(kind, stream):
    qwen = limited_qwen()
    with serve(qwen) as http:
        error = assert_upload_limited(post(http, ask(BINARY[kind]), stream=stream))
    assert "Images, PDFs and Office files" in error["message"]
    assert qwen.called("create_chat") == [] and qwen.called("stream") == []
    row = last_row()
    assert row["status"] == 429 and row["error"].startswith("upload_quota_exhausted: ")
    assert row["upload_limit"]["recovers_at"] == error["recovers_at"]


@pytest.mark.parametrize("parts", [(IMAGE,), (text_part(), file_part())], ids=["image", "text and pdf"])
def test_a_stream_already_begun_ends_with_the_same_error_as_a_frame(committed, parts):
    qwen = limited_qwen()
    quick = qwen.fetch_json

    async def slow(*args, **kwargs):
        await asyncio.sleep(0.05)  # the role chunk goes out first
        return await quick(*args, **kwargs)

    qwen.fetch_json = slow
    with serve(qwen) as http:
        response = post(http, ask(*parts), stream=True)
    assert response.status_code == 200
    out = frames(response.text)
    assert out[-1] == "[DONE]" and out[-2]["error"]["code"] == "upload_quota_exhausted"
    assert out[-2]["error"]["recovers_at"] == iso_time(USAGE.upload["recovers_at"])
    assert out[-2]["error"]["type"] == "rate_limit_error" and qwen.called("stream") == []


@BOTH
def test_no_backup_model_is_tried_and_no_model_is_marked(stream):
    set_settings(Settings(fallback_models="qwen3.8-max,qwen3.7-max"))
    qwen = limited_qwen()
    with serve(qwen) as http:
        assert_upload_limited(post(http, ask(IMAGE), stream=stream))
        health = http.get("/health").json()
    assert last_row()["switches"] == [] and qwen.called("create_chat") == []
    assert health["fallback"]["last"] is None and health["usage"]["models"] == []
    assert health["usage"]["chat"] == {"exhausted": False, "recovers_at": None}


def test_a_text_attachment_goes_into_the_prompt_at_its_place():
    qwen = limited_qwen(qwen_sse("ok"))
    with serve(qwen) as http:
        assert answer_of(post(http, ask(text_part(), text_part("b.txt", b"second file\n"))), stream=False) == "ok"
    prompt = prompt_of(qwen)
    assert prompt.index(ASK["text"]) < prompt.index(inline_text("notes.md", TEXT.decode()))
    assert inline_text("b.txt", "second file\n") in prompt
    assert sent_files(qwen) == [] and len(asked(qwen, STS)) == 1 and asked(qwen, PARSE) == []
    assert last_row()["upload_limit"]["inlined"] == 2


def test_an_image_edit_is_the_same_429():
    qwen = limited_qwen()
    with serve(qwen) as http:
        assert_upload_limited(http.post("/v1/images/edits", json={"prompt": "red", "image": data_url(PNG, "image/png")}))
    assert qwen.called("stream") == []


# -- 3b. files of earlier messages -------------------------------------------------------------------

MISSING = {"image": "Image image-1.png", "pdf": "File report.pdf", "word": "File plan.docx"}
WHY = " was attached here; it is missing: Qwen's daily file-upload limit is reached, so it could not be sent."


@BOTH
@pytest.mark.parametrize("kind", list(BINARY))
def test_a_file_of_an_earlier_message_is_named_with_a_note_once_its_chat_is_lost(kind, stream, caplog):
    uploads = Uploads(None)
    qwen = limited_qwen(*(qwen_sse(f"answer {n}", rid=f"r{n}") for n in range(3)), uploads=uploads)
    history = ask(BINARY[kind])
    with caplog.at_level(logging.WARNING), serve(qwen) as http:
        assert answer_of(post(http, history, stream=stream), stream=stream) == "answer 0"
        uploads.left = 0
        history += [{"role": "assistant", "content": "answer 0"}, {"role": "user", "content": "more"}]
        assert answer_of(post(http, history, stream=stream), stream=stream) == "answer 1"   # in its chat: no upload
        assert len(sent_files(qwen, 0)) == 1 and WHY not in prompt_of(qwen, 1)
        CACHE.clear()
        history += [{"role": "assistant", "content": "answer 1"}, {"role": "user", "content": "again"}]
        assert answer_of(post(http, history, stream=stream), stream=stream) == "answer 2"
    prompt = prompt_of(qwen, 2)
    assert prompt.index(ASK["text"]) < prompt.index(MISSING[kind] + WHY) < prompt.index("answer 0")
    assert sent_files(qwen, 2) == [] and last_row()["upload_limit"]["missing"] == 1
    [said] = [w for w in warnings(caplog) if "earlier message" in w]
    assert MISSING[kind].split(" ", 1)[1] in said


def test_only_the_newest_user_message_is_refused_its_file():
    newest = [{"role": "user", "content": [ASK, IMAGE]}]
    old = [{"role": "user", "content": [ASK, file_part()]}, SAID]
    turns = {"old and new": ([*old, *newest], 429), "the same image again": ([*newest, SAID, *newest], 429),
             "sent just before the question": ([*old, *newest, GO], 429), "while the model works": ([*newest, *results(10)], 429),
             "a tool's image": ([GO, {"role": "assistant", "content": None, "tool_calls": [
                 {"id": "c1", "type": "function", "function": {"name": "lookup", "arguments": "{}"}}]},
                 {"role": "tool", "tool_call_id": "c1", "content": [IMAGE]}], 200)}
    for name, (messages, status) in turns.items():
        CACHE.clear()
        qwen = limited_qwen(qwen_sse("ok"))
        with serve(qwen) as http:
            assert post(http, messages).status_code == status, name


def test_the_files_already_uploaded_in_the_turn_stay_beside_the_note():
    messages = [{"role": "user", "content": [ASK, IMAGE]}, SAID, {"role": "user", "content": [ASK, file_part()]}, SAID, GO]
    qwen = limited_qwen(qwen_sse("ok"), uploads=Uploads(1))
    with serve(qwen) as http:
        assert answer_of(post(http, messages), stream=False) == "ok"
    assert [f["name"] for f in sent_files(qwen)] == ["image-1.png"] and "File report.pdf" + WHY in prompt_of(qwen)
    assert "Image image-1.png" not in prompt_of(qwen)


# -- 4. files/parse ------------------------------------------------------------------------------


def test_the_same_refusal_from_the_parse_counts_the_file_is_not_attached_and_its_text_goes_in_the_prompt():
    qwen = file_qwen(qwen_sse("ok"))
    qwen.json_routes[PARSE] = refusal()
    with serve(qwen) as http:
        assert answer_of(post(http, ask(text_part())), stream=False) == "ok"
        assert_upload_limited(post(http, ask(file_part())))
    assert sent_files(qwen) == [] and inline_text("notes.md", TEXT.decode()) in prompt_of(qwen)
    assert len(asked(qwen, STS)) == 1


def test_another_parse_refusal_stays_what_it_was():
    qwen = file_qwen()
    qwen.json_routes[PARSE] = {"success": False, "data": {"code": "Bad_Request", "details": "no such file"}}
    with serve(qwen) as http:
        response = post(http, ask(text_part()))
    assert response.status_code == 502 and "Qwen refused to parse 'notes.md'" in response.json()["error"]["message"]
    assert USAGE.upload is None


# -- 5. what the refusal looks like ---------------------------------------------------------------------


@pytest.mark.parametrize("num", [..., None, "5", "soon", True, 0, -3, 25, 10**400, 1e308, float("nan"), float("inf"), [5], {}],
                         ids=range(14))
def test_a_missing_odd_or_huge_wait_is_an_unknown_reset_time(num):
    qwen = limited_qwen(uploads=Uploads(answer=refusal(num)))
    with serve(qwen) as http:
        error = assert_upload_limited(post(http, ask(IMAGE)), None)
        assert "did not say when" in error["message"]
        assert http.get("/health").json()["usage"]["uploads"]["recovers_at"] is None


@pytest.mark.parametrize("num", [0.5, 1, 24])
def test_the_wait_is_read_in_hours(num):
    qwen = limited_qwen(uploads=Uploads(answer=refusal(num)))
    with serve(qwen) as http:
        assert_upload_limited(post(http, ask(IMAGE)), num)


def test_the_same_body_under_an_http_status_is_recognised():
    answer = {"success": False, "status": 429, "raw": json.dumps(refusal())}  # what a Transport makes of a non-200
    qwen = limited_qwen(uploads=Uploads(answer=answer))
    with serve(qwen) as http:
        assert_upload_limited(post(http, ask(IMAGE)))


def test_the_same_body_without_its_success_flag_is_recognised():
    """The log of 2026-12-23 shows only the ``data`` object."""
    qwen = limited_qwen(uploads=Uploads(answer={"data": refusal()["data"]}))
    with serve(qwen) as http:
        assert_upload_limited(post(http, ask(IMAGE)))


@pytest.mark.parametrize("answer", [
    {"success": False, "data": {"code": "Bad_Request", "details": "file type not allowed"}},
    {"success": False, "status": 500, "raw": "RateLimited"}, {"success": False, "status": 429, "raw": "[1]"},
    {"success": True, "data": None}, {"success": False, "data": "RateLimited"}], ids=range(5))
def test_any_other_refusal_stays_a_502_and_is_not_remembered(answer):
    qwen = limited_qwen(uploads=Uploads(answer=answer))
    with serve(qwen) as http:
        response = post(http, [GO, *tool_turns(1)])
    assert response.status_code == 502 and response.json()["error"]["message"].startswith("upload refused by Qwen: ")
    assert USAGE.upload is None and "upload_limit" not in last_row()


SLOW_DOWN = {
    "wording": {"code": "RateLimited", "details": "Too many requests, please slow down."},
    "seconds": {"code": "RateLimited", "details": "Too many requests.", "template": "Please wait {{num}} seconds.", "num": 5},
    "nothing": {"code": "RateLimited"}, "odd": {"code": "RateLimited", "details": ["x"], "template": 3, "num": "5"},
}


@pytest.mark.parametrize("case", list(SLOW_DOWN))
def test_a_rate_limit_that_is_not_the_daily_one_is_short_and_not_remembered(case, caplog):
    set_settings(Settings(fallback_models="qwen3.8-max"))
    messages = [GO, *tool_turns(2)]
    qwen = limited_qwen(qwen_sse("ok"), uploads=Uploads(answer={"success": False, "data": SLOW_DOWN[case]}))
    with caplog.at_level(logging.WARNING), serve(qwen) as http:
        assert answer_of(post(http, messages), stream=False) == "ok"
        row = last_row()
        image = post(http, ask(IMAGE))
        old = post(http, [*ask(IMAGE), SAID, GO])
        assert http.get("/health").json()["usage"]["uploads"]["exhausted"] is False
    assert prompt_of(qwen) == plain(messages) and len(qwen.called("stream")) == 1
    assert row["upload_limit"] == {"daily": False, "recovers_at": None, "inlined": 2, "uploads": 0}
    for refused in (image, old):  # a resend in a moment can still attach it
        assert refused.status_code == 429 and refused.json()["error"]["code"] == "rate_limit_exceeded"
        assert "Retry-After" not in refused.headers and "file upload" in refused.json()["error"]["message"]
    assert len(asked(qwen, STS)) == 3 and USAGE.upload is None  # each turn asks
    assert last_row()["switches"] == [] and any("rate limiting file uploads" in w for w in warnings(caplog))


@pytest.mark.parametrize("data", [
    {"code": "RateLimited", "num": 5}, {"code": "RateLimited", "details": "You've reached today's limit."},
    {"code": "RateLimited", "template": "You have reached the daily usage limit."}], ids=["hours", "details", "template"])
def test_hours_or_the_daily_wording_each_make_it_the_daily_limit(data):
    qwen = limited_qwen(uploads=Uploads(answer={"success": False, "data": data}))
    with serve(qwen) as http:
        assert_upload_limited(post(http, ask(IMAGE)), data.get("num"))


# -- 6. remembered and probed --------------------------------------------------------------------------


@BOTH
def test_quick_resends_cost_qwen_nothing_whatever_the_model(stream):
    """The client resends within 1 to 3 s of an error: only the first image asks Qwen, and no resend opens a chat."""
    qwen = limited_qwen()
    with serve(qwen) as http:
        waits = []
        for model in ("qwen4-max", "qwen4-max", "qwen3.8-max@", "qwen3.8-max", "qwen3.7-max"):
            response = post(http, ask(IMAGE), stream=stream, model=model.rstrip("@"))
            assert_upload_limited(response)
            waits.append(int(response.headers["Retry-After"]))
    assert len(asked(qwen, STS)) == 1 and qwen.called("create_chat") == [] and qwen.called("send_raw") == []
    assert waits == sorted(waits, reverse=True)  # never later for asking again


def test_a_tool_result_turn_needs_no_resend_and_later_turns_ask_for_no_upload():
    qwen = limited_qwen(*(qwen_sse("ok", rid=f"r{n}") for n in range(3)))
    with serve(qwen) as http:
        for n, model in enumerate(("qwen4-max", "qwen3.8-max", "qwen3.7-max")):
            assert answer_of(post(http, [{"role": "user", "content": f"go {n}"}, *tool_turns(2)], model=model),
                             stream=False) == "ok"
    assert len(asked(qwen, STS)) == 1 and len(qwen.called("stream")) == 3


def test_one_upload_probes_every_15_minutes_and_a_good_one_ends_the_limit(monkeypatch, caplog):
    uploads = Uploads()
    qwen = limited_qwen(*(qwen_sse("ok", rid=f"r{n}") for n in range(6)), uploads=uploads)
    start = time.time()

    def turn(minutes: float) -> tuple[int, int]:
        monkeypatch.setattr(USAGE, "_wall", lambda: start + minutes * 60)
        assert answer_of(post(http, [{"role": "user", "content": f"at {minutes}"}, *tool_turns(2)]), stream=False) == "ok"
        return len(asked(qwen, STS)), len(puts(qwen))

    with caplog.at_level(logging.INFO), serve(qwen) as http:
        assert turn(0) == (1, 0)
        assert turn(14) == (1, 0)
        assert turn(16) == (2, 0)       # a probe, refused; the rest of the turn does not ask
        assert turn(17) == (2, 0)
        assert len(warnings(caplog)) == 1  # one episode, one warning
        uploads.left = None                # back well before the 5 hours
        assert turn(32) == (4, 2)
        assert http.get("/health").json()["usage"]["uploads"] == {
            "exhausted": False, "recovers_at": None, "seen_at": None, "message": None}
        assert turn(33) == (6, 4)
    assert "upload_limit" not in last_row() and len(warnings(caplog)) == 1


def test_at_the_reset_time_uploads_are_tried_again_and_whole_hours_do_not_make_a_new_episode(monkeypatch, caplog):
    uploads = Uploads()
    qwen = limited_qwen(*(qwen_sse("ok", rid=f"r{n}") for n in range(4)), uploads=uploads)
    start = time.time()

    def turn(hours: float) -> int:
        monkeypatch.setattr(USAGE, "_wall", lambda: start + hours * 3600)
        monkeypatch.setattr(upload.time, "time", lambda: start + hours * 3600)
        assert answer_of(post(http, [{"role": "user", "content": f"at {hours}"}, *tool_turns(1)]), stream=False) == "ok"
        return len(asked(qwen, STS))

    with caplog.at_level(logging.INFO), serve(qwen) as http:
        assert turn(0) == 1
        USAGE.upload["next_probe"] = start + 99 * 3600
        uploads.answer = refusal(1)
        assert turn(5.01) == 2 and len(warnings(caplog)) == 1    # "5" was 5.6 hours
        assert abs(USAGE.upload["recovers_at"] - start - 6.01 * 3600) < 5
        assert turn(5.2) == 2
        uploads.answer = refusal(9)
        assert turn(30) == 3 and len(warnings(caplog)) == 2      # another day, another limit


def test_an_upload_that_began_before_the_refusal_does_not_end_the_limit():
    usage = UsageState()
    before = usage.upload
    usage.note_upload_limit(UploadQuotaExhausted("x", recovers_at=time.time() + 3600))
    usage.note_upload_ok(before)
    assert usage.upload_limit() is not None
    usage.note_upload_ok(usage.upload)
    assert usage.upload_limit() is None


# -- 7. accounts ---------------------------------------------------------------------------------------


async def test_one_accounts_limit_leaves_the_others_uploads_alone():
    set_settings(Settings(chat_title="", update_check=False))
    default = QwenClient(file_qwen(qwen_sse("ok"), qwen_sse("ok", rid="r2")))
    app = create_app(backend_factory=lambda: default)
    configs = browser_account(ID_A, "work", 9301), browser_account(ID_B, "home", 9302)
    configure(*configs)
    mine, theirs = limited_qwen(qwen_sse("ok")), file_qwen(qwen_sse("ok"))
    for qwen, config in zip((mine, theirs), configs):
        account = RUNTIMES.web(config)
        account._client = QwenClient(qwen, account=account)
    async with local(app) as http:
        async def turn(name):
            return await http.post(CHAT, headers={"X-Qwen-Account": name}, json={
                "messages": [GO, *tool_turns(1)], "tools": LOOKUP})

        for name in ("work", "home", "default"):
            assert (await turn(name)).status_code == 200, name
        accounts = {a["id"]: a["usage"]["uploads"] for a in (await http.get("/health")).json()["accounts"]["browser"]}
    assert [len(puts(q)) for q in (mine, theirs, default.transport)] == [0, 1, 1]
    assert accounts[ID_A]["exhausted"] is True and accounts[ID_B]["exhausted"] is False and USAGE.upload is None


def test_the_limit_of_a_key_the_caller_brought_is_not_the_accounts():
    """Another Qwen login on the default account's route: its refusal is not remembered, nor is ours held against it."""
    qwen = limited_qwen(*(qwen_sse("ok", rid=f"r{n}") for n in range(3)))
    qwen.json_routes[STS] = lambda payload, token: refusal() if token else sts(payload, token)
    key = {"Authorization": f"Bearer {jwt()}"}
    messages = [GO, *tool_turns(2)]
    with serve(qwen) as http:
        body = {"messages": messages, "tools": LOOKUP}
        assert http.post(CHAT, json=body, headers=key).status_code == 200
        assert USAGE.upload is None and last_row()["upload_limit"]["inlined"] == 2 and len(asked(qwen, STS)) == 1
        assert http.post(CHAT, json=body).status_code == 200 and len(puts(qwen)) == 2
        USAGE.note_upload_limit(UploadQuotaExhausted("x", recovers_at=time.time() + 3600))
        qwen.json_routes[STS] = sts
        assert http.post(CHAT, json=body, headers=key).status_code == 200 and len(puts(qwen)) == 4
        assert USAGE.upload is not None


def test_the_configured_api_keys_limit_is_the_default_accounts(monkeypatch):
    key = jwt()
    set_settings(Settings(api_key=key))
    monkeypatch.setattr(apikey, "KEYS", apikey.KeyStore())
    qwen = limited_qwen()
    with serve(qwen) as http:
        for _ in range(2):
            assert_upload_limited(post(http, ask(IMAGE)))
    assert len(asked(qwen, STS)) == 1 and USAGE.upload is not None


# -- 8. chats --------------------------------------------------------------------------------------------


@BOTH
def test_a_follow_up_in_its_chat_carries_the_new_result_as_text(stream):
    qwen = limited_qwen(qwen_sse("first", rid="r1"), qwen_sse("second", rid="r2"), qwen_sse("third", rid="r3"))
    with serve(qwen) as http:
        assert answer_of(post(http, [GO], stream=stream), stream=stream) == "first"
        history = [GO, {"role": "assistant", "content": "first"}, {"role": "user", "content": "look"}]
        assert answer_of(post(http, history, stream=stream), stream=stream) == "second"
        result = {"role": "tool", "tool_call_id": "c9", "content": "RESULT-9 " + "line " * 8000}
        history += [{"role": "assistant", "content": "second"}, result]
        assert answer_of(post(http, history, stream=stream), stream=stream) == "third"
    sends = [s["payload"] for s in qwen.called("stream")]
    assert [s["chat_id"] for s in sends] == ["chat-0001"] * 3 and sends[2]["parent_id"] == "r2"
    assert result["content"] in prompt_of(qwen, 2) and sent_files(qwen, 2) == [] and "first" not in prompt_of(qwen, 2)


def test_what_the_chat_holds_already_counts_for_a_follow_up():
    """The chat cache counts the dense message once, so the chat is reused; its tokens count twice."""
    qwen = limited_qwen(qwen_sse("first", rid="r1"), qwen_sse("second", rid="r2"))
    history = [{"role": "user", "content": "\u6f22" * 80_000}]
    with serve(qwen) as http:
        assert answer_of(post(http, history, model=SMALL), stream=False) == "first"
        result = {"role": "tool", "tool_call_id": "c9", "content": "RESULT-9 " + "line " * 20_000}
        assert answer_of(post(http, [*history, {"role": "assistant", "content": "first"}, result], model=SMALL),
                         stream=False) == "second"
    assert [s["payload"]["chat_id"] for s in qwen.called("stream")] == ["chat-0001"] * 2
    [left] = cuts(prompt_of(qwen, 1))
    assert 30_000 < left < 37_000


def test_a_rejected_follow_up_moves_with_the_history_as_text():
    qwen = limited_qwen(qwen_sse("first", rid="r1"), qwen_sse("second", rid="r2"), uploads=Uploads(1))
    first = [GO, *tool_turns(1)]
    with serve(qwen) as http:
        assert answer_of(post(http, first), stream=False) == "first"
        assert len(sent_files(qwen)) == 1
        qwen.replies.insert(0, client_mod.UpstreamRejected("HTTP 400: Bad_Request", status=400))
        later = [*first, {"role": "assistant", "content": "first"}, {"role": "user", "content": "and now?"}]
        assert answer_of(post(http, later), stream=False) == "second"
    assert qwen.called("stream")[2]["payload"]["chat_id"] == "chat-0002"
    assert prompt_of(qwen, 2) == plain(later) and sent_files(qwen, 2) == []


# -- 9. a normal upload --------------------------------------------------------------------------------


def test_with_uploads_allowed_the_turn_is_as_before_and_no_field_is_added():
    messages = [GO, *tool_turns(3), {"role": "user", "content": [ASK, text_part(), IMAGE]}]
    qwen = file_qwen(qwen_sse("ok"))
    with serve(qwen) as http:
        assert answer_of(post(http, messages), stream=False) == "ok"
    assert prompt_of(qwen) == plain(offloaded(messages[:-1]) + [{"role": "user", "content": [ASK]}])
    names = [f"tool-result-c{n}.txt" for n in range(3)] + ["notes.md", "image-1.png"]
    assert [f["name"] for f in sent_files(qwen)] == names and [p["filename"] for p in asked(qwen, STS)] == names
    assert "upload_limit" not in last_row() and last_row()["timing"]["uploads"] == 5
    assert "upload limit" not in eventlog.timing_line(eventlog.REQUESTS.recent()[0])
