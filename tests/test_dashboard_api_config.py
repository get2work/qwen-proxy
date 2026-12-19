"""Adding, editing, deleting and importing MCP servers, and adding and removing projects, from the dashboard.

Through the real app over FakeQwen; no route here may reach Qwen, so each test checks the transport saw nothing.
"""

from __future__ import annotations

import json
import logging

import pytest

from qwen_proxy.server import dashboard
from qwen_proxy.settings import Settings, config_file_path, get_settings, load_settings
from test_dashboard_api import MODELS, fresh_state, serve  # noqa: F401  (autouse fixture)
from test_integration_chat import FakeQwen

SECRET = "sk-abcdefghijklmnopqrstuvwxyz"
ENV_SECRET = "env-value-that-must-never-leave-0123"


@pytest.fixture
def mcp_path(tmp_path):
    path = tmp_path / "mcp.json"
    path.write_text(json.dumps({"other": 1, "mcpServers": {
        "files": {"command": "npx", "args": ["-y", "files-server", "--token", SECRET], "env": {"API_KEY": ENV_SECRET},
                  "autoApprove": ["read"], "allowedTools": ["read", "write"], "x-note": "keep me"},
        "web": {"type": "http", "url": "https://mcp.example/sse?key=abcdefghijklmnop", "headers": {"Authorization": "Bearer zzz"}},
    }}), encoding="utf-8")
    return path


@pytest.fixture
def app(mcp_path):
    qwen = FakeQwen(json_routes=MODELS)
    with serve(Settings(mcp_config=mcp_path, project_header=True), qwen) as http:
        http.qwen = qwen
        http.safe = {"X-QP-Token": http.get("/ui/api/session").json()["token"], "Sec-Fetch-Site": "same-origin"}
        yield http
    assert [c for c in qwen.calls if c.method != "start"] == []  # nothing here talks to Qwen


def stored(path):
    return json.loads(path.read_text(encoding="utf-8"))


NEW = {"name": "notes", "transport": "stdio", "command": "uvx", "args": ["notes-mcp", "--api-key", SECRET],
       "env": {"NOTES_TOKEN": ENV_SECRET}, "timeout": 30, "disabled": False}


# ---------------------------------------------------------------------------
# Who may call them


@pytest.mark.parametrize("call", [
    ("POST", "/ui/api/mcp", NEW),
    ("PUT", "/ui/api/mcp/files", {"disabled": True}),
    ("DELETE", "/ui/api/mcp/files", {"confirm": "files"}),
    ("POST", "/ui/api/mcp/import/claude", {"keys": ["x"]}),
    ("POST", "/ui/api/mcp/import/claude/list", {}),
    ("POST", "/ui/api/projects", {"name": "p"}),
    ("DELETE", "/ui/api/projects/p", None),
])
@pytest.mark.parametrize("headers", ["no_token", "no_fetch_site", "cross-site", "same-site", "none"])
def test_config_routes_need_the_token_and_same_origin(app, mcp_path, call, headers):
    method, path, body = call
    before = mcp_path.read_text(encoding="utf-8")
    sent = {
        "no_token": {"Sec-Fetch-Site": "same-origin"},
        "no_fetch_site": {"X-QP-Token": app.safe["X-QP-Token"]},
        "cross-site": {**app.safe, "Sec-Fetch-Site": "cross-site"},
        "same-site": {**app.safe, "Sec-Fetch-Site": "same-site"},
        "none": {**app.safe, "Sec-Fetch-Site": "none"},
    }[headers]
    response = app.request(method, path, headers=sent, json=body)
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == ("bad_ui_token" if headers == "no_token" else "forbidden")
    assert mcp_path.read_text(encoding="utf-8") == before and not config_file_path().exists()


def test_import_listing_is_a_post_of_the_page(app, isolated_home):
    assert app.get("/ui/api/mcp/import/claude", headers={"Sec-Fetch-Site": "same-origin"}).status_code == 404
    assert app.post("/ui/api/mcp/import/claude/list", headers=app.safe).status_code == 200


# ---------------------------------------------------------------------------
# MCP: add


def test_add_a_server(app, mcp_path, caplog):
    caplog.set_level(logging.WARNING, logger="qwen_proxy.server")
    response = app.post("/ui/api/mcp", headers=app.safe, json=NEW)
    assert response.status_code == 200, response.text
    row = response.json()
    assert row["name"] == "notes" and row["auto_approve"] == [] and row["allowed_tools"] is None
    assert row["env"] == {"NOTES_TOKEN": "***"} and SECRET not in json.dumps(row)
    saved = stored(mcp_path)["mcpServers"]["notes"]
    assert saved == {"command": "uvx", "args": ["notes-mcp", "--api-key", SECRET], "env": {"NOTES_TOKEN": ENV_SECRET},
                     "timeout": 30}
    assert "added MCP server notes (stdio): uvx notes-mcp --api-key ***wxyz" in caplog.text
    assert ENV_SECRET not in caplog.text and SECRET not in caplog.text
    listed = app.get("/ui/api/mcp").text
    assert SECRET not in listed and ENV_SECRET not in listed and "Bearer zzz" not in listed


@pytest.mark.parametrize("body, field", [
    ({**NEW, "command": ""}, "command"),
    ({**NEW, "name": "bad name!"}, "name"),
    ({**NEW, "name": ""}, "name"),
    ({**NEW, "transport": "pipe"}, "transport"),
    ({**NEW, "timeout": -1}, "timeout"),
    ({**NEW, "timeout": True}, "timeout"),
    ({**NEW, "env": {"NOTES_TOKEN": "***"}}, "env"),
    ({**NEW, "env": {"NOTES_TOKEN": 5}}, "env"),
    ({**NEW, "args": "notes-mcp"}, "args"),
    ({**NEW, "auto_approve": ["everything"]}, "auto_approve"),
    ({"name": "w2", "transport": "http", "url": "ftp://x.example"}, "url"),
    ({"name": "w2", "transport": "http", "url": ""}, "url"),
    ({"name": "w2", "transport": "http", "url": "https://x.example", "args": ["a"]}, "args"),
    ({**NEW, "headers": {"X-Key": "v"}}, "headers"),
])
def test_add_validation_names_the_field(app, mcp_path, body, field):
    before = mcp_path.read_text(encoding="utf-8")
    response = app.post("/ui/api/mcp", headers=app.safe, json=body)
    assert response.status_code == 400, response.text
    error = response.json()["error"]
    assert field in error["fields"] and error["fields"][field] and error["message"]
    assert mcp_path.read_text(encoding="utf-8") == before


def test_add_needs_json(app):
    response = app.post("/ui/api/mcp", headers=app.safe, content=json.dumps(NEW))
    assert response.status_code == 415


def test_a_taken_name_is_409(app, mcp_path):
    response = app.post("/ui/api/mcp", headers=app.safe, json={**NEW, "name": "files"})
    assert response.status_code == 409 and response.json()["error"]["code"] == "mcp_exists"
    assert stored(mcp_path)["mcpServers"]["files"]["command"] == "npx"


@pytest.mark.parametrize("command, args", [
    ("qwen-proxy-mcp", []), ("uvx", ["qwen-proxy-mcp"]), ("python", ["-m", "qwen_proxy.mcp.server"]),
])
def test_a_server_that_runs_qwen_proxy_mcp_is_refused(app, mcp_path, command, args):
    response = app.post("/ui/api/mcp", headers=app.safe, json={**NEW, "command": command, "args": args})
    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "mcp_self" and "command" in error["fields"]
    assert "notes" not in stored(mcp_path)["mcpServers"]


# ---------------------------------------------------------------------------
# MCP: edit and delete


@pytest.mark.parametrize("path", ["/mcp/", "/./mcp", "/old/../mcp"])
def test_local_mcp_url_is_refused_on_add_and_edit(app, mcp_path, path):
    get_settings().port = 18432
    url = f"http://[::1]:18432{path}?token=private"
    before = stored(mcp_path)
    for response in (
        app.post("/ui/api/mcp", headers=app.safe, json={"name": "me", "transport": "http", "url": url}),
        app.put("/ui/api/mcp/web", headers=app.safe, json={"url": url}),
    ):
        assert response.status_code == 400 and "private" not in response.text
        error = response.json()["error"]
        assert error["code"] == "mcp_self" and "url" in error["fields"]
    assert stored(mcp_path) == before
    before["mcpServers"]["web"]["url"] = url
    mcp_path.write_text(json.dumps(before), encoding="utf-8")
    web = next(s for s in app.get("/ui/api/mcp").json()["servers"] if s["name"] == "web")
    assert web["is_self"]


def test_edit_keeps_secrets_unknown_keys_and_approvals(app, mcp_path, caplog):
    caplog.set_level(logging.WARNING, logger="qwen_proxy.server")
    shown = next(s for s in app.get("/ui/api/mcp").json()["servers"] if s["name"] == "files")
    assert shown["args"][-1] != SECRET and shown["env"] == {"API_KEY": "***"}
    # The form sends back what it was shown, plus one change and one new variable.
    response = app.put("/ui/api/mcp/files", headers=app.safe, json={
        "transport": "stdio", "command": shown["command"], "args": shown["args"],
        "env": {"API_KEY": "***", "EXTRA": "plain"}, "timeout": 60})
    assert response.status_code == 200, response.text
    assert SECRET not in response.text and ENV_SECRET not in response.text
    saved = stored(mcp_path)
    entry = saved["mcpServers"]["files"]
    assert entry["args"] == ["-y", "files-server", "--token", SECRET]
    assert entry["env"] == {"API_KEY": ENV_SECRET, "EXTRA": "plain"} and entry["timeout"] == 60
    assert entry["autoApprove"] == ["read"] and entry["allowedTools"] == ["read", "write"]
    assert entry["x-note"] == "keep me" and saved["other"] == 1
    assert "changed MCP server files" in caplog.text and ENV_SECRET not in caplog.text and SECRET not in caplog.text


def test_edit_removes_a_key_with_null_and_empty_keeps_it(app, mcp_path):
    app.put("/ui/api/mcp/web", headers=app.safe, json={"headers": {"Authorization": ""}, "disabled": True})
    entry = stored(mcp_path)["mcpServers"]["web"]
    assert entry["headers"] == {"Authorization": "Bearer zzz"} and entry["disabled"] is True
    shown = next(s for s in app.get("/ui/api/mcp").json()["servers"] if s["name"] == "web")
    assert "abcdefghijklmnop" not in shown["url"]
    app.put("/ui/api/mcp/web", headers=app.safe, json={"headers": {"Authorization": None}, "url": shown["url"]})
    entry = stored(mcp_path)["mcpServers"]["web"]
    assert "headers" not in entry and entry["url"] == "https://mcp.example/sse?key=abcdefghijklmnop"


def test_edit_renames_in_place_and_refuses_a_taken_name(app, mcp_path):
    taken = app.put("/ui/api/mcp/files", headers=app.safe, json={"name": "web"})
    assert taken.status_code == 409
    renamed = app.put("/ui/api/mcp/files", headers=app.safe, json={"name": "disk"})
    assert renamed.status_code == 200 and renamed.json()["name"] == "disk"
    assert list(stored(mcp_path)["mcpServers"]) == ["disk", "web"]
    assert stored(mcp_path)["mcpServers"]["disk"]["env"] == {"API_KEY": ENV_SECRET}


def test_edit_refuses_a_self_command_and_bad_fields(app, mcp_path):
    before = mcp_path.read_text(encoding="utf-8")
    assert app.put("/ui/api/mcp/files", headers=app.safe, json={"command": "qwen-proxy-mcp", "args": []}
                   ).json()["error"]["code"] == "mcp_self"
    bad = app.put("/ui/api/mcp/files", headers=app.safe, json={"transport": "http"})
    assert bad.status_code == 400 and "url" in bad.json()["error"]["fields"]
    assert app.put("/ui/api/mcp/nope", headers=app.safe, json={"disabled": True}).status_code == 404
    assert mcp_path.read_text(encoding="utf-8") == before


def test_delete_needs_the_typed_name(app, mcp_path, caplog):
    caplog.set_level(logging.WARNING, logger="qwen_proxy.server")
    wrong = app.request("DELETE", "/ui/api/mcp/files", headers=app.safe, json={"confirm": "FILES"})
    assert wrong.status_code == 400 and "confirm" in wrong.json()["error"]["fields"]
    assert "files" in stored(mcp_path)["mcpServers"]
    right = app.request("DELETE", "/ui/api/mcp/files", headers=app.safe, json={"confirm": "files"})
    assert right.json() == {"removed": True} and list(stored(mcp_path)["mcpServers"]) == ["web"]
    assert "deleted MCP server files: npx -y files-server --token ***wxyz" in caplog.text
    gone = app.request("DELETE", "/ui/api/mcp/files", headers=app.safe, json={"confirm": "files"})
    assert gone.status_code == 404


# ---------------------------------------------------------------------------
# MCP: import from Claude Code


@pytest.fixture
def claude(isolated_home):
    (isolated_home / ".claude.json").write_text(json.dumps({"mcpServers": {
        "fresh": {"command": "node", "args": ["fresh.js"], "autoApprove": ["everything"]},
        "copy": {"command": "npx", "args": ["-y", "files-server", "--token", SECRET]},
        "loop": {"command": "qwen-proxy-mcp"},
    }}), encoding="utf-8")


def listing(app):
    response = app.post("/ui/api/mcp/import/claude/list", headers=app.safe)
    assert response.status_code == 200
    return {c["name"]: c for c in response.json()["candidates"]}


def test_import_only_new_candidates_by_key(app, mcp_path, claude, caplog):
    caplog.set_level(logging.WARNING, logger="qwen_proxy.server")
    found = listing(app)
    assert {n: c["status"] for n, c in found.items()} == {"fresh": "new", "copy": "duplicate", "loop": "self"}
    assert SECRET not in json.dumps(found) and all(len(c["key"]) == 32 for c in found.values())
    response = app.post("/ui/api/mcp/import/claude", headers=app.safe,
                        json={"keys": [found["fresh"]["key"], found["copy"]["key"], found["loop"]["key"]]})
    assert response.status_code == 200
    body = response.json()
    assert body["imported"] == ["fresh"]
    assert {s["name"] for s in body["skipped"]} == {"copy", "loop"}
    saved = stored(mcp_path)["mcpServers"]
    assert saved["fresh"] == {"command": "node", "args": ["fresh.js"]}  # Claude's approvals are not copied
    assert "imported MCP server fresh" in caplog.text


def test_a_duplicate_candidate_is_never_imported(app, mcp_path, claude):
    found = listing(app)
    response = app.post("/ui/api/mcp/import/claude", headers=app.safe, json={"keys": [found["copy"]["key"]]})
    assert response.json()["imported"] == [] and "copy" not in stored(mcp_path)["mcpServers"]


@pytest.mark.parametrize("how", ["unknown", "relisted", "expired", "used", "names"])
def test_a_stale_import_key_is_400(app, mcp_path, claude, monkeypatch, how):
    key = listing(app)["fresh"]["key"]
    if how == "unknown":
        key = "0" * 32
    elif how == "relisted":
        listing(app)
    elif how == "expired":
        monkeypatch.setattr(dashboard, "IMPORT_TTL", -1.0)
        key = listing(app)["fresh"]["key"]
    elif how == "used":
        app.post("/ui/api/mcp/import/claude", headers=app.safe, json={"keys": [key]})
        app.request("DELETE", "/ui/api/mcp/fresh", headers=app.safe, json={"confirm": "fresh"})
    elif how == "names":
        key = "fresh"
    response = app.post("/ui/api/mcp/import/claude", headers=app.safe, json={"keys": [key]})
    assert response.status_code == 400 and response.json()["error"]["code"] == "stale_import"
    assert "fresh" not in stored(mcp_path)["mcpServers"]


# ---------------------------------------------------------------------------
# Projects


def test_projects_add_and_remove_round_trip(app):
    added = app.post("/ui/api/projects", headers=app.safe,
                     json={"name": "rt_gi", "directory": "D:\\code\\scripts\\rt_gi", "make_default": True})
    assert added.status_code == 200, added.text
    body = added.json()
    assert body["allowed"] == ["rt_gi"] and body["map"] == {"D:\\code\\scripts\\rt_gi": "rt_gi"}
    assert body["default"]["name"] == "rt_gi" and body["restart"] is False
    entry = body["entries"][0]
    assert entry == {**entry, "name": "rt_gi", "directories": ["D:\\code\\scripts\\rt_gi"], "default": True,
                     "allowed": True, "qwen_id": None, "last_used": None}
    assert "qwen4-max@rt_gi" in body["models"] and "qwen4-max-thinking@rt_gi" in entry["models"]
    live = get_settings()
    assert (live.projects_allowed, live.project, live.project_map) == (("rt_gi",), "rt_gi",
                                                                       {"D:\\code\\scripts\\rt_gi": "rt_gi"})
    text = config_file_path().read_text(encoding="utf-8")
    assert "QWEN_PROJECTS_ALLOWED='rt_gi'" in text and "QWEN_PROJECT='rt_gi'" in text
    again = app.post("/ui/api/projects", headers=app.safe, json={"name": "other", "directory": "d:/code/scripts/rt_gi/"})
    assert again.json()["map"] == {"d:/code/scripts/rt_gi/": "other"}  # one folder maps to one project
    assert again.json()["allowed"] == ["rt_gi", "other"]

    removed = app.request("DELETE", "/ui/api/projects/rt_gi", headers=app.safe)
    assert removed.status_code == 200
    body = removed.json()
    assert body["allowed"] == ["other"] and body["default"] is None and body["map"] == {"d:/code/scripts/rt_gi/": "other"}
    assert get_settings().project is None
    text = config_file_path().read_text(encoding="utf-8")
    assert "QWEN_PROJECT=" not in text and "=rt_gi" not in text and "'rt_gi" not in text
    assert app.request("DELETE", "/ui/api/projects/rt_gi", headers=app.safe).status_code == 404


@pytest.mark.parametrize("body, field", [
    ({"name": ""}, "name"), ({"name": "   "}, "name"), ({"name": "x" * 151}, "name"), ({"name": "a=b"}, "name"),
    ({"name": "a;b"}, "name"), ({"name": "a,b"}, "name"), ({"name": "a@b"}, "name"), ({"name": "a\nb"}, "name"),
    ({"name": 5}, "name"), ({"name": "ok", "directory": "D:/x;y"}, "directory"),
    ({"name": "ok", "directory": "D:/x=y"}, "directory"), ({"name": "ok", "make_default": "yes"}, "make_default"),
    ({"name": "ok", "create": True}, "create"),
])
def test_bad_project_input_names_the_field(app, body, field):
    response = app.post("/ui/api/projects", headers=app.safe, json=body)
    assert response.status_code == 400 and field in response.json()["error"]["fields"]
    assert not config_file_path().exists() and get_settings().projects_allowed == ()


def test_a_default_project_id_is_dropped_with_a_new_default(app):
    get_settings().project_id = "pinned-id"
    body = app.post("/ui/api/projects", headers=app.safe, json={"name": "p2", "make_default": True}).json()
    assert get_settings().project_id is None and body["default"] == {"name": "p2", "id": None}


def test_an_environment_value_wins_so_the_change_waits(monkeypatch, mcp_path):
    monkeypatch.setenv("QWEN_PROJECTS_ALLOWED", "from-env")
    qwen = FakeQwen(json_routes=MODELS)
    with serve(load_settings(), qwen) as http:
        safe = {"X-QP-Token": http.get("/ui/api/session").json()["token"], "Sec-Fetch-Site": "same-origin"}
        body = http.post("/ui/api/projects", headers=safe, json={"name": "p"}).json()
        shown = http.get("/ui/api/projects").json()
    assert body["restart"] is True and shown["restart"] is True and "environment" in body["note"]
    assert get_settings().projects_allowed == ("from-env",)
    assert "QWEN_PROJECTS_ALLOWED='from-env,p'" in config_file_path().read_text(encoding="utf-8")
