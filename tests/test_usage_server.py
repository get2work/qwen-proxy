"""Usage and reset cards through the entry points: /v1/usage, /health, POST /v1/usage/reset (off by default), the
dashboard's /ui/api/usage routes, the `qwen-proxy usage` CLI, and Qwen's chat limit (quota_exhausted) as a 429 with
Retry-After and no backup models. The app runs QwenClient over FakeQwen plus fake entitlement routes; nothing reaches
Qwen and no reset card is spent."""

from __future__ import annotations

import builtins
import json
import time
from urllib.parse import urlsplit

import pytest

from fakes import Call
from qwen_proxy import cli
from qwen_proxy import client as client_mod
from qwen_proxy.browser import _status_error as browser_status_error
from qwen_proxy.contracts import entitlement_url
from qwen_proxy.errors import QuotaExhausted, RateLimited
from qwen_proxy.http_transport import _status_error as http_status_error
from qwen_proxy.server import dashboard
from qwen_proxy.settings import Settings, config_file_path, get_settings
from qwen_proxy.usage import USAGE
from test_dashboard_api import MODELS, fresh_state, serve, token_of  # noqa: F401  (autouse fixture)
from test_integration_chat import FakeQwen, qwen_sse
from test_usage import ANSWERS, ok

USE = "/api/entitlement/reset_card/use"


class UsageQwen(FakeQwen):
    """FakeQwen that also answers Qwen's usage service (routes by URL path)."""

    def __init__(self, *replies, answers=None, **kwargs):
        super().__init__(*replies, json_routes=MODELS, **kwargs)
        self.answers = dict(ANSWERS if answers is None else answers)

    async def locale(self):
        return {"la": "en-US", "tz": "UTC"}

    async def fetch_entitlement(self, method, url, payload=None, *, token=None):
        entitlement_url(method, url)
        self.calls.append(Call("fetch_entitlement", {"method": method, "url": url, "payload": payload, "token": token}))
        answer = self.answers.get(urlsplit(url).path, {"success": False, "status": 404, "raw": "", "body": None})
        return answer

    def sent(self, path: str | None = None) -> list[dict]:
        return [c for c in self.called("fetch_entitlement") if path is None or urlsplit(c["url"]).path == path]


@pytest.fixture
def qwen():
    return UsageQwen()


# ---------------------------------------------------------------------------
# /v1/usage and /health


def test_v1_usage_reads_caches_and_refreshes(qwen):
    with serve(Settings(), qwen) as http:
        first = http.get("/v1/usage")
        assert first.status_code == 200
        body = first.json()
        assert body["agent"]["remaining_percent"] == 72.5 and body["reset_cards"][0]["id"] == "g-1"
        assert body["credits"]["history"] and body["chat"] == {"exhausted": False, "recovers_at": None}
        count = len(qwen.sent())
        assert count == len(ANSWERS)
        assert http.get("/v1/usage").json() == body and len(qwen.sent()) == count
        http.get("/v1/usage?refresh=1")
        assert len(qwen.sent()) == 2 * count
        health = http.get("/health").json()
    assert health["usage"]["agent"]["remaining_percent"] == 72.5 and "history" not in health["usage"]["credits"]
    assert set(health["update"]) >= {"installed", "latest", "behind", "checked_at", "command"}


def test_health_never_reads_usage(qwen):
    with serve(Settings(), qwen) as http:
        health = http.get("/health").json()
    assert health["usage"]["available"] is None and qwen.sent() == []


# ---------------------------------------------------------------------------
# POST /v1/usage/reset: off by default, a setting the dashboard cannot change


def test_api_reset_is_off_by_default(qwen):
    qwen.answers[USE] = ok(None)
    with serve(Settings(), qwen) as http:
        answer = http.post("/v1/usage/reset", json={"grant_id": "g-1", "confirm": True})
    assert answer.status_code == 403 and answer.json()["error"]["code"] == "reset_disabled"
    assert "QWEN_PROXY_ALLOW_API_RESET" in answer.json()["error"]["message"]
    assert qwen.sent() == []


def test_api_reset_with_the_setting_and_confirm(qwen):
    qwen.answers[USE] = ok(None)
    with serve(Settings(allow_api_reset=True), qwen) as http:
        unconfirmed = http.post("/v1/usage/reset", json={"grant_id": "g-1"})
        assert unconfirmed.status_code == 400 and qwen.sent(USE) == []
        answer = http.post("/v1/usage/reset", json={"grant_id": "g-1", "confirm": True})
    assert answer.status_code == 200
    body = answer.json()
    assert body["ok"] is True and body["restored"] == "the weekly Agent limit only"
    assert "weekly Agent limit only" in body["note"] and body["usage"]["agent"]["remaining_percent"] == 72.5
    [use] = qwen.sent(USE)
    assert use["payload"] == {"grantId": "g-1"} and use["method"] == "POST"


def test_api_reset_409_and_unknown_card(qwen):
    qwen.answers[USE] = {"success": False, "status": 409, "raw": "", "body": {"success": False, "errMsg": "used"}}
    with serve(Settings(allow_api_reset=True), qwen) as http:
        conflict = http.post("/v1/usage/reset", json={"grant_id": "g-1", "confirm": True})
        unknown = http.post("/v1/usage/reset", json={"grant_id": "nope", "confirm": True})
    assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "reset_conflict"
    assert unknown.status_code == 404 and unknown.json()["error"]["code"] == "unknown_reset_card"
    assert len(qwen.sent(USE)) == 1


def test_the_reset_setting_is_locked_in_the_dashboard(qwen):
    assert "QWEN_PROXY_ALLOW_API_RESET" in dashboard.LOCKED
    with serve(Settings(), qwen) as http:
        rows = {r["key"]: r for g in http.get("/ui/api/settings").json()["groups"] for r in g["settings"]}
        answer = http.post("/ui/api/settings", headers=token_of(http),
                           json={"key": "QWEN_PROXY_ALLOW_API_RESET", "value": "1"})
    assert rows["QWEN_PROXY_ALLOW_API_RESET"]["locked"] is True and rows["QWEN_PROXY_ALLOW_API_RESET"]["value"] == "0"
    assert answer.status_code == 403 and answer.json()["error"]["code"] == "setting_locked"
    assert not config_file_path().exists() and get_settings().allow_api_reset is False


# ---------------------------------------------------------------------------
# The dashboard


def test_dashboard_usage_get_reads_only_what_was_read(qwen):
    with serve(Settings(), qwen) as http:
        empty = http.get("/ui/api/usage").json()
        assert empty["available"] is None and qwen.sent() == []
        read = http.post("/ui/api/usage/refresh", headers=token_of(http), json={})
        assert read.status_code == 200 and len(qwen.sent()) == len(ANSWERS)
        assert http.get("/ui/api/usage").json() == read.json()
        again = http.post("/ui/api/usage/refresh", headers=token_of(http), json={"refresh": True})
        assert again.status_code == 200 and len(qwen.sent()) == len(ANSWERS)  # forced reads: at most every 30 s
        assert http.get("/v1/usage").json() == read.json()


def test_dashboard_reset_needs_the_typed_confirmation(qwen):
    qwen.answers[USE] = ok(None)
    with serve(Settings(), qwen) as http:
        safe = token_of(http)
        missing = http.post("/ui/api/usage/reset", headers=safe, json={"grantId": "g-1"})
        wrong = http.post("/ui/api/usage/reset", headers=safe, json={"grantId": "g-1", "confirm": "USE g-2"})
        lower = http.post("/ui/api/usage/reset", headers=safe, json={"grantId": "g-1", "confirm": "use g-1"})
        no_token = http.post("/ui/api/usage/reset", headers={"Sec-Fetch-Site": "same-origin"},
                             json={"grantId": "g-1", "confirm": "USE g-1"})
        cross = http.post("/ui/api/usage/reset", headers={**safe, "Sec-Fetch-Site": "cross-site"},
                          json={"grantId": "g-1", "confirm": "USE g-1"})
        assert [r.status_code for r in (missing, wrong, lower)] == [400, 400, 400]
        assert missing.json()["error"]["fields"] == {"confirm": "type USE g-1 to use this reset card"}
        assert [no_token.status_code, cross.status_code] == [403, 403] and qwen.sent(USE) == []
        done = http.post("/ui/api/usage/reset", headers=safe, json={"grantId": "g-1", "confirm": "USE g-1"})
    assert done.status_code == 200 and done.json()["ok"] is True and len(qwen.sent(USE)) == 1


def test_dashboard_reset_works_with_the_api_route_off(qwen):
    qwen.answers[USE] = ok(None)
    with serve(Settings(allow_api_reset=False), qwen) as http:
        done = http.post("/ui/api/usage/reset", headers=token_of(http), json={"grantId": "g-1", "confirm": "USE g-1"})
    assert done.status_code == 200


# ---------------------------------------------------------------------------
# The chat limit: quota_exhausted -> 429 + Retry-After, no backup models


def _quota_frame(recovery_ms: int | None) -> str:
    error = {"code": "quota_exhausted", "details": "You have reached the limit. Try again at {time}."}
    if recovery_ms is not None:
        error["recovery_time"] = recovery_ms
    return f"data: {json.dumps({'error': error})}\n\n"


@pytest.mark.parametrize("stream", [False, True])
def test_quota_exhausted_is_a_429_with_retry_after_and_no_backups(stream):
    recovery_ms = int((time.time() + 3600) * 1000)
    qwen = UsageQwen(_quota_frame(recovery_ms), qwen_sse("from the backup"))
    with serve(Settings(fallback_models="qwen3.7-max"), qwen) as http:
        answer = http.post("/v1/chat/completions", json={"model": "qwen4-max", "stream": stream,
                                                          "messages": [{"role": "user", "content": "hi"}]})
        health = http.get("/health").json()
    assert answer.status_code == 429
    error = answer.json()["error"]
    assert error["code"] == "quota_exhausted" and error["type"] == "rate_limit_error"
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(recovery_ms / 1000))
    assert when in error["message"] and "{time}" not in error["message"]
    assert 3500 <= int(answer.headers["Retry-After"]) <= 3600
    assert len(qwen.called("stream")) == 1 and [c["model"] for c in qwen.called("create_chat")] == ["qwen4-max"]
    assert health["usage"]["chat"]["exhausted"] is True and health["usage"]["chat"]["recovers_at"]
    assert health["fallback"]["by_reason"]["rate_limit"] == 0


def test_quota_without_recovery_time_and_a_good_turn_clears_it():
    qwen = UsageQwen(_quota_frame(None), qwen_sse("back"))
    with serve(Settings(), qwen) as http:
        answer = http.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "hi"}]})
        assert answer.status_code == 429 and answer.headers["Retry-After"] == "3600"
        assert "did not say when" in answer.json()["error"]["message"]
        assert http.get("/ui/api/usage").json()["chat"] == {"exhausted": True, "recovers_at": None}
        assert http.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "again"}]}).status_code == 200
        assert http.get("/ui/api/usage").json()["chat"]["exhausted"] is False


def test_quota_as_a_success_false_body_and_as_an_update_member_answer():
    body = json.dumps({"success": False, "data": {"code": "quota_exhausted", "details": "limit", "recovery_time": 0}})
    member = json.dumps({"response_id": "r", "choices": [{"index": 0, "delta": {
        "phase": "answer", "content": "Limit reached, back at {time}",
        "extra": {"update_member": True, "recovery_time": int((time.time() + 60) * 1000)}}}]})
    qwen = UsageQwen(body + "\n\n", f"data: {member}\n\n")
    with serve(Settings(fallback_models="qwen3.7-max"), qwen) as http:
        first = http.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "a"}]})
        second = http.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "b"}]})
    assert [first.status_code, second.status_code] == [429, 429]
    assert second.json()["error"]["code"] == "quota_exhausted" and int(second.headers["Retry-After"]) <= 60
    assert len(qwen.called("stream")) == 2


def test_a_plain_rate_limit_still_moves_to_the_backup():
    qwen = UsageQwen(RateLimited("429", status=429), RateLimited("429", status=429), RateLimited("429", status=429),
                     qwen_sse("from the backup"))
    client_mod.QwenClient.retry_delay = 0.0
    try:
        with serve(Settings(fallback_models="qwen3.7-max"), qwen) as http:
            answer = http.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "hi"}]})
    finally:
        client_mod.QwenClient.retry_delay = 2.0
    assert answer.status_code == 200 and answer.headers.get("Retry-After") is None


@pytest.mark.parametrize("status_error", [browser_status_error, http_status_error])
def test_an_http_error_body_with_quota_exhausted_is_the_chat_limit(status_error):
    text = json.dumps({"success": False, "data": {"code": "quota_exhausted", "details": "x", "recovery_time": 90}})
    before = time.time()
    error = status_error(429, "application/json", text)
    assert isinstance(error, QuotaExhausted) and before + 90 <= error.recovers_at <= time.time() + 90  # seconds from now
    assert type(status_error(429, "application/json", '{"code": "RateLimited"}')) is RateLimited


# ---------------------------------------------------------------------------
# The CLI


@pytest.fixture
def cli_qwen(monkeypatch):
    fake = UsageQwen()
    fake.answers[USE] = ok(None)
    monkeypatch.setattr(client_mod, "make_transport", lambda settings: fake)
    return fake


def test_cli_usage_summary_and_json(cli_qwen, capsys):
    assert cli.main(["usage"]) == 0
    text = capsys.readouterr().out
    assert "agent limit   72.5% left, resets in" in text and "reset cards   1" in text and "g-1" in text
    assert cli.main(["usage", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["plan"]["tier"] == "lite"
    assert cli_qwen.sent(USE) == [] and cli_qwen.closed


def test_cli_reset_asks_and_no_keeps_the_card(cli_qwen, capsys, monkeypatch):
    asked: list[str] = []
    monkeypatch.setattr(cli, "_isatty", lambda: True)
    monkeypatch.setattr(builtins, "input", lambda question: asked.append(question) or "n")
    assert cli.main(["usage", "reset"]) == 0
    [question] = asked
    assert question.startswith("Use reset card g-1 (7D, expires ")
    assert question.endswith(")? It restores the weekly Agent limit only. [y/N] ")
    assert "was not used" in capsys.readouterr().out and cli_qwen.sent(USE) == []


def test_cli_reset_yes_answer_and_yes_flag(cli_qwen, capsys, monkeypatch):
    monkeypatch.setattr(cli, "_isatty", lambda: True)
    monkeypatch.setattr(builtins, "input", lambda question: "y")
    assert cli.main(["usage", "reset", "g-1"]) == 0
    assert len(cli_qwen.sent(USE)) == 1 and "weekly Agent limit only" in capsys.readouterr().out
    monkeypatch.setattr(cli, "_isatty", lambda: False)
    monkeypatch.setattr(builtins, "input", lambda question: pytest.fail("--yes must not ask"))
    assert cli.main(["usage", "reset", "--yes"]) == 0
    assert len(cli_qwen.sent(USE)) == 2


def test_cli_reset_refuses_without_a_terminal_or_a_known_card(cli_qwen, capsys, monkeypatch):
    monkeypatch.setattr(cli, "_isatty", lambda: False)
    monkeypatch.setattr(builtins, "input", lambda question: pytest.fail("no prompt without a terminal"))
    assert cli.main(["usage", "reset"]) == 2
    assert "pass --yes" in capsys.readouterr().err
    assert cli.main(["usage", "reset", "g-9", "--yes"]) == 1
    assert cli_qwen.sent(USE) == []
