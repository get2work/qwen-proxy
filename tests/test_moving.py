"""Turns that go to the next account of their group at a limit (QWEN_PROXY_ROTATE, server/moving.py): create_app over the
real client, chat cache, project registry and send log, with one fake Qwen per account. Not here: a real Chrome
(``Qwen.up`` stands for BrowserTransport.running, which test_a_chrome_that_does_not_run_is_said_so runs for real over
fake Chromes) and a live Qwen."""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import time
from contextlib import closing
from types import SimpleNamespace

import pytest

from account_fakes import ID_A, ID_B, browser_account, configure, fast_browsers, local
from qwen_proxy import accounts, model_info
from qwen_proxy.account_runtime import RUNTIMES
from qwen_proxy.accounts import DEFAULT, Group
from qwen_proxy.chat_log import CHATS
from qwen_proxy.client import QwenClient
from qwen_proxy.contracts import ChatRequest, ContentEvent, ErrorEvent, ReasoningEvent, ToolCallsEvent
from qwen_proxy.errors import AuthError, QuotaExhausted, QwenError, TransportError, UpstreamRejected
from qwen_proxy.rotation import Ask
from qwen_proxy.send_log import SENDS
from qwen_proxy.server import app as app_module
from qwen_proxy.server import eventlog, moving
from qwen_proxy.settings import Settings, set_settings
from qwen_proxy.usage import USAGE
from code_fakes import stream_of
from fakes import collect
from test_code_empty import empty_raw
from test_code_wiring import code, fake  # noqa: F401 (fixtures)
from test_file_parts import PDF, STS, Parsing, file_part, fresh, puts, sent_files, text_part  # noqa: F401 (fresh: autouse)
from test_integration_chat import LOOKUP, FakeQwen, frames, jwt, qwen_sse
from test_model_limit import captured, created, soon_ms
from test_upload_limit import Uploads, refusal

CHAT = "/v1/chat/completions"
ID_C = "browser-cccccccccccc"
BOTH = pytest.mark.parametrize("stream", [False, True], ids=["whole", "stream"])
HI = {"role": "user", "content": "hi"}
WORK = {"X-Qwen-Project": "work"}


def chat_limit(ms: int | None = None) -> str:
    error = {"code": "quota_exhausted", "details": "You have reached the limit. Try again at {time}.",
             "recovery_time": ms or soon_ms()}
    return created("resp-lim") + f"data: {json.dumps({'error': error, 'response_id': 'resp-lim'})}\n\n"


LIMITS = pytest.mark.parametrize(("limit", "event", "code"), [
    (chat_limit, "chat_limit", "quota_exhausted"), (captured, "model_limit", "model_quota_exhausted")], ids=["chat", "model"])


class Qwen(FakeQwen):
    """One account at chat.qwen.ai: its chats carry its name, and it has projects of its own. A reply can be an async
    generator function."""

    def __init__(self, name: str) -> None:
        super().__init__(json_routes=Parsing().routes())
        self.name = name
        self._chat_ids = (f"{name}-chat-{n}" for n in range(1, 99))
        self.projects: dict[str, dict] = {}
        self.up = True
        self.starts = 0
        self.start_gate: asyncio.Event | None = None
        self.start_error: Exception | None = None
        self.refuses_put = self.loses_put = False

    async def running(self) -> bool:
        return self.up

    async def start(self) -> None:
        if self.up:
            return
        self.starts += 1
        if self.start_gate is not None:
            await self.start_gate.wait()
        if self.start_error is not None:
            raise self.start_error
        self.up = True

    def project(self, name: str, *, instruction: str = "", files: int | list | None = 0) -> None:
        """``files``: how many (0.txt with 100 characters, ...), or their names and sizes; None: Qwen does not list them."""
        if isinstance(files, int):
            files = [(f"{n}.txt", 100 + n) for n in range(files)]
        self.projects[name] = {"id": f"{self.name}-{name}", "name": name, "custom_instruction": instruction, "files": files}

    async def fetch_json(self, path, payload=None, *, method="POST", token=None):
        if not path.startswith("/api/v2/projects"):
            return await super().fetch_json(path, payload, method=method, token=token)
        self.json_routes[method, path] = self._projects(path, payload, method)
        return await super().fetch_json(path, payload, method=method, token=token)

    def _projects(self, path, payload, method):
        rest = path.removeprefix("/api/v2/projects/")
        if method == "POST":
            self.project(payload["name"], instruction=payload["custom_instruction"])
            return {"success": True, "data": {"id": f"{self.name}-{payload['name']}"}}
        if not rest:
            return {"success": True, "data": list(self.projects.values())}
        found = next((p for p in self.projects.values() if p["id"] == rest.split("/")[0]), None)
        if found is None:
            return {"success": False, "data": {"code": "Not_Found"}}
        if method == "PUT":
            if self.refuses_put:
                return {"success": False, "data": {"code": "Forbidden"}}
            assert list(payload) == ["custom_instruction"]
            found["custom_instruction"] = payload["custom_instruction"]
            if self.loses_put:
                raise TransportError("the answer was lost")
            return {"success": True, "data": {"status": True}}
        if not rest.endswith("/files"):
            return {"success": True, "data": found}
        if found["files"] is None:
            return {"success": False, "data": {"code": "Internal"}}
        return {"success": True, "data": {"files": [
            {"file_id": f"{self.name}-f{n}", "name": name, "size": size} for n, (name, size) in enumerate(found["files"])]}}

    async def stream(self, path, payload, *, token=None):
        if self.replies and callable(self.replies[0]):
            script = self.replies[0]
            self.replies[0] = ""
            async for _ in super().stream(path, payload, token=token):
                pass
            async for chunk in script():
                yield chunk
            return
        async for chunk in super().stream(path, payload, token=token):
            yield chunk

    @property
    def sent(self) -> list[dict]:
        return [s["payload"] for s in self.called("stream")]

    @property
    def models(self) -> list[str]:
        return [p["model"] for p in self.sent]


def use(**changes) -> None:
    set_settings(Settings(**{"chat_title": "", "update_check": False, "project_header": True, "rotate": True} | changes))


def group(world, *groups: Group, off: tuple[str, ...] = ()) -> None:
    configs = [browser_account(i, label, port, enabled=i not in off) for i, label, port in
               ((ID_A, "one", 9301), (ID_B, "two", 9302), (ID_C, "three", 9303))]
    configure(*configs, groups=groups or (Group("office", (ID_A, ID_B), other_projects=True),))


@pytest.fixture
async def world(monkeypatch):
    use()
    monkeypatch.setattr(app_module, "PREFLIGHT_SECONDS", 30)                          # an error before output is an HTTP one
    fakes = {name: Qwen(name) for name in ("default", "a", "b", "c")}
    default = QwenClient(fakes["default"])
    app = app_module.create_app(backend_factory=lambda: default)
    it = SimpleNamespace(**fakes, app=app)
    group(it)
    for config in accounts.load().browser:
        account = RUNTIMES.web(config)
        account._client = QwenClient(fakes[{"one": "a", "two": "b", "three": "c"}[config.label]], account=account)
    async with local(app) as http:
        it.http = http
        yield it


def web(account_id: str):
    return RUNTIMES._web[account_id]


async def ask(world, *messages, stream=False, headers=None, **body):
    return await world.http.post(CHAT, headers=headers or {}, json={
        "model": "qwen4-max", "stream": stream, "messages": list(messages) or [HI], **body})


def said(reply) -> str:
    """The text of a good reply, stream or not."""
    assert reply.status_code == 200, reply.text
    if not reply.headers["content-type"].startswith("text/event-stream"):
        return reply.json()["choices"][0]["message"]["content"] or ""
    chunks = frames(reply.text)
    assert chunks[-1] == "[DONE]" and not any("error" in c for c in chunks[:-1]), reply.text
    roles = [c for c in chunks[:-1] if c.get("choices") and "role" in c["choices"][0]["delta"]]
    assert len(roles) == 1 and roles[0] is chunks[0]
    return "".join(c["choices"][0]["delta"].get("content") or "" for c in chunks[:-1] if c.get("choices"))


def error(reply) -> dict:
    if reply.status_code == 200:
        return next(c["error"] for c in frames(reply.text)[:-1] if "error" in c)
    return reply.json()["error"]


def row() -> dict:
    return eventlog.REQUESTS.recent()[0].as_dict()


def sends(columns: str) -> list[tuple]:
    SENDS.flush(10)
    with closing(sqlite3.connect(SENDS.path)) as db:
        return db.execute(f"SELECT {columns} FROM sends ORDER BY t").fetchall()


def talk(*turns: str) -> list[dict]:
    return [{"role": "user" if n % 2 == 0 else "assistant", "content": t} for n, t in enumerate(turns)]


# -- a limit moves the turn -----------------------------------------------------------------------------


@BOTH
@LIMITS
async def test_a_limit_is_answered_by_the_next_account_with_the_same_model(world, limit, event, code, stream, caplog):
    caplog.set_level(logging.INFO)
    use(fallback_models="qwen3.8-max")
    world.a.replies, world.b.replies = [limit()], [qwen_sse("from b")]
    reply = await ask(world, *talk("first", "answer", "second"), stream=stream)
    assert said(reply) == "from b"
    assert (world.a.models, world.b.models, world.default.calls) == (["qwen4-max"], ["qwen4-max"], [])
    assert "first" in world.b.prompts()[0] and "answer" in world.b.prompts()[0]      # the whole history
    assert world.b.sent[0]["chat_id"] == "b-chat-1" and not world.b.sent[0].get("parent_id")
    assert "a-chat" not in json.dumps(world.b.sent)
    # What a client and the person at the dashboard see of it.
    assert reply.headers["X-Qwen-Account"] == ID_B or stream
    final = frames(reply.text)[-2] if stream else reply.json()
    assert (final["qwen_account"], final["qwen_model"], final["conversation_id"]) == (ID_B, "qwen4-max", "b-chat-1")
    [move] = row()["moves"]
    assert (move["from"], move["to"], move["event"]) == (ID_A, ID_B, event) and 0 <= move["ms"] < 30_000
    assert set(move) == {"from", "to", "event", "ms"} and row()["account"] == ID_B and row()["switches"] == []
    health = (await world.http.get("/health")).json()["rotation"]
    assert (health["moves"], health["by_event"], health["last"]["to"]) == (1, {event: 1}, ID_B)
    [line] = [r for r in caplog.records if "the turn goes from" in r.message]
    assert line.levelno == logging.INFO and not [r for r in caplog.records if r.levelno >= logging.WARNING
                                                 and "goes from" in r.message]
    assert "second" not in line.message and "@" not in line.message
    assert sends("account, kind, outcome") == [(ID_A, "turn", code), (ID_B, "move", "ok")]


@BOTH
@LIMITS
async def test_the_conversation_stays_on_its_new_account_and_goes_on_in_its_chat(world, limit, event, code, stream):
    world.a.replies = [qwen_sse("one"), limit()]
    world.b.replies = [qwen_sse("two", rid="b1"), qwen_sse("three", rid="b2")]
    assert said(await ask(world, *talk("1"), stream=stream)) == "one"
    assert said(await ask(world, *talk("1", "one", "2"), stream=stream)) == "two"
    web(ID_A).usage.clear()                                                         # the first account works again
    assert said(await ask(world, *talk("1", "one", "2", "two", "3"), stream=stream)) == "three"
    assert len(world.a.sent) == 2 and [p["chat_id"] for p in world.b.sent] == ["b-chat-1"] * 2
    assert world.b.sent[1]["parent_id"] == "b1" and "one" not in world.b.prompts()[1]  # the new message alone
    assert not [c for c in world.a.calls if "DELETE" in str(c.args)] and CHATS.get("a-chat-1").account == ID_A
    assert "moves" not in row() and row()["account"] == ID_B
    world.a.replies = [qwen_sse("new")]
    assert said(await ask(world, *talk("another conversation"), stream=stream)) == "new"  # starts at the first account


@BOTH
@LIMITS
async def test_a_known_limit_costs_no_send(world, limit, event, code, stream):
    world.a.replies = [limit()]
    world.b.replies = [qwen_sse("b"), qwen_sse("b again")]
    await ask(world, stream=stream)
    assert said(await ask(world, *talk("other"), stream=stream)) == "b again"
    assert len(world.a.sent) == 1 and row()["moves"][0]["event"] == event
    assert sends("account, kind") == [(ID_A, "turn"), (ID_B, "move"), (ID_B, "turn")]


@BOTH
async def test_a_limit_met_when_the_chat_is_made_moves_the_turn_too(world, stream):
    async def refused(**kwargs):
        from qwen_proxy.errors import QuotaExhausted

        raise QuotaExhausted("You have reached the limit.", recovers_at=time.time() + 60)

    world.a.create_chat = refused
    world.b.replies = [qwen_sse("b")]
    assert said(await ask(world, stream=stream)) == "b" and world.a.sent == []


# -- after every account --------------------------------------------------------------------------------


@BOTH
async def test_when_every_account_is_out_of_the_model_the_backup_answers_once_in_the_old_chat(world, stream):
    use(fallback_models="qwen3.8-max")
    world.a.replies = [qwen_sse("one", rid="a1"), captured(soon_ms()), qwen_sse("weaker", rid="a2")]
    world.b.replies = [captured(soon_ms())]
    await ask(world, *talk("1"), stream=stream)
    reply = await ask(world, *talk("1", "one", "2"), stream=stream)
    assert said(reply) == "weaker"
    assert world.a.models == ["qwen4-max", "qwen4-max", "qwen3.8-max"] and world.b.models == ["qwen4-max"]
    assert world.a.sent[2]["chat_id"] == "a-chat-1"                                  # where the history is
    moves = [(m["from"], m["to"], m.get("backup")) for m in row()["moves"]]
    assert moves == [(ID_A, ID_B, None), (ID_B, ID_A, True)] and row()["account"] == ID_A
    final = frames(reply.text)[-2] if stream else reply.json()
    assert (final["qwen_account"], final["qwen_model"]) == (ID_A, "qwen3.8-max")
    # Both are known now: the backup answers at once, and nobody else is asked.
    world.a.replies = [qwen_sse("weaker again")]
    assert said(await ask(world, *talk("1", "one", "2", "weaker", "3"), stream=stream)) == "weaker again"
    assert world.a.models[3:] == ["qwen3.8-max"] and len(world.b.sent) == 1 and "moves" not in row()


@BOTH
@LIMITS
@pytest.mark.parametrize("first_back", ["a", "b"])
async def test_all_out_is_one_429_with_the_earliest_time(world, limit, event, code, first_back, stream):
    early, late = soon_ms(400), soon_ms(7000)
    world.a.replies, world.b.replies = ([limit(early)], [limit(late)]) if first_back == "a" else ([limit(late)], [limit(early)])
    for sent in (1, 1):                                                              # found now, then known
        reply = await ask(world, stream=stream)
        assert reply.status_code == 429 and error(reply)["code"] == code, reply.text
        assert 330 <= int(reply.headers["Retry-After"]) <= 401
        assert (len(world.a.sent), len(world.b.sent), world.default.calls) == (sent, sent, [])
    assert row()["account"] == ID_A


@BOTH
async def test_an_account_moved_to_that_fails_otherwise_tells_its_own_error(world, stream):
    """It happened to the turn, and unlike the limit it can be over at once: a client that asks again gets an answer."""
    use(refusal_retries=0)
    world.a.replies, world.b.replies = [chat_limit()], [UpstreamRejected("Bad words", status=400)] * 2
    reply = await ask(world, stream=stream)
    assert error(reply)["code"] == "upstream_error" and "Retry-After" not in reply.headers, reply.text
    world.b.replies = [qwen_sse("b")]
    assert said(await ask(world, stream=stream)) == "b" and len(world.a.sent) == 1


@BOTH
@pytest.mark.parametrize("why", ["signed out", "no chrome", "401", "no model"])
async def test_an_account_that_cannot_be_used_is_passed_over_and_the_limit_is_told(world, why, stream):
    group(world, Group("office", (ID_A, ID_B, ID_C), other_projects=True))
    world.a.replies = [chat_limit(), chat_limit()]
    if why == "signed out":
        world.b._logged_in = False
    elif why == "no chrome":
        world.b.up, world.b.start_error = False, TransportError("no browser found")
    elif why == "401":
        world.b.replies = [AuthError("expired", status=401)]
    else:
        web(ID_B).live.remember([{"id": "qwen3.8-max", "name": "x", "info": {}}])
    world.c.replies = [qwen_sse("c")]
    assert said(await ask(world, stream=stream)) == "c"
    assert [(m["from"], m["to"]) for m in row()["moves"]][-1][1] == ID_C
    assert len(world.b.sent) == int(why == "401")
    world.c._logged_in, world.c.up = False, True
    if why == "401":
        world.b.replies = [AuthError("expired", status=401)]
    reply = await ask(world, *talk("new"), stream=stream)
    assert reply.status_code == 429 and error(reply)["code"] == "quota_exhausted"


@BOTH
@pytest.mark.parametrize("rest", ["nobody", "a third", "a backup"])
@pytest.mark.parametrize("exc", [TransportError("the tab is gone"), QwenError("chats/new: HTTP 500", status=500)])
async def test_an_account_whose_chat_cannot_be_made_was_never_asked(world, rest, exc, stream):
    """0 posts there: the limit is what happened to the turn, and somebody else may still take it."""
    group(world, Group("office", (ID_A, ID_B, ID_C) if rest == "a third" else (ID_A, ID_B), other_projects=True))
    use(fallback_models="qwen3.8-max")
    tried = []

    async def broken(**kwargs):
        tried.append(kwargs["model"])
        raise exc

    world.b.create_chat = broken
    world.a.replies = [captured(soon_ms()) if rest == "a backup" else chat_limit(), qwen_sse("weaker")]
    world.c.replies = [qwen_sse("c")]
    reply = await ask(world, stream=stream)
    assert world.b.sent == [] and set(tried) == {"qwen4-max"}                         # no weaker model there either
    if rest == "nobody":
        assert reply.status_code == 429 and error(reply)["code"] == "quota_exhausted", reply.text
        assert int(reply.headers["Retry-After"]) > 0 and row()["account"] == ID_A
    else:
        assert said(reply) == ("c" if rest == "a third" else "weaker")
        assert world.a.models == (["qwen4-max"] if rest == "a third" else ["qwen4-max", "qwen3.8-max"])


@BOTH
async def test_when_the_sends_run_out_on_an_account_that_was_never_asked_the_limit_is_told(world, stream, monkeypatch):
    from qwen_proxy import fallback

    monkeypatch.setattr(fallback.SendBudget.__init__, "__defaults__", (2,))

    async def broken(**kwargs):
        raise TransportError("the tab is gone")

    world.b.create_chat = broken
    world.a.replies = [chat_limit()]
    reply = await ask(world, stream=stream)
    assert reply.status_code == 429 and error(reply)["code"] == "quota_exhausted", reply.text


@BOTH
async def test_one_request_makes_at_most_eight_sends_over_all_accounts(world, stream, monkeypatch):
    use(fallback_models="qwen3.8-max,qwen3.7-max,qwen3.6-max,qwen3.5-max")
    monkeypatch.setattr(QwenClient, "retry_delay", 0, raising=False)
    group(world, Group("office", (ID_A, ID_B, ID_C), other_projects=True))
    for name in "abc":
        client = web({"a": ID_A, "b": ID_B, "c": ID_C}[name])._client
        client.retry_delay = 0
    from qwen_proxy.errors import RateLimited

    slow = RateLimited("slow down", status=429)
    world.a.replies = [slow, slow, captured(soon_ms())]
    world.b.replies = [slow, slow, captured(soon_ms())]
    world.c.replies = [slow, captured(soon_ms()), *[slow] * 9]
    reply = await ask(world, stream=stream)
    assert reply.status_code == 429, reply.text
    assert len(world.a.sent) + len(world.b.sent) + len(world.c.sent) == 8


# -- nothing of the reply may have gone out ---------------------------------------------------------------


def then_limit(kind: str) -> str:
    phase = {"reasoning": "think", "content": "answer"}[kind]
    delta = {"role": "assistant", "content": "part of it", "phase": phase}
    return created("r") + f"data: {json.dumps({'choices': [{'delta': delta}], 'response_id': 'r'})}\n\n" + \
        chat_limit().split("\n\n", 1)[1]


@BOTH
@pytest.mark.parametrize("kind", ["reasoning", "content"])
async def test_once_part_of_the_reply_came_the_turn_stays_and_the_next_one_moves(world, kind, stream):
    use(refusal_detect="off")
    world.a.replies, world.b.replies = [then_limit(kind)], [qwen_sse("b")]
    reply = await ask(world, stream=stream)
    assert error(reply)["code"] == "quota_exhausted" and world.b.sent == [], reply.text
    assert "moves" not in row()
    assert said(await ask(world, stream=stream)) == "b" and len(world.a.sent) == 1


async def test_a_stream_that_only_said_keep_alive_can_still_move_and_gets_its_role_from_the_answer(world, monkeypatch):
    monkeypatch.setattr(app_module, "PREFLIGHT_SECONDS", 0.02)
    monkeypatch.setattr(app_module, "HEARTBEAT_SECONDS", 0.02)

    async def late():
        await asyncio.sleep(0.3)
        yield chat_limit()

    world.a.replies, world.b.replies = [late], [qwen_sse("b")]
    reply = await ask(world, stream=True)
    assert said(reply) == "b" and reply.text.startswith(": keep-alive\n\n")
    assert reply.text.index('"role"') > reply.text.rindex(": keep-alive")           # no role before the account is known
    assert reply.headers["X-Qwen-Account"] == ID_A                                   # at the start, as with the model
    assert frames(reply.text)[-2]["qwen_account"] == ID_B
    world.a.replies, world.b.replies = [], [chat_limit()]
    web(ID_A).usage.clear()
    world.a.replies = [late]
    reply = await ask(world, *talk("x"), stream=True)
    assert error(reply)["code"] == "quota_exhausted" and '"role"' not in reply.text


def driven(*scripts):
    """A Moving over the real accounts whose turn on each is one of ``scripts``: what a backend may do and ours does not."""
    chosen = RUNTIMES.of_group(accounts.load(), accounts.load().groups[0])
    log, waiting = [], list(scripts)

    async def prepare(member, answering, home, carried):
        log.append(f"prepare {member.label}")
        return moving.Prepared(None, None, request(), False, SimpleNamespace(account=None))

    def request():
        return ChatRequest("qwen4-max", [HI])

    async def run(ready):
        number = len(scripts) - len(waiting)
        try:
            for item in waiting.pop(0):
                if isinstance(item, BaseException):
                    raise item
                yield item
        finally:
            log.append(f"closed {number}")

    turn = moving.Moving(chosen, moving.web_rules(chosen), Ask("qwen4-max"), [HI], request, prepare, run,
                         lambda account: None)
    return turn, log


async def test_an_error_event_before_anything_else_moves_and_the_first_attempt_ends_before_the_next(world):
    quota = QuotaExhausted("limit", recovers_at=time.time() + 60)
    turn, log = driven([ErrorEvent(quota), ContentEvent("never")], [ContentEvent("b")])
    await turn.begin()
    assert await collect(turn.events()) == [ContentEvent("b")]
    assert log == ["prepare one", "closed 0", "prepare two", "closed 1"]


@pytest.mark.parametrize("late", [lambda e: ErrorEvent(e), lambda e: e], ids=["event", "raised"])
@pytest.mark.parametrize("first", [ReasoningEvent("t"), ContentEvent("c"), ToolCallsEvent([])], ids=["reasoning", "content", "calls"])
async def test_whatever_comes_after_the_first_event_the_turn_stays(world, first, late):
    quota = QuotaExhausted("limit", recovers_at=time.time() + 60)
    turn, log = driven([first, late(quota)], [ContentEvent("b")])
    await turn.begin()
    seen = []
    try:
        async for event in turn.events():
            seen.append(event)
    except QuotaExhausted as exc:
        seen.append(ErrorEvent(exc))
    assert seen == [first, ErrorEvent(quota)] and log == ["prepare one", "closed 0"]


@BOTH
@pytest.mark.parametrize("empty", ["reasoning only", "nothing at all"])
async def test_a_web_turn_in_a_stream_qwen_code_began_does_not_move(world, fake, code, empty, stream):  # noqa: F811
    """Its role chunk, and its thinking, are part of a reply. Not streamed, nothing went out, and the turn moves."""
    use(code_mode="prefer")
    group(world, Group("office", (ID_A, ID_B), code=(DEFAULT,), other_projects=True))
    fake.chat = [stream_of(empty_raw(empty)), stream_of(empty_raw(empty))]
    world.a.replies, world.b.replies = [chat_limit()], [qwen_sse("b")]
    reply = await ask(world, stream=stream)
    if stream:
        assert error(reply)["code"] == "quota_exhausted" and world.b.calls == [], reply.text
    else:
        assert said(reply) == "b"


# -- what never moves -----------------------------------------------------------------------------------


@BOTH
@pytest.mark.parametrize("how", ["account", "account and group", "conversation", "parent", "files", "chat type", "key",
                                 "elsewhere", "no group", "event off", "alone", "off"])
async def test_what_never_moves(world, how, stream):
    headers, body, qwen = {}, {}, world.a
    if how.startswith("account"):
        headers = {"X-Qwen-Account": "one"} | ({"X-Qwen-Group": "office"} if "group" in how else {})
    elif how == "conversation":
        world.a.replies = [qwen_sse("a", rid="a1")]
        await ask(world)
        body = {"conversation_id": "a-chat-1", "parent_id": "a1"}
    elif how == "parent":
        body = {"parent_id": "a1"}
    elif how == "files":
        body = {"files": [{"id": "f", "type": "file", "name": "x", "url": "https://x.example/f"}]}
    elif how == "chat type":
        body = {"chat_type": "deep_research"}
    elif how == "key":
        qwen, headers = world.default, {"Authorization": f"Bearer {jwt()}"}
        group(world, Group("office", (DEFAULT, ID_B), other_projects=True))
    elif how == "elsewhere":
        qwen = world.default
        group(world, Group("office", (DEFAULT, ID_B), other_projects=True))
        world.http = local(world.app, client=("192.168.1.9", 5))
        use(host="0.0.0.0")
    elif how == "no group":
        qwen = world.default
        group(world, Group("office", (ID_A, ID_B), projects=("work",)))
    elif how == "event off":
        use(rotate_on="model_limit")
    elif how == "alone":
        group(world, off=(ID_B,))
    else:
        use(rotate=False)
    qwen.replies = [chat_limit()]
    reply = await ask(world, stream=stream, headers=headers, **body)
    if how == "elsewhere" and reply.status_code == 403:
        pytest.skip("the guard refuses this caller")
    assert error(reply)["code"] == "quota_exhausted", reply.text
    assert world.b.calls == [] and "moves" not in row() and len(qwen.sent) == 1 + (how == "conversation")
    if how != "event off":
        assert "X-Qwen-Account" not in reply.headers
        qwen.replies = [qwen_sse("fine")]
        for account in RUNTIMES._web.values():
            account.usage.clear()
        again = await ask(world, stream=stream, headers=headers, **body)
        assert said(again) == "fine" and "qwen_account" not in again.text and "X-Qwen-Account" not in again.headers
    if how == "elsewhere":
        assert "office" not in reply.text and "two" not in reply.text and ID_B not in reply.text


@BOTH
async def test_off_leaves_no_trace(world, stream):
    use(rotate=False)
    world.a.replies = [qwen_sse("a")]
    reply = await ask(world, stream=stream)
    assert said(reply) == "a" and "X-Qwen-Account" not in reply.headers and "qwen_account" not in reply.text
    assert "moves" not in row() and "rotation" not in (await world.http.get("/health")).json() and len(moving.HOMES) == 0


# -- files ---------------------------------------------------------------------------------------------


@BOTH
async def test_the_clients_files_are_uploaded_again_where_the_turn_goes(world, stream):
    world.a.replies, world.b.replies = [chat_limit()], [qwen_sse("b")]
    question = {"role": "user", "content": [{"type": "text", "text": "what is it"}, file_part()]}
    assert said(await ask(world, question, stream=stream)) == "b"
    assert puts(world.a) == puts(world.b) == [PDF] and len(sent_files(world.b)) == 1


@BOTH
async def test_the_upload_limit_moves_only_a_turn_that_cannot_do_without(world, stream):
    world.a.json_routes[STS] = Uploads()
    world.a.replies = [qwen_sse("as text")]
    text = {"role": "user", "content": [{"type": "text", "text": "read"}, text_part()]}
    assert said(await ask(world, text, stream=stream)) == "as text" and world.b.calls == []
    world.b.replies = [qwen_sse("b"), qwen_sse("b2")]
    pdf = {"role": "user", "content": [{"type": "text", "text": "read"}, file_part()]}
    for answer in ("b", "b2"):                                                       # refused now, then known
        assert said(await ask(world, pdf, stream=stream)) == answer
        assert row()["moves"][0]["event"] == "upload_limit"
    assert len(world.a.sent) == 1 and len(puts(world.b)) == 2
    world.a.replies = [qwen_sse("still as text")]                                    # the known limit moves no other turn
    assert said(await ask(world, text | {"content": [*text["content"], {"type": "text", "text": "now"}]},
                          stream=stream)) == "still as text"
    world.b.json_routes[STS] = Uploads(answer=refusal(2))
    reply = await ask(world, pdf, stream=stream)
    assert reply.status_code == 429 and error(reply)["code"] == "upload_quota_exhausted"
    assert int(reply.headers["Retry-After"]) <= 2 * 3600 and len(world.b.sent) == 2


@BOTH
@pytest.mark.parametrize("why", ["limit", "limit known", "too many"])
async def test_a_file_the_other_account_cannot_have_keeps_the_turn(world, why, stream):
    """In the old chat the file is there; the answer of an account without it would be about another conversation."""
    files = [file_part(f"{n}.pdf", PDF + bytes([n])) for n in range(11 if why == "too many" else 1)]
    old = [{"role": "user", "content": [{"type": "text", "text": f"file {n}"}, f]} for n, f in enumerate(files)]
    messages = [m for q in old for m in (q, {"role": "assistant", "content": "ok"})] + [HI]
    if why != "too many":
        world.b.json_routes[STS] = Uploads()
    if why == "limit known":
        world.b.replies = [qwen_sse("x")]
        pdf = {"role": "user", "content": [file_part("z.pdf"), {"type": "text", "text": "z"}]}
        await ask(world, pdf, headers={"X-Qwen-Account": "two"})
    before = len(world.b.sent)
    world.a.replies = [chat_limit()]
    reply = await ask(world, *messages, stream=stream)
    assert reply.status_code == 429 and error(reply)["code"] in ("quota_exhausted", "upload_quota_exhausted"), reply.text
    assert len(world.b.sent) == before and len(world.a.sent) == 1
    assert ("moves" in row()) is (why != "limit known")                              # what is known is not tried


# -- the size ------------------------------------------------------------------------------------------


@BOTH
@pytest.mark.parametrize("backup", ["", "qwen3.8-max"])
async def test_a_history_too_long_for_the_other_account_stays(world, backup, stream, monkeypatch):
    use(fallback_models=backup)
    web(ID_B).live.remember([{"id": "qwen4-max", "info": {"meta": {"max_context_length": 1}}}])
    real = model_info.reuse_limit
    monkeypatch.setattr(model_info, "reuse_limit", lambda model, entry, **more: 3000 if entry else real(model, entry, **more))
    history = talk("x" * 5000, "one", "2")
    world.a.replies = [qwen_sse("one"), captured(soon_ms()), *([qwen_sse("weaker")] if backup else [])]
    await ask(world, *history[:1], stream=stream)
    reply = await ask(world, *history, stream=stream)
    assert world.b.calls == []
    if backup:
        assert said(reply) == "weaker" and world.a.sent[-1]["chat_id"] == "a-chat-1"
    else:
        assert reply.status_code == 429 and error(reply)["code"] == "model_quota_exhausted"
        assert "two cannot take a conversation this long" in error(reply)["message"]


def small(world, monkeypatch, cap: int) -> None:
    """Account two's model is sent at most ``cap`` characters."""
    web(ID_B).live.remember([{"id": "qwen4-max", "info": {"meta": {"max_context_length": 1}}}])
    real = model_info.reuse_limit
    monkeypatch.setattr(model_info, "reuse_limit", lambda model, entry, **more: cap if entry else real(model, entry, **more))


@BOTH
@pytest.mark.parametrize("what", ["system", "tools", "instruction there", "instruction along", "history"])
async def test_the_whole_prompt_must_fit_where_it_goes(world, what, stream, monkeypatch):
    """Measured on what would be sent: at exactly that size it goes, one character less and it stays."""
    use(projects_allowed=("work",))
    body, headers, messages = {}, {}, [HI]
    if what == "system":
        messages = [{"role": "system", "content": "RULES " * 400}, HI]
    elif what == "tools":
        body = {"tools": [{**LOOKUP, "function": {**LOOKUP["function"], "description": "finds it " * 300}}]}
    elif what == "history":
        messages = talk("first " * 400, "one", "2")
    else:
        headers = WORK
        world.a.project("work", instruction="Speak Latin. " * 150)
        world.b.project("work", instruction="Speak Latin. " * 150 if "there" in what else "Speak Greek. " * 10)
    world.a.replies, world.b.replies = [chat_limit()], [qwen_sse("b")]
    assert said(await ask(world, *messages, headers=headers, stream=stream, **body)) == "b"
    size = model_info.prompt_chars(world.b.prompts()[0])
    assert size > 1500 or what == "instruction there"
    if headers:
        size += model_info.prompt_chars(world.b.projects["work"]["custom_instruction"])
    for cap, moves in ((size, True), (size - 1, False)):
        small(world, monkeypatch, cap)
        web(ID_B).cache.clear()
        before = len(world.b.sent)
        world.b.replies = [qwen_sse("b")]
        reply = await ask(world, *messages, headers=headers, stream=stream, **body)
        if moves:
            assert said(reply) == "b"
        else:
            assert reply.status_code == 429 and "two cannot take a conversation this long" in error(reply)["message"]
            assert not row().get("moves")                                             # known before it went there
        assert len(world.b.sent) == before + moves


@BOTH
async def test_text_files_that_go_into_the_prompt_count_there(world, stream, monkeypatch):
    """More text files than Qwen takes at once are written into the prompt: known only when the turn is prepared."""
    from qwen_proxy.attachments import MAX_DOCUMENTS

    files = [text_part(f"{n}.txt", f"line {n} ".encode() * 300) for n in range(MAX_DOCUMENTS + 3)]
    one, two = ({"role": "user", "content": [{"type": "text", "text": "read"}, *part]} for part in (files[:4], files[4:]))
    small(world, monkeypatch, 3000)
    world.a.replies = [chat_limit()]
    reply = await ask(world, one, {"role": "assistant", "content": "ok"}, two, stream=stream)
    assert reply.status_code == 429 and world.b.sent == [], reply.text


@BOTH
async def test_a_large_tool_result_counts_as_the_preview_that_is_sent(world, stream, monkeypatch):
    small(world, monkeypatch, 12_000)
    calls = [{"id": "c1", "type": "function", "function": {"name": "lookup", "arguments": "{}"}}]
    messages = [HI, {"role": "assistant", "content": None, "tool_calls": calls},
                {"role": "tool", "tool_call_id": "c1", "content": "row " * 20_000}]
    world.a.replies, world.b.replies = [chat_limit()], [qwen_sse("b")]
    assert said(await ask(world, *messages, tools=[LOOKUP], stream=stream)) == "b"
    assert len(world.b.prompts()[0]) < 12_000


# -- projects ------------------------------------------------------------------------------------------


@BOTH
@pytest.mark.parametrize("known", [False, True])
@pytest.mark.parametrize("there", ["missing", "same", "empty", "other instruction"])
async def test_the_project_is_found_or_made_by_name_with_its_instruction(world, there, known, stream):
    use(projects_allowed=("work",))
    world.a.project("work", instruction="Speak Latin.")
    if there != "missing":
        world.b.project("work", instruction={"same": "Speak Latin.\n", "empty": " "}.get(there, "Speak Greek."))
    world.a.replies, world.b.replies = [chat_limit()], [qwen_sse("b"), qwen_sse("b")]
    assert said(await ask(world, headers=WORK, stream=stream)) == "b"
    if known:
        assert said(await ask(world, *talk("again"), headers=WORK, stream=stream)) == "b"
    assert {c["project_id"] for c in world.b.called("create_chat")} == {"b-work"}
    assert [c["project_id"] for c in world.a.called("create_chat")] == ["a-work"]
    want = "Speak Greek." if there == "other instruction" else "Speak Latin."
    assert world.b.projects["work"]["custom_instruction"].strip() == want            # one of its own is never overwritten
    for prompt in world.b.prompts():
        assert prompt.count("Speak Latin.") == (there == "other instruction") and "Speak Greek." not in prompt
    says = {"missing": "created", "same": None, "empty": "instruction filled in",
            "other instruction": "another instruction, the first one goes along"}[there]
    assert row()["moves"][0].get("project") == (None if known and there in ("missing", "empty") else says)
    assert row()["project"] == "work" and CHATS.get("b-chat-1").project == "work"


@BOTH
@pytest.mark.parametrize("why", ["next message", "new chat", "rejected"])
async def test_the_first_projects_instruction_stays_with_the_conversation_and_is_never_there_twice(world, why, stream):
    use(projects_allowed=("work",))
    world.a.project("work", instruction="Speak Latin.")
    world.b.project("work", instruction="Speak Greek.")
    world.a.replies, world.b.replies = [chat_limit()], [qwen_sse("two", rid="b1"), qwen_sse("three", rid="b2")]
    assert said(await ask(world, *talk("1"), headers=WORK, stream=stream)) == "two"
    [prompt] = world.b.prompts()
    assert prompt.count("Speak Latin.") == 1 and prompt.startswith("[System]\nSpeak Latin.")
    if why == "new chat":
        web(ID_B).cache.clear()
    elif why == "rejected":
        world.b.replies = [UpstreamRejected("no such parent", status=400), qwen_sse("three", rid="b2")]
    assert said(await ask(world, *talk("1", "two", "3"), headers=WORK, stream=stream)) == "three"
    last = world.b.sent[-1]
    assert last["chat_id"] == ("b-chat-1" if why == "next message" else "b-chat-2")
    assert world.b.prompts()[-1].count("Speak Latin.") == (why != "next message")     # once in every chat
    assert len(world.a.sent) == 1 and world.b.projects["work"]["custom_instruction"] == "Speak Greek."
    world.b.replies = [qwen_sse("other")]
    web(ID_A).usage.clear()
    world.a.replies = [qwen_sse("a")]
    assert said(await ask(world, *talk("something else"), headers=WORK, stream=stream)) == "a"
    assert "Speak Latin." not in world.a.prompts()[-1]                                # its project says it there


@BOTH
async def test_a_second_move_brings_the_first_projects_instruction_not_the_second_ones(world, stream):
    use(projects_allowed=("work",))
    group(world, Group("office", (ID_A, ID_B, ID_C), projects=("work",)))
    world.a.project("work", instruction="Speak Latin.")
    world.b.project("work", instruction="Speak Greek.")
    world.c.project("work")
    world.a.replies, world.b.replies, world.c.replies = [chat_limit()], [qwen_sse("two"), chat_limit()], [qwen_sse("four")]
    await ask(world, *talk("1"), headers=WORK, stream=stream)
    assert said(await ask(world, *talk("1", "two", "3"), headers=WORK, stream=stream)) == "four"
    assert world.c.projects["work"]["custom_instruction"] == "Speak Latin."
    assert "Speak" not in world.c.prompts()[0]
    assert row()["moves"][0]["project"] == "instruction filled in"


@BOTH
async def test_an_instruction_that_cannot_be_filled_in_goes_along(world, stream, caplog):
    use(projects_allowed=("work",))
    world.a.project("work", instruction="Speak Latin.")
    world.b.project("work")
    world.b.refuses_put = True
    world.a.replies, world.b.replies = [chat_limit()], [qwen_sse("b")]
    assert said(await ask(world, headers=WORK, stream=stream)) == "b"
    assert world.b.prompts()[0].count("Speak Latin.") == 1 and world.b.projects["work"]["custom_instruction"] == ""
    assert row()["moves"][0]["project"] == "no instruction, the first one goes along" and "setting it failed" in caplog.text
    assert "Speak Latin." not in caplog.text


@BOTH
async def test_an_instruction_that_was_filled_in_although_the_answer_was_lost_is_not_there_twice(world, stream):
    use(projects_allowed=("work",))
    world.a.project("work", instruction="Speak Latin.")
    world.b.project("work")
    world.b.loses_put = True
    world.a.replies, world.b.replies = [chat_limit()], [qwen_sse("b")]
    assert said(await ask(world, headers=WORK, stream=stream)) == "b"
    assert world.b.projects["work"]["custom_instruction"] == "Speak Latin." and "Speak" not in world.b.prompts()[0]


@BOTH
async def test_the_first_projects_instruction_is_in_the_new_chat_after_a_summary_too(world, stream):
    use(projects_allowed=("work",), reuse_max_chars=2000, rollover="summary")
    world.a.project("work", instruction="Speak Latin.")
    world.b.project("work", instruction="Speak Greek.")
    long = "word " * 500
    world.a.replies = [chat_limit()]
    world.b.replies = [qwen_sse("two", rid="b1"), qwen_sse("SUMMARY " * 60, rid="b2"), qwen_sse("three", rid="b3")]
    assert said(await ask(world, *talk(long), headers=WORK, stream=stream)) == "two"
    assert said(await ask(world, *talk(long, "two", "3"), headers=WORK, stream=stream)) == "three"
    assert [s["chat_id"] for s in world.b.sent] == ["b-chat-1", "b-chat-1", "b-chat-2"]
    assert [p.count("Speak Latin.") for p in world.b.prompts()] == [1, 0, 1]


@BOTH
async def test_a_project_with_an_instruction_only_there_is_said(world, stream):
    use(projects_allowed=("work",))
    world.a.project("work")
    world.b.project("work", instruction="Speak Greek.", files=1)
    world.a.replies, world.b.replies = [chat_limit()], [qwen_sse("b")]
    assert said(await ask(world, headers=WORK, stream=stream)) == "b"
    assert row()["moves"][0]["project"] == "1 more file(s); an instruction of its own"
    assert world.b.projects["work"]["custom_instruction"] == "Speak Greek."


@BOTH
@pytest.mark.parametrize("style", ["labeled", "user"])
async def test_the_instruction_goes_along_in_both_prompt_styles_and_with_a_system_prompt(world, style, stream):
    use(projects_allowed=("work",), prompt_style=style)
    world.a.project("work", instruction="Speak Latin.")
    world.b.project("work", instruction="Speak Greek.")
    world.a.replies, world.b.replies = [chat_limit()], [qwen_sse("two", rid="b1"), qwen_sse("three", rid="b2")]
    system = {"role": "system", "content": "Be brief."}
    assert said(await ask(world, system, *talk("1"), headers=WORK, stream=stream, tools=[LOOKUP])) == "two"
    prompt = world.b.prompts()[0]
    assert prompt.count("Speak Latin.") == prompt.count("Be brief.") == 1
    assert prompt.index("Speak Latin.") < prompt.index("Be brief.")
    assert said(await ask(world, system, *talk("1", "two", "3"), headers=WORK, stream=stream, tools=[LOOKUP])) == "three"
    assert world.b.sent[1]["chat_id"] == "b-chat-1" and "Speak Latin." not in world.b.prompts()[1]


@BOTH
@pytest.mark.parametrize("there", ["missing", "fewer", "unknown", "another name", "another size", "without sizes"])
async def test_a_project_whose_files_the_other_account_lacks_does_not_go_there(world, there, stream, caplog):
    use(projects_allowed=("work",))
    world.a.project("work", files=2)
    if there != "missing":
        world.b.project("work", files={
            "fewer": 1, "unknown": None, "another name": [("0.txt", 100), ("other.txt", 101)],
            "another size": [("0.txt", 100), ("1.txt", 999)], "without sizes": [("0.txt", None), ("1.txt", None)]}[there])
    world.a.replies = [chat_limit()]
    for _ in range(2):
        reply = await ask(world, headers=WORK, stream=stream)
        assert reply.status_code == 429 and error(reply)["code"] == "quota_exhausted", reply.text
    assert world.b.sent == [] and ("work" in world.b.projects) is (there != "missing")
    [line] = [r.message for r in caplog.records if r.levelno == logging.WARNING and "file(s) that account" in r.message]
    assert "project work" in line and "two" in line
    world.b.project("work", files=2)
    web(ID_B).projects.clear()
    world.b.replies = [qwen_sse("b")]
    assert said(await ask(world, headers=WORK, stream=stream)) == "b"


@BOTH
async def test_what_a_project_holds_must_be_known(world, stream):
    use(projects_allowed=("work",))
    world.a.project("work", files=None)
    world.a.replies = [chat_limit()]
    assert (await ask(world, headers=WORK, stream=stream)).status_code == 429 and world.b.sent == []


@BOTH
async def test_a_pinned_project_id_never_goes_to_another_login(world, stream):
    use(project_id="a-work", project="work")
    world.a.project("work")
    world.b.project("work")
    world.a.replies = [chat_limit()]
    assert (await ask(world, stream=stream)).status_code == 429
    assert world.b.sent == [] and world.b.called("create_chat") == [] and "a-work" not in str(world.b.calls)


@BOTH
async def test_a_prompts_project_that_is_missing_there_is_not_answered_in_the_default_one(world, stream):
    use(project_from_prompt=True, project="general")
    group(world, Group("office", (ID_A, ID_B), projects=("work", "general")))
    world.a.project("work")
    world.b.project("general")
    system = {"role": "system", "content": "Project directory: D:/code/work"}
    world.a.replies = [chat_limit()]
    assert (await ask(world, system, HI, stream=stream)).status_code == 429 and world.b.sent == []
    world.b.project("work")
    web(ID_B).projects.clear()
    world.b.replies = [qwen_sse("b")]
    assert said(await ask(world, system, HI, stream=stream)) == "b"
    assert world.b.called("create_chat")[0]["project_id"] == "b-work"


@BOTH
@pytest.mark.parametrize("default_in", ["the group", "another group"])
async def test_a_prompts_project_that_exists_nowhere_means_the_same_on_both_accounts(world, default_in, stream):
    """The fallback is the one of a turn that does not move: the default project, but not outside its group."""
    use(project_from_prompt=True, project="general")
    inside = default_in == "the group"
    group(world, Group("office", (ID_A, ID_B), projects=("nowhere", *(("general",) if inside else ()))),
          *(() if inside else (Group("private", (ID_C,), projects=("general",)),)))
    world.a.project("general")
    world.b.project("general")
    system = {"role": "system", "content": "Project directory: D:/code/nowhere"}
    world.a.replies, world.b.replies = [chat_limit()], [qwen_sse("b")]
    assert said(await ask(world, system, HI, stream=stream)) == "b"
    projects = [q.called("create_chat")[0]["project_id"] for q in (world.a, world.b)]
    assert projects == (["a-general", "b-general"] if inside else [None, None])


# -- several requests ------------------------------------------------------------------------------------


@BOTH
async def test_a_client_that_leaves_between_two_accounts_leaves_nothing_behind(world, stream):
    there, go_on = asyncio.Event(), asyncio.Event()

    async def slow(**kwargs):
        there.set()
        await go_on.wait()
        return True

    world.b.logged_in = slow
    world.a.replies = [chat_limit()]
    asking = asyncio.ensure_future(ask(world, stream=stream))
    await asyncio.wait_for(there.wait(), 10)
    assert web(ID_A).turns.health()["active"] == 0                                   # the first one's slot is free
    asking.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asking
    assert world.b.sent == [] and len(moving.HOMES) == 0 and moving.MOVES.moves == 0
    assert web(ID_B).turns.health()["active"] == 0
    del world.b.logged_in
    world.b.replies = [qwen_sse("b")]
    assert said(await ask(world)) == "b"


async def test_a_move_leaves_another_running_request_of_the_conversation_alone(world):
    begun, go_on = asyncio.Event(), asyncio.Event()

    async def slowly():
        text = qwen_sse("slow", "ly", rid="a2")
        yield text[:len(text) // 2]
        begun.set()
        await go_on.wait()
        yield text[len(text) // 2:]

    world.a.replies = [qwen_sse("one", rid="a1"), slowly, chat_limit()]
    world.b.replies = [qwen_sse("moved")]
    await ask(world, *talk("1"))
    first = asyncio.ensure_future(ask(world, *talk("1", "one", "2")))
    await asyncio.wait_for(begun.wait(), 10)
    assert said(await ask(world, *talk("1", "one", "3"))) == "moved"
    go_on.set()
    assert said(await first) == "slowly"
    assert [r.account for r in eventlog.REQUESTS.recent()[:2]] == [ID_A, ID_B]
    assert web(ID_A).usage.chat()["exhausted"] is True                               # the older turn does not end the limit
    world.b.replies = [qwen_sse("still b")]
    assert said(await ask(world, *talk("1", "one", "3", "moved", "4"))) == "still b"


@BOTH
async def test_the_same_history_in_two_groups_has_two_accounts(world, stream):
    use(projects_allowed=("work", "home"))
    group(world, Group("office", (ID_A, ID_B), projects=("work",)), Group("private", (DEFAULT, ID_C), projects=("home",)))
    history = talk("1", "same", "2")
    world.a.replies, world.b.replies = [chat_limit()], [qwen_sse("same"), qwen_sse("b")]
    world.default.replies, world.c.replies = [qwen_sse("same"), qwen_sse("default")], []
    for name in ("work", "home"):
        assert said(await ask(world, *history[:1], headers={"X-Qwen-Project": name}, stream=stream)) == "same"
    web(ID_A).usage.clear()
    for name, answer in (("work", "b"), ("home", "default")):
        assert said(await ask(world, *history, headers={"X-Qwen-Project": name}, stream=stream)) == answer
    assert world.c.sent == [] and len(world.a.sent) == 1


# -- everything the turn leaves behind is the right account's -----------------------------------------------


@BOTH
async def test_titles_records_limits_and_the_log_belong_to_the_account_that_did_it(world, stream, caplog):
    caplog.set_level(logging.INFO)
    use(chat_title="{first}")
    seen = []

    def noted(qwen, reply):
        async def script():
            summary = eventlog.current()
            seen.append((qwen.name, summary.account, eventlog.timings.current().sending.fields["account"]))
            yield reply

        return script

    world.a.replies, world.b.replies = [noted(world.a, chat_limit())], [noted(world.b, qwen_sse("b"))]
    assert said(await ask(world, *talk("what it is about"), stream=stream)) == "b"
    assert seen == [("a", ID_A, ID_A), ("b", ID_B, ID_B)]
    for _ in range(100):
        if any("chats/b-chat-1" in str(c.args) for c in world.b.calls):
            break
        await asyncio.sleep(0.01)
    assert any("chats/b-chat-1" in str(c.args) for c in world.b.calls)
    assert not any("b-chat" in str(c.args) for c in world.a.calls) and not any("a-chat" in str(c.args) for c in world.b.calls)
    assert (CHATS.get("a-chat-1").account, CHATS.get("b-chat-1").account) == (ID_A, ID_B)
    assert web(ID_A).usage.chat()["exhausted"] and not web(ID_B).usage.chat()["exhausted"] and not USAGE.chat()["exhausted"]
    [line] = [r.message for r in caplog.records if r.message.startswith("timing ")]
    assert f"account two ({ID_B}), moves 1" in line and "attempts 2" in line
    timing = row()["timing"]
    assert timing["retry_ms"] + timing["first_byte_ms"] <= timing["total_ms"]


@BOTH
async def test_the_default_account_is_one_of_a_group_and_never_a_guest(world, stream):
    group(world, Group("office", (ID_A, DEFAULT), other_projects=True))
    world.a.replies = [chat_limit()]
    world.default._logged_in = False
    assert (await ask(world, stream=stream)).status_code == 429 and world.default.sent == []
    world.default._logged_in = True
    world.default.replies = [qwen_sse("default")]
    reply = await ask(world, stream=stream)
    assert said(reply) == "default" and row()["account"] == DEFAULT and CHATS.get("default-chat-1").account is None


@BOTH
async def test_a_stall_on_the_account_moved_to_stays_a_stall(world, stream):
    from qwen_proxy.errors import UpstreamStalled

    world.a.replies = [chat_limit()]
    world.b.replies = [UpstreamStalled("no output"), UpstreamStalled("no output")]
    reply = await ask(world, stream=stream)
    assert error(reply)["code"] != "quota_exhausted" and len(world.b.sent) == 2


@BOTH
@pytest.mark.parametrize("exc", [TransportError("lost"), QwenError("x", status=500)])
async def test_a_first_account_that_only_fails_moves_nothing(world, exc, stream):
    world.a.replies = [exc] * 3
    reply = await ask(world, stream=stream)
    assert reply.status_code == 502 or reply.status_code == 503, reply.text
    assert world.b.calls == []


async def test_a_rolled_over_conversation_does_not_send_its_summary_question_elsewhere(world):
    """The summary is asked with any model that has quota: ``hold`` is for the turn itself."""
    use(fallback_models="qwen3.8-max", reuse_max_chars=2000, rollover="summary")
    long = "word " * 500
    world.a.replies = [qwen_sse("one", rid="a1"), captured(soon_ms()), qwen_sse("S " * 300, rid="a2")]
    world.b.replies = [qwen_sse("b")]
    await ask(world, *talk(long))
    reply = await ask(world, *talk(long, "one", "2"))
    assert said(reply) == "b" and world.a.models[:3] == ["qwen4-max", "qwen4-max", "qwen3.8-max"]


async def test_a_chrome_that_does_not_run_is_said_so(monkeypatch):
    """The real BrowserTransport.running over fake Chromes."""
    from qwen_proxy import cdp
    from qwen_proxy.browser import BrowserTransport

    fast_browsers(monkeypatch)
    answers = [None, {"Browser": "Chrome"}]

    async def probe(port):
        return answers.pop(0)

    monkeypatch.setattr(cdp, "probe", probe)
    monkeypatch.setattr(cdp, "launch_chrome", lambda *a, **k: pytest.fail("a Chrome was started"))
    transport = BrowserTransport(Settings(), port=9399)
    assert [await transport.running(), await transport.running()] == [False, True]


async def test_two_tools_calls_are_part_of_the_reply(world):
    call = json.dumps({"tool_calls": [{"name": "lookup", "arguments": {"q": "x"}}]})
    world.a.replies, world.b.replies = [chat_limit()], [qwen_sse(call)]
    reply = await ask(world, tools=[LOOKUP])
    assert reply.json()["choices"][0]["finish_reason"] == "tool_calls" and reply.json()["qwen_account"] == ID_B
