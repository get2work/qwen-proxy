import argparse
import socket
from pathlib import Path

import pytest
import uvicorn
from dotenv import dotenv_values

from qwen_proxy import cli
from qwen_proxy import settings as s
from qwen_proxy.errors import ConfigError


@pytest.fixture
def config(isolated_home, monkeypatch) -> Path:
    path = isolated_home / ".qwen-proxy" / "config.env"
    monkeypatch.setenv("QWEN_PROXY_CONFIG", str(path))
    return path


@pytest.fixture
def served(monkeypatch):
    """Stub uvicorn.run; records each call and the process-wide settings at that moment."""
    calls = []

    def fake_run(app, **kwargs):
        calls.append({"app": app, **kwargs, "settings": s.get_settings()})

    monkeypatch.setattr(uvicorn, "run", fake_run)
    monkeypatch.setattr(cli, "pick_port", lambda host, port, *, explicit: port)
    return calls


@pytest.fixture
def busy_port():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen()
    yield sock.getsockname()[1]
    sock.close()


# --- serve -------------------------------------------------------------------


@pytest.mark.parametrize("argv", [[], ["serve"]])
def test_serve_runs_uvicorn_with_the_app_import_string(served, argv, capsys):
    assert cli.main(argv) == 0
    (call,) = served
    assert call["app"] == "qwen_proxy.server.app:app"
    assert (call["host"], call["port"], call["log_level"]) == ("127.0.0.1", 8090, "info")
    out = capsys.readouterr().out
    assert "http://127.0.0.1:8090/v1" in out and "/v1/chat/completions" in out and "qwen4-max" in out


def test_bare_flags_mean_serve(served):
    assert cli.main(["--port", "9100", "--host", "0.0.0.0", "--log-level", "debug"]) == 0
    (call,) = served
    assert (call["host"], call["port"], call["log_level"]) == ("0.0.0.0", 9100, "debug")
    assert call["settings"].port == 9100 and call["settings"].source_of("QWEN_PORT") == "flag"


def test_flags_beat_env_and_config(served, config, monkeypatch):
    config.parent.mkdir(parents=True)
    config.write_text("QWEN_PORT=1111\nQWEN_HOST=cfg\n", encoding="utf-8")
    monkeypatch.setenv("QWEN_PORT", "2222")
    cli.main(["serve"])
    cli.main(["serve", "--port", "3333"])
    assert [(c["host"], c["port"]) for c in served] == [("cfg", 2222), ("cfg", 3333)]


def test_debug_setting_raises_log_level(served, monkeypatch):
    monkeypatch.setenv("QWEN_DEBUG", "1")
    cli.main([])
    assert served[0]["log_level"] == "debug"


def test_captcha_flags_go_into_settings(served):
    cli.main(["--no-captcha-sound", "--no-captcha-focus"])
    settings = served[0]["settings"]
    assert settings.captcha_sound is False and settings.captcha_focus is False
    cli.main([])
    assert served[1]["settings"].captcha_sound is True


def test_public_url_in_banner(served, monkeypatch, capsys):
    monkeypatch.setenv("QWEN_PUBLIC_URL", "https://proxy.example/")
    cli.main([])
    assert "https://proxy.example/v1" in capsys.readouterr().out


def test_http_mode_without_key_notes_it(served, monkeypatch, capsys):
    monkeypatch.setenv("QWEN_BROWSER", "0")
    cli.main([])
    assert "QWEN_API_KEY" in capsys.readouterr().err


def test_default_port_falls_back_when_busy(monkeypatch, busy_port, capsys):
    calls = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: calls.append(kw))
    real_load = s.load_settings

    # Pretend the busy port is the default one.
    def load_with_default_busy(flags=None, **kw):
        settings = real_load(flags, **kw)
        if settings.source_of("QWEN_PORT") == "default":
            settings.port = busy_port
        return settings

    monkeypatch.setattr(cli, "load_settings", load_with_default_busy)
    assert cli.main([]) == 0
    assert calls[0]["port"] > busy_port
    assert f"port {busy_port} is busy" in capsys.readouterr().err

    calls.clear()
    assert cli.main(["--port", str(busy_port)]) == 0
    assert calls[0]["port"] == busy_port


def test_ctrl_c_is_a_clean_exit(monkeypatch):
    def interrupted(app, **kw):
        raise KeyboardInterrupt

    monkeypatch.setattr(uvicorn, "run", interrupted)
    monkeypatch.setattr(cli, "pick_port", lambda host, port, *, explicit: port)
    assert cli.main([]) == 0


def test_legacy_env_vars_warn_once_each(served, monkeypatch, capsys):
    monkeypatch.setenv("QWEN_PORTAL_URL", "http://x")
    monkeypatch.setenv("QWEN_PORTAL_MCP_MODEL", "m")
    cli.main([])
    err = capsys.readouterr().err
    assert err.count("QWEN_PORTAL_URL is no longer read; rename it to QWEN_PROXY_URL") == 1
    assert err.count("QWEN_PORTAL_MCP_MODEL") == 1
    assert served[0]["settings"].proxy_url == "http://127.0.0.1:8090"


def test_portal_hint_printed_at_startup(served, isolated_home, capsys):
    (isolated_home / ".qwen-portal").mkdir()
    (isolated_home / ".qwen-portal" / "config.env").write_text("QWEN_PORT=1\n", encoding="utf-8")
    cli.main([])
    assert capsys.readouterr().err.count("qwen-proxy config import-portal") == 1


def test_bad_setting_is_an_error_not_a_traceback(monkeypatch, capsys):
    monkeypatch.setenv("QWEN_PORT", "eighty")
    assert cli.main([]) == 1
    assert "QWEN_PORT" in capsys.readouterr().err


def test_help_and_version(capsys):
    assert cli.main(["--help"]) == 0
    assert "serve" in capsys.readouterr().out
    assert cli.main(["--version"]) == 0
    assert "qwen-proxy" in capsys.readouterr().out
    assert cli.main(["nonsense"]) == 2


# --- project flags -----------------------------------------------------------


def run_flags(served, argv):
    served.clear()
    cli.main(argv)
    return served[0]["settings"]


def test_project_flag_clears_stored_id(served, config):
    config.parent.mkdir(parents=True)
    config.write_text("QWEN_PROJECT_ID=stored-id\nQWEN_PROJECT=stored\n", encoding="utf-8")
    st = run_flags(served, ["--project", "mine"])
    assert (st.project, st.project_id) == ("mine", None)
    assert st.source_of("QWEN_PROJECT_ID") == "flag"
    st = run_flags(served, ["--project-id", "pid"])
    assert (st.project, st.project_id) == (None, "pid")
    st = run_flags(served, ["--project", "n", "--project-id", "i"])
    assert (st.project, st.project_id) == ("n", "i")
    st = run_flags(served, [])
    assert (st.project, st.project_id) == ("stored", "stored-id")


def test_project_flags_beat_env(served, monkeypatch):
    monkeypatch.setenv("QWEN_PROJECT_HEADER", "1")
    monkeypatch.setenv("QWEN_PROJECT_FROM_PROMPT", "0")
    st = run_flags(served, ["--no-project-header", "--project-from-prompt",
                            "--projects-allowed", "a, b", "--project-map", "D:/x=alpha;/y=beta"])
    assert st.project_header is False and st.project_from_prompt is True
    assert st.projects_allowed == ("a", "b")
    assert st.project_map == {"D:/x": "alpha", "/y": "beta"}
    assert st.source_of("QWEN_PROJECT_HEADER") == "flag"
    st = run_flags(served, [])
    assert st.project_header is True and st.project_from_prompt is False


def test_settings_from_args_accepts_any_namespace():
    st = cli.settings_from_args(argparse.Namespace())
    assert st.port == 8090 and st.project is None
    st = cli.settings_from_args(argparse.Namespace(project="", project_id=None))
    assert st.project is None


def test_bad_project_map_flag(served, capsys):
    assert cli.main(["--project-map", "nodir"]) == 1
    assert "QWEN_PROJECT_MAP" in capsys.readouterr().err


def test_fallback_models_flag(served, monkeypatch, capsys):
    monkeypatch.setenv("QWEN_PROXY_FALLBACK_MODELS", "qwen3.5-plus")
    st = run_flags(served, ["serve", "--fallback-models", "qwen3.7-max,qwen3.8-max"])
    assert st.fallback_models == "qwen3.7-max,qwen3.8-max" and st.source_of("QWEN_PROXY_FALLBACK_MODELS") == "flag"
    assert run_flags(served, []).fallback_models == "qwen3.5-plus"
    served.clear()
    assert cli.main(["--fallback-models", "a;b"]) == 1 and served == []
    assert "QWEN_PROXY_FALLBACK_MODELS" in capsys.readouterr().err


# --- pick_port ---------------------------------------------------------------


def test_pick_port_free_and_explicit(busy_port):
    assert cli.pick_port("127.0.0.1", busy_port, explicit=True) == busy_port
    picked = cli.pick_port("127.0.0.1", busy_port, explicit=False)
    assert busy_port < picked <= busy_port + 100


def test_pick_port_gives_up_after_100(monkeypatch):
    monkeypatch.setattr(cli, "_port_free", lambda host, port: False)
    with pytest.raises(ConfigError, match="pass --port"):
        cli.pick_port("127.0.0.1", 8090, explicit=False)
    seen = []
    monkeypatch.setattr(cli, "_port_free", lambda host, port: seen.append(port) or port == 8190)
    assert cli.pick_port("127.0.0.1", 8090, explicit=False) == 8190
    assert seen[0] == 8090 and len(seen) == 101


# --- config ------------------------------------------------------------------


def test_config_set_list_unset(config, capsys):
    assert cli.main(["config", "set", "qwen_api_key", "abcdefghijklmnopqrst"]) == 0
    out = capsys.readouterr().out
    assert "QWEN_API_KEY=***qrst" in out and "abcdefgh" not in out
    assert "takes effect the next time qwen-proxy starts" in out
    assert cli.main(["config", "set", "QWEN_CHROME", "C:\\Chrome\\"]) == 0
    assert dotenv_values(config)["QWEN_CHROME"] == "C:\\Chrome\\"
    capsys.readouterr()
    assert cli.main(["config", "list"]) == 0
    assert capsys.readouterr().out.splitlines() == ["QWEN_API_KEY=***qrst", "QWEN_CHROME=C:\\Chrome\\"]
    assert cli.main(["config", "unset", "QWEN_CHROME"]) == 0
    assert "removed QWEN_CHROME" in capsys.readouterr().out
    assert cli.main(["config", "unset", "QWEN_CHROME"]) == 0
    assert "not set" in capsys.readouterr().out
    assert s.load_settings().api_key == "abcdefghijklmnopqrst"


def test_config_set_value_starting_with_dash(config):
    assert cli.main(["config", "set", "QWEN_PROJECT", "--", "-dash"]) == 0
    assert dotenv_values(config)["QWEN_PROJECT"] == "-dash"


def test_config_set_refuses_unknown_without_force(config, capsys):
    assert cli.main(["config", "set", "QWEN_NOPE", "1"]) == 1
    assert "--force" in capsys.readouterr().err and not config.exists()
    assert cli.main(["config", "set", "QWEN_NOPE", "1", "--force"]) == 0
    assert dotenv_values(config)["QWEN_NOPE"] == "1"


def test_config_set_bad_value(config, capsys):
    assert cli.main(["config", "set", "QWEN_BROWSER", "perhaps"]) == 1
    assert "QWEN_BROWSER" in capsys.readouterr().err


def test_config_set_notes_override(config, monkeypatch, capsys):
    monkeypatch.setenv("QWEN_PORT", "7")
    cli.main(["config", "set", "QWEN_PORT", "8"])
    assert "environment" in capsys.readouterr().out
    cli.main(["config", "unset", "QWEN_PORT"])
    assert "environment" in capsys.readouterr().out


def test_config_list_all_and_path(config, monkeypatch, capsys):
    monkeypatch.setenv("QWEN_TOKEN", "tttttttttttttttt1234")
    assert cli.main(["config", "list", "--all"]) == 0
    out = capsys.readouterr().out
    assert "***1234  [env]" in out and "tttt" not in out
    assert len(out.splitlines()) == len(s.SETTINGS)
    assert cli.main(["config", "list"]) == 0
    assert "nothing stored" in capsys.readouterr().out
    assert cli.main(["config", "path"]) == 0
    assert capsys.readouterr().out.strip() == str(config)


def test_config_does_not_start_server(config, monkeypatch):
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: pytest.fail("uvicorn started"))
    cli.main(["config", "path"])
