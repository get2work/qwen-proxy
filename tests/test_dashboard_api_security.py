"""The dashboard review's findings, through the real app: no GET starts or changes anything and other sites cannot
read; every other route needs the page's token AND Sec-Fetch-Site: same-origin; locked settings; masked secrets
are never saved as values; secrets in URL paths and fragments are masked; project names that break paths."""

from __future__ import annotations

import json
import logging
import re
import warnings

import pytest

from qwen_proxy import cli
from qwen_proxy.mcp import config as mcp_config
from qwen_proxy.mcp.config import ServerEntry
from qwen_proxy.mcp.manager import ToolInfo
from qwen_proxy.server import dashboard
from qwen_proxy.settings import Settings, config_file_path, get_settings
from test_dashboard_api import MODELS, fresh_state, serve, token_of  # noqa: F401  (autouse fixture)
from test_integration_chat import FakeQwen

SECRET = "sk-abcdefghijklmnopqrstuvwxyz"
PATH_TOKEN = "SECRETPATHTOKEN1234567"
WEB_URL = f"https://user:hunter2-password@mcp.example/k/{PATH_TOKEN}/sse?key=abcdefghijklmnop&page=2#frag-secret"


@pytest.fixture
def mcp_path(tmp_path):
    path = tmp_path / "mcp.json"
    path.write_text(json.dumps({"mcpServers": {
        "files": {"command": "npx", "args": ["--token", SECRET], "env": {"API_KEY": "env-secret-value-0123456789"}},
        "web": {"type": "http", "url": WEB_URL},
    }}), encoding="utf-8")
    return path


@pytest.fixture
def probes(monkeypatch):
    started: list[str] = []

    async def probe(entry, *, timeout=20, log_path=None):
        started.append(entry.name)
        return [ToolInfo(f"{entry.name}__t", entry.name, "t", "a tool", {}, False, True)], "ready (1 tool)"

    monkeypatch.setattr(mcp_config, "probe_tools", probe)
    return started


@pytest.fixture
def app(mcp_path, probes):
    qwen = FakeQwen(json_routes=MODELS)
    with serve(Settings(mcp_config=mcp_path, project_header=True), qwen) as http:
        http.qwen = qwen
        http.safe = token_of(http)
        yield http


def ui_routes(http, *, get: bool) -> list[tuple[str, str]]:
    """(method, path) of every /ui/api route the app has, path parameters filled with the server name 'files'."""
    with warnings.catch_warnings():  # multi-method routes repeat an operation id; irrelevant here
        warnings.simplefilter("ignore", UserWarning)
        schema = http.app.openapi()
    found = [(method.upper(), re.sub(r"\{[^}]+\}", "files", path))
             for path, operations in schema["paths"].items() if path.startswith("/ui/api/")
             for method in operations if (method == "get") == get and method != "head"]
    assert len(found) >= 10, found  # a route list that came back empty would pass every check below
    return found


def qwen_calls(http) -> list:
    return [c for c in http.qwen.calls if c.method != "start"]


def stored(path):
    return json.loads(path.read_text(encoding="utf-8"))["mcpServers"]


# ---------------------------------------------------------------------------
# 1. No GET starts a process, calls Qwen or changes anything; other sites cannot read


def test_the_tools_listing_is_a_post_of_the_page(app, probes):
    img = app.get("/ui/api/mcp/files/tools", headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Dest": "image"})
    plain_get = app.get("/ui/api/mcp/files/tools")
    no_token = app.post("/ui/api/mcp/files/tools", headers={"Sec-Fetch-Site": "same-origin"})
    token_only = app.post("/ui/api/mcp/files/tools", headers={"X-QP-Token": app.safe["X-QP-Token"]})
    other_site = app.post("/ui/api/mcp/files/tools", headers={**app.safe, "Sec-Fetch-Site": "same-site"})
    assert img.status_code == 403 and plain_get.status_code == 404
    assert [r.status_code for r in (no_token, token_only, other_site)] == [403, 403, 403]
    assert probes == []
    page = app.post("/ui/api/mcp/files/tools", headers=app.safe)
    assert page.status_code == 200 and page.json()["ok"] is True and probes == ["files"]


def test_no_get_starts_calls_or_changes_anything(app, mcp_path, probes, isolated_home):
    (isolated_home / ".claude.json").write_text(json.dumps({"mcpServers": {"fresh": {"command": "node"}}}),
                                                encoding="utf-8")
    state = app.app.state.ui
    before = (mcp_path.read_bytes(), config_file_path().exists(), dict(state.imports), dict(state.tools),
              set(state.pending), state.rechecked)
    routes = [r for r in ui_routes(app, get=True) if r[1] != "/ui/api/logs/stream"]  # endless; reads only
    assert ("GET", "/ui/api/mcp") in routes and len(routes) >= 9
    for _, path in routes:
        for headers in ({}, {"Sec-Fetch-Site": "same-origin"}):
            # TestClient's peer is not loopback. Even progress is private to trusted callers.
            expected = (403,) if path == "/ui/api/live-check" else (200, 404)
            assert app.get(path, headers=headers).status_code in expected, path
    after = (mcp_path.read_bytes(), config_file_path().exists(), dict(state.imports), dict(state.tools),
             set(state.pending), state.rechecked)
    assert probes == [] and qwen_calls(app) == [] and after == before


@pytest.mark.parametrize("site", ["cross-site", "same-site"])
def test_other_sites_cannot_read_the_api(app, site):
    for _, path in ui_routes(app, get=True):  # the stream too: refused before it starts
        response = app.get(path, headers={"Sec-Fetch-Site": site})
        assert response.status_code == 403 and response.json()["error"]["code"] == "forbidden", path
        assert "token" not in response.json()


@pytest.mark.parametrize("site", [None, "same-origin", "none"])
def test_the_page_and_local_tools_can_read(app, site):
    headers = {} if site is None else {"Sec-Fetch-Site": site}
    for path in ("/ui/api/status", "/ui/api/mcp", "/ui/api/settings", "/ui/api/logs"):
        assert app.get(path, headers=headers).status_code == 200, path


# ---------------------------------------------------------------------------
# 4. Every write: token AND Sec-Fetch-Site: same-origin


@pytest.mark.parametrize("headers", ["token_only", "cross-site", "same-site", "none"])
def test_every_write_needs_the_page_itself(app, mcp_path, probes, headers):
    sent = {"token_only": {"X-QP-Token": app.safe["X-QP-Token"]},
            "cross-site": {**app.safe, "Sec-Fetch-Site": "cross-site"},
            "same-site": {**app.safe, "Sec-Fetch-Site": "same-site"},
            "none": {**app.safe, "Sec-Fetch-Site": "none"}}[headers]
    before = mcp_path.read_bytes()
    routes = ui_routes(app, get=False)
    assert {("POST", "/ui/api/settings"), ("POST", "/ui/api/chats/prune"), ("POST", "/ui/api/chats/forget"),
            ("POST", "/ui/api/mcp/files"), ("POST", "/ui/api/captcha/focus"), ("POST", "/ui/api/captcha/recheck"),
            ("POST", "/ui/api/account/recheck"),
            ("POST", "/ui/api/mcp/files/tools"), ("POST", "/ui/api/mcp/import/claude/list")} <= set(routes)
    for method, path in routes:
        response = app.request(method, path, headers=sent, json={"key": "QWEN_REUSE_CHATS", "value": "0"})
        assert response.status_code == 403 and response.json()["error"]["code"] == "forbidden", (method, path)
    assert mcp_path.read_bytes() == before and not config_file_path().exists()
    assert probes == [] and qwen_calls(app) == [] and get_settings().reuse_chats is True


# ---------------------------------------------------------------------------
# 4. Locked settings


BRIEF_LOCKED = {"QWEN_PROXY_ALLOWED_HOSTS", "QWEN_PROXY_ALLOWED_ORIGINS", "QWEN_HOST",
                "QWEN_CHROME", "QWEN_PROXY_UI"}


def test_locked_settings_are_read_only_from_the_dashboard(app):
    assert BRIEF_LOCKED <= dashboard.LOCKED
    rows = {r["key"]: r for g in app.get("/ui/api/settings").json()["groups"] for r in g["settings"]}
    assert {k for k, r in rows.items() if r["locked_why"] == "expert"} == dashboard.LOCKED - {"QWEN_PROXY_URL"}
    for key in sorted(dashboard.LOCKED):
        for value in ("*", None):
            response = app.post("/ui/api/settings", headers=app.safe, json={"key": key.lower(), "value": value})
            assert response.status_code == 403, (key, value)
            error = response.json()["error"]
            assert error["code"] == "setting_locked" and "qwen-proxy config set" in error["message"]
    assert not config_file_path().exists()
    assert get_settings().allowed_hosts == () and get_settings().browser_path is None
    # what the review showed: after allowed_hosts=*, a rebinding host got the token
    rebinding = app.get("/ui/api/session", headers={"Host": "evil.example:8090", "Sec-Fetch-Site": "same-origin"})
    assert rebinding.status_code == 403 and "token" not in rebinding.text
    assert app.post("/ui/api/settings", headers=app.safe, json={"key": "QWEN_PORT", "value": "9000"}).status_code == 200


# ---------------------------------------------------------------------------
# 2. A mask is never saved as a value


def test_inserting_an_argument_before_a_secret_keeps_it(app, mcp_path):
    shown = next(s for s in app.get("/ui/api/mcp").json()["servers"] if s["name"] == "files")["args"]
    assert shown == ["--token", "***wxyz"]
    response = app.put("/ui/api/mcp/files", headers=app.safe, json={"args": ["-v", *shown]})
    assert response.status_code == 200, response.text
    assert stored(mcp_path)["files"]["args"] == ["-v", "--token", SECRET]
    moved = app.put("/ui/api/mcp/files", headers=app.safe, json={"args": ["--api-token", "***wxyz", "-v"]})
    assert moved.status_code == 200 and stored(mcp_path)["files"]["args"] == ["--api-token", SECRET, "-v"]
    as_value = app.put("/ui/api/mcp/files", headers=app.safe, json={"args": ["--key=***wxyz"]})
    assert as_value.status_code == 200 and stored(mcp_path)["files"]["args"] == [f"--key={SECRET}"]


def test_two_secrets_with_the_same_mask_follow_their_flags(app, mcp_path):
    app.put("/ui/api/mcp/files", headers=app.safe, json={"args": ["--api-key", "abc123", "--password", "xyz789"]})
    shown = next(s for s in app.get("/ui/api/mcp").json()["servers"] if s["name"] == "files")["args"]
    assert shown == ["--api-key", "***", "--password", "***"]
    swapped = app.put("/ui/api/mcp/files", headers=app.safe, json={"args": ["-v", "--password", "***", "--api-key", "***"]})
    assert swapped.status_code == 200 and stored(mcp_path)["files"]["args"] == [
        "-v", "--password", "xyz789", "--api-key", "abc123"]
    guess = app.put("/ui/api/mcp/files", headers=app.safe, json={"args": ["--secret", "***"]})
    assert guess.status_code == 400 and "re-enter the secret value for argument 2" in guess.text


@pytest.mark.parametrize("args", [["--token", "***zzzz"], ["--token", "***"], ["API_KEY=***abcd"],
                                  ["https://h.example/sse?key=***mnop"]])
def test_a_mask_that_matches_no_stored_secret_is_refused(app, mcp_path, args):
    before = mcp_path.read_bytes()
    response = app.put("/ui/api/mcp/files", headers=app.safe, json={"args": args})
    assert response.status_code == 400
    assert "re-enter the secret value" in response.json()["error"]["fields"]["args"]
    assert mcp_path.read_bytes() == before


def test_a_new_server_cannot_be_given_a_mask(app, mcp_path):
    for body in ({"args": ["--token", "***wxyz"]}, {"env": {"API_KEY": "***wxyz"}}):
        response = app.post("/ui/api/mcp", headers=app.safe,
                            json={"name": "copy", "transport": "stdio", "command": "npx", **body})
        assert response.status_code == 400 and "re-enter the secret value" in response.text
    url = app.post("/ui/api/mcp", headers=app.safe,
                   json={"name": "web2", "transport": "http", "url": "https://h.example/sse?key=***mnop"})
    assert url.status_code == 400 and "re-enter the secret value" in url.json()["error"]["fields"]["url"]
    assert set(stored(mcp_path)) == {"files", "web"}


def test_a_url_keeps_its_secrets_when_another_part_changes(app, mcp_path):
    shown = next(s for s in app.get("/ui/api/mcp").json()["servers"] if s["name"] == "web")["url"]
    edited = shown.replace("mcp.example", "mcp2.example").replace("page=***", "page=3")
    response = app.put("/ui/api/mcp/web", headers=app.safe, json={"url": edited})
    assert response.status_code == 200, response.text
    assert stored(mcp_path)["web"]["url"] == WEB_URL.replace("mcp.example", "mcp2.example").replace("page=2", "page=3")
    bad = app.put("/ui/api/mcp/web", headers=app.safe, json={"url": "https://mcp.example/k/***9999/sse"})
    assert bad.status_code == 400 and "re-enter the secret value" in bad.json()["error"]["fields"]["url"]


def test_env_and_headers_never_store_a_mask(app, mcp_path):
    kept = app.put("/ui/api/mcp/files", headers=app.safe, json={"env": {"API_KEY": "***6789"}})
    assert kept.status_code == 200 and stored(mcp_path)["files"]["env"] == {"API_KEY": "env-secret-value-0123456789"}
    for env in ({"API_KEY": "***zzzz"}, {"OTHER": "***"}):
        response = app.put("/ui/api/mcp/files", headers=app.safe, json={"env": env})
        assert response.status_code == 400 and "re-enter the secret value" in response.json()["error"]["fields"]["env"]
    headers = app.put("/ui/api/mcp/web", headers=app.safe, json={"headers": {"Authorization": "***abcd"}})
    assert headers.status_code == 400 and "headers" in headers.json()["error"]["fields"]
    assert stored(mcp_path)["files"]["env"] == {"API_KEY": "env-secret-value-0123456789"}


# ---------------------------------------------------------------------------
# 3. Secrets in a URL's path, fragment and userinfo


def test_url_path_fragment_and_userinfo_are_masked_everywhere(app, mcp_path, caplog, isolated_home, capsys):
    caplog.set_level(logging.WARNING, logger="qwen_proxy.server")
    leaks = (PATH_TOKEN, "frag-secret", "hunter2", "abcdefghijklmnop")
    row = next(s for s in app.get("/ui/api/mcp").json()["servers"] if s["name"] == "web")
    assert row["url"] == "https://user:***word@mcp.example/k/***4567/sse?key=***mnop&page=***#***"
    assert row["target"] == row["url"]
    after_key = "https://h.example/api/token/short1/x"
    app.post("/ui/api/mcp", headers=app.safe, json={"name": "web3", "transport": "http", "url": after_key})
    logs = json.dumps(app.get("/ui/api/logs").json())
    assert "short1" not in logs and "added MCP server web3" in logs
    (isolated_home / ".claude.json").write_text(json.dumps({"mcpServers": {"cw": {"type": "http", "url": WEB_URL}}}),
                                                encoding="utf-8")
    candidates = app.post("/ui/api/mcp/import/claude/list", headers=app.safe).text
    assert cli.main(["mcp", "--mcp-config", str(mcp_path), "list"]) == 0
    printed = capsys.readouterr().out
    for text in (json.dumps(row), logs, candidates, printed, caplog.text):
        assert not any(leak in text for leak in leaks), text
    assert "mcp.example/k/***4567/sse" in printed


@pytest.mark.parametrize("url, shown", [
    ("http://127.0.0.1:47000/mcp", "http://127.0.0.1:47000/mcp"),
    ("https://h.example/v1/modelcontextprotocol/server-filesystem/sse", None),
    ("https://h.example/hooks/abcdef0123456789abcdef/x", "https://h.example/hooks/***cdef/x"),
    ("https://h.example/api-key/v1/mcp", "https://h.example/api-key/***/mcp"),
    ("https://tok@h.example/mcp", "https://***@h.example/mcp"),
    ("https://h.example/mcp#anything", "https://h.example/mcp#***"),
])
def test_mask_url_keeps_ordinary_parts_readable(url, shown):
    assert mcp_config.mask_url(url) == (url if shown is None else shown)
    assert mcp_config.unmask_url(mcp_config.mask_url(url), url) == url
    entry = ServerEntry("w", "http", url=url)
    assert mcp_config.describe_target(entry) == mcp_config.mask_url(url)


# ---------------------------------------------------------------------------
# 5. Project names


BAD_NAMES = ["../x", "a/b", "a\\b", "a..b", "q?x", "h#x", "p%2f", " lead", "trail ", "c\x01x", "c\x85x"]


def test_bad_project_names_are_refused_by_the_dashboard(app):
    for name in BAD_NAMES:
        response = app.post("/ui/api/projects", headers=app.safe, json={"name": name})
        assert response.status_code == 400 and "name" in response.json()["error"]["fields"], repr(name)
    assert not config_file_path().exists() and get_settings().projects_allowed == ()
    assert app.post("/ui/api/projects", headers=app.safe, json={"name": "rt_gi.v2 (main)"}).status_code == 200


@pytest.mark.parametrize("key, template", [("QWEN_PROJECTS_ALLOWED", "ok,{}"), ("QWEN_PROJECT", "{}"),
                                           ("QWEN_PROJECT_MAP", "D:/w/ok=ok;D:/w/x={}")])
@pytest.mark.parametrize("name", ["../x", "a/b", "q?x", "h#x", "p%x", "a\\b"])
def test_config_set_refuses_bad_project_names(key, template, name, capsys):
    assert cli.main(["config", "set", key, template.format(name)]) == 1
    assert "project name cannot contain" in capsys.readouterr().err
    assert not config_file_path().exists()


def test_config_set_and_the_dashboard_settings_route_accept_good_names(app):
    assert cli.main(["config", "set", "QWEN_PROJECT_MAP", "D:/w/a b=a b;D:\\w\\c=c"]) == 0
    bad = app.post("/ui/api/settings", headers=app.safe, json={"key": "QWEN_PROJECTS_ALLOWED", "value": "ok,../x"})
    assert bad.status_code == 400 and "cannot contain" in bad.json()["error"]["message"]


def test_models_never_list_a_bad_name(app):
    get_settings().projects_allowed = ("ok", "../x", "a?b")  # as a value from before this check would arrive
    ids = [m["id"] for m in app.get("/v1/models").json()["data"]]
    ui_ids = [m["id"] for m in app.get("/ui/api/models").json()["models"]]
    assert "qwen4-max@ok" in ids and "qwen4-max@ok" in ui_ids
    assert not [i for i in ids + ui_ids if "../x" in i or "a?b" in i]
    assert [e["name"] for e in app.get("/ui/api/projects").json()["entries"]] == ["ok"]


def test_a_bad_project_name_at_start_turns_the_setting_off(caplog):
    caplog.set_level(logging.ERROR)
    with serve(Settings(project_header=True, projects_allowed=("ok", "a/b"), project_map={"D:/w": "c#d"},
                        project="../up")) as http:
        ids = [m["id"] for m in http.get("/v1/models").json()["data"]]
    assert not [i for i in ids if "@" in i]
    settings = get_settings()
    assert (settings.projects_allowed, dict(settings.project_map), settings.project) == ((), {}, None)
    assert "QWEN_PROJECTS_ALLOWED: a project name cannot contain /" in caplog.text
