"""Duplicate tool results on the Qwen Code route (code/backend.py dedupe_tool_results, CodeRoute._dedupe,
QWEN_CODE_DEDUPE) and their counters (code.snapshot() history_chars/duplicate_chars/deduped_chars, the request
record's ``history``).

A ``tool`` message of at least DEDUPE_MIN characters whose text an earlier tool result had, byte for byte, is a
duplicate. Off (the default) sends every request as before and only counts; on sends the later copies as a pointer
to the first. The outgoing JSON is read from tests/code_fakes.py's FakeQwenCode, through the real create_app."""

from __future__ import annotations

import copy
import gc
import json
import logging
import time

import pytest

from code_fakes import answer_events, json_of, sse_bytes, stream_of
from test_code_wiring import USER, code, fake, last_row, post, web_backend  # noqa: F401
from qwen_proxy.code import backend, router
from qwen_proxy.code.backend import DEDUPE_MIN, dedupe_tool_results
from qwen_proxy.server import eventlog
from qwen_proxy.settings import get_settings

MARK = {"type": "ephemeral"}
SYSTEM = {"role": "system", "content": "You are an agent."}
TOOLS = [{"type": "function", "function": {"name": "decompile", "parameters": {"type": "object"}}}]
DECOMPILED = "int main(void) {\n" + "    puts(\"step\");\n" * 140 + "}\n"  # 2,536 characters
LISTING = "src/\n" + "".join(f"src/module_{n:03d}.py\n" for n in range(150))
assert len(DECOMPILED) >= DEDUPE_MIN and len(LISTING) >= DEDUPE_MIN


def pointer(call_id: str, name: str, size: int) -> str:
    return f"[Same output as the earlier result of tool call {call_id} ({name}), {size} characters, unchanged.]"


def ask(call_id: str, name: str = "decompile") -> dict:
    return {"role": "assistant", "content": None, "tool_calls": [
        {"id": call_id, "type": "function", "function": {"name": name, "arguments": "{\"at\": \"0x401000\"}"}}]}


def result(call_id: str, content) -> dict:
    return {"role": "tool", "tool_call_id": call_id, "content": content}


@pytest.fixture(autouse=True)
def route_on(monkeypatch):
    monkeypatch.setattr(backend, "CACHE", True)
    get_settings().code_mode = "prefer"


@pytest.fixture
def dedupe(monkeypatch):
    monkeypatch.setattr(get_settings(), "code_dedupe", True)


def raw_sent(fake) -> bytes:
    return [r["body"] for r in fake.requests if r["path"].endswith("/chat/completions")][-1]


async def send(fake, messages: list[dict], *, stream: bool = True, model: str = "qwen4-max") -> dict:
    fake.chat = [stream_of(sse_bytes(answer_events()))]
    reply = await post(web_backend(), {"model": model, "messages": messages, "stream": stream, "tools": TOOLS})
    assert reply.status_code == 200 and reply.headers["X-Qwen-Backend"] == "code", reply.text
    return fake.chat_bodies[-1]


def unmarked(messages: list[dict]) -> list[dict]:
    """``messages`` with the route's cache markers taken off again (a marked string became one text block)."""
    out = []
    for message in messages:
        content = message.get("content")
        if isinstance(content, list) and content and content[-1].get("cache_control") == MARK:
            parts = [*content[:-1], {k: v for k, v in content[-1].items() if k != "cache_control"}]
            content = parts[0]["text"] if len(parts) == 1 and parts[0].keys() == {"type", "text"} else parts
            message = {**message, "content": content}
        out.append(message)
    return out


# A session that runs the same decompile three times and lists the files twice.
SESSION = [SYSTEM, *USER,
           ask("call_1"), result("call_1", DECOMPILED),
           ask("call_2", "list_files"), result("call_2", LISTING),
           ask("call_3"), result("call_3", DECOMPILED),
           ask("call_4", "list_files"), result("call_4", LISTING),
           ask("call_5"), result("call_5", DECOMPILED),
           {"role": "user", "content": "go on"}]


# -- off: sent as before, counted ---------------------------------------------------------


@pytest.mark.parametrize("stream", [True, False])
async def test_off_sends_the_same_bytes_as_without_the_feature_and_still_counts(fake, code, monkeypatch, stream):
    assert get_settings().code_dedupe is False
    await send(fake, copy.deepcopy(SESSION), stream=stream)
    counted, snapshot, row = raw_sent(fake), code.snapshot(), last_row()
    with monkeypatch.context() as patch:  # the route as it was before QWEN_CODE_DEDUPE existed
        patch.setattr(router, "dedupe_tool_results", lambda messages, apply: (None, dict.fromkeys(
            ("chars", "duplicate", "deduped"), 0)))
        await send(fake, copy.deepcopy(SESSION), stream=stream)
    assert counted == raw_sent(fake) and json.loads(counted)["messages"][9]["content"] == LISTING
    duplicate = 2 * len(DECOMPILED) + len(LISTING)
    history = sum(len(m["content"]) for m in SESSION if isinstance(m.get("content"), str)) + 5 * len("{\"at\": \"0x401000\"}")
    assert (snapshot["history_chars"], snapshot["duplicate_chars"], snapshot["deduped_chars"]) == (history, duplicate, 0)
    assert row["history"] == {"chars": history, "duplicate": duplicate, "deduped": 0}


# -- on: later copies become pointers ---------------------------------------------------------


async def test_on_replaces_the_later_copies_and_keeps_the_first(fake, code, dedupe):
    sent = unmarked((await send(fake, copy.deepcopy(SESSION)))["messages"])
    expected = copy.deepcopy(SESSION)
    expected[7]["content"] = pointer("call_1", "decompile", len(DECOMPILED))
    expected[9]["content"] = pointer("call_2", "list_files", len(LISTING))
    expected[11]["content"] = pointer("call_1", "decompile", len(DECOMPILED))  # the third points at the first too
    assert sent == expected
    assert sent[3]["content"] == DECOMPILED and sent[5]["content"] == LISTING
    duplicate = 2 * len(DECOMPILED) + len(LISTING)
    removed = duplicate - 2 * len(pointer("call_1", "decompile", len(DECOMPILED))) \
        - len(pointer("call_2", "list_files", len(LISTING)))
    snapshot = code.snapshot()
    assert (snapshot["duplicate_chars"], snapshot["deduped_chars"]) == (duplicate, removed)
    assert last_row()["history"] == {"chars": snapshot["history_chars"], "duplicate": duplicate, "deduped": removed}


async def test_the_size_limit_is_inclusive_and_shorter_results_stay(fake, code, dedupe):
    at, under = "a" * DEDUPE_MIN, "b" * (DEDUPE_MIN - 1)
    messages = [SYSTEM, *USER, ask("c1"), result("c1", at), ask("c2"), result("c2", under),
                ask("c3"), result("c3", at), ask("c4"), result("c4", under), {"role": "user", "content": "next"}]
    sent = unmarked((await send(fake, copy.deepcopy(messages)))["messages"])
    assert sent[7]["content"] == pointer("c1", "decompile", DEDUPE_MIN) and sent[9]["content"] == under
    assert code.snapshot()["duplicate_chars"] == DEDUPE_MIN


async def test_only_text_tool_results_are_touched(fake, code, dedupe):
    image = [{"type": "text", "text": DECOMPILED}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA"}}]
    parts = [{"type": "text", "text": DECOMPILED[:1000]}, {"type": "text", "text": DECOMPILED[1000:]}]
    own = {**result("c6", DECOMPILED), "cache_control": MARK}  # a client's own marker: left as it came
    messages = [SYSTEM, {"role": "user", "content": DECOMPILED},
                ask("c1"), result("c1", DECOMPILED),
                {"role": "user", "content": DECOMPILED},                   # a user message: never touched
                {"role": "assistant", "content": DECOMPILED},              # nor an assistant one
                ask("c2"), result("c2", image),                            # a non-text part
                ask("c3"), result("c3", parts),
                ask("c4"), result("c4", copy.deepcopy(parts)),             # text parts repeat text parts
                ask("c5"), result("c5", DECOMPILED),
                ask("c6"), own,
                {"role": "user", "content": "next"}]
    # a code/ id: an automatic turn with an image stays on the web route
    sent = unmarked((await send(fake, copy.deepcopy(messages), model="code/qwen4-max"))["messages"])
    expected = copy.deepcopy(messages)
    expected[11]["content"] = pointer("c3", "decompile", len(DECOMPILED))
    expected[13]["content"] = pointer("c1", "decompile", len(DECOMPILED))
    assert sent == expected
    assert fake.chat_bodies[-1]["tools"] == TOOLS


async def test_the_pointer_takes_the_name_from_the_call_and_a_first_copy_without_one_stays_unnamed(fake, code,
                                                                                                    dedupe):
    messages = [SYSTEM, *USER, {"role": "assistant", "content": None, "tool_calls": [
        {"id": "a", "type": "function", "function": {"name": "read_file", "arguments": "{}"}},
        {"id": "b", "type": "function", "function": {"name": "grep", "arguments": "{}"}}]},
        result("a", LISTING), result("b", LISTING),
        {"role": "tool", "content": DECOMPILED},                            # no id: its copies cannot point at it
        {"role": "tool", "tool_call_id": "z", "name": "shell", "content": DECOMPILED},
        {"role": "tool", "content": DECOMPILED}]
    sent = unmarked((await send(fake, copy.deepcopy(messages)))["messages"])
    assert [m["content"] for m in sent[3:]] == [LISTING, pointer("a", "read_file", len(LISTING)), DECOMPILED,
                                               DECOMPILED, DECOMPILED]
    assert code.snapshot()["duplicate_chars"] == len(LISTING) + 2 * len(DECOMPILED)


# -- the prompt cache --------------------------------------------------------------------


async def test_each_turn_extends_the_last_turns_messages_exactly(fake, code, dedupe, monkeypatch):
    """The gateway caches by prefix: what went out on one turn must go out the same on every later one."""
    outputs = [DECOMPILED, LISTING, "short", DECOMPILED, "short", LISTING, DECOMPILED, LISTING + "!", LISTING]
    turns = []
    for cache in ("off", "on"):
        monkeypatch.setattr(get_settings(), "code_cache", cache)
        history, sent_turns = [SYSTEM, *USER], []
        for n, output in enumerate(outputs, 1):
            history += [ask(f"call_{n}", "decompile" if output is DECOMPILED else "list_files"),
                        result(f"call_{n}", output)]
            sent_turns.append((await send(fake, copy.deepcopy(history)))["messages"])
        turns.append(sent_turns)
    plain, marked = turns
    for before, after in zip(plain, plain[1:]):
        assert after[:len(before)] == before
    for before, after in zip(marked, marked[1:]):  # only the marker on the newest message moves, as in Qwen Code
        assert after[:len(before) - 1] == before[:-1]
    assert unmarked(marked[-1]) == plain[-1]
    final = [m["content"] for m in plain[-1] if m["role"] == "tool"]
    assert final == [DECOMPILED, LISTING, "short", pointer("call_1", "decompile", len(DECOMPILED)), "short",
                     pointer("call_2", "list_files", len(LISTING)), pointer("call_1", "decompile", len(DECOMPILED)),
                     LISTING + "!", pointer("call_2", "list_files", len(LISTING))]


async def test_the_cache_marker_lands_on_a_pointer_that_is_the_last_message(fake, code, dedupe):
    messages = [SYSTEM, *USER, ask("c1"), result("c1", DECOMPILED), ask("c2"), result("c2", DECOMPILED)]
    sent = (await send(fake, copy.deepcopy(messages)))["messages"]
    assert sent[0]["content"] == [{"type": "text", "text": "You are an agent.", "cache_control": MARK}]
    assert sent[3]["content"] == DECOMPILED
    assert sent[5]["content"] == [{"type": "text", "text": pointer("c1", "decompile", len(DECOMPILED)),
                                   "cache_control": MARK}]


# -- the caller's body, the retry, size ---------------------------------------------------------


async def test_the_callers_body_and_list_are_left_unchanged(fake, code, dedupe):
    body = {"model": "qwen4-max", "messages": copy.deepcopy(SESSION), "tools": TOOLS}
    before = copy.deepcopy(body)
    reply = await code.serve(body)
    assert reply.status_code == 200 and body == before
    assert fake.chat_bodies[-1]["messages"][7]["content"] == pointer("call_1", "decompile", len(DECOMPILED))
    shorter, _ = dedupe_tool_results(body["messages"], apply=True)
    assert shorter is not body["messages"] and body == before


async def test_the_retry_after_an_empty_reply_sends_the_same_shortened_body_and_counts_once(fake, code, dedupe):
    head = {"id": "e1", "object": "chat.completion.chunk", "created": 1_800_000_000, "model": "qwen4-max"}
    empty = [{**head, "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}]},
             {**head, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}]
    fake.chat = [stream_of(sse_bytes(empty)), stream_of(sse_bytes(answer_events("Fine")))]
    reply = await post(web_backend(), {"model": "qwen4-max", "messages": copy.deepcopy(SESSION), "stream": True,
                                       "tools": TOOLS})
    assert reply.status_code == 200 and b"Fine" in reply.content
    first, second = fake.chat_bodies
    assert first == second and first["messages"][11]["content"] == pointer("call_1", "decompile", len(DECOMPILED))
    assert code.snapshot()["duplicate_chars"] == 2 * len(DECOMPILED) + len(LISTING)


def test_a_history_of_one_and_a_half_megabytes_takes_well_under_a_second():
    distinct = [f"{n:04d} " + DECOMPILED for n in range(300)]
    messages: list[dict] = [SYSTEM]
    for n in range(600):
        messages += [ask(f"call_{n}"), result(f"call_{n}", distinct[n % 300])]
    assert sum(len(m.get("content") or "") for m in messages) > 1_500_000
    gc.collect()  # Don't charge the scan for collecting cycles left by earlier tests.
    started = time.perf_counter()
    shorter, counts = dedupe_tool_results(messages, apply=True)
    took = time.perf_counter() - started
    assert counts["duplicate"] == sum(map(len, distinct)) and len(shorter) == len(messages)
    assert took < 0.25, f"{took:.3f} s"


# -- a pointer only where it names its target unambiguously -------------------------------------


def calls(*pairs: tuple, role: str = "assistant") -> dict:
    """One message with a tool call per (id, name) pair."""
    return {"role": role, "content": None, "tool_calls": [
        {"id": call_id, "type": "function", "function": {"name": name, "arguments": "{}"}} for call_id, name in pairs]}


A, B = DECOMPILED, LISTING
SAFE_120 = "a.b:c-d_9" + "x" * 111
AMBIGUITY = {
    # the proxy's own CodeAnswer ids (call_{index}_{n}) and many clients' come back on every turn
    "an id on every turn": ([ask("call_0"), result("call_0", A), ask("call_0"), result("call_0", B),
                             ask("call_0"), result("call_0", A)], [A, B, A]),
    "the proxy's call_0_0 twice": ([ask("call_0_0"), result("call_0_0", A), ask("call_0_0"), result("call_0_0", A)],
                                   [A, A]),
    "an id reused by another tool": ([ask("x", "read"), result("x", A), ask("x", "grep"), result("x", B),
                                      ask("y"), result("y", B), ask("z"), result("z", A)], [A, B, B, A]),
    "one call, two results with its id": ([ask("u"), result("u", A), result("u", B), ask("v"), result("v", A)],
                                          [A, B, A]),
    "no call for the first copy": ([result("ghost", A), ask("b"), result("b", A)], [A, A]),
    "the first copy has no id": ([{"role": "tool", "content": A}, ask("b"), result("b", A), ask("c"),
                                  result("c", A)], [A, A, A]),
    "the first copy's id is empty": ([result("", A), ask("b"), result("b", A)], [A, A]),
    "the first copy's id is not a string": ([ask("7"), result(7, A), ask("b"), result("b", A)], [A, A]),
    "two calls with one id": ([calls(("d", "read"), ("d", "grep")), result("d", A), ask("e"), result("e", A)],
                              [A, A]),
    "the call after its result": ([result("late", A), ask("late"), ask("b"), result("b", A)], [A, A]),
    "a call that is not an assistant's": ([calls(("u", "read"), role="user"), result("u", A), ask("b"),
                                           result("b", A)], [A, A]),
    "a name that is not a string": ([calls(("n", 5)), result("n", A), ask("b"), result("b", A)], [A, A]),
    "an empty name": ([calls(("n", "")), result("n", A), ask("b"), result("b", A)], [A, A]),
    # characters that could end the pointer early or forge a line: left whole rather than escaped
    "an id with a newline and )": ([ask("a) (x\n[fake"), result("a) (x\n[fake", A), ask("b"), result("b", A)],
                                   [A, A]),
    "an id with a space": ([ask("a b"), result("a b", A), ask("b"), result("b", A)], [A, A]),
    "a non-ASCII id": ([ask("ü"), result("ü", A), ask("b"), result("b", A)], [A, A]),
    "an id of 121 characters": ([ask("x" * 121), result("x" * 121, A), ask("b"), result("b", A)], [A, A]),
    "a name with a space": ([ask("a", "read file"), result("a", A), ask("b"), result("b", A)], [A, A]),
    "a name with )": ([ask("a", "f)"), result("a", A), ask("b"), result("b", A)], [A, A]),
    # named unambiguously
    # a client's resent result: the repeat carries the id too, but only one result BEFORE it does (history unchanged
    # in shape: the same roles and ids, only the repeat's text)
    "one call, the same result twice": ([ask("u"), result("u", A), result("u", A)],
                                        [A, pointer("u", "decompile", len(A))]),
    "parallel calls, one output": ([calls(("p1", "read"), ("p2", "read")), result("p1", A), result("p2", A)],
                                   [A, pointer("p1", "read", len(A))]),
    "120 allowed characters": ([ask(SAFE_120, "mcp__ida.decompile:v-2"), result(SAFE_120, A), ask("b"),
                                result("b", A)], [A, pointer(SAFE_120, "mcp__ida.decompile:v-2", len(A))]),
}


@pytest.mark.parametrize("label", list(AMBIGUITY))
def test_a_copy_is_replaced_only_when_the_pointer_names_its_target_unambiguously(label):
    messages, contents = AMBIGUITY[label]
    out, counts = dedupe_tool_results([SYSTEM, *USER, *messages], apply=True)
    assert [m["content"] for m in out or messages if m.get("role") == "tool"] == contents
    copies = [m["content"] for m in messages if m.get("role") == "tool"]
    assert counts["duplicate"] == sum(len(c) for n, c in enumerate(copies) if c in copies[:n])
    pointers = [c for c in contents if c not in (A, B)]
    assert counts["deduped"] == sum(len(A) - len(p) for p in pointers)


def test_a_pointer_already_sent_stays_when_its_id_comes_back_and_the_next_copy_stays_whole():
    turn_1 = [SYSTEM, *USER, ask("u", "read"), result("u", A), ask("v"), result("v", A)]
    sent_1, _ = dedupe_tool_results(turn_1, apply=True)
    assert sent_1[-1]["content"] == pointer("u", "read", len(A))
    turn_2 = turn_1 + [ask("u", "grep"), result("u", B), ask("w"), result("w", A)]  # the client reuses "u"
    sent_2, counts = dedupe_tool_results(turn_2, apply=True)
    assert sent_2[:len(sent_1)] == sent_1  # what went up on turn 1 goes up the same: the prompt cache's prefix
    assert sent_2[-1]["content"] == A  # "u" now names two results: no pointer to it any more
    assert counts["duplicate"] == 2 * len(A) and counts["deduped"] == len(A) - len(pointer("u", "read", len(A)))


def test_random_histories_extend_each_other_and_every_pointer_resolves_to_its_text():
    """300 growing histories with ids that repeat (every turn's call_0, the proxy's call_0_0, empty and unsafe ids):
    each turn's messages start with the last turn's, and each pointer names the one earlier result with that id,
    whose text is the replaced one, and the name of the one call with that id."""
    import random

    rng = random.Random(7)
    pool = [A, B, "C" * DEDUPE_MIN, "D" * (DEDUPE_MIN - 1), "short", A + " ", [{"type": "text", "text": A}],
            [{"type": "text", "text": B[:5]}, {"type": "text", "text": B[5:]}], ""]
    shared = ["call_0", "call_0_0", "", "a b", "x)"]
    for _ in range(300):
        history, before = [SYSTEM, *USER], None
        for n in range(25):
            ids = [f"c{n}_{k}" if rng.random() < .7 else rng.choice(shared) for k in range(rng.choice([1, 1, 2, 3]))]
            history = history + [calls(*((i, rng.choice(["read", "grep"])) for i in ids))] + [
                result(i, copy.deepcopy(rng.choice(pool))) for i in ids]
            out = dedupe_tool_results(history, apply=True)[0] or history
            assert dedupe_tool_results(history, apply=False)[0] is None
            assert before is None or out[:len(before)] == before
            before = out
        for index, message in enumerate(out):
            if message is history[index]:
                continue
            original = history[index]["content"]
            target = [m for m in history[:index] if m.get("tool_call_id") == pointed(message)[0]]
            named = [c for m in history[:index] for c in m.get("tool_calls") or [] if c["id"] == pointed(message)[0]]
            assert len(target) == 1 and target[0]["content"] == original, message
            assert len(named) == 1 and named[0]["function"]["name"] == pointed(message)[1]


def pointed(message: dict) -> tuple[str, str]:
    content = message["content"]
    assert content.startswith("[Same output as the earlier result of tool call ")
    call_id, rest = content[len("[Same output as the earlier result of tool call "):].split(" (", 1)
    return call_id, rest.split("), ", 1)[0]


# -- malformed bodies: the scan never fails a request -------------------------------------------


MALFORMED = {
    "tool_calls an int": [{"role": "assistant", "content": "x", "tool_calls": 5}],
    "tool_calls true": [{"role": "assistant", "content": "x", "tool_calls": True}],
    "tool_calls a dict": [{"role": "assistant", "content": "x", "tool_calls": {"id": "a"}}],
    "calls that are not dicts": [{"role": "assistant", "content": "x", "tool_calls": ["zz", None, 3, ["a"]]}],
    "function not a dict": [{"role": "assistant", "content": None, "tool_calls": [{"id": "a", "function": "f"}]}],
    "ids, names, arguments not strings": [{"role": "assistant", "content": None, "tool_calls": [
        {"id": ["a"], "function": {"name": {"n": 1}, "arguments": 9}}, {"id": 5, "function": None}]}],
    "messages that are not dicts": ["stray", None, 3, ["x"]],
    "content of every type": [ask("a"), result("a", 5), result("a", {"k": 1}), result("a", None),
                              result("a", [{"type": "text", "text": 5}, "s", None]), result("a", True)],
    "ids and names not strings": [ask("a"), result(["a"], A), result({"x": 1}, A),
                                  {"role": "tool", "tool_call_id": None, "name": ["n"], "content": A}],
    "a role that is not a string": [{"role": ["tool"], "content": A}, {"role": None, "content": A}],
}


@pytest.mark.parametrize("label", list(MALFORMED))
async def test_every_malformed_shape_is_scanned_and_sent_as_it_came(fake, code, monkeypatch, label):
    messages = [SYSTEM, *USER, *MALFORMED[label], {"role": "user", "content": "y"}]
    for apply in (False, True):
        _, counts = dedupe_tool_results(copy.deepcopy(messages), apply=apply)
        assert counts["chars"] >= len("x") and counts["deduped"] == 0
    body = {"model": "code/qwen4-max", "messages": messages, "stream": True, "tools": TOOLS}

    async def turn() -> tuple[int, bytes | None]:
        fake.chat, sent = [stream_of(sse_bytes(answer_events()))], len(fake.chat_bodies)
        reply = await post(web_backend(), copy.deepcopy(body))
        return reply.status_code, raw_sent(fake) if len(fake.chat_bodies) > sent else None

    now = await turn()
    with monkeypatch.context() as patch:  # the route as it was before QWEN_CODE_DEDUPE existed
        patch.setattr(router, "dedupe_tool_results", lambda messages, apply: (None, dict.fromkeys(
            ("chars", "duplicate", "deduped"), 0)))
        before = await turn()
    assert now == before
    # a list with messages that are not objects is refused before any route (400), as it always was
    assert now[0] == (400 if label == "messages that are not dicts" else 200)


@pytest.mark.parametrize("stream", [True, False])
async def test_a_scan_that_raises_sends_the_turn_as_it_came_uncounted_with_one_warning(fake, code, dedupe,
                                                                                       monkeypatch, caplog, stream):
    def stub(messages, apply):
        return None, dict.fromkeys(("chars", "duplicate", "deduped"), 0)

    def broken(messages, apply):
        raise RuntimeError("a bug in the counter")

    with monkeypatch.context() as patch:
        patch.setattr(router, "dedupe_tool_results", stub)
        await send(fake, copy.deepcopy(SESSION), stream=stream)
    untouched = raw_sent(fake)
    code.clear()
    monkeypatch.setattr(router, "dedupe_tool_results", broken)
    for _ in range(2):
        await send(fake, copy.deepcopy(SESSION), stream=stream)  # 200 from the Qwen Code route, asserted there
        assert raw_sent(fake) == untouched and last_row()["history"] is None
    snapshot = code.snapshot()
    assert (snapshot["history_chars"], snapshot["duplicate_chars"], snapshot["deduped_chars"]) == (0, 0, 0)
    warned = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING and "scan failed" in r.getMessage()]
    assert len(warned) == 1 and "RuntimeError" in warned[0] and "a bug" not in warned[0]


# -- only turns Qwen Code served are counted ------------------------------------------------------


EMPTY_HEAD = {"id": "e1", "object": "chat.completion.chunk", "created": 1_800_000_000, "model": "qwen4-max"}
EMPTY = [{**EMPTY_HEAD, "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}]},
         {**EMPTY_HEAD, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}]


@pytest.mark.parametrize("stream", [True, False])
@pytest.mark.parametrize("gateway", ["500 before any byte", "empty twice", "empty, then a 500"])
async def test_a_turn_that_goes_to_the_web_route_is_not_counted(fake, code, dedupe, stream, gateway):
    fake.chat = {"500 before any byte": [json_of({"error": {"message": "boom"}}, 500)],
                 "empty twice": [stream_of(sse_bytes(EMPTY)), stream_of(sse_bytes(EMPTY))],
                 "empty, then a 500": [stream_of(sse_bytes(EMPTY)), json_of({"error": {"message": "boom"}}, 500)],
                 }[gateway]
    reply = await post(web_backend(), {"model": "qwen4-max", "messages": copy.deepcopy(SESSION), "stream": stream,
                                       "tools": TOOLS})
    assert reply.status_code == 200 and fake.chat == []
    row = last_row()
    assert row["backend"] == "web" and row["history"] is None
    snapshot = code.snapshot()
    assert (snapshot["history_chars"], snapshot["duplicate_chars"], snapshot["deduped_chars"]) == (0, 0, 0)
    await send(fake, copy.deepcopy(SESSION), stream=stream)  # the next turn, which Qwen Code answers, is counted
    assert last_row()["history"]["duplicate"] == code.snapshot()["duplicate_chars"] == 2 * len(A) + len(B)
