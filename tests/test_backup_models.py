"""Integration of model_info, fallback, refusals, the same-chat undo and the concurrency limit.

End to end through the real app (server.app), chat cache and QwenClient, faked only at the Transport:
FakeQwen answers each completion with the next scripted Qwen v2 SSE reply.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from fakes import FakeBackend, collect
from qwen_proxy import chat_log, cli
from qwen_proxy import client as client_mod
from qwen_proxy.chat_cache import ChatCache
from qwen_proxy.chat_log import ChatLog, ChatRecord
from qwen_proxy.client import QwenClient
from qwen_proxy.concurrency import TURNS
from qwen_proxy.contracts import ChatRequest, ContentEvent, DoneEvent
from qwen_proxy.errors import AuthError, CaptchaRequired, InvalidRequest, ModelUnavailable, RateLimited, UpstreamRejected
from qwen_proxy.fallback import FALLBACKS
from qwen_proxy.server import app as app_mod
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import Settings, get_settings, set_settings
from test_integration_chat import FakeQwen, frames, fresh_state, qwen_sse, serve  # noqa: F401

LIVE = json.loads((Path(__file__).parent / "fixtures" / "models" / "live_models.json").read_text(encoding="utf-8"))
REFUSAL = "I'm sorry, but I can't help with that."
LONG = "Here is a complete answer. " * 12  # past REFUSAL_HOLD_CHARS


@pytest.fixture
def settings(monkeypatch) -> Settings:
    monkeypatch.setattr(QwenClient, "retry_delay", 0.0)
    value = Settings(fallback_models="qwen3.7-max,qwen3.8-max")
    set_settings(value)
    return value


def ask(http, messages, **body):
    return http.post("/v1/chat/completions", json={"messages": messages, **body})


def sends(qwen) -> list[dict]:
    return [s["payload"] for s in qwen.called("stream")]


def text_of(out) -> tuple[str, str]:
    deltas = [c["choices"][0]["delta"] for c in out if isinstance(c, dict) and c.get("choices")]
    return "".join(d.get("content") or "" for d in deltas), "".join(d.get("reasoning_content") or "" for d in deltas)


# ---------------------------------------------------------------------------
# 0. chats.json never leaks into the real home under pytest


def record(chat_id: str) -> ChatRecord:
    return ChatRecord(chat_id, None, None, None, None, "qwen4-max", 1.0, 1.0)


def test_a_log_that_outlives_its_test_never_writes_the_real_home(isolated_home, tmp_path, monkeypatch, caplog):
    real = tmp_path / "real-home"
    monkeypatch.setattr(chat_log, "_REAL_DIRS", (real / ".qwen-proxy",))
    log = ChatLog(flush_every=0)          # follows HOME, as CHATS does
    log.add(record("chat-aaaa-0001"))
    assert (isolated_home / ".qwen-proxy" / "chats.json").is_file()
    # The test is over: HOME is the real one again, and something still touches the log.
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(real))
    monkeypatch.setenv("QWEN_PROXY_CONFIG", str(real / ".qwen-proxy" / "config.env"))
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.chat_log"):
        log.add(record("chat-aaaa-0002"))   # flush_quietly: logged, never raised into a request
    assert "under pytest" in caplog.text
    with pytest.raises(RuntimeError, match="under pytest"):
        log.flush()
    log.close()
    log._at_exit()
    assert not real.exists()


def test_the_exit_hook_writes_nothing_under_a_test_or_into_a_folder_that_is_gone(tmp_path):
    folder = tmp_path / "gone"
    folder.mkdir()
    log = ChatLog(folder / "chats.json", flush_every=3600)
    log.add(record("chat-aaaa-0001"))
    log.add(record("chat-aaaa-0002"))     # pending: debounced
    log._at_exit()
    assert [r["id"] for r in json.loads((folder / "chats.json").read_text(encoding="utf-8"))["chats"]] == ["chat-aaaa-0001"]
    log._under_test = False
    (folder / "chats.json").unlink()
    (folder / "chats.json.lock").unlink()
    folder.rmdir()
    log._at_exit()
    assert not folder.exists()


def test_close_writes_pending_changes_and_forgets_the_file(tmp_path):
    path = tmp_path / "chats.json"
    log = ChatLog(path, flush_every=3600)
    log.add(record("chat-aaaa-0001"))
    log.add(record("chat-aaaa-0002"))
    log.close()
    assert len(ChatLog(path).records()) == 2 and log._loaded_from is None


# ---------------------------------------------------------------------------
# 1. /v1/models cards, overrides, the single-model route, /health.models


def test_models_carry_live_context_windows_and_overrides(settings):
    settings.context_length = "qwen3.5-omni-plus=200k"
    qwen = FakeQwen(json_routes={("GET", "/api/v2/models/"): LIVE})
    with serve(qwen) as http:
        cards = {m["id"]: m for m in http.get("/v1/models").json()["data"]}
        one = http.get("/v1/models/qwen4-max-thinking").json()
        missing = http.get("/v1/models/not-a-model")
        health = http.get("/health").json()
    big = cards["qwen4-max"]
    assert big["context_length"] == big["context_window"] == big["max_input_tokens"] == 1_000_000
    assert big["context_source"] == "live" and big["max_output_tokens"] == 131_072
    assert cards["qwen4-max-search-thinking"]["context_length"] == 1_000_000  # variants too
    assert cards["qwen3.5-omni-plus"]["context_length"] == 200_000 and cards["qwen3.5-omni-plus"]["context_source"] == "override"
    assert one["id"] == "qwen4-max-thinking" and one["context_length"] == 1_000_000
    assert missing.status_code == 404
    assert health["models"]["largest"]["context"] == 1_000_000


def test_built_in_list_gets_default_windows(settings):
    with serve(FakeQwen()) as http:  # no live list
        cards = {m["id"]: m for m in http.get("/v1/models").json()["data"]}
    assert cards["qwen4-max"]["context_source"] == "builtin"
    assert cards["qwen3-coder-plus"]["context_length"] == 131_072


# ---------------------------------------------------------------------------
# 2. Backup models on errors before output


@pytest.mark.parametrize("error", [ModelUnavailable("Model not found"), RateLimited("429")])
def test_an_error_before_output_moves_to_the_backup_model(settings, error):
    failures = [error] * (3 if isinstance(error, RateLimited) else 1)
    qwen = FakeQwen(*failures, qwen_sse("from the backup", rid="resp-9"))
    with serve(qwen) as http:
        response = ask(http, [{"role": "user", "content": "hi"}], stream=True)
        health = http.get("/health").json()
    out = frames(response.text)
    assert response.status_code == 200 and text_of(out)[0] == "from the backup"
    assert response.headers["X-Qwen-Model"] == "qwen3.7-max"
    assert out[-2]["model"] == "qwen4-max" and out[-2]["qwen_model"] == "qwen3.7-max"
    models = [p["model"] for p in sends(qwen)]
    assert models == ["qwen4-max"] * len(failures) + ["qwen3.7-max"]
    assert len(qwen.called("create_chat")) == 1  # the failed turn left no reply: the same chat, the same parent
    last = sends(qwen)[-1]
    assert last["parent_id"] is None and last["messages"][0]["models"] == ["qwen3.7-max"]
    reason = "unavailable" if isinstance(error, ModelUnavailable) else "rate_limit"
    assert health["fallback"]["by_reason"][reason] == 1
    assert health["fallback"]["last"] == {"from": "qwen4-max", "to": "qwen3.7-max", "reason": reason}


def test_non_stream_reports_the_answering_model(settings):
    qwen = FakeQwen(ModelUnavailable("Model not found"), qwen_sse("ok"))
    with serve(qwen) as http:
        response = ask(http, [{"role": "user", "content": "hi"}])
    body = response.json()
    assert body["model"] == "qwen4-max" and body["qwen_model"] == "qwen3.7-max"
    assert response.headers["X-Qwen-Model"] == "qwen3.7-max"


@pytest.mark.parametrize(("error", "status"), [
    (AuthError("401", status=401), 401), (CaptchaRequired("captcha"), 503), (InvalidRequest("bad"), 400),
])
def test_no_backup_for_auth_captcha_or_a_bad_request(settings, error, status):
    qwen = FakeQwen(error, qwen_sse("never"))
    with serve(qwen) as http:
        response = ask(http, [{"role": "user", "content": "hi"}])
    assert response.status_code == status and len(qwen.called("stream")) == 1


@pytest.mark.parametrize(("path", "body"), [
    ("/v1/images/generations", {"prompt": "a cat"}),
    ("/v1/videos/generations", {"prompt": "a cat"}),
])
def test_images_and_video_never_fall_back(settings, path, body):
    qwen = FakeQwen(ModelUnavailable("Model not found"), qwen_sse("never"))
    with serve(qwen) as http:
        response = http.post(path, json=body)
    assert response.status_code == 404 and len(qwen.called("stream")) == 1
    assert FALLBACKS.health()["last"] is None


# ---------------------------------------------------------------------------
# 3. Refusals and the same-chat undo


def test_a_refusal_in_a_new_chat_is_branched_inside_that_chat(settings):
    qwen = FakeQwen(qwen_sse(REFUSAL, rid="resp-1"), qwen_sse("Sure: 42.", rid="resp-2"))
    with serve(qwen) as http:
        body = ask(http, [{"role": "user", "content": "the answer?"}]).json()
    assert body["choices"][0]["message"]["content"] == "Sure: 42." and body["qwen_model"] == "qwen3.7-max"
    first, again = sends(qwen)
    assert len(qwen.called("create_chat")) == 1 and again["chat_id"] == first["chat_id"] == "chat-0001"
    assert again["parent_id"] is None and again["messages"][0]["parentId"] is None
    assert again["messages"][0]["user_action"] == "edit" and again["model"] == "qwen3.7-max"
    assert again["messages"][0]["content"] == first["messages"][0]["content"]
    assert client_mod.REFUSALS.health()["text"] == 1 and client_mod.REFUSALS.recovered == 1


def test_a_refusal_in_a_reused_chat_is_undone_in_that_chat_and_the_next_turn_continues_from_the_new_reply(settings):
    qwen = FakeQwen(qwen_sse("Hello.", rid="resp-1"), qwen_sse(REFUSAL, rid="resp-2"),
                    qwen_sse("Here you go.", rid="resp-3"), qwen_sse("Done.", rid="resp-4"))
    history = [{"role": "user", "content": "hi"}]
    with serve(qwen) as http:
        ask(http, history)
        history += [{"role": "assistant", "content": "Hello."}, {"role": "user", "content": "now the hard part"}]
        second = ask(http, history).json()
        history += [{"role": "assistant", "content": second["choices"][0]["message"]["content"]},
                    {"role": "user", "content": "thanks"}]
        ask(http, history)
    first, refused, branch, after = sends(qwen)
    assert (refused["chat_id"], refused["parent_id"], refused["model"]) == ("chat-0001", "resp-1", "qwen4-max")
    assert (branch["chat_id"], branch["parent_id"], branch["model"]) == ("chat-0001", "resp-1", "qwen3.7-max")
    message = branch["messages"][0]
    assert message["user_action"] == "edit" and message["parentId"] == "resp-1" and message["id"] is None
    assert message["models"] == ["qwen3.7-max"] and message["fid"] != refused["messages"][0]["fid"]
    assert message["content"] == refused["messages"][0]["content"]
    assert second["choices"][0]["message"]["content"] == "Here you go."
    # The next turn starts from the REQUESTED model again, under the backup's reply, not the refusal.
    assert (after["chat_id"], after["parent_id"], after["model"]) == ("chat-0001", "resp-3", "qwen4-max")
    assert after["messages"][0]["user_action"] == "chat" and len(qwen.called("create_chat")) == 1


def test_a_rejected_branch_moves_once_to_a_new_chat_and_one_rejection_does_not_stop_branching(settings, caplog):
    rejected = UpstreamRejected("Qwen rejected the request: Bad_Request: bad parent", status=400)
    qwen = FakeQwen(qwen_sse("Hello.", rid="resp-1"), qwen_sse(REFUSAL, rid="resp-2"), rejected,
                    qwen_sse("Here you go.", rid="resp-3"),
                    qwen_sse(REFUSAL, rid="resp-4"), qwen_sse("Fine.", rid="resp-5"))
    history = [{"role": "user", "content": "hi"}]
    with serve(qwen) as http, caplog.at_level(logging.WARNING, logger="qwen_proxy.client"):
        ask(http, history)
        history += [{"role": "assistant", "content": "Hello."}, {"role": "user", "content": "the hard part"}]
        second = ask(http, history).json()
        history += [{"role": "assistant", "content": "Here you go."}, {"role": "user", "content": "more"}]
        third = ask(http, history).json()
    payloads = sends(qwen)
    assert second["choices"][0]["message"]["content"] == "Here you go." and second["conversation_id"] == "chat-0002"
    moved = payloads[3]
    assert moved["chat_id"] == "chat-0002" and moved["parent_id"] is None and moved["model"] == "qwen3.7-max"
    assert "[User]\nhi" in moved["messages"][0]["content"] and "Hello." in moved["messages"][0]["content"]
    assert caplog.text.count("rejected the edit-style branch") == 1
    # One rejection does not switch branching off: the next refusal is branched again.
    assert client_mod.REFUSALS.health()["branch_rejected"] == 0  # reset by that accepted branch
    assert payloads[4]["chat_id"] == "chat-0002" and payloads[4]["parent_id"] == "resp-3"
    assert payloads[5]["chat_id"] == "chat-0002" and payloads[5]["messages"][0]["user_action"] == "edit"
    assert payloads[5]["parent_id"] == "resp-3"
    assert third["choices"][0]["message"]["content"] == "Fine."
    assert len(payloads) == 6 and client_mod.REFUSALS.undo_in_chat


def test_undo_off_always_uses_a_new_chat(settings):
    settings.refusal_undo = False
    qwen = FakeQwen(qwen_sse(REFUSAL), qwen_sse("Sure.", rid="resp-2"))
    with serve(qwen) as http:
        ask(http, [{"role": "user", "content": "q"}])
    assert [p["chat_id"] for p in sends(qwen)] == ["chat-0001", "chat-0002"]


# ---------------------------------------------------------------------------
# 4. The streaming hold


def test_stream_a_refusal_is_caught_before_any_content_is_sent(settings):
    qwen = FakeQwen(qwen_sse("I'm sorry, ", "but I can't help ", "with that.", think="Hmm."),
                    qwen_sse("Sure: ", "42.", rid="resp-2", think="Ok."))
    with serve(qwen) as http:
        response = ask(http, [{"role": "user", "content": "q"}], stream=True)
    content, reasoning = text_of(frames(response.text))
    assert content == "Sure: 42." and "sorry" not in response.text
    assert reasoning == "Hmm.\n\n[switched to qwen3.7-max]\n\nOk."
    assert frames(response.text)[-2]["qwen_model"] == "qwen3.7-max"


def test_stream_a_normal_answer_streams_after_the_hold(settings):
    pieces = [LONG[i:i + 30] for i in range(0, len(LONG), 30)]
    qwen = FakeQwen(qwen_sse(*pieces))
    with serve(qwen) as http:
        response = ask(http, [{"role": "user", "content": "q"}], stream=True)
    out = frames(response.text)
    deltas = [c["choices"][0]["delta"].get("content") for c in out if isinstance(c, dict) and c.get("choices")]
    assert text_of(out)[0] == LONG and len([d for d in deltas if d]) == len(pieces)
    assert len(qwen.called("stream")) == 1


def test_nothing_switches_after_content_was_sent(settings):
    late = {"success": False, "data": {"code": "Not_Found", "details": "Model not found"}}
    reply = qwen_sse(LONG).replace("data: [DONE]", f"data: {json.dumps(late)}\n\ndata: [DONE]")
    qwen = FakeQwen(reply, qwen_sse("never"))
    with serve(qwen) as http:
        response = ask(http, [{"role": "user", "content": "q"}], stream=True)
    out = frames(response.text)
    assert text_of(out)[0] == LONG and any(isinstance(f, dict) and "error" in f for f in out)
    assert len(qwen.called("stream")) == 1


# ---------------------------------------------------------------------------
# 5. /health and settings


def test_health_has_the_new_parts(settings):
    with serve(FakeQwen()) as http:
        health = http.get("/health").json()
    assert set(health["refusals"]) == {"seen", "tool", "text", "retried", "recovered", "undo_in_chat",
                                        "branch_rejected", "undo_back_in"}
    assert health["account"] == {"memory": "unknown", "custom_instruction": "unknown", "tools_on": None}
    assert health["fallback"] == {"by_reason": {"unavailable": 0, "rate_limit": 0, "upstream": 0, "refusal": 0},
                                  "retries": 0, "last": None}
    assert health["concurrency"] == {"limit": 4, "active": 0, "queued": 0, "peak": 0, "min_interval": 0.0,
                                     "per_minute": {"limit": 0, "used": 0}, "waited_ms_avg": 0}
    assert health["models"]["largest"] == {"id": "qwen4-max", "context": 1_000_000}


@pytest.mark.parametrize(("key", "value", "says"), [
    ("QWEN_PROXY_FALLBACK_MODELS", "a1;b1", "';' only separates"),
    ("QWEN_PROXY_FALLBACK_ON", "timeout", "unknown 'timeout'"),
    ("QWEN_PROXY_REFUSAL_PATTERNS", "(", "not a valid regex"),
    ("QWEN_PROXY_CONTEXT_LENGTH", "qwen4-max=lots", "bad context length"),
    ("QWEN_PROXY_MAX_CONCURRENT", "-1", "must be 0 or more"),
])
def test_config_set_refuses_bad_values(capsys, key, value, says):
    assert cli.main(["config", "set", key, value]) == 1
    err = capsys.readouterr().err
    assert key in err and says in err


def test_bad_values_at_start_are_logged_and_turn_the_feature_off(caplog):
    value = Settings(fallback_models="a1;b1", fallback_on="sometimes", refusal_patterns="(", context_length="x")
    set_settings(value)
    qwen = FakeQwen(ModelUnavailable("Model not found"))
    with caplog.at_level(logging.ERROR, logger="qwen_proxy.server"), serve(qwen) as http:
        response = ask(http, [{"role": "user", "content": "hi"}])
    assert response.status_code == 404 and len(qwen.called("stream")) == 1
    assert (value.fallback_models, value.fallback_on, value.refusal_patterns, value.context_length) == ("", "off", "", "")
    assert caplog.text.count("bad setting") == 4 and "QWEN_PROXY_FALLBACK_MODELS" in caplog.text


# ---------------------------------------------------------------------------
# 6. The per-model chat reuse cap


@pytest.mark.parametrize(("model", "size", "reused", "why"), [
    ("qwen3.5-omni-plus", 228_000, True, None),       # 2 chars a token: 2 x (262,144 - 65,536 - 82,000) = 229,216
    ("qwen3.5-omni-plus", 230_000, False, "(the context window of qwen3.5-omni-plus)"),
    # QWEN_REUSE_MAX_CHARS (1,500,000) is the smaller of it and qwen4-max's own 2 x (1,000,000 - 131,072 - 82,000)
    # = 1,573,856; 1,490,000 rolled over at the old 800,000 default
    ("qwen4-max", 1_490_000, True, None),
    ("qwen4-max", 1_510_000, False, "(QWEN_REUSE_MAX_CHARS)"),
    ("some-new-model", 390_000, True, None),          # an unknown window: 400,000
    ("some-new-model", 410_000, False, "(the cap for a model of unknown size, some-new-model)"),
])
async def test_reuse_is_capped_by_the_models_context_window(model, size, reused, why, caplog):
    cache = ChatCache()
    backend = FakeBackend(replies=[[ContentEvent("ok"), DoneEvent("chat-0001", "resp-1")]])
    first = [{"role": "user", "content": "x" * size}]
    await collect(cache.chat(ChatRequest(model=model, messages=first), backend))
    with caplog.at_level(logging.INFO, logger="qwen_proxy.chat_cache"):
        await collect(cache.chat(ChatRequest(model=model, messages=[*first, {"role": "assistant", "content": "ok"},
                                                                         {"role": "user", "content": "more"}]), backend))
    assert backend.requests[-1].followup is reused
    if not reused:
        assert cache.last_reason == "too large" and why in caplog.text


# ---------------------------------------------------------------------------
# 7. QWEN_PROXY_MAX_CONCURRENT


class SlowQwen(FakeQwen):
    """Each completion takes a moment; counts how many run at once."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.active = self.peak = 0

    async def stream(self, path, payload, *, token=None):
        self.active += 1
        self.peak = max(self.peak, self.active)
        try:
            await asyncio.sleep(0.05)
            for chunk in qwen_sse("ok"):
                yield chunk
        finally:
            self.active -= 1


@pytest.mark.parametrize(("limit", "peak"), [(2, 2), (0, 6)])
async def test_concurrent_turns_respect_the_limit(limit, peak):
    set_settings(Settings(max_concurrent=limit))
    qwen = SlowQwen()
    backend = QwenClient(qwen)
    app = create_app(backend_factory=lambda: backend)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8090") as http:
        answers = await asyncio.gather(*(
            http.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": f"q{n}"}]})
            for n in range(6)
        ))
    assert [a.status_code for a in answers] == [200] * 6
    assert qwen.peak == peak and TURNS.health()["peak"] == peak and TURNS.active == 0


async def test_a_client_that_leaves_while_queued_leaves_the_queue(monkeypatch):
    set_settings(Settings(max_concurrent=1))
    monkeypatch.setattr(app_mod, "PREFLIGHT_SECONDS", 0.05)
    monkeypatch.setattr(app_mod, "HEARTBEAT_SECONDS", 0.05)
    qwen = FakeQwen(qwen_sse("ok"))
    backend = QwenClient(qwen)
    app = create_app(backend_factory=lambda: backend)
    await TURNS.acquire()                      # another turn holds the only slot
    gone = asyncio.Event()
    body = json.dumps({"stream": True, "messages": [{"role": "user", "content": "q"}]}).encode()
    received = iter([{"type": "http.request", "body": body, "more_body": False}])
    sent: list[dict] = []

    async def receive():
        try:
            return next(received)
        except StopIteration:
            await gone.wait()
            return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"}, "http_version": "1.1",
             "method": "POST", "scheme": "http", "path": "/v1/chat/completions", "raw_path": b"/v1/chat/completions",
             "query_string": b"", "root_path": "", "client": ("127.0.0.1", 50000), "server": ("127.0.0.1", 8090),
             "headers": [(b"host", b"127.0.0.1:8090"), (b"content-type", b"application/json")]}
    call = asyncio.ensure_future(app(scope, receive, send))
    for _ in range(100):
        if TURNS.health()["queued"] == 1 and any(b"keep-alive" in m.get("body", b"") for m in sent):
            break
        await asyncio.sleep(0.02)
    streamed = b"".join(m.get("body", b"") for m in sent)
    assert b'"role": "assistant"' in streamed and b"keep-alive" in streamed  # the role chunk went out while queued
    gone.set()
    await asyncio.wait_for(call, 5)
    assert TURNS.health()["queued"] == 0 and qwen.called("stream") == []
    TURNS.release()
    assert TURNS.active == 0
    events = await collect(backend.create_chat(ChatRequest(model="qwen4-max", messages=[{"role": "user", "content": "x"}])))
    assert isinstance(events[-1], DoneEvent)   # the slot is free for the next turn
    assert get_settings().max_concurrent == 1
