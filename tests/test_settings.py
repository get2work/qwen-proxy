import os
from pathlib import Path

import pytest

from qwen_proxy import settings as s
from qwen_proxy.errors import ConfigError


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_defaults(isolated_home):
    st = s.load_settings()
    assert (st.host, st.port, st.browser, st.reuse_max_chars, st.mcp_model) == ("127.0.0.1", 8090, True, 1_500_000, "qwen4-max")
    assert st.mcp_config == isolated_home / ".qwen-proxy" / "mcp.json"
    assert st.browser_profile == isolated_home / ".qwen" / "browser-profile"
    assert st.project_map == {} and st.projects_allowed == ()
    assert all(st.source_of(spec.key) == "default" for spec in s.SETTINGS)


def test_dataclass_defaults_match_registry():
    plain = s.Settings()
    for spec in s.SETTINGS:
        assert getattr(plain, spec.attr) == spec.default_value(), spec.key


def test_precedence_flag_env_dotenv_config(tmp_path, monkeypatch):
    config = write(tmp_path / "cfg" / "config.env", "QWEN_PORT=1001\nQWEN_HOST='cfg-host'\nQWEN_PROJECT=cfg\nQWEN_DEBUG=1\n")
    work = tmp_path / "work" / "sub"
    work.mkdir(parents=True)
    write(tmp_path / "work" / ".env", "QWEN_PORT=1002\nQWEN_HOST=dotenv-host\nQWEN_PROJECT=dotenv\n")
    monkeypatch.chdir(work)
    monkeypatch.setenv("QWEN_PROXY_CONFIG", str(config))
    monkeypatch.setenv("QWEN_PORT", "1003")
    monkeypatch.setenv("QWEN_HOST", "env-host")

    st = s.load_settings({"QWEN_PORT": "1004", "QWEN_HOST": None})
    assert (st.port, st.source_of("QWEN_PORT")) == (1004, "flag")
    assert (st.host, st.source_of("QWEN_HOST")) == ("env-host", "env")
    assert (st.project, st.source_of("QWEN_PROJECT")) == ("dotenv", ".env")
    assert (st.debug, st.source_of("QWEN_DEBUG")) == (True, "config")
    assert st.config_path == config


def test_default_config_path_is_under_home(isolated_home, monkeypatch):
    monkeypatch.delenv("QWEN_PROXY_CONFIG")
    write(isolated_home / ".qwen-proxy" / "config.env", "QWEN_REUSE_CHATS=off\n")
    assert s.config_file_path() == isolated_home / ".qwen-proxy" / "config.env"
    st = s.load_settings()
    assert st.reuse_chats is False and st.source_of("QWEN_REUSE_CHATS") == "config"


def test_config_file_is_not_interpolated_but_dotenv_is(tmp_path, monkeypatch):
    monkeypatch.setenv("SOME_VAR", "expanded")
    config = write(tmp_path / "config.env", "QWEN_PROJECT=${SOME_VAR}\n")
    assert s.load_settings(config_path=config).project == "${SOME_VAR}"
    write(Path.cwd() / ".env", "QWEN_PROJECT=${SOME_VAR}\n")
    assert s.load_settings(config_path=config).project == "expanded"


def test_explicit_inputs_do_not_touch_process(tmp_path):
    before = dict(os.environ)
    st = s.load_settings(environ={"QWEN_PORT": "7000"}, cwd=tmp_path, config_path=tmp_path / "none.env")
    assert st.port == 7000 and dict(os.environ) == before


def test_empty_value_counts_as_unset(monkeypatch, tmp_path):
    config = write(tmp_path / "config.env", "QWEN_PROJECT=cfg\n")
    st = s.load_settings({"QWEN_PROJECT": ""}, environ={"QWEN_PROJECT": ""}, config_path=config)
    assert (st.project, st.source_of("QWEN_PROJECT")) == ("cfg", "config")


@pytest.mark.parametrize(
    ("key", "raw", "expected"),
    [
        ("QWEN_BROWSER", "off", False),
        ("QWEN_BROWSER", "YES", True),
        ("QWEN_PORT", " 9000 ", 9000),
        ("QWEN_PROJECTS_ALLOWED", "a, b,,c", ("a", "b", "c")),
        ("QWEN_PROJECT_MAP", "D:/x=alpha; /y = beta ;", {"D:/x": "alpha", "/y": "beta"}),
    ],
)
def test_parse_value(key, raw, expected):
    assert s.parse_value(s.SPECS_BY_KEY[key], raw) == expected


def test_path_values_expand_home(isolated_home):
    assert s.parse_value(s.SPECS_BY_KEY["QWEN_CHROME"], "~/chrome.exe") == isolated_home / "chrome.exe"


@pytest.mark.parametrize(
    ("key", "raw"),
    [("QWEN_BROWSER", "maybe"), ("QWEN_PORT", "80a"), ("QWEN_PROJECT_MAP", "nodir"), ("QWEN_PROJECT", "a\nb")],
)
def test_parse_value_errors_name_the_key(key, raw):
    with pytest.raises(ConfigError, match=key):
        s.parse_value(s.SPECS_BY_KEY[key], raw)


def test_bad_value_reports_source():
    with pytest.raises(ConfigError, match=r"QWEN_PORT.*\(from env\)"):
        s.load_settings(environ={"QWEN_PORT": "x"})


def test_unknown_flag_key_is_refused():
    with pytest.raises(ConfigError, match="unknown setting"):
        s.load_settings({"QWEN_NOPE": "1"})


def test_unknown_keys_in_files_are_ignored(tmp_path):
    config = write(tmp_path / "config.env", "OTHER=1\nQWEN_PORT=1234\n")
    assert s.load_settings(config_path=config).port == 1234


@pytest.mark.parametrize("key", [spec.key for spec in s.SETTINGS])
def test_format_parse_round_trip(key):
    spec = s.SPECS_BY_KEY[key]
    samples = {"bool": True, "int": 42, "float": 1.5, "list": ("a", "b"), "map": {"d": "n"}, "path": Path("x") / "y"}
    value = samples.get(spec.kind, "value")
    assert s.parse_value(spec, s.format_value(spec, value)) == value


def test_api_key_alias():
    assert s.Settings(token="t").effective_api_key == "t"
    assert s.Settings(api_key="k", token="t").effective_api_key == "k"


def test_live_set_and_get():
    st = s.Settings()
    st.set("QWEN_PROJECT", "live")
    assert st.get("QWEN_PROJECT") == "live" and st.source_of("QWEN_PROJECT") == "flag"
    with pytest.raises(ConfigError):
        st.set("QWEN_PROJECT_HEADER", "perhaps")
    with pytest.raises(KeyError):
        st.source_of("NOPE")


def test_process_wide_settings(monkeypatch):
    monkeypatch.setenv("QWEN_PORT", "8123")
    first = s.get_settings()
    assert first.port == 8123 and s.get_settings() is first
    custom = s.Settings(port=1)
    s.set_settings(custom)
    assert s.get_settings() is custom
    s.reset_settings()
    assert s.get_settings().port == 8123


def test_layers_winner(tmp_path):
    config = write(tmp_path / "config.env", "QWEN_PORT=1\n")
    layers = s.read_layers(environ={"QWEN_PORT": "2"}, config_path=config)
    assert layers.winner("QWEN_PORT") == ("2", "env")
    assert layers.config == {"QWEN_PORT": "1"}
    assert layers.winner("QWEN_HOST") == (None, "default")


def test_legacy_env_vars_reported_not_read():
    env = {"QWEN_PORTAL_URL": "http://x", "QWEN_PORTAL_MCP_MODEL": "m"}
    assert s.legacy_env_vars(env) == [("QWEN_PORTAL_URL", "QWEN_PROXY_URL"), ("QWEN_PORTAL_MCP_MODEL", "QWEN_PROXY_MCP_MODEL")]
    assert s.load_settings(environ=env).proxy_url == "http://127.0.0.1:8090"


def test_isolation_fixture_hides_real_home(isolated_home):
    assert Path.home() == isolated_home
    assert not any(k.startswith("QWEN_") and k != "QWEN_PROXY_CONFIG" for k in os.environ)
    assert s.find_dotenv_file() is None
