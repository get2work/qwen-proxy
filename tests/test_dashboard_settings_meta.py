"""Setting metadata for the dashboard's Settings page (settings.SettingSpec choices/ranges, dashboard._setting_row,
_GROUPS): every input type, select choices, number ranges that `config set` and POST /ui/api/settings both enforce."""

from __future__ import annotations

import json
import re

import pytest

from qwen_proxy import cli, settings_store
from qwen_proxy.code.router import parse_models
from qwen_proxy.context_blocks import parse_skip
from qwen_proxy.fallback import parse_reasons
from qwen_proxy.refusals import parse_patterns
from qwen_proxy.rotation import parse_events
from qwen_proxy.server import dashboard
from qwen_proxy.code import backend
from qwen_proxy.settings import (
    SETTINGS,
    SPECS_BY_KEY,
    Settings,
    config_file_path,
    format_value,
    load_settings,
    parse_value,
    set_settings,
)
from test_dashboard_api import serve, token_of

INPUTS = {"toggle", "select", "number", "text", "secret", "list"}
NUMBERS = [s for s in SETTINGS if s.input_type == "number"]
SELECTS = [s for s in SETTINGS if s.input_type == "select"]
# Settings with a fixed set of values: each must be a select.
FIXED = ("QWEN_CODE_MODE", "QWEN_PROXY_AUTO_LOGIN", "QWEN_PROXY_PROMPT_STYLE", "QWEN_PROXY_MCP_LOG_LEVEL",
         "QWEN_PROXY_REFUSAL_DETECT", "QWEN_PROXY_CAPTCHA_SOLVE_ATTEMPTS", "QWEN_PROXY_ROLLOVER",
         "QWEN_PROXY_ROTATE_CAPTCHA", "QWEN_PROXY_ROTATE_ORDER", "QWEN_PROXY_HANDOFF")
# On/off settings: a toggle, since a bool select's "1"/"0" choices would refuse nothing a toggle accepts.
ON_OFF = ("QWEN_PROXY_REASONING", "QWEN_PROXY_UPDATE_CHECK", "QWEN_BROWSER", "QWEN_CODE_CACHE", "QWEN_CODE_DEDUPE")


def rows_of(body: dict) -> dict[str, dict]:
    return {row["key"]: row for group in body["groups"] for row in group["settings"]}


def outside(spec) -> list[str]:
    """Values just below the minimum and just above the maximum."""
    step = 0.1 if spec.kind == "float" else 1
    values = []
    if spec.minimum is not None:
        values.append(f"{spec.minimum - step:g}")
    if spec.maximum is not None:
        values.append(f"{spec.maximum + step:g}")
    return values


def test_every_setting_has_an_input_and_the_metadata_of_its_kind():
    with serve() as http:
        rows = rows_of(http.get("/ui/api/settings").json())
    assert set(rows) == {s.key for s in SETTINGS} - {"QWEN_PROXY_URL"}  # nothing reads that one
    for key, row in rows.items():
        spec = SPECS_BY_KEY[key]
        assert row["input"] in INPUTS, key
        assert row["help"] and row["help"][0].isupper() and row["help"].endswith("."), key
        if spec.kind == "secret":
            assert row["input"] == "secret", key
        elif spec.kind == "bool":
            assert row["input"] in ("toggle", "select"), key
        if row["input"] == "select":
            assert row["choices"], key
        else:
            assert row["choices"] is None, key
        if row["input"] == "number":
            assert spec.kind in ("int", "float") and row["step"] and row["min"] is not None, key
        else:
            assert (row["min"], row["max"], row["step"], row["unit"]) == (None, None, None, None), key
        if row["input"] not in ("text", "list"):
            assert row["placeholder"] is None, key
    assert {key for key in FIXED if rows[key]["input"] != "select"} == set()
    assert {key for key in ON_OFF if rows[key]["input"] != "toggle"} == set()


def test_a_setting_shows_its_label_and_without_one_a_name_made_from_its_key():
    with serve() as http:
        rows = rows_of(http.get("/ui/api/settings").json())
    assert (rows["QWEN_PROXY_ROTATE"]["label"], rows["QWEN_PROXY_ROTATE_ON"]["label"]) == ("Move at a limit", "Which limits")
    assert SPECS_BY_KEY["QWEN_REUSE_CHATS"].label is None and rows["QWEN_REUSE_CHATS"]["label"] == "Reuse chats"


@pytest.mark.parametrize("spec", SELECTS, ids=lambda s: s.key)
def test_a_select_offers_labelled_choices_with_hints_and_its_default(spec):
    with serve() as http:
        row = rows_of(http.get("/ui/api/settings").json())[spec.key]
    values = [c["value"] for c in row["choices"]]
    assert len(values) >= 2 and len(set(v.lower() for v in values)) == len(values)
    assert all(set(c) == {"value", "label", "hint"} and c["label"] and c["hint"].endswith(".") for c in row["choices"])
    assert row["default"] in values and row["value"] in values


@pytest.mark.parametrize("spec", NUMBERS, ids=lambda s: s.key)
def test_a_number_range_is_what_config_set_and_the_dashboard_accept(spec, capsys):
    assert outside(spec), f"{spec.key} has no range"
    for edge in (spec.minimum, spec.maximum):
        if edge is not None:
            assert cli.main(["config", "set", spec.key, f"{edge:g}"]) == 0, (spec.key, edge)
    for value in outside(spec):
        assert cli.main(["config", "set", spec.key, value]) == 1, (spec.key, value)
        assert f"{spec.key}: must be" in capsys.readouterr().err
    stored = config_file_path().read_text(encoding="utf-8")
    with serve() as http:
        headers = token_of(http)
        row = rows_of(http.get("/ui/api/settings").json())[spec.key]
        refused = [http.post("/ui/api/settings", headers=headers, json={"key": spec.key, "value": v})
                   for v in outside(spec)]
    assert (row["min"], row["max"], row["unit"]) == (spec.minimum, spec.maximum, spec.unit)
    if row["locked"]:
        code = {"expert": "setting_locked", "not_allowed": "not_allowed"}[row["locked_why"]]
        assert all(r.status_code == 403 and r.json()["error"]["code"] == code for r in refused)
    else:
        assert all(r.status_code == 400 and f"{spec.key}: must be" in r.json()["error"]["message"] for r in refused)
    assert config_file_path().read_text(encoding="utf-8") == stored


def test_the_ranges_that_existed_before_are_kept():
    ranges = {key: (SPECS_BY_KEY[key].minimum, SPECS_BY_KEY[key].maximum) for key in (
        "QWEN_PROXY_MIN_INTERVAL", "QWEN_PROXY_NEWCHAT_JITTER", "QWEN_PROXY_ACTIVITY", "QWEN_PROXY_BLOCK_BACKOFF",
        "QWEN_CODE_RESERVE", "QWEN_PROXY_MAX_CONCURRENT", "QWEN_PROXY_MAX_PER_MINUTE", "QWEN_PROXY_REFUSAL_RETRIES")}
    assert ranges == {
        "QWEN_PROXY_MIN_INTERVAL": (0, 3600), "QWEN_PROXY_NEWCHAT_JITTER": (0, 60), "QWEN_PROXY_ACTIVITY": (0, 60),
        "QWEN_PROXY_BLOCK_BACKOFF": (0, 86400), "QWEN_CODE_RESERVE": (0, 100), "QWEN_PROXY_MAX_CONCURRENT": (0, None),
        "QWEN_PROXY_MAX_PER_MINUTE": (0, None), "QWEN_PROXY_REFUSAL_RETRIES": (0, None),
    }
    assert [c.value for c in SPECS_BY_KEY["QWEN_PROXY_CAPTCHA_SOLVE_ATTEMPTS"].choices] == ["1", "2"]


@pytest.mark.parametrize(("key", "bad", "good"), [
    ("QWEN_CODE_MODE", "sometimes", "Prefer"),
    ("QWEN_PROXY_MCP_LOG_LEVEL", "LOUD", "warning"),
    ("QWEN_PROXY_CAPTCHA_SOLVE_ATTEMPTS", "3", "2"),
    ("QWEN_PROXY_PROMPT_STYLE", "poem", "user"),
    ("QWEN_PROXY_ROLLOVER", "bogus", "Full"),
])
def test_a_choice_outside_the_list_is_refused_by_both(key, bad, good, capsys):
    assert cli.main(["config", "set", key, bad]) == 1
    assert key in capsys.readouterr().err
    with serve() as http:
        headers = token_of(http)
        refused = http.post("/ui/api/settings", headers=headers, json={"key": key, "value": bad})
        saved = http.post("/ui/api/settings", headers=headers, json={"key": key, "value": good})
        row = rows_of(http.get("/ui/api/settings").json())[key]
    assert refused.status_code == 400 and refused.json()["error"]["code"] == "invalid_request"
    message = refused.json()["error"]["message"]
    assert message.startswith(f"{key}: ") and any(c.value in message for c in SPECS_BY_KEY[key].choices)
    assert saved.status_code == 200 and f"{key}='{good}'" in config_file_path().read_text(encoding="utf-8")
    assert row["value"].lower() == (good if row["restart"] is False else row["default"]).lower()


@pytest.mark.parametrize("key", ["QWEN_PROXY_REASONING", "QWEN_CODE_CACHE"])
def test_an_on_off_toggle_stores_1_or_0_and_applies_live(key):
    with serve() as http:
        headers = token_of(http)
        saved = http.post("/ui/api/settings", headers=headers, json={"key": key, "value": "off"})
        row = rows_of(http.get("/ui/api/settings").json())[key]
    assert saved.json()["applied"] is True and (row["value"], row["default"], row["choices"]) == ("0", "1", None)
    assert f"{key}='0'" in config_file_path().read_text(encoding="utf-8")


@pytest.mark.parametrize(("raw", "marked"), [("off", False), ("0", False), ("FALSE", False), ("on", True),
                                             ("1", True), ("true", True), (None, True)])
def test_qwen_code_cache_takes_every_value_caching_reads(raw, marked):
    settings = load_settings(environ={} if raw is None else {"QWEN_CODE_CACHE": raw})
    set_settings(settings)
    assert settings.sources["QWEN_CODE_CACHE"] == ("default" if raw is None else "env")
    assert backend.caching() is marked


def test_locked_settings_stay_locked():
    with serve() as http:
        headers = token_of(http)
        before = http.get("/ui/api/settings").json()
        answers = {key: http.post("/ui/api/settings", headers=headers,
                                  json={"key": key, "value": format_value(SPECS_BY_KEY[key],
                                                                          SPECS_BY_KEY[key].default_value()) or "x"})
                   for key in dashboard.LOCKED}
        after = http.get("/ui/api/settings").json()
    assert all(r.status_code == 403 and r.json()["error"]["code"] == "setting_locked" for r in answers.values())
    assert not config_file_path().exists() and before == after
    rows = rows_of(after)
    assert {key for key, row in rows.items() if row["locked_why"] == "expert"} == dashboard.LOCKED - {"QWEN_PROXY_URL"}
    assert "Only for experts" in after["locked_note"] and all(row["locked"] == bool(row["locked_why"]) for row in rows.values())


# How each list setting is really split: (its parser, two items to join with the row's separator).
LIST_PARSERS = {
    "QWEN_PROXY_ALLOWED_HOSTS": (None, ("a", "b")),
    "QWEN_PROXY_ALLOWED_ORIGINS": (None, ("http://a", "http://b")),
    "QWEN_PROJECTS_ALLOWED": (None, ("app", "site")),
    "QWEN_PROJECT_MAP": (None, ("D:/a=app", "D:/b=site")),
    "QWEN_PROXY_TITLE_SKIP": (parse_skip, ("^a", "^b")),
    "QWEN_PROXY_REFUSAL_PATTERNS": (parse_patterns, ("no, sorry", "cannot")),
    "QWEN_PROXY_FALLBACK_ON": (parse_reasons, ("unavailable", "refusal")),
    "QWEN_CODE_MODELS": (parse_models, ("qwen4-max", "a=b")),
    "QWEN_PROXY_ROTATE_ON": (parse_events, ("chat_limit", "block")),
}


def test_every_list_row_names_the_separator_its_parser_splits_on():
    with serve() as http:
        rows = rows_of(http.get("/ui/api/settings").json())
    lists = {key: row["separator"] for key, row in rows.items() if row["input"] == "list"}
    assert set(lists) == set(LIST_PARSERS)
    assert all(row["separator"] is None for row in rows.values() if row["input"] != "list")
    for key, separator in lists.items():
        parser, items = LIST_PARSERS[key]
        parse = parser or (lambda text, spec=SPECS_BY_KEY[key]: parse_value(spec, text))
        assert len(parse(separator.join(items))) == 2, (key, separator)
    assert (lists["QWEN_PROXY_TITLE_SKIP"], lists["QWEN_PROJECT_MAP"], lists["QWEN_CODE_MODELS"]) == (";;", ";", ",")


def test_a_restart_setting_shows_the_running_value_and_the_saved_one_as_pending():
    with serve() as http:
        headers = token_of(http)
        before = rows_of(http.get("/ui/api/settings").json())
        saved = http.post("/ui/api/settings", headers=headers, json={"key": "QWEN_DEBUG", "value": "on"})
        live = http.post("/ui/api/settings", headers=headers, json={"key": "QWEN_PROXY_REASONING", "value": "off"})
        after = rows_of(http.get("/ui/api/settings").json())
        unset = http.post("/ui/api/settings", headers=headers, json={"key": "QWEN_DEBUG", "value": None})
        undone = rows_of(http.get("/ui/api/settings").json())
    assert all(row["pending"] is None for row in before.values())
    assert saved.json()["restart"] is True and live.json()["applied"] is True and unset.status_code == 200
    assert (after["QWEN_DEBUG"]["value"], after["QWEN_DEBUG"]["pending"]) == ("0", "1")
    assert (after["QWEN_PROXY_REASONING"]["value"], after["QWEN_PROXY_REASONING"]["pending"]) == ("0", None)
    assert [key for key, row in after.items() if row["pending"] is not None] == ["QWEN_DEBUG"]
    assert undone["QWEN_DEBUG"]["pending"] is None


def test_a_value_the_file_no_longer_holds_is_pending_its_default():
    with serve(Settings(debug=True, port=8123, sources={"QWEN_DEBUG": "config", "QWEN_PORT": "config"})) as http:
        rows = rows_of(http.get("/ui/api/settings").json())
    assert (rows["QWEN_DEBUG"]["value"], rows["QWEN_DEBUG"]["pending"]) == ("1", "0")
    assert (rows["QWEN_PORT"]["value"], rows["QWEN_PORT"]["pending"]) == ("8123", "8090")


def test_pending_compares_parsed_values_and_masks_secrets():
    settings_store.set_value("QWEN_BROWSER_PROFILE", "~/.qwen/browser-profile")  # the default, written with ~
    settings_store.set_value("QWEN_PROXY_MIN_INTERVAL", "1.00")
    running = Settings(api_key="RUNNING-SECRET-VALUE-1111", sources={"QWEN_API_KEY": "env"})
    with serve(running) as http:
        headers = token_of(http)
        saved = http.post("/ui/api/settings", headers=headers,
                          json={"key": "QWEN_API_KEY", "value": "STORED-SECRET-VALUE-2222"})
        reply = http.get("/ui/api/settings")
    rows = rows_of(reply.json())
    assert saved.json()["applied"] is False and "SECRET" not in reply.text and "2222" not in reply.text
    assert (rows["QWEN_API_KEY"]["value"], rows["QWEN_API_KEY"]["pending"]) == ("set", "set")
    assert rows["QWEN_BROWSER_PROFILE"]["pending"] is None and rows["QWEN_PROXY_MIN_INTERVAL"]["pending"] is None


def test_every_setting_sits_in_one_described_group():
    with serve() as http:
        groups = http.get("/ui/api/settings").json()["groups"]
    names = [g["name"] for g in groups]
    assert "Other" not in names
    assert {"Login", "Qwen Code", "Captchas", "Chats", "Pacing", "Models", "Server"} <= set(names)
    assert all(g["description"] and g["description"].endswith(".") and g["settings"] for g in groups)
    keys = [row["key"] for g in groups for row in g["settings"]]
    assert sorted(keys) == sorted(s.key for s in SETTINGS if s.key != "QWEN_PROXY_URL")  # each once
    code = next(g for g in groups if g["name"] == "Qwen Code")
    assert [row["key"] for row in code["settings"]] == ["QWEN_CODE_MODE", "QWEN_CODE_RESERVE", "QWEN_CODE_MODELS",
                                                       "QWEN_CODE_CACHE", "QWEN_CODE_DEDUPE", "QWEN_CODE_USER_AGENT"]
    chats = next(g for g in groups if g["name"] == "Chats")
    assert [row["key"] for row in chats["settings"]][:3] == ["QWEN_REUSE_CHATS", "QWEN_REUSE_MAX_CHARS",
                                                            "QWEN_PROXY_ROLLOVER"]
    moving = next(g for g in groups if g["name"] == "Accounts")
    assert [row["key"] for row in moving["settings"]] == [*(k for k in SPECS_BY_KEY if k.startswith("QWEN_PROXY_ROTATE")), "QWEN_PROXY_HANDOFF"]


def test_every_group_has_a_sub_tab_of_its_own_on_the_page():
    """A group settings.js does not name would land under "Other": put a new one into its SETTINGS_TABS."""
    page = (dashboard.UI_DIR / "assets" / "settings.js").read_text(encoding="utf-8")
    tabs = page.split("SETTINGS_TABS = [", 1)[1].split("\n];", 1)[0]
    listed = [name for groups in re.findall(r"groups: (\[.*?\])", tabs) for name in json.loads(groups)]
    assert sorted(listed) == sorted(name for name, _, _ in dashboard._GROUPS)


def test_rollover_is_a_select_of_summary_and_full_that_applies_live():
    with serve() as http:
        headers = token_of(http)
        saved = http.post("/ui/api/settings", headers=headers, json={"key": "QWEN_PROXY_ROLLOVER", "value": "full"})
        row = rows_of(http.get("/ui/api/settings").json())["QWEN_PROXY_ROLLOVER"]
    assert [c["value"] for c in row["choices"]] == ["summary", "full"]
    assert (row["input"], row["default"], row["value"], row["restart"]) == ("select", "summary", "full", False)
    assert saved.json()["applied"] is True


def test_a_bogus_rollover_is_refused_by_config_set_and_a_stored_one_means_summary(tmp_path, caplog, capsys):
    from qwen_proxy.chat_cache import _rollover_mode
    from qwen_proxy.settings import check_settings

    assert cli.main(["config", "set", "QWEN_PROXY_ROLLOVER", "bogus"]) == 1
    assert "QWEN_PROXY_ROLLOVER: must be one of summary, full" in capsys.readouterr().err
    assert not config_file_path().exists()
    # A value written into the file by hand: soft, so the start logs it and uses the default.
    config = tmp_path / "hand.env"
    config.write_text("QWEN_PROXY_ROLLOVER='bogus'\n", encoding="utf-8")
    loaded = load_settings(environ={}, cwd=tmp_path, config_path=config)
    assert (loaded.rollover, loaded.source_of("QWEN_PROXY_ROLLOVER")) == ("summary", "default")
    assert "QWEN_PROXY_ROLLOVER: must be one of summary, full (from config); using the default summary" in caplog.text
    assert check_settings(loaded) == [] and _rollover_mode(loaded) == "summary"
    # Only a value set in code gets past loading: the start check turns it into `off` (full), as the cache reads it.
    built = Settings(rollover="bogus")
    assert _rollover_mode(built) == "full"
    [problem] = check_settings(built)
    assert problem.startswith("QWEN_PROXY_ROLLOVER: must be one of") and built.rollover == "full"


# Values that worked before choices and ranges came in (d970c62), and what each did there.
STILL_WORKING = [
    ("QWEN_PORT", "0"),  # uvicorn binds port 0: the system picks a free one
    ("QWEN_PROXY_VIDEO_TIMEOUT", "0"),  # client.py: `video_timeout or 600`
    ("QWEN_PROXY_MCP_TIMEOUT", "0"),  # aiohttp ClientTimeout(total=0): no limit
    ("QWEN_PROXY_MCP_LOG_LEVEL", "warn"), ("QWEN_PROXY_MCP_LOG_LEVEL", "CRITICAL"),
    ("QWEN_PROXY_MCP_LOG_LEVEL", "fatal"), ("QWEN_PROXY_MCP_LOG_LEVEL", "NotSet"),
]


@pytest.mark.parametrize(("key", "raw"), STILL_WORKING, ids=[f"{k}={v}" for k, v in STILL_WORKING])
def test_a_value_that_worked_before_the_ranges_still_works(key, raw, tmp_path, capsys):
    from qwen_proxy.settings import check_settings

    config = tmp_path / "old.env"
    config.write_text(f"{key}='{raw}'\n", encoding="utf-8")
    loaded = load_settings(environ={}, cwd=tmp_path, config_path=config)
    assert loaded.source_of(key) == "config" and format_value(SPECS_BY_KEY[key], loaded.get(key)) == raw
    assert check_settings(loaded) == [] and format_value(SPECS_BY_KEY[key], loaded.get(key)) == raw
    assert cli.main(["config", "set", key, raw]) == 0, capsys.readouterr().err


def test_the_dashboard_keeps_the_legacy_mcp_log_level_but_marks_it_unused():
    key = "QWEN_PROXY_MCP_LOG_LEVEL"
    with serve(load_settings(environ={key: "warn"})) as http:
        row = rows_of(http.get("/ui/api/settings").json())[key]
    assert (row["input"], row["default"], row["value"]) == ("select", "INFO", "warn")
    assert {"WARN", "FATAL", "NOTSET"} <= {c["value"] for c in row["choices"]}
    assert "unused by /mcp" in row["help"]


@pytest.mark.parametrize(("key", "raw"), [("QWEN_PROXY_BACKOFF", "-1"), ("QWEN_REUSE_MAX_CHARS", "-1")])
def test_a_negative_that_meant_off_still_means_off(key, raw):
    """-1 turned the back-off off (``gap <= 0``) and continued no chat (every size is above it); the start-up check
    now names it and uses 0, which does the same."""
    from qwen_proxy.settings import check_settings

    loaded = load_settings(environ={key: raw})
    [problem] = check_settings(loaded)
    assert problem.startswith(f"{key}: must be") and loaded.get(key) == 0


@pytest.mark.parametrize("port", ["-1", "65536"])
def test_a_port_out_of_range_is_refused_before_the_socket_is_bound(port, monkeypatch, capsys):
    import uvicorn

    runs = []
    monkeypatch.setattr(uvicorn, "run", lambda *a, **kw: runs.append(kw))
    monkeypatch.setattr(cli, "pick_port", lambda *a, **kw: runs.append("pick") or 8090)
    assert cli.main(["serve", "--port", port]) == 1
    assert runs == [] and "QWEN_PORT: must be from 0 to 65535" in capsys.readouterr().err


def test_port_0_uses_the_reserved_port(monkeypatch):
    import uvicorn

    from qwen_proxy.settings import check_settings, get_settings

    runs = []

    def run(server, sockets):
        [sock] = sockets
        runs.append(sock.getsockname()[1])
        assert server.config.port == get_settings().port == runs[0] > 0
        server.started = True

    monkeypatch.setattr(uvicorn.Server, "run", run)
    assert cli.main(["serve", "--port", "0"]) == 0
    assert runs == [get_settings().port] and check_settings(get_settings()) == []
