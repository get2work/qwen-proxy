"""The dashboard's server side (server/dashboard.py, server/eventlog.py) through the real app.

The app runs the real lanes (QwenClient, chat cache, projects, chat record) over FakeQwen, a scripted
Transport; MCP servers are never started (``probe_tools`` is replaced where a test needs tools).
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fakes import FAKE_OWNER
from qwen_proxy import apikey, cli
from qwen_proxy.account import CONFIG_PATH, SETTINGS_PATH
from qwen_proxy.chat_cache import CACHE
from qwen_proxy.chat_log import CHATS, ChatRecord
from qwen_proxy.client import QwenClient
from qwen_proxy.mcp import config as mcp_config
from qwen_proxy.mcp.manager import ToolInfo
from qwen_proxy.projects import PROJECTS
from qwen_proxy.server import dashboard, eventlog
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import SETTINGS, Settings, load_settings, reset_settings, set_settings
from test_integration_chat import FakeQwen, qwen_sse

BASE = "http://127.0.0.1:8090"
MODELS = {("GET", "/api/v2/models/"): {"success": True, "data": {"data": [{"id": "qwen4-max"}]}}}
BATCH = ("POST", "/api/v2/chats/batch_delete")
JWT = "eyJhbGciOiJIUzI1NiJ9.eyJleHAiOjk5OTk5OTk5OTl9.c2lnbmF0dXJl"
SECRET_KEY = "sk-very-secret-api-key-0123456789"


@pytest.fixture(autouse=True)
def fresh_state(monkeypatch):
    CACHE.clear()
    PROJECTS.clear()
    eventlog.REQUESTS.clear()
    eventlog.LOGS.clear()
    monkeypatch.setattr(apikey, "KEYS", apikey.KeyStore())
    yield
    CACHE.clear()
    PROJECTS.clear()


@pytest.fixture
def ui_dir(tmp_path, monkeypatch) -> Path:
    """A dashboard folder with a page, three assets, a .py file inside and a file next to it."""
    folder = tmp_path / "ui"
    (folder / "assets").mkdir(parents=True)
    (folder / "index.html").write_text("<!doctype html><title>qwen-proxy</title>", encoding="utf-8")
    (folder / "assets" / "app.js").write_text("export {};", encoding="utf-8")
    (folder / "assets" / "app.css").write_text("body{}", encoding="utf-8")
    (folder / "assets" / "logo.svg").write_text("<svg/>", encoding="utf-8")
    (folder / "assets" / "secret.py").write_text("SECRET = 1", encoding="utf-8")
    (folder / "assets" / ".hidden.js").write_text("hidden", encoding="utf-8")
    (folder / "settings.py").write_text("OUTSIDE = 1", encoding="utf-8")
    monkeypatch.setattr(dashboard, "UI_DIR", folder)
    return folder


def serve(settings: Settings | None = None, qwen: FakeQwen | None = None) -> TestClient:
    set_settings(settings or Settings())
    backend = QwenClient(qwen or FakeQwen(json_routes=MODELS))
    return TestClient(create_app(backend_factory=lambda: backend), base_url=BASE, raise_server_exceptions=False)


def token_of(http: TestClient) -> dict[str, str]:
    """What the page sends with every write: its token, and the browser's Sec-Fetch-Site."""
    return {"X-QP-Token": http.get("/ui/api/session").json()["token"], "Sec-Fetch-Site": "same-origin"}


def record(chat_id: str, *, account: str | None = None, age: float = 0.0) -> str:
    import time

    now = time.time() - age
    CHATS.add(ChatRecord(chat_id, account, None, None, "a title", "qwen4-max", now, now, owner=FAKE_OWNER))
    return chat_id


def write_mcp(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"mcpServers": {
        "files": {"command": "npx", "args": ["-y", "files-server", "--token", "sk-abcdefghijklmnop"]},
        "self": {"command": "qwen-proxy-mcp"},
    }}), encoding="utf-8")


def tool(name: str, *, allowed: bool = True, auto: bool = False) -> ToolInfo:
    return ToolInfo(f"files__{name}", "files", name, f"{name} a file", {}, auto, allowed)


# ---------------------------------------------------------------------------
# Read routes: the contract's shapes


def test_every_get_route_returns_the_contract_shape(ui_dir, tmp_path, monkeypatch):
    mcp_path = tmp_path / "mcp.json"
    write_mcp(mcp_path)

    async def probe(entry, *, timeout=20, log_path=None):
        return [tool("read"), tool("write", allowed=False)], "ready (2 tools)"

    monkeypatch.setattr(mcp_config, "probe_tools", probe)
    with serve(Settings(mcp_config=mcp_path)) as http:
        session = http.get("/ui/api/session").json()
        status = http.get("/ui/api/status").json()
        logs = http.get("/ui/api/logs").json()
        requests = http.get("/ui/api/requests").json()
        projects = http.get("/ui/api/projects").json()
        chats = http.get("/ui/api/chats?older_than=0m").json()
        mcp = http.get("/ui/api/mcp").json()
        tools = http.post("/ui/api/mcp/files/tools", headers=token_of(http)).json()
        settings = http.get("/ui/api/settings").json()
        models = http.get("/ui/api/models").json()
        health = http.get("/health").json()

    assert set(session) == {"token", "version"} and len(session["token"]) >= 32
    assert set(status) == {"health", "doctor", "server"}
    assert status["health"].keys() == health.keys()
    assert {row["id"] for row in status["doctor"]} >= {"config", "transport", "login", "memory", "tools"}
    assert all(set(row) == {"id", "label", "state", "detail", "fix"} for row in status["doctor"])
    assert all(row["state"] in ("ok", "warn", "bad", "unknown") for row in status["doctor"])
    assert set(status["server"]) == {"version", "base_url", "started_at", "uptime_s", "transport", "wireguard"}
    assert status["server"]["base_url"] == BASE + "/v1" and status["server"]["transport"] == "browser"
    assert set(logs) == {"lines", "next", "dropped"}
    assert all(set(line) == {"seq", "t", "level", "logger", "message"} for line in logs["lines"])
    assert requests == {"requests": []}  # /ui itself is never recorded
    assert set(projects) == {"default", "allowed", "map", "from_prompt", "header", "known", "last", "warning",
                             "models", "restart", "entries", "note"}
    assert chats == {"chats": [], "total": 0, "path": str(CHATS.path)}
    assert mcp["path"] == str(mcp_path) and mcp["warning"] is None
    files, self_row = mcp["servers"]
    assert set(files) == {"name", "transport", "target", "command", "args", "env", "headers", "url", "disabled",
                          "timeout", "auto_approve", "allowed_tools", "is_self"}
    assert "sk-abcdefghijklmnop" not in json.dumps(mcp) and files["is_self"] is False and self_row["is_self"] is True
    assert tools == {"ok": True, "error": None, "tools": [
        {"name": "read", "description": "read a file", "allowed": True, "auto": False},
        {"name": "write", "description": "write a file", "allowed": False, "auto": False},
    ]}
    assert set(settings) == {"path", "locked_note", "groups"}
    rows = [row for group in settings["groups"] for row in group["settings"]]
    assert {row["key"] for row in rows} == {spec.key for spec in SETTINGS} - {"QWEN_PROXY_URL"}
    assert [g["settings"] for g in settings["groups"] if g["name"] == "Other"] == []  # every setting has its group
    assert all(set(row) == {"key", "label", "help", "kind", "value", "source", "default", "restart", "overridden",
                            "locked", "locked_why", "input", "choices", "min", "max", "step", "unit", "placeholder", "separator",
                            "pending"} for row in rows)
    assert all(set(group) == {"name", "description", "settings"} for group in settings["groups"])
    assert all(row["kind"] in ("bool", "int", "str", "list", "map", "secret") for row in rows)
    port = next(row for row in rows if row["key"] == "QWEN_PORT")
    assert port == {**port, "value": "8090", "source": "default", "default": "8090", "restart": True, "overridden": False,
                    "locked": False, "locked_why": None}
    assert set(models) == {"models", "fallback"}
    assert all(set(m) == {"id", "context", "max_output", "source", "capabilities", "project"} for m in models["models"])
    assert models["fallback"] == {"rules": "", "on": ["unavailable", "rate_limit", "upstream", "refusal"],
                                  "valid": True, "error": None}


def test_chats_lists_only_this_logins_records_with_age_filter():
    old, new = record(str(uuid.uuid4()), age=8 * 86400), record(str(uuid.uuid4()))
    record("chat-not-a-uuid", age=9 * 86400)
    record(str(uuid.uuid4()), account="someone-else", age=9 * 86400)
    with serve() as http:
        body = http.get("/ui/api/chats", params={"older_than": "7d"}).json()
        bad = http.get("/ui/api/chats", params={"older_than": "soon"})
    assert [c["id"] for c in body["chats"]] == ["chat-not-a-uuid", old]
    assert [c["prunable"] for c in body["chats"]] == [False, True]
    assert body["total"] == 3 and new not in json.dumps(body)
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "invalid_request"


# ---------------------------------------------------------------------------
# Session token


def test_writes_need_the_session_token():
    with serve() as http:
        page = token_of(http)
        missing = http.post("/ui/api/captcha/focus", headers={"Sec-Fetch-Site": "same-origin"})
        wrong = http.post("/ui/api/captcha/focus", headers={**page, "X-QP-Token": "x" * 43})
        not_the_page = http.post("/ui/api/captcha/focus", headers={"X-QP-Token": page["X-QP-Token"]})
        right = http.post("/ui/api/captcha/focus", headers=page)
    for response in (missing, wrong):
        assert response.status_code == 403 and response.json()["error"]["code"] == "bad_ui_token"
    assert not_the_page.status_code == 403 and not_the_page.json()["error"]["code"] == "forbidden"
    assert right.status_code == 200 and right.json() == {"ok": False}  # a fake transport has no window


@pytest.mark.parametrize("headers", [
    {"Sec-Fetch-Site": "cross-site"},
    {"Sec-Fetch-Site": "same-site"},
    {"Origin": "http://localhost:5173"},       # loopback, so the guard lets it through, but not this origin
    {"Origin": "http://127.0.0.1:8091"},
    {"Sec-Fetch-Site": "same-origin", "Origin": "http://localhost:8090"},
])
def test_session_is_refused_to_other_pages(headers):
    with serve() as http:
        response = http.get("/ui/api/session", headers=headers)
    assert response.status_code == 403 and response.json()["error"]["code"] == "forbidden"
    assert "token" not in response.text


@pytest.mark.parametrize("headers", [{}, {"Sec-Fetch-Site": "same-origin"},
                                     {"Sec-Fetch-Site": "same-origin", "Origin": "http://127.0.0.1:8090"}])
def test_session_is_given_to_the_page_itself(headers):
    with serve() as http:
        assert http.get("/ui/api/session", headers=headers).status_code == 200


def test_the_guard_still_applies_and_ui_gets_no_cors(ui_dir):
    with serve() as http:
        bad_host = http.get("/ui/api/status", headers={"Host": "evil.example"})
        page_bad_host = http.get("/ui", headers={"Host": "evil.example:8090"})
        foreign = http.get("/ui/api/status", headers={"Origin": "https://evil.example"})
        local_page = http.get("/ui/api/status", headers={"Origin": "http://localhost:5173"})
        preflight = http.options("/ui/api/settings", headers={
            "Origin": "http://localhost:5173", "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "x-qp-token, content-type"})
        api_preflight = http.options("/v1/chat/completions", headers={
            "Origin": "http://localhost:5173", "Access-Control-Request-Method": "POST"})
    assert bad_host.status_code == 403 and bad_host.json()["error"]["code"] == "forbidden_host"
    assert page_bad_host.status_code == 403
    assert foreign.status_code == 403 and foreign.json()["error"]["code"] == "forbidden_origin"
    assert local_page.status_code == 200 and "access-control-allow-origin" not in local_page.headers
    assert preflight.status_code != 204 and "access-control-allow-origin" not in preflight.headers
    assert api_preflight.status_code == 204  # the API keeps its CORS


# ---------------------------------------------------------------------------
# Static files and headers

HEADERS = {
    "cache-control": "no-store",
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    "x-frame-options": "DENY",
    "content-security-policy": "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                               "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
}


@pytest.mark.parametrize("path", ["/ui", "/ui/", "/ui/assets/app.js", "/ui/assets/app.css", "/ui/assets/logo.svg",
                                  "/ui/api/status", "/ui/nothing", "/ui/assets/missing.js"])
def test_security_headers_on_every_ui_response(ui_dir, path):
    with serve() as http:
        response = http.get(path)
    for name, value in HEADERS.items():
        assert response.headers.get(name) == value, (path, name)


def test_page_and_assets_are_served_with_their_types(ui_dir):
    with serve() as http:
        page, js, css, svg = (http.get(p) for p in ("/ui", "/ui/assets/app.js", "/ui/assets/app.css",
                                                     "/ui/assets/logo.svg"))
        health = http.get("/health")
    assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
    assert "qwen-proxy" in page.text
    assert js.headers["content-type"].startswith("text/javascript") and js.text == "export {};"
    assert css.headers["content-type"].startswith("text/css")
    assert svg.headers["content-type"].startswith("image/svg+xml")
    assert "content-security-policy" not in health.headers  # only /ui gets them


@pytest.mark.parametrize("path", [
    "/ui/assets/..%2f..%2fsettings.py",
    "/ui/assets/..%2fsettings.py",
    "/ui/assets/..%5c..%5csettings.py",
    "/ui/assets/..%5csettings.py",
    "/ui/assets/%2e%2e%2findex.html",
    "/ui/assets/secret.py",
    "/ui/assets/.hidden.js",
    "/ui/assets/%2Fetc%2Fpasswd",
    "/ui/assets/C:%5CWindows%5Cwin.ini",
    "/ui/assets/C:%2FWindows%2Fwin.ini",
    "/ui/assets/app.js%00.py",
    "/ui/assets/",
    "/ui/settings.py",
    "/ui/..%2fdashboard.py",
    "/ui/index.html",
])
def test_static_path_tricks_are_not_found(ui_dir, path):
    with serve() as http:
        response = http.get(path)
    assert response.status_code == 404, path
    assert "OUTSIDE" not in response.text and "SECRET" not in response.text


def test_missing_page_files_are_a_clear_503(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "UI_DIR", tmp_path / "no-ui")
    with serve() as http:
        response = http.get("/ui")
    assert response.status_code == 503
    assert "dashboard files are missing" in response.json()["error"]["message"]


def test_the_packaged_page_is_served_or_reported_missing():
    """The real ui/ folder: the page agent may not have written index.html yet."""
    with serve() as http:
        response = http.get("/ui/")
    if (dashboard.UI_DIR / "index.html").is_file():
        assert response.status_code == 200 and response.headers["content-type"].startswith("text/html")
    else:
        assert response.status_code == 503 and "dashboard files are missing" in response.text


# ---------------------------------------------------------------------------
# Chats: prune and forget


def prune_qwen() -> FakeQwen:
    return FakeQwen(json_routes={**MODELS, BATCH: {"success": True, "data": {"status": True}}})


def test_prune_deletes_through_the_transport_and_updates_the_record():
    ids = [record(str(uuid.uuid4()), age=86400), record(str(uuid.uuid4()), age=86400)]
    keep = record(str(uuid.uuid4()))
    qwen = prune_qwen()
    with serve(qwen=qwen) as http:
        response = http.post("/ui/api/chats/prune", headers=token_of(http), json={"ids": ids, "confirm": "DELETE 2"})
    assert response.status_code == 200
    assert response.json() == {"deleted": 2, "gone": 0, "failed": 0, "errors": []}
    sent = [c for c in qwen.called("fetch_json") if c["path"] == BATCH[1]]
    assert [c["payload"] for c in sent] == [{"ids": ids}]
    assert [r.id for r in CHATS.records()] == [keep]


@pytest.mark.parametrize("case", ["unknown", "not_uuid", "other_login", "confirm", "confirm_count", "too_many",
                                  "empty", "repeat", "no_token"])
def test_prune_refusals_send_nothing(case):
    mine = record(str(uuid.uuid4()))
    ids, confirm = [mine], "DELETE 1"
    if case == "unknown":
        ids = [mine, str(uuid.uuid4())]
        confirm = "DELETE 2"
    elif case == "not_uuid":
        ids = [record("chat-0000-not-uuid")]
    elif case == "other_login":
        ids = [record(str(uuid.uuid4()), account="another-login")]
    elif case == "confirm":
        confirm = "delete 1"
    elif case == "confirm_count":
        confirm = "DELETE 2"
    elif case == "too_many":
        ids = [record(str(uuid.uuid4())) for _ in range(201)]
        confirm = "DELETE 201"
    elif case == "empty":
        ids, confirm = [], "DELETE 0"
    elif case == "repeat":
        ids, confirm = [mine, mine], "DELETE 2"
    qwen = prune_qwen()
    before = {r.id for r in CHATS.records()}
    with serve(qwen=qwen) as http:
        headers = {} if case == "no_token" else token_of(http)
        response = http.post("/ui/api/chats/prune", headers=headers, json={"ids": ids, "confirm": confirm})
    assert response.status_code == (403 if case == "no_token" else 400), response.text
    assert [c for c in qwen.called("fetch_json") if "chats" in c["path"]] == []
    assert {r.id for r in CHATS.records()} == before


def test_forget_drops_records_without_deleting():
    ids = [record(str(uuid.uuid4())), record("chat-0000-not-uuid")]
    qwen = prune_qwen()
    with serve(qwen=qwen) as http:
        response = http.post("/ui/api/chats/forget", headers=token_of(http), json={"ids": ids})
        bad = http.post("/ui/api/chats/forget", headers=token_of(http), json={"ids": ["../x"]})
    assert response.json() == {"forgotten": 2} and CHATS.records() == []
    assert bad.status_code == 400
    assert [c for c in qwen.called("fetch_json") if "chats" in c["path"]] == []


# ---------------------------------------------------------------------------
# Settings


def test_a_bad_setting_is_a_400_with_the_message():
    with serve() as http:
        headers = token_of(http)
        port = http.post("/ui/api/settings", headers=headers, json={"key": "QWEN_PORT", "value": "eighty"})
        rules = http.post("/ui/api/settings", headers=headers,
                          json={"key": "QWEN_PROXY_FALLBACK_MODELS", "value": "qwen4-max-thinking"})
        unknown = http.post("/ui/api/settings", headers=headers, json={"key": "NOPE", "value": "1"})
        not_json = http.post("/ui/api/settings", headers=headers, content="key=QWEN_PORT")
    assert port.status_code == 400 and "QWEN_PORT: expected an integer" in port.json()["error"]["message"]
    assert rules.status_code == 400 and "base model id" in rules.json()["error"]["message"]
    assert unknown.status_code == 400 and "unknown setting" in unknown.json()["error"]["message"]
    assert not_json.status_code == 415


def test_a_live_setting_is_applied_and_unset_restores_the_default():
    from qwen_proxy.settings import config_file_path, get_settings

    with serve() as http:
        headers = token_of(http)
        off = http.post("/ui/api/settings", headers=headers, json={"key": "qwen_reuse_chats", "value": "0"}).json()
        assert get_settings().reuse_chats is False
        shown = http.get("/ui/api/settings").json()
        unset = http.post("/ui/api/settings", headers=headers, json={"key": "QWEN_REUSE_CHATS", "value": None}).json()
    assert off == {"ok": True, "applied": True, "restart": False, "note": None}
    row = next(r for g in shown["groups"] for r in g["settings"] if r["key"] == "QWEN_REUSE_CHATS")
    assert (row["value"], row["source"]) == ("0", "config")
    assert unset["applied"] is True and get_settings().reuse_chats is True
    assert "QWEN_REUSE_CHATS" not in config_file_path().read_text(encoding="utf-8")


def test_a_startup_setting_needs_a_restart_and_an_overridden_one_says_why(monkeypatch):
    from qwen_proxy.settings import get_settings

    monkeypatch.setenv("QWEN_PROJECT", "from-env")
    settings = load_settings()
    with serve(settings) as http:
        headers = token_of(http)
        port = http.post("/ui/api/settings", headers=headers, json={"key": "QWEN_PORT", "value": "9000"}).json()
        project = http.post("/ui/api/settings", headers=headers, json={"key": "QWEN_PROJECT", "value": "x"}).json()
    assert port["applied"] is False and port["restart"] is True and get_settings().port == 8090
    assert project["applied"] is False and "environment" in project["note"] and get_settings().project == "from-env"


def test_a_secret_is_never_returned(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    mcp_path = tmp_path / "mcp.json"
    write_mcp(mcp_path)
    with serve(Settings(mcp_config=mcp_path)) as http:
        headers = token_of(http)
        saved = http.post("/ui/api/settings", headers=headers, json={"key": "QWEN_API_KEY", "value": SECRET_KEY})
        logging.getLogger("qwen_proxy.test").info("the key is %s", SECRET_KEY)
        texts = [http.get(p).text for p in ("/ui/api/settings", "/ui/api/status", "/ui/api/logs", "/ui/api/requests",
                                            "/ui/api/projects", "/ui/api/chats", "/ui/api/mcp", "/ui/api/models")]
        row = next(r for g in http.get("/ui/api/settings").json()["groups"] for r in g["settings"]
                   if r["key"] == "QWEN_API_KEY")
        unset = http.post("/ui/api/settings", headers=headers, json={"key": "QWEN_API_KEY", "value": None}).json()
        after = next(r for g in http.get("/ui/api/settings").json()["groups"] for r in g["settings"]
                     if r["key"] == "QWEN_API_KEY")
    assert saved.status_code == 200 and saved.json()["applied"] is True
    assert all(SECRET_KEY not in text and SECRET_KEY[-12:] not in text for text in texts)
    assert (row["value"], row["kind"], row["default"]) == ("set", "secret", None)
    assert unset["ok"] is True and after["value"] is None


# ---------------------------------------------------------------------------
# Logs


def test_secret_looking_values_in_server_logs_are_masked(caplog):
    caplog.set_level(logging.INFO)
    with serve(Settings(api_key="access-token-abc|refresh-token-xyz-123")) as http:
        refused = http.get("/v1/models", headers={"Host": JWT})   # the guard logs the Host it refuses
        logging.getLogger("qwen_proxy.server").info("upstream said Authorization: Bearer abc.def-ghi and %s",
                                                    "refresh-token-xyz-123")
        lines = http.get("/ui/api/logs").json()["lines"]
    assert refused.status_code == 403
    text = json.dumps(lines)
    assert "refused GET /v1/models" in text and "[redacted-jwt]" in text and JWT not in text
    assert "abc.def-ghi" not in text and "refresh-token-xyz-123" not in text
    assert "dashboard: http://127.0.0.1:8090/ui" in text  # the start line


def test_logs_page_with_after_limit_and_level(caplog):
    caplog.set_level(logging.INFO)
    with serve() as http:
        start = eventlog.LOGS.last_seq
        log = logging.getLogger("qwen_proxy.test")
        for n in range(5):
            (log.warning if n == 3 else log.info)("line %d", n)
        first = http.get("/ui/api/logs", params={"after": start, "limit": 2}).json()
        rest = http.get("/ui/api/logs", params={"after": first["next"]}).json()
        warnings = http.get("/ui/api/logs", params={"after": start, "level": "WARNING"}).json()
        bad = http.get("/ui/api/logs", params={"limit": 501})
        bad_level = http.get("/ui/api/logs", params={"level": "LOUD"})
    assert [line["message"] for line in first["lines"]] == ["line 0", "line 1"]
    assert first["next"] == first["lines"][-1]["seq"]
    assert [line["message"] for line in rest["lines"]][:3] == ["line 2", "line 3", "line 4"]
    assert [line["message"] for line in warnings["lines"]] == ["line 3"]
    assert bad.status_code == 400 and bad_level.status_code == 400


def test_ring_buffer_keeps_2000_lines_and_counts_what_it_dropped():
    buffer = eventlog.LogBuffer()
    for n in range(2050):
        buffer.add("INFO", logging.INFO, "t", f"m{n}")
    lines, following, dropped = buffer.since(0, limit=500)
    assert lines[0].seq == 51 and dropped == 50 and following == lines[-1].seq
    assert buffer.since(10_000)[0][0].seq == 51  # a stale `after` (server restarted) starts again


def scope_for(path: str, query: str = "") -> dict:
    return {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET", "scheme": "http",
        "path": path, "raw_path": path.encode(), "query_string": query.encode(), "root_path": "",
        "headers": [(b"host", b"127.0.0.1:8090")], "server": ("127.0.0.1", 8090), "client": ("127.0.0.1", 50000),
    }


async def run_stream(app, until):
    """Drive the stream route as a real server would; ``until(sent, disconnect)`` decides when to leave."""
    sent: list[bytes] = []
    disconnect = asyncio.Event()
    first = True

    async def receive():
        nonlocal first
        if first:
            first = False
            return {"type": "http.request", "body": b"", "more_body": False}
        await disconnect.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.body":
            sent.append(message.get("body", b""))

    task = asyncio.ensure_future(app(scope_for("/ui/api/logs/stream", f"after={eventlog.LOGS.last_seq}"), receive, send))
    try:
        await until(sent, disconnect)
        await asyncio.wait_for(task, 5)
    finally:
        task.cancel()
    return b"".join(sent).decode()


async def test_log_stream_delivers_new_lines_and_ends_on_disconnect(monkeypatch):
    monkeypatch.setattr(dashboard, "POLL_SECONDS", 0.05)
    set_settings(Settings())
    app = create_app(backend_factory=lambda: QwenClient(FakeQwen()))
    eventlog.install()
    try:
        async def until(sent, disconnect):
            await asyncio.sleep(0.1)
            logging.getLogger("qwen_proxy.server").warning("a new line with Bearer abc.secret")
            for _ in range(100):
                if b"a new line" in b"".join(sent):
                    break
                await asyncio.sleep(0.02)
            disconnect.set()

        text = await run_stream(app, until)
    finally:
        eventlog.uninstall()
    event = json.loads(next(b for b in text.split("\n\n") if "a new line" in b)[len("data: "):])
    assert event["message"] == "a new line with Bearer [redacted]" and event["level"] == "WARNING"


async def test_log_stream_ends_when_the_server_stops_and_keeps_alive(monkeypatch):
    monkeypatch.setattr(dashboard, "POLL_SECONDS", 0.02)
    monkeypatch.setattr(dashboard, "KEEPALIVE_SECONDS", 0.05)
    set_settings(Settings())
    app = create_app(backend_factory=lambda: QwenClient(FakeQwen()))
    eventlog.install()

    async def until(sent, disconnect):
        # Waits for the keep-alive rather than a fixed 0.3 s, which a slow moment of the full suite overran.
        for _ in range(250):
            if b": keep-alive" in b"".join(sent):
                break
            await asyncio.sleep(0.02)
        eventlog.uninstall()   # what the app's shutdown (or uvicorn's Ctrl+C) does

    text = await run_stream(app, until)
    assert ": keep-alive" in text


# ---------------------------------------------------------------------------
# Requests


def test_a_chat_request_is_summarised_without_its_text():
    qwen = FakeQwen(qwen_sse("SECRET-REPLY-TEXT"), qwen_sse("streamed", rid="resp-2"), json_routes={
        **MODELS,
        ("GET", "/api/v2/projects/pid-1"): {"success": True, "data": {"id": "pid-1", "name": "alpha"}},
    })
    with serve(Settings(project="alpha", project_id="pid-1"), qwen) as http:
        reply = http.post("/v1/chat/completions", json={
            "model": "qwen4-max", "messages": [{"role": "user", "content": "SECRET-PROMPT-TEXT"}]})
        streamed = http.post("/v1/chat/completions", json={
            "model": "qwen4-max", "stream": True, "messages": [{"role": "user", "content": "other words"}]})
        refused = http.post("/v1/chat/completions", json={"messages": []})
        body = http.get("/ui/api/requests").json()
    assert reply.status_code == 200 and streamed.status_code == 200
    bad, second, first = body["requests"]
    assert first == {**first, "endpoint": "/v1/chat/completions", "model": "qwen4-max", "model_used": "qwen4-max",
                     "project": "alpha", "project_source": "default", "chat": "new", "chat_id": "chat-0001",
                     "stream": False, "status": 200, "tokens": {"prompt": 3, "completion": 4}, "switches": [],
                     "error": None}
    assert isinstance(first["duration_ms"], int) and first["duration_ms"] >= 0 and first["t"]
    assert second["stream"] is True and second["status"] == 200 and second["chat_id"] == "chat-0002"
    assert bad["status"] == 400 and bad["error"].startswith("invalid_request: messages")
    text = json.dumps(body)
    assert "SECRET-PROMPT-TEXT" not in text and "SECRET-REPLY-TEXT" not in text and "other words" not in text


# ---------------------------------------------------------------------------
# MCP, captcha, account


def test_mcp_switches_go_through_the_config_functions(tmp_path, monkeypatch):
    mcp_path = tmp_path / "mcp.json"
    write_mcp(mcp_path)
    probes = []

    async def probe(entry, *, timeout=20, log_path=None):
        probes.append(entry.name)
        return [tool("read"), tool("write")], "ready (2 tools)"

    monkeypatch.setattr(mcp_config, "probe_tools", probe)
    with serve(Settings(mcp_config=mcp_path)) as http:
        headers = token_of(http)
        off = http.post("/ui/api/mcp/files", headers=headers, json={"disabled": True}).json()
        auto = http.post("/ui/api/mcp/files", headers=headers, json={"auto_approve": {"read": True}}).json()
        blocked = http.post("/ui/api/mcp/files", headers=headers, json={"allowed": {"write": False}}).json()
        missing = http.post("/ui/api/mcp/nope", headers=headers, json={"disabled": True})
        bad = http.post("/ui/api/mcp/files", headers=headers, json={"allowed": {"write": "no"}})
        empty = http.post("/ui/api/mcp/files", headers=headers, json={})
        no_token = http.post("/ui/api/mcp/files", json={"disabled": False})
    assert off["disabled"] is True and auto["auto_approve"] == ["read"]
    assert blocked["allowed_tools"] == ["read"] and probes == ["files"]  # blocking needs the full tool list once
    assert missing.status_code == 404 and bad.status_code == 400 and empty.status_code == 400
    assert no_token.status_code == 403
    saved = json.loads(mcp_path.read_text(encoding="utf-8"))["mcpServers"]["files"]
    assert saved["disabled"] is True and saved["autoApprove"] == ["read"] and saved["allowedTools"] == ["read"]


def test_captcha_focus_uses_the_transports_focus():
    class Window(FakeQwen):
        focused = 0

        async def focus(self):
            self.focused += 1
            return True

    qwen = Window(json_routes=MODELS)
    with serve(qwen=qwen) as http:
        response = http.post("/ui/api/captcha/focus", headers=token_of(http))
    assert response.json() == {"ok": True} and qwen.focused == 1


def test_account_recheck_reads_qwen_at_most_every_30_seconds():
    routes = {**MODELS,
              ("GET", SETTINGS_PATH): {"success": True, "data": {"memory": {"enable_memory": True},
                                                                  "personalization": {"enable_for_new_chat": False}}},
              ("GET", CONFIG_PATH): {"success": True, "data": {}}}
    qwen = FakeQwen(json_routes=routes)
    with serve(qwen=qwen) as http:
        headers = token_of(http)
        before = {row["id"]: row for row in http.get("/ui/api/status").json()["doctor"]}
        first = http.post("/ui/api/account/recheck", headers=headers).json()
        second = http.post("/ui/api/account/recheck", headers=headers).json()
    reads = [c for c in qwen.called("fetch_json") if c["path"] == SETTINGS_PATH]
    assert before["login"]["state"] == "unknown" and before["memory"]["state"] == "unknown"
    rows = {row["id"]: row for row in first}
    assert rows["login"]["state"] == "ok" and rows["memory"]["state"] == "bad" and "Memory" in rows["memory"]["fix"]
    assert second == first and len(reads) == 1
    assert {c["method"] for c in qwen.called("fetch_json")} == {"GET"}


# ---------------------------------------------------------------------------
# Switched off


# Not /ui/api/logs/stream: if this broke, TestClient would wait on it forever (same router dependency anyway).
UI_PATHS = ["/ui", "/ui/", "/ui/assets/app.js", "/ui/api/session", "/ui/api/status", "/ui/api/logs",
            "/ui/api/requests", "/ui/api/settings", "/ui/api/models", "/ui/whatever"]


@pytest.mark.parametrize("how", ["settings", "env", "flag"])
def test_ui_off_is_404_everywhere(ui_dir, monkeypatch, how):
    if how == "settings":
        settings = Settings(ui=False)
    elif how == "env":
        monkeypatch.setenv("QWEN_PROXY_UI", "0")
        reset_settings()
        settings = load_settings()
    else:
        settings = cli.settings_from_args(cli._build_parser().parse_args(["serve", "--no-ui"]))
    assert settings.ui is False
    with serve(settings) as http:
        gets = [http.get(path) for path in UI_PATHS]
        post = http.post("/ui/api/settings", json={"key": "QWEN_PORT", "value": "1"})
        health = http.get("/health")
    assert all(r.status_code == 404 for r in gets), [(p, r.status_code) for p, r in zip(UI_PATHS, gets)]
    assert post.status_code == 404 and health.status_code == 200
