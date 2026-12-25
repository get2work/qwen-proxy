"""A conversation that a limit sends where its whole history does not fit goes on there with a summary (QWEN_PROXY_HANDOFF,
handoff.py): to the next account of its group, and to a smaller backup model on its own. Over create_app and the real
client, chat cache and moves, with one fake Qwen per account that remembers what each of its chats was sent and summarizes
that. Not here: whether the real Qwen takes prompts this long, and how good its summaries are."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace

import pytest

from account_fakes import ID_A, ID_B, local
from fakes import Call
from qwen_proxy import accounts, captcha, fallback, handoff, model_info, rollover
from qwen_proxy.account_runtime import RUNTIMES
from qwen_proxy.accounts import Group
from qwen_proxy.chat_cache import CACHE
from qwen_proxy.client import QwenClient
from qwen_proxy.contracts import ChatRequest
from qwen_proxy.errors import (
    AuthError, CaptchaRequired, ConversationTooLong, ModelQuotaExhausted, QwenError, RateLimited,
)
from qwen_proxy.server import app as app_module
from qwen_proxy.server import moving
from qwen_proxy.settings import SPECS_BY_KEY, load_settings
from qwen_proxy.usage import USAGE
from test_file_parts import PDF, STS, file_part, fresh, puts  # noqa: F401 (fresh: autouse)
from test_integration_chat import LOOKUP, frames, qwen_sse
from test_model_limit import captured, soon_ms
from test_moving import BOTH, ID_C, WORK, Qwen, ask, chat_limit, error, group, row, said, sends, use, web
from test_upload_limit import Uploads

ASK = "Summarize everything we have established so far into a dense, structured handoff"
CAP = 100_000  # model_info.REUSE_FLOOR: what a model with a tiny window is sent
FACT = re.compile(r"FACT-[a-z]+")
SYSTEM = {"role": "system", "content": "SYSTEM RULES: answer in one line.\nNever touch prod."}
TASK = {"role": "user", "content": "TASK: port the parser.\n\n  Keep   the spacing, and FACT-task."}
RESULT = "RESULT begins\n" + "a line of the log\n" * 1200 + "RESULT ends"
REFUSAL = (Path(__file__).parent / "fixtures" / "refusals" / "refusal_en_alternatives.md").read_text(encoding="utf-8")
WORDS = "zero one two three four five six seven eight nine ten eleven twelve".split()


def limited(model: str) -> str:
    return captured(soon_ms()).replace("Qwen4-Max", model.replace("qwen", "Qwen").replace("max", "Max").replace("plus", "Plus"))


class Smart(Qwen):
    """Answers a summary turn with every FACT its chat was sent, and any other turn with NAME-<n> or the next of ``texts``.
    ``out``: models at their limit; ``summary``: a text, an error or an async function to use instead."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.out: set[str] = set()
        self.chat_out = False
        self.summary = None
        self.texts: list[str] = []
        self.held: dict[str, str] = defaultdict(str)

    async def stream(self, path, payload, *, token=None):
        self.calls.append(Call("stream", {"path": path, "payload": payload, "token": token}))
        prompt, model, chat = payload["messages"][0]["content"], payload["model"], payload["chat_id"]
        n = len(self.sent)
        if self.chat_out:
            yield chat_limit()
            return
        if model in self.out:
            yield limited(model)
            return
        if ASK in prompt:
            summary = self.summary
            if callable(summary):
                summary = await summary(self)
            if isinstance(summary, BaseException):
                raise summary
            facts = " ".join(dict.fromkeys(FACT.findall(self.held[chat] + prompt)))
            text = summary if summary is not None else f"SUMMARY by {self.name} {model}: {facts}. " + "It was agreed. " * 40
        else:
            text = self.texts.pop(0) if self.texts else f"{self.name}-{n}"
        self.held[chat] += prompt + text
        yield qwen_sse(text, rid=f"{self.name}-r{n}")

    @property
    def asks(self) -> list[dict]:
        return [p for p in self.sent if ASK in p["messages"][0]["content"]]

    @property
    def turns(self) -> list[dict]:
        return [p for p in self.sent if ASK not in p["messages"][0]["content"]]


def text_of(payload: dict) -> str:
    return payload["messages"][0]["content"]


def small(account_id: str | None, *models: str) -> None:
    """The account has these models, each with the smallest window; None: the default account."""
    live = model_info.LIVE if account_id is None else web(account_id).live
    big = {} if account_id else {"qwen4-max": 1_000_000, "qwen3.8-max": 1_000_000}
    live.remember([{"id": m, "info": {"meta": {"max_context_length": c}}} for m, c in
                   ({m: 1 for m in models} | big if account_id is None else {m: 1 for m in models}).items()])


@pytest.fixture
async def world(monkeypatch):
    use()
    monkeypatch.setattr(app_module, "PREFLIGHT_SECONDS", 30)
    fakes = {name: Smart(name) for name in ("default", "a", "b", "c")}
    default = QwenClient(fakes["default"])
    app = app_module.create_app(backend_factory=lambda: default)
    it = SimpleNamespace(**fakes, app=app)
    group(it)
    for config in accounts.load().browser:
        account = RUNTIMES.web(config)
        account._client = QwenClient(fakes[{"one": "a", "two": "b", "three": "c"}[config.label]], account=account)
    small(ID_B, "qwen4-max")
    small(ID_C, "qwen4-max")
    async with local(app) as http:
        it.http = http
        yield it


def past(count: int = 7, size: int = 18_000) -> list[dict]:
    """TASK, then ``count`` exchanges with a fact in each question."""
    filler = "some words of the talk. "
    messages = [SYSTEM, TASK, {"role": "assistant", "content": "Understood."}]
    for word in WORDS[:count]:
        messages += [{"role": "user", "content": f"FACT-{word} {filler * (size // len(filler))}"},
                     {"role": "assistant", "content": f"noted {word}"}]
    return messages


NEWEST = {"role": "user", "content": "NEWEST QUESTION:  look   it up,\n\tthen fix it"}
CALL = json.dumps({"tool_calls": [{"name": "lookup", "arguments": {"q": "the open call"}}]})


async def with_an_open_call(world, qwen, history=None, stream=False, **more) -> list[dict]:
    """The conversation so far, in a chat of ``qwen``: its last reply is a tool call, and the client has the result."""
    history = [*(history or past()), NEWEST]
    qwen.texts = [CALL]
    reply = await ask(world, *history, tools=[LOOKUP], stream=stream, **more)
    assert reply.status_code == 200, reply.text
    if stream:
        deltas = [c["choices"][0]["delta"] for c in frames(reply.text)[:-1] if c.get("choices")]
        [call] = [{k: d["tool_calls"][0][k] for k in ("id", "type", "function")} for d in deltas if d.get("tool_calls")]
    else:
        [call] = reply.json()["choices"][0]["message"]["tool_calls"]
    return [*history, {"role": "assistant", "content": None, "tool_calls": [call]},
            {"role": "tool", "tool_call_id": call["id"], "content": RESULT}]


def check_opened(prompt: str, *, writer: str, call_id: str, dropped: str = "FACT-zero some words") -> str:
    """Everything that must survive is there word for word, and once; returns the summary."""
    assert prompt.count(SYSTEM["content"]) == 1 and prompt.count(TASK["content"]) == 1
    assert "Available tools: lookup" in prompt and "[Tool format]" in prompt
    assert prompt.count(NEWEST["content"]) == 1 and prompt.count(RESULT) == 1
    assert prompt.count('{"tool_calls": [{"name": "lookup", "arguments": {"q": "the open call"}}]}') == 1
    assert f"[Tool response: lookup (id={call_id})]\nRESULT begins" in prompt
    assert prompt.count(rollover.SUMMARY_LABEL) == 1 and dropped not in prompt
    order = [prompt.index(piece) for piece in (SYSTEM["content"], TASK["content"], rollover.SUMMARY_ASK, NEWEST["content"],
                                               '"q": "the open call"', "RESULT begins")]
    assert order == sorted(order)
    summary = prompt.split(rollover.SUMMARY_LABEL)[1].split("\n\n[User]")[0].strip()
    assert summary.startswith(f"SUMMARY by {writer}")
    return summary


# -- to another account ----------------------------------------------------------------------------------


@BOTH
async def test_a_model_limit_another_model_summarizes_in_the_old_chat_and_the_same_model_goes_on(world, stream, caplog):
    """The user's own example: qwen4-max is out, qwen3.8-max summarizes, qwen4-max of account 2 goes on."""
    caplog.set_level(logging.INFO)
    history = await with_an_open_call(world, world.a, stream=stream)
    world.a.out = {"qwen4-max"}
    reply = await ask(world, *history, tools=[LOOKUP], stream=stream)
    assert said(reply) == "b-1"
    assert world.a.models == ["qwen4-max", "qwen4-max", "qwen3.8-max"] and world.b.models == ["qwen4-max"]
    [asked] = world.a.asks
    assert (asked["chat_id"], asked["parent_id"]) == ("a-chat-1", "a-r1") and world.default.calls == world.c.calls == []
    opened = text_of(world.b.sent[0])
    summary = check_opened(opened, writer="a qwen3.8-max", call_id=history[-1]["tool_call_id"])
    assert set(FACT.findall(summary)) == {"FACT-task", *(f"FACT-{w}" for w in WORDS[:7])}
    assert model_info.prompt_chars(opened) <= CAP and "SUMMARY" not in reply.text
    assert sends("account, kind, outcome") == [
        (ID_A, "turn", "ok"), (ID_A, "turn", "model_quota_exhausted"), (ID_A, "summary", "ok"), (ID_B, "move", "ok")]
    assert row()["rollover"] == "summary" and [m["to"] for m in row()["moves"]] == [ID_B]
    said_so = [r.message for r in caplog.records if r.message.startswith("Handoff")]
    assert len(said_so) == 1 and "FACT" not in said_so[0]
    # The next turns go on in that chat, with the new message alone, and nobody is asked for a summary again.
    history.append({"role": "assistant", "content": "b-1"})
    for n in (2, 3):
        history.append({"role": "user", "content": f"next question {n}"})
        assert said(await ask(world, *history, tools=[LOOKUP], stream=stream)) == f"b-{n}"
        history.append({"role": "assistant", "content": f"b-{n}"})
        last = world.b.sent[-1]
        assert last["chat_id"] == "b-chat-1" and last["parent_id"] == f"b-r{n - 1}" and "FACT" not in text_of(last)
    assert len(world.a.sent) == 3 and len(world.b.sent) == 3 and "moves" not in row()


@BOTH
async def test_a_chat_limit_the_next_account_summarizes_in_pieces_that_fit(world, stream):
    history = await with_an_open_call(world, world.a, past(12), stream=stream)
    world.a.chat_out = True
    assert said(await ask(world, *history, tools=[LOOKUP], stream=stream)).startswith("b-")
    assert len(world.a.sent) == 2 and world.a.asks == []                              # the whole account is out
    assert len(world.b.asks) in (2, 3) and len(world.b.turns) == 1
    for asked in world.b.asks:
        assert model_info.prompt_chars(text_of(asked)) <= CAP and "Available tools" not in text_of(asked)
        assert not asked.get("parent_id")
    assert len({p["chat_id"] for p in world.b.sent}) == len(world.b.sent)             # a chat for each
    assert rollover.SUMMARY_LABEL not in text_of(world.b.asks[0]) and rollover.SUMMARY_LABEL in text_of(world.b.asks[1])
    whole = "".join(map(text_of, world.b.asks))
    summary = check_opened(text_of(world.b.turns[0]), writer="b qwen4-max", call_id=history[-1]["tool_call_id"])
    for word in WORDS[:12]:                                                           # nothing fell between two pieces
        assert f"FACT-{word} some words" in whole + text_of(world.b.turns[0]) and (
            f"FACT-{word}" in summary or f"FACT-{word} some words" in text_of(world.b.turns[0]))
    assert [k for _, k in sends("t, kind")] == ["turn", "turn", *["summary"] * len(world.b.asks), "move"]
    before = len(world.b.sent)
    history += [{"role": "assistant", "content": f"b-{before}"}, {"role": "user", "content": "and then"}]
    assert said(await ask(world, *history, tools=[LOOKUP], stream=stream)) == f"b-{before + 1}"
    assert world.b.sent[-1]["chat_id"] == world.b.turns[0]["chat_id"] and len(world.b.sent) == before + 1


@BOTH
async def test_a_known_limit_works_the_same(world, stream):
    history = await with_an_open_call(world, world.a, stream=stream)
    world.a.out = {"qwen4-max"}
    await ask(world, {"role": "user", "content": "find the limit"}, stream=stream)
    before = len(world.a.sent)
    assert said(await ask(world, *history, tools=[LOOKUP], stream=stream)) == "b-2"
    assert world.a.models[before:] == ["qwen3.8-max"]                                 # straight to the summary
    check_opened(text_of(world.b.sent[-1]), writer="a qwen3.8-max", call_id=history[-1]["tool_call_id"])


@BOTH
@pytest.mark.parametrize("why", ["too long", "over the reuse limit"])
async def test_the_summary_a_conversation_has_goes_along(world, why, stream):
    """Step 7: rolled over on A, limited, then on B as summary and tail; B's next turn goes on in that chat."""
    use(reuse_max_chars=CAP)
    if why != "too long":
        web(ID_B).live.clear()
    messages = past(4)
    reply = said(await ask(world, *messages, {"role": "user", "content": "FACT-middle " + "more of it. " * 1700}, stream=stream))
    messages += [{"role": "user", "content": "FACT-middle " + "more of it. " * 1700}, {"role": "assistant", "content": reply}]
    messages.append({"role": "user", "content": "over the size " + "again and again. " * 700})
    assert said(await ask(world, *messages, stream=stream)) == "a-3" and len(world.a.asks) == 1
    messages += [{"role": "assistant", "content": "a-3"}, NEWEST]
    world.a.chat_out = True
    assert said(await ask(world, *messages, stream=stream)) == "b-1"
    assert len(world.a.asks) == 1 and world.b.asks == [] and len(world.b.sent) == 1
    opened = text_of(world.b.sent[0])
    summary = opened.split(rollover.SUMMARY_LABEL)[1]
    assert "SUMMARY by a" in summary and "FACT-zero some words" not in opened
    assert all(opened.count(m["content"]) == 1 for m in (SYSTEM, TASK, NEWEST, messages[-3]))
    assert row()["rollover"] == "summary"
    messages += [{"role": "assistant", "content": "b-1"}, {"role": "user", "content": "go on"}]
    assert said(await ask(world, *messages, stream=stream)) == "b-2"
    assert world.b.sent[1]["chat_id"] == "b-chat-1" and "TASK" not in text_of(world.b.sent[1])


@BOTH
@pytest.mark.parametrize("how", ["again", "edited"])
async def test_a_reply_asked_for_again_after_a_move_gets_the_summary_too(world, how, stream):
    history = await with_an_open_call(world, world.a, stream=stream)
    world.a.out = {"qwen4-max"}
    assert said(await ask(world, *history, tools=[LOOKUP], stream=stream)) == "b-1"
    history += [{"role": "assistant", "content": "b-1"}, {"role": "user", "content": "SECOND question"}]
    assert said(await ask(world, *history, tools=[LOOKUP], stream=stream)) == "b-2"
    if how == "edited":
        history[-1] = {"role": "user", "content": "SECOND question, edited"}
    assert said(await ask(world, *history, tools=[LOOKUP], stream=stream)) == "b-3"
    last = world.b.sent[-1]
    check_opened(text_of(last), writer="a qwen3.8-max", call_id=history[-3]["tool_call_id"])
    assert model_info.prompt_chars(text_of(last)) <= CAP and text_of(last).count(history[-1]["content"]) == 1
    assert last["chat_id"] == "b-chat-2" and len(world.a.asks) == 1 and world.b.asks == [] and len(world.a.sent) == 3
    history += [{"role": "assistant", "content": "b-3"}, {"role": "user", "content": "THIRD question"}]
    assert said(await ask(world, *history, tools=[LOOKUP], stream=stream)) == "b-4"
    assert world.b.sent[-1]["chat_id"] == "b-chat-2" and "TASK" not in text_of(world.b.sent[-1])


@BOTH
@pytest.mark.parametrize("gone_on", [True, False])
async def test_a_reply_asked_for_again_in_another_project_does_not_get_the_summary_of_the_first(world, gone_on, stream):
    use(projects_allowed=("work", "home"))
    for qwen in (world.a, world.b):
        qwen.project("work", instruction="Speak Latin.")
        qwen.project("home", instruction="Speak Greek.")
    history = await with_an_open_call(world, world.a, headers=WORK, stream=stream)
    world.a.out = {"qwen4-max"}
    assert said(await ask(world, *history, tools=[LOOKUP], headers=WORK, stream=stream)) == "b-1"
    history += [{"role": "assistant", "content": "b-1"}, {"role": "user", "content": "SECOND question"}]
    if gone_on:
        assert said(await ask(world, *history, tools=[LOOKUP], headers=WORK, stream=stream)) == "b-2"
    await ask(world, *history, tools=[LOOKUP], headers={"X-Qwen-Project": "home"}, stream=stream)
    assert world.b.called("create_chat")[-1]["project_id"] == "b-home"
    assert rollover.SUMMARY_LABEL not in text_of(world.b.sent[-1])
    if gone_on:                                                    # the one of its own project is still there
        await ask(world, *history, tools=[LOOKUP], headers=WORK, stream=stream)
        assert world.b.called("create_chat")[-1]["project_id"] == "b-work"
        check_opened(text_of(world.b.sent[-1]), writer="a qwen3.8-max", call_id=history[-3]["tool_call_id"])
    assert len(world.a.asks) == 1 and world.b.asks == []


@BOTH
async def test_a_reply_asked_for_again_after_the_next_rollover_gets_its_summary(world, stream):
    """The first turn after the move already outgrows the chat: it rolls over with a summary, never with the whole history."""
    history = await with_an_open_call(world, world.a, stream=stream)
    world.a.out = {"qwen4-max"}
    assert said(await ask(world, *history, tools=[LOOKUP], stream=stream)) == "b-1"
    history += [{"role": "assistant", "content": "b-1"}, {"role": "user", "content": "FACT-big " + "and more of it. " * 4060}]
    assert said(await ask(world, *history, tools=[LOOKUP], stream=stream)) == "b-3" and len(world.b.asks) == 1
    assert all(model_info.prompt_chars(text_of(p)) <= CAP for p in world.b.sent)
    assert said(await ask(world, *history, tools=[LOOKUP], stream=stream)) == "b-4" and len(world.b.asks) == 1
    prompt = text_of(world.b.sent[-1])
    assert model_info.prompt_chars(prompt) <= CAP and prompt.count(rollover.SUMMARY_LABEL) == 1
    assert "SUMMARY by b" in prompt and all(prompt.count(m["content"]) == 1 for m in (SYSTEM, TASK, history[-1]))


@BOTH
async def test_a_reply_of_a_smaller_backup_model_asked_for_again_pays_for_no_second_summary(alone, stream):
    qwen = alone.default
    history = await with_an_open_call(alone, qwen, stream=stream)
    qwen.out = {"qwen4-max"}
    history += [{"role": "assistant", "content": said(await ask(alone, *history, tools=[LOOKUP], stream=stream))},
                {"role": "user", "content": "SECOND question"}]
    for reply in ("default-5", "default-6"):
        assert said(await ask(alone, *history, tools=[LOOKUP], stream=stream)) == reply
    assert len(qwen.asks) == 1 and model_info.prompt_chars(text_of(qwen.sent[-1])) <= CAP
    check_opened(text_of(qwen.sent[-1]), writer="default qwen3.8-max", call_id=history[-3]["tool_call_id"])


@BOTH
async def test_the_whole_history_goes_whenever_a_chat_there_can_hold_it(world, stream):
    """Also when the chat it leaves was opened with a summary: B may take more than A did."""
    history = await with_an_open_call(world, world.a, stream=stream)
    world.a.out = {"qwen4-max"}
    assert said(await ask(world, *history, tools=[LOOKUP], stream=stream)) == "b-1"    # B has it with a summary
    web(ID_A).usage.clear()
    world.a.out.clear()
    world.b.chat_out = True
    history += [{"role": "assistant", "content": "b-1"}, {"role": "user", "content": "LATER question"}]
    assert said(await ask(world, *history, tools=[LOOKUP], stream=stream)) == "a-4"
    prompt = text_of(world.a.sent[-1])
    assert rollover.SUMMARY_LABEL not in prompt and all(f"FACT-{w} some words" in prompt for w in WORDS[:7])
    assert len(world.a.asks) == 1 and world.b.asks == []


@BOTH
async def test_a_second_move_brings_the_summary_of_the_first(world, stream):
    group(world, Group("office", (ID_A, ID_B, ID_C), other_projects=True))
    history = await with_an_open_call(world, world.a, stream=stream)
    world.a.out = {"qwen4-max"}
    assert said(await ask(world, *history, tools=[LOOKUP], stream=stream)) == "b-1"
    world.b.chat_out = True
    history += [{"role": "assistant", "content": "b-1"}, {"role": "user", "content": "LATER question"}]
    assert said(await ask(world, *history, tools=[LOOKUP], stream=stream)) == "c-1"
    assert len(world.a.asks) == 1 and world.b.asks == world.c.asks == []
    prompt = text_of(world.c.sent[0])
    check_opened(prompt, writer="a qwen3.8-max", call_id=history[-3]["tool_call_id"])
    assert "[Assistant]\nb-1" in prompt and "LATER question" in prompt


@BOTH
async def test_the_first_projects_instruction_and_the_size_of_the_other_one_count(world, stream):
    use(projects_allowed=("work",))
    world.a.project("work", instruction="Speak Latin.")
    greek = "Speak Greek. " * 4100                       # not counted, 24,000 characters more would stay word for word
    world.b.project("work", instruction=greek)
    history = await with_an_open_call(world, world.a, past(7, 12_000), headers=WORK)
    world.a.out = {"qwen4-max"}
    assert said(await ask(world, *history, tools=[LOOKUP], headers=WORK, stream=stream)) == "b-1"
    prompt = text_of(world.b.sent[0])
    assert prompt.count("Speak Latin.") == 1 and prompt.index("Speak Latin.") < prompt.index(SYSTEM["content"])
    check_opened(prompt, writer="a qwen3.8-max", call_id=history[-1]["tool_call_id"])
    assert model_info.prompt_chars(prompt) + model_info.prompt_chars(greek) <= CAP
    assert {c["project_id"] for c in world.b.called("create_chat")} == {"b-work"}
    assert "a-work" not in str(world.b.calls) and "b-work" not in str(world.a.calls)


@BOTH
@pytest.mark.parametrize("why", ["model", "chat"])
async def test_the_files_of_the_summarized_part_are_uploaded_again_or_the_turn_stays(world, why, stream):
    history = past()
    history[3] = {"role": "user", "content": [{"type": "text", "text": history[3]["content"]}, file_part("plan.pdf")]}
    history = await with_an_open_call(world, world.a, history)
    if why == "model":
        world.a.out = {"qwen4-max"}
    else:
        world.a.chat_out = True
    assert said(await ask(world, *history, tools=[LOOKUP], stream=stream)).startswith("b-")
    [turn] = world.b.turns
    assert [f["name"] for f in turn["messages"][0]["files"]] == ["plan.pdf"] and puts(world.b) == [PDF]
    assert f"{rollover.SUMMARY_ATTACHED} plan.pdf." in text_of(turn) and "not attached" not in text_of(turn)
    check_opened(text_of(turn), writer="a qwen3.8-max" if why == "model" else "b qwen4-max",
                 call_id=history[-1]["tool_call_id"])
    if why == "chat":
        assert "(attached here: plan.pdf)" in text_of(world.b.asks[0]) and not world.b.asks[0]["messages"][0]["files"]
    web(ID_B).cache.clear()
    moving.HOMES.clear()
    world.b.json_routes[STS] = Uploads()
    before = len(world.b.turns)
    reply = await ask(world, *history, tools=[LOOKUP], stream=stream)
    assert reply.status_code == 429 and len(world.b.turns) == before


@BOTH
async def test_a_message_longer_than_a_piece_is_cut_only_for_the_summary(world, stream):
    long = {"role": "user", "content": "FACT-long " + "of the huge paste. " * 8000 + "FACT-tailend"}
    history = [SYSTEM, TASK, {"role": "assistant", "content": "ok"}, long]
    history = await with_an_open_call(world, world.a, [*history, {"role": "assistant", "content": "read"}])
    world.a.chat_out = True
    assert said(await ask(world, *history, tools=[LOOKUP], stream=stream)).startswith("b-")
    assert all(model_info.prompt_chars(text_of(p)) <= CAP for p in world.b.sent)
    summary = check_opened(text_of(world.b.turns[0]), writer="b qwen4-max", call_id=history[-1]["tool_call_id"],
                           dropped="FACT-long of the huge")
    assert {"FACT-long", "FACT-tailend", "FACT-task"} <= set(FACT.findall(summary)) | {"FACT-task"}


# -- when there is no summary: as without them ----------------------------------------------------------


@BOTH
@pytest.mark.parametrize("backup", ["", "qwen3.7-plus"])
@pytest.mark.parametrize("summary", ["Sure.", "S" * 45_000, CALL, RateLimited("slow down", status=429),
                                     QwenError("HTTP 500", status=500), REFUSAL],
                         ids=["short", "long", "a call", "429", "500", "a refusal"])
async def test_a_bad_summary_moves_nothing(world, summary, backup, stream, monkeypatch, caplog):
    use(fallback_models=backup)
    for account in (ID_A, ID_B):
        monkeypatch.setattr(web(account)._client, "retry_delay", 0)
    history = await with_an_open_call(world, world.a, stream=stream)
    world.a.out, world.a.summary, world.b.summary = {"qwen4-max"}, summary, summary
    before = len(world.a.sent)
    reply = await ask(world, *history, tools=[LOOKUP], stream=stream)
    assert world.b.turns == [] and len(world.a.sent) - before + len(world.b.sent) <= 8
    if backup:
        assert said(reply).startswith("a-") and world.a.models[-1] == backup and world.a.sent[-1]["chat_id"] == "a-chat-1"
        assert text_of(world.a.sent[-1]).count(RESULT) == 1 and "FACT" not in text_of(world.a.sent[-1])
    else:
        assert reply.status_code == 429 and error(reply)["code"] == "model_quota_exhausted", reply.text
        assert "two cannot take a conversation this long" in error(reply)["message"]
    assert "no summary of the conversation" in caplog.text and len(moving.HOMES) >= 1
    assert "SUMMARY" not in reply.text


@BOTH
async def test_a_captcha_in_the_old_chat_asks_nobody_else_there(world, stream):
    """It is the account's: another model would wait for the person again, out of the sends for the next account's pieces."""
    use(fallback_models="qwen3.7-max")
    history = await with_an_open_call(world, world.a, stream=stream)
    world.a.out, world.a.summary = {"qwen4-max"}, CaptchaRequired("not solved")
    assert said(await ask(world, *history, tools=[LOOKUP], stream=stream)) == "b-3"
    assert len(world.a.asks) == 1 and len(world.b.asks) == 2
    check_opened(text_of(world.b.turns[0]), writer="b qwen4-max", call_id=history[-1]["tool_call_id"])


@BOTH
async def test_a_captcha_that_waits_for_a_person_in_the_old_chat_is_not_waited_for(world, stream, monkeypatch):
    """The real one is an error only after 3 minutes, all the time a request has for its summaries."""
    monkeypatch.setattr(handoff, "_LOOK_SECONDS", 0.02)
    state, left = web(ID_A).captcha, []

    async def waits(qwen):
        state.begin(180)
        try:
            await asyncio.sleep(0.1)
            assert state.hand_to_human()
            await asyncio.sleep(60)
        finally:
            left.append(qwen.name)
            state.end("error")

    history = await with_an_open_call(world, world.a, stream=stream)
    world.a.out, world.a.summary = {"qwen4-max"}, waits
    reply = await asyncio.wait_for(ask(world, *history, tools=[LOOKUP], stream=stream), 20)
    assert said(reply) == "b-3" and left == ["a"] and len(world.a.asks) == 1 and len(world.b.asks) == 2
    assert web(ID_A).turns.health()["active"] == 0 and not any(r.busy for r in web(ID_A).cache._records.values())


@BOTH
@pytest.mark.parametrize("backup", ["", "qwen3.8-max"])
@pytest.mark.parametrize("where", ["source", "target"])
async def test_what_the_client_hears_of_a_captcha_during_the_summary(world, where, backup, stream, caplog):
    """The limit is why the turn failed. The captcha is told when it kept the next account from taking the turn."""
    use(fallback_models=backup)
    history = await with_an_open_call(world, world.a, stream=stream)
    captcha = CaptchaRequired("not solved")
    world.a.out = {"qwen4-max"}
    world.a.summary, world.b.summary = (captcha, "Sure.") if where == "source" else ("Sure.", captcha)
    reply = await ask(world, *history, tools=[LOOKUP], stream=stream)
    assert len(world.a.asks) == len(world.b.asks) == 1 and world.b.turns == []        # nobody waits for a person twice
    if backup and where == "target":
        assert said(reply).startswith("a-") and world.a.sent[-1]["chat_id"] == "a-chat-1"
        return
    if backup:                                                     # only the captcha keeps the backup model from answering
        assert reply.status_code == 503 and error(reply)["code"] == "captcha_required", reply.text
        assert "one waits for a captcha" in error(reply)["message"] and len(world.a.sent) == 3
        return
    assert reply.status_code == 429 and error(reply)["code"] == "model_quota_exhausted", reply.text
    assert ("two waits for a captcha" in error(reply)["message"]) is (where == "target")
    assert ("two cannot take a conversation this long" in error(reply)["message"]) is (where == "source")
    assert ("no summary of the conversation" in caplog.text) is (where == "source")


@BOTH
async def test_a_refusal_is_not_the_summary_and_the_next_one_is_asked(world, stream):
    use(fallback_models="qwen3.7-max")
    history = await with_an_open_call(world, world.a, stream=stream)
    replies = [REFUSAL, None]

    async def first_refuses(qwen):
        return replies.pop(0)

    world.a.out, world.a.summary = {"qwen4-max"}, first_refuses
    assert said(await ask(world, *history, tools=[LOOKUP], stream=stream)) == "b-1"
    assert world.a.models[2:] == ["qwen3.7-max", "qwen3.8-max"] and world.b.asks == []
    check_opened(text_of(world.b.sent[0]), writer="a qwen3.8-max", call_id=history[-1]["tool_call_id"])
    assert "keylogger" not in text_of(world.b.sent[0])


@BOTH
async def test_a_tool_call_in_a_summary_is_refused_without_tools_too(world, stream):
    history = [*past(), NEWEST]
    history.append({"role": "assistant", "content": said(await ask(world, *history, stream=stream))})
    history.append({"role": "user", "content": "go on"})
    world.a.out = {"qwen4-max"}
    world.a.summary = world.b.summary = "The work so far. " * 40 + "\n" + CALL + "\n" + "And more of it. " * 10
    reply = await ask(world, *history, stream=stream)
    assert reply.status_code == 429 and world.b.turns == [] and len(world.a.asks) == 1


def captcha_first(qwen, calls: list):
    """The first summary there meets a captcha; ``calls``: how much was asked of the account then."""

    async def summary(_):
        calls.append(len(qwen.calls))
        if len(calls) == 1:
            raise CaptchaRequired("not solved")

    return summary


@BOTH
async def test_after_a_captcha_nothing_more_is_asked_of_the_only_account(alone, stream):
    qwen, calls = alone.default, []
    history = await with_an_open_call(alone, qwen, stream=stream)
    qwen.out, qwen.summary = {"qwen4-max"}, captcha_first(qwen, calls)
    reply = await ask(alone, *history, tools=[LOOKUP], stream=stream)
    assert reply.status_code == 503 and error(reply)["code"] == "captcha_required", reply.text
    assert calls == [len(qwen.calls)] and qwen.models == ["qwen4-max", "qwen4-max", "qwen3.8-max"]
    assert not any(record.busy for record in cached_chats())
    assert said(await ask(alone, *history, tools=[LOOKUP], stream=stream)).startswith("default-")  # the next request may


@BOTH
@pytest.mark.parametrize("smaller", [False, True])
async def test_after_a_captcha_the_backup_model_is_not_asked_there_either(world, smaller, stream):
    use(fallback_models="qwen3.7-plus")
    if smaller:
        web(ID_A).live.remember([{"id": m, "info": {"meta": {"max_context_length": c}}} for m, c in
                                 (("qwen4-max", 1_000_000), ("qwen3.8-max", 1_000_000), ("qwen3.7-plus", 1))])
    calls = []
    history = await with_an_open_call(world, world.a, stream=stream)
    world.a.out, world.a.summary, world.b.summary = {"qwen4-max"}, captcha_first(world.a, calls), "Sure."
    reply = await ask(world, *history, tools=[LOOKUP], stream=stream)
    assert reply.status_code == 503 and error(reply)["code"] == "captcha_required", reply.text
    assert calls == [len(world.a.calls)] and len(world.b.asks) == 1


@BOTH
@pytest.mark.parametrize("solved", [True, False])
async def test_the_only_account_waits_for_its_person_once(alone, solved, stream, monkeypatch):
    monkeypatch.setattr(handoff, "_LOOK_SECONDS", 0.02)
    monkeypatch.setattr(handoff, "SUMMARY_SECONDS", 5.0 if solved else 0.3)
    state, qwen = captcha.CAPTCHA, alone.default

    async def waits(_):
        state.begin(180)
        try:
            assert state.hand_to_human()
            await asyncio.sleep(0.1 if solved else 60)
        finally:
            state.end("solved" if solved else "error")

    history = await with_an_open_call(alone, qwen, stream=stream)
    qwen.out, qwen.summary = {"qwen4-max"}, waits
    reply = await asyncio.wait_for(ask(alone, *history, tools=[LOOKUP], stream=stream), 20)
    assert len(qwen.asks) == 1
    if solved:
        assert said(reply) == "default-4" and rollover.SUMMARY_LABEL in text_of(qwen.sent[-1])
    else:
        assert reply.status_code == 503 and error(reply)["code"] == "captcha_required" and len(qwen.sent) == 3


@BOTH
async def test_an_account_that_is_limited_for_every_model_leaves_the_sends_to_the_next(world, stream):
    history = await with_an_open_call(world, world.a, stream=stream)
    world.a.out = {"qwen4-max", "qwen3.8-max", "qwen3.8-omni-flash", "qwen3.7-max", "qwen3.7-plus"}
    assert said(await ask(world, *history, tools=[LOOKUP], stream=stream)) == "b-3"
    assert world.a.models == ["qwen4-max", "qwen4-max", "qwen3.8-max"] and len(world.b.asks) == 2


@BOTH
@pytest.mark.parametrize("why", ["known", "found meanwhile", "time to look again", "only others there"])
async def test_no_summary_is_asked_of_a_model_that_is_limited_or_nobody_chose(world, why, stream):
    history = await with_an_open_call(world, world.a, stream=stream)
    usage = web(ID_A).usage

    def limit() -> None:
        usage.note_model_limit(ModelQuotaExhausted("out", model="qwen3.8-max", recovers_at=time.time() + 3600))

    async def running() -> bool:
        limit()
        usage.model_limits["qwen3.8-max"]["next_probe"] = 0.0
        return True

    if why == "found meanwhile":
        world.a.running = running
    elif why == "only others there":
        web(ID_A).live.remember([{"id": m, "info": {"meta": {"max_context_length": 1_000_000}}}
                                 for m in ("qwen4-max", "qwen3.8-omni-flash", "qwen3.7-max")])
    else:
        limit()
        if why != "known":
            usage.model_limits["qwen3.8-max"]["next_probe"] = 0.0
    world.a.out = {"qwen4-max"}
    assert said(await ask(world, *history, tools=[LOOKUP], stream=stream)) == "b-3"
    assert world.a.models == ["qwen4-max", "qwen4-max"] and len(world.b.asks) == 2


@BOTH
async def test_all_summaries_of_a_request_share_half_of_its_sends(world, stream, monkeypatch):
    """The move and then the smaller backup model at home: not half of the rest again."""
    use(fallback_models="qwen3.7-plus")
    web(ID_A).live.remember([{"id": m, "info": {"meta": {"max_context_length": c}}} for m, c in
                             (("qwen4-max", 1_000_000), ("qwen3.8-max", 1_000_000), ("qwen3.7-plus", 1))])
    for account in (ID_A, ID_B):
        monkeypatch.setattr(web(account)._client, "retry_delay", 0)
    history = await with_an_open_call(world, world.a, stream=stream)
    world.a.out, world.a.summary = {"qwen4-max"}, RateLimited("slow down", status=429)
    assert said(await ask(world, *history, tools=[LOOKUP], stream=stream)).startswith("a-")
    assert len(world.a.asks) + len(world.b.asks) == 3                                  # of the 7 after the limit
    assert world.a.models[-1] == "qwen3.7-plus"


@BOTH
@pytest.mark.parametrize("results", [1, 4])
async def test_a_long_tool_result_the_target_takes_no_upload_of_is_summarized_whole_or_not_at_all(world, results, stream):
    history = [SYSTEM, TASK]
    for n in range(results):
        call = {"id": f"call_{n:024x}", "type": "function", "function": {"name": "lookup", "arguments": f'{{"q": "dump {n}"}}'}}
        history += [{"role": "assistant", "content": None, "tool_calls": [call]},
                    {"role": "tool", "tool_call_id": call["id"], "content": (
                        f"FACT-start{'abcd'[n]} " + "row of the dump. " * 3600 + f"FACT-end{'abcd'[n]}")}]
    history = await with_an_open_call(world, world.a, [*history, {"role": "assistant", "content": "read"}, *past(5)[3:]],
                                      stream=stream)
    world.a.chat_out, world.b.json_routes[STS] = True, Uploads()
    reply = await ask(world, *history, tools=[LOOKUP], stream=stream)
    assert not any("left out the last" in text_of(p) for p in world.b.sent)
    assert all(model_info.prompt_chars(text_of(p)) <= CAP for p in world.b.sent)
    if results > 1:                                                                    # more pieces than sends
        assert reply.status_code == 429 and world.b.sent == []
        return
    assert said(reply) == "b-3" and any("[Tool response: lookup (id=" in text_of(p) for p in world.b.asks)
    summary = check_opened(text_of(world.b.turns[0]), writer="b qwen4-max", call_id=history[-1]["tool_call_id"])
    assert {"FACT-starta", "FACT-enda"} <= set(FACT.findall(summary))


@BOTH
async def test_a_summary_that_meets_a_limit_ends_there(world, stream):
    history = await with_an_open_call(world, world.a, past(12), stream=stream)
    world.a.chat_out, world.b.out = True, {"qwen4-max"}
    for _ in range(2):
        reply = await ask(world, *history, tools=[LOOKUP], stream=stream)
        assert reply.status_code == 429 and int(reply.headers["Retry-After"]) > 0, reply.text
        assert len(world.b.sent) == 1 and len(world.a.sent) == 2                      # known the second time


@BOTH
async def test_a_limited_member_and_an_account_outside_the_group_write_nothing(world, stream):
    history = await with_an_open_call(world, world.a, stream=stream)
    world.b.chat_out = world.a.chat_out = True
    await ask(world, {"role": "user", "content": "find both limits"}, stream=stream)
    calls = len(world.a.sent), len(world.b.sent)
    assert (await ask(world, *history, tools=[LOOKUP], stream=stream)).status_code == 429
    assert (len(world.a.sent), len(world.b.sent)) == calls and world.c.calls == world.default.calls == []


@BOTH
@pytest.mark.parametrize("where", ["a", "b"])
async def test_a_summary_has_a_time_limit_and_then_the_backup_answers(world, where, stream, monkeypatch):
    use(fallback_models="qwen3.8-max")
    monkeypatch.setattr(handoff, "SUMMARY_SECONDS", 0.3)
    ended = []

    async def never(qwen):
        try:
            await asyncio.sleep(60)
        finally:
            ended.append(qwen.name)

    history = await with_an_open_call(world, world.a, stream=stream)
    world.a.out, world.a.summary, world.b.summary = {"qwen4-max"}, never if where == "a" else "Sure.", never
    reply = await asyncio.wait_for(ask(world, *history, tools=[LOOKUP], stream=stream), 10)
    assert said(reply).startswith("a-") and ended == [where] and world.b.turns == [] and web(ID_B).turns.health()["active"] == 0


@BOTH
@pytest.mark.parametrize("left", [31.0, 29.0])
async def test_a_request_with_little_time_left_begins_no_summary(world, left, stream, monkeypatch):
    real = fallback.SendBudget.__init__

    def timed(self, *args):
        real(self, *args)
        self.until = handoff.time.monotonic() + left

    history = await with_an_open_call(world, world.a, stream=stream)
    monkeypatch.setattr(fallback.SendBudget, "__init__", timed)
    world.a.out = {"qwen4-max"}
    reply = await ask(world, *history, tools=[LOOKUP], stream=stream)
    assert reply.status_code == (200 if left > 30 else 429) and len(world.a.asks) == (left > 30) == len(world.b.sent)


@BOTH
@pytest.mark.parametrize("where", ["a", "b"])
async def test_a_client_that_leaves_stops_the_summary(world, where, stream):
    asked, ended = asyncio.Event(), asyncio.Event()

    async def slow(qwen):
        asked.set()
        try:
            await asyncio.sleep(60)
        finally:
            ended.set()

    history = await with_an_open_call(world, world.a, stream=stream)
    homes = len(moving.HOMES)
    if where == "a":
        world.a.out, world.a.summary = {"qwen4-max"}, slow
    else:
        world.a.chat_out, world.b.summary = True, slow
    asking = asyncio.ensure_future(ask(world, *history, tools=[LOOKUP], stream=stream))
    await asyncio.wait_for(asked.wait(), 10)
    asking.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asking
    await asyncio.wait_for(ended.wait(), 10)
    for _ in range(200):                                                              # the rest of the turn's clean-up
        if web(ID_A).turns.health()["active"] == web(ID_B).turns.health()["active"] == 0:
            break
        await asyncio.sleep(0.01)
    assert world.b.turns == [] and len(moving.HOMES) == homes
    assert web(ID_A).turns.health()["active"] == web(ID_B).turns.health()["active"] == 0
    assert not any(record.busy for record in web(ID_A).cache._records.values())


async def test_only_keep_alives_go_out_before_the_answer(world, monkeypatch):
    history = await with_an_open_call(world, world.a)
    monkeypatch.setattr(app_module, "PREFLIGHT_SECONDS", 0.02)
    monkeypatch.setattr(app_module, "HEARTBEAT_SECONDS", 0.02)

    async def slow(qwen):
        await asyncio.sleep(0.3)

    world.a.out, world.a.summary = {"qwen4-max"}, slow
    reply = await ask(world, *history, tools=[LOOKUP], stream=True)
    assert said(reply) == "b-1" and reply.text.startswith(": keep-alive\n\n")
    assert reply.text.index("data:") > reply.text.rindex(": keep-alive") and "SUMMARY" not in reply.text


@BOTH
@pytest.mark.parametrize("writer", ["the old chat", "the target"])
async def test_a_login_that_is_renewed_does_not_pay_for_the_summary_again(world, writer, stream):
    history = await with_an_open_call(world, world.a, stream=stream)
    world.a.out, world.a.chat_out = {"qwen4-max"}, writer == "the target"
    real, refused = world.b.stream, []

    async def once(path, payload, *, token=None):
        if not refused and ASK not in text_of(payload):
            refused.append(path)
            raise AuthError("expired", status=401)
        async for chunk in real(path, payload, token=token):
            yield chunk

    async def renew():
        return True

    world.b.stream, world.b.renew_login = once, renew
    asks = (1, 0) if writer == "the old chat" else (0, 2)
    assert said(await ask(world, *history, tools=[LOOKUP], stream=stream)) == f"b-{asks[1] + 1}"
    assert refused and (len(world.a.asks), len(world.b.asks)) == asks


@BOTH
async def test_more_pieces_than_sends_left_are_not_begun(world, stream):
    history = await with_an_open_call(world, world.a, past(13, 45_000), stream=stream)
    world.a.chat_out = True
    reply = await ask(world, *history, tools=[LOOKUP], stream=stream)
    assert reply.status_code == 429 and error(reply)["code"] == "quota_exhausted", reply.text
    assert world.b.sent == [] and len(world.a.sent) == 2


@BOTH
@pytest.mark.parametrize("how", ["off", "no reuse"])
async def test_off_is_as_before(world, how, stream):
    history = await with_an_open_call(world, world.a, stream=stream)
    use(**({"handoff": "off"} if how == "off" else {"reuse_chats": False}))
    world.a.out = {"qwen4-max"}
    reply = await ask(world, *history, tools=[LOOKUP], stream=stream)
    assert reply.status_code == 429 and "two cannot take a conversation this long" in error(reply)["message"]
    assert world.b.calls == [] and world.a.asks == []


@BOTH
async def test_a_history_that_fits_goes_whole(world, stream):
    history = await with_an_open_call(world, world.a, past(2), stream=stream)
    world.a.out = {"qwen4-max"}
    assert said(await ask(world, *history, tools=[LOOKUP], stream=stream)) == "b-1"
    prompt = text_of(world.b.sent[0])
    assert "FACT-zero some words" in prompt and rollover.SUMMARY_LABEL not in prompt and world.a.asks == []


# -- to a smaller backup model on the same account ------------------------------------------------------


def cached_chats() -> list:
    return list(CACHE._records.values())


@pytest.fixture
async def alone(monkeypatch):
    """The default account without rotation; its backup model has a small window."""
    use(rotate=False, fallback_models="qwen3.7-plus", handoff="summarize")
    monkeypatch.setattr(app_module, "PREFLIGHT_SECONDS", 30)
    small(None, "qwen3.7-plus")
    qwen = Smart("default")
    default = QwenClient(qwen)
    async with local(app_module.create_app(backend_factory=lambda: default)) as http:
        yield SimpleNamespace(default=qwen, http=http)


@BOTH
@pytest.mark.parametrize("concurrent", [1, 4])
async def test_a_smaller_backup_model_goes_on_with_a_summary(alone, concurrent, stream):
    use(rotate=False, fallback_models="qwen3.7-plus", handoff="summarize", max_concurrent=concurrent)
    qwen = alone.default
    history = await with_an_open_call(alone, qwen, stream=stream)
    qwen.out = {"qwen4-max"}
    reply = await asyncio.wait_for(ask(alone, *history, tools=[LOOKUP], stream=stream), 20)
    assert said(reply) == "default-4" and "SUMMARY" not in reply.text
    assert qwen.models == ["qwen4-max", "qwen4-max", "qwen3.8-max", "qwen3.7-plus"]
    assert [p["chat_id"] for p in qwen.sent] == ["default-chat-1"] * 3 + ["default-chat-2"]
    opened = text_of(qwen.sent[-1])
    check_opened(opened, writer="default qwen3.8-max", call_id=history[-1]["tool_call_id"])
    assert model_info.prompt_chars(opened) <= CAP
    final = frames(reply.text)[-2] if stream else reply.json()
    assert final["qwen_model"] == "qwen3.7-plus" and row()["rollover"] == "summary" and "account" not in row()
    # The next turns go on there: with the backup model, then with the one asked for, once it is back.
    history += [{"role": "assistant", "content": "default-4"}, {"role": "user", "content": "next"}]
    assert said(await ask(alone, *history, tools=[LOOKUP], stream=stream)) == "default-5"
    qwen.out.clear()
    USAGE.clear()
    history += [{"role": "assistant", "content": "default-5"}, {"role": "user", "content": "more"}]
    assert said(await ask(alone, *history, tools=[LOOKUP], stream=stream)) == "default-6"
    assert qwen.models[4:] == ["qwen3.7-plus", "qwen4-max"] and len(qwen.asks) == 1
    assert {p["chat_id"] for p in qwen.sent[4:]} == {"default-chat-2"} and "FACT" not in text_of(qwen.sent[-1])


@BOTH
async def test_a_conversation_without_a_chat_is_summarized_by_the_backup_model_in_pieces(alone, stream):
    qwen = alone.default
    qwen.out = {"qwen4-max", "qwen3.8-max"}
    messages = [*past(8), NEWEST]
    assert said(await ask(alone, *messages, stream=stream)).startswith("default-")
    assert qwen.models[0] == "qwen4-max" and set(qwen.models[1:]) == {"qwen3.7-plus"} and len(qwen.asks) == 2
    opened = text_of(qwen.sent[-1])
    assert "SUMMARY by default qwen3.7-plus" in opened and "FACT-zero some words" not in opened
    assert opened.count(TASK["content"]) == opened.count(NEWEST["content"]) == 1
    assert all(model_info.prompt_chars(text_of(p)) <= CAP for p in qwen.sent[1:])


@BOTH
@pytest.mark.parametrize("how", ["off", "no value", "bad summary"])
async def test_without_a_summary_the_backup_model_gets_the_turn_as_before(alone, how, stream):
    qwen = alone.default
    history = await with_an_open_call(alone, qwen, stream=stream)
    qwen.out = {"qwen4-max"}
    if how != "bad summary":
        use(rotate=False, fallback_models="qwen3.7-plus", **({"handoff": "off"} if how == "off" else {}))
    else:
        qwen.summary = "Sure."
    before = len(qwen.sent)
    assert said(await ask(alone, *history, tools=[LOOKUP], stream=stream)).startswith("default-")
    last = qwen.sent[-1]
    assert (last["model"], last["chat_id"], last["parent_id"]) == ("qwen3.7-plus", "default-chat-1", "default-r1")
    assert "FACT" not in text_of(last) and text_of(last).count(RESULT) == 1
    asks = len(qwen.asks)
    assert len(qwen.sent) - before <= 8 and bool(asks) is (how == "bad summary")
    history += [{"role": "assistant", "content": f"default-{len(qwen.sent)}"}, {"role": "user", "content": "next"}]
    await ask(alone, *history, tools=[LOOKUP], stream=stream)
    assert len(qwen.asks) == asks                                                      # not at every turn


@BOTH
async def test_a_new_chat_that_cannot_be_made_leaves_the_old_one_as_it_was(alone, stream, monkeypatch):
    qwen, real = alone.default, QwenClient._prepare

    async def prepare(self, request):
        if any(rollover.SUMMARY_LABEL in str(m.get("content")) for m in request.messages):
            raise RateLimited("no more uploads", status=429)
        return await real(self, request)

    history = await with_an_open_call(alone, qwen, stream=stream)
    monkeypatch.setattr(QwenClient, "_prepare", prepare)
    [record] = cached_chats()
    chars = record.chars
    qwen.out = {"qwen4-max"}
    assert said(await ask(alone, *history, tools=[LOOKUP], stream=stream)) == "default-4"
    assert qwen.sent[-1]["chat_id"] == "default-chat-1" and len(qwen.asks) == 1
    [record] = cached_chats()
    assert record.chars > chars and record.handoff is None and record.chat_id == "default-chat-1"


@BOTH
async def test_the_time_for_summaries_is_one_for_the_whole_request(world, stream, monkeypatch):
    """The move gives up on it, and the smaller backup model on the first account then does not start it again."""
    use(fallback_models="qwen3.7-plus")
    web(ID_A).live.remember([{"id": m, "info": {"meta": {"max_context_length": c}}} for m, c in
                             (("qwen4-max", 1_000_000), ("qwen3.8-max", 1_000_000), ("qwen3.7-plus", 1))])
    monkeypatch.setattr(handoff, "SUMMARY_SECONDS", 0.3)

    async def never(qwen):
        await asyncio.sleep(60)

    history = await with_an_open_call(world, world.a, stream=stream)
    world.a.out, world.a.summary = {"qwen4-max"}, never
    assert said(await ask(world, *history, tools=[LOOKUP], stream=stream)).startswith("a-")
    assert len(world.a.asks) == 1 and world.b.asks == [] and world.a.models[-1] == "qwen3.7-plus"


@BOTH
async def test_without_rotation_and_a_smaller_backup_nothing_is_summarized(alone, stream):
    use(rotate=False, fallback_models="qwen3.8-max", handoff="summarize")
    qwen = alone.default
    history = await with_an_open_call(alone, qwen, stream=stream)
    qwen.out = {"qwen4-max"}
    assert said(await ask(alone, *history, tools=[LOOKUP], stream=stream)) == "default-3"
    assert qwen.asks == [] and {p["chat_id"] for p in qwen.sent} == {"default-chat-1"}


# -- the function by itself -----------------------------------------------------------------------------


async def test_a_route_of_its_own_can_be_the_target_and_bring_a_writer():
    """What the Qwen Code lane needs: a size of its own, no chat, and somebody else who writes."""
    history = [*past(6), NEWEST]
    asked = []

    async def write(leaving, count, limit):
        asked.append((count, limit))
        return "SUMMARY of the caller. " * 40

    def size(messages):
        return sum(len(str(m.get("content"))) for m in messages)

    leaving = handoff.Leaving(ChatRequest("qwen4-max", history), fallback.SendBudget())
    target = handoff.Target("qwen4-max on Qwen Code", size, 60_000, 60_000)
    with pytest.raises(ConversationTooLong):
        await handoff.hand_off(leaving, target)                                       # nobody can write one
    leaving.writers.append(handoff.Writer("the web chat", write))
    made = await handoff.hand_off(leaving, target)
    assert size(made.messages) <= 60_000 and made.asked and len(asked) == 1
    assert made.messages[0] == SYSTEM and made.messages[1] == TASK and made.messages[-1] == NEWEST
    again = await handoff.hand_off(leaving, handoff.Target("another", size, 60_000, 60_000))
    assert again.messages == made.messages and not again.asked and len(asked) == 1


@pytest.mark.parametrize(("roles", "tail", "want"), [
    ("uauatat", 6, (0, 2)), ("uauau", 4, (0,)), ("uuauat", 5, (0, 1, 3)), ("uatatat", 6, (0,)), ("aua", 2, (1,)),
    ("at", 1, ()), ("uauuat", 5, (0, 2, 3)), ("uuuat", 1, (0,))])
def test_the_task_is_the_first_question_and_the_open_one(roles, tail, want):
    names = {"u": "user", "a": "assistant", "t": "tool"}
    messages = [SYSTEM, *({"role": names[r], "content": f"{n}"} for n, r in enumerate(roles))]
    assert rollover.task_turns(messages, tail) == want


async def test_the_share_knows_the_accounts_that_are_stopped():
    """A summary's own turn, which has the share, is not begun where the request met a captcha."""
    qwen, budget = Smart("default"), fallback.SendBudget()
    budget.stopped[accounts.DEFAULT] = CaptchaRequired("not solved")
    share = handoff.Leaving(ChatRequest("qwen4-max", [TASK]), budget).share
    with pytest.raises(CaptchaRequired):
        await handoff.answer(QwenClient(qwen), ChatRequest("qwen4-max", [TASK], sends=share), share)
    assert qwen.calls == [] and share.left == 4 and budget.left == 8


def test_what_a_handoff_opened_can_be_built_again_after_more_turns():
    messages = [*past(6), NEWEST, {"role": "assistant", "content": "x"}, {"role": "tool", "content": "r" * 100}]
    reduced = rollover.reduce(messages, 1, "S" * 600, limit=50_000, task=True)
    more = [*messages, {"role": "assistant", "content": "y"}, {"role": "user", "content": "z"}]
    assert rollover.rebuild(more, "S" * 600, reduced.dropped, reduced.task) == [*reduced.messages, *more[-2:]]
    assert reduced.chars <= 50_000


@pytest.mark.parametrize(("value", "alone", "rotating"), [
    (None, False, True), ("auto", False, True), ("Summarize", True, True), ("Off", False, False), ("maybe", False, True)])
def test_without_a_value_it_follows_rotation(value, alone, rotating):
    for rotate, on in (("0", alone), ("1", rotating)):
        environ = {"QWEN_PROXY_ROTATE": rotate} | ({"QWEN_PROXY_HANDOFF": value} if value else {})
        assert handoff.enabled(load_settings(environ=environ), moves=True) is on
        assert handoff.enabled(load_settings(environ=environ), moves=False) is alone      # nowhere to go to: as with rotation off
    assert SPECS_BY_KEY["QWEN_PROXY_HANDOFF"].default == "auto"
