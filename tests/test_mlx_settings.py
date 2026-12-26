"""Optional MLX assistance: config, dashboard metadata and writes. No MLX server is started."""

from __future__ import annotations

from functools import partial
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from qwen_proxy import cli, mlx_support, settings_store
from qwen_proxy.mlx_review import review_answer
from qwen_proxy.settings import Settings, check_settings, config_file_path, load_settings
from test_dashboard_api import BASE, serve, token_of

MODE = "QWEN_PROXY_MLX_MODE"
MODEL = "QWEN_PROXY_MLX_MODEL"
PORT = "QWEN_PROXY_MLX_PORT"
URL = "QWEN_PROXY_MLX_URL"
MODEL_ID = "QWEN_PROXY_MLX_MODEL_ID"
TIMEOUT = "QWEN_PROXY_MLX_TIMEOUT"
AUTO_UPDATE = "QWEN_PROXY_MLX_AUTO_UPDATE"
REVIEW = "QWEN_PROXY_MLX_REVIEW"
API = "/ui/api/settings"


def test_mlx_is_opt_in():
    for settings in (Settings(), load_settings()):
        assert (settings.mlx_mode, settings.mlx_model) == ("off", "auto")
        assert (settings.mlx_port, settings.mlx_timeout) == (8080, 4.0)
        assert (settings.mlx_url, settings.mlx_model_id) == ("", "")
        assert settings.mlx_auto_update is False and settings.mlx_review == "off"


def test_config_set_and_unset_and_environment_override():
    values = {MODE: "managed", MODEL: "9b", PORT: "8081", TIMEOUT: "1.25", AUTO_UPDATE: "yes", REVIEW: "suspicious"}
    for key, value in values.items():
        assert cli.main(["config", "set", key, value]) == 0
    assert settings_store.stored_values() == {**values, AUTO_UPDATE: "1"}
    settings = load_settings()
    assert (settings.mlx_mode, settings.mlx_model) == ("managed", "9b")
    assert (settings.mlx_port, settings.mlx_timeout) == (8081, 1.25)
    assert settings.mlx_auto_update is True and settings.mlx_review == "suspicious"
    external = load_settings(environ={MODE: "external", MODEL: "4b"}, config_path=config_file_path())
    assert (external.mlx_mode, external.mlx_model, external.mlx_port) == ("external", "4b", 8081)
    for key in values:
        assert cli.main(["config", "unset", key]) == 0
    assert load_settings() == Settings()


def test_external_overrides_round_trip_without_changing_the_presets():
    url = "http://localhost:8081/v1/"
    alias = "Qwen3.5-4B-Q4_K_M.gguf"
    for key, value in ((MODE, "external"), (URL, url), (MODEL_ID, alias)):
        assert cli.main(["config", "set", key, value]) == 0
    settings = load_settings()
    assert (settings.mlx_url, settings.mlx_model_id) == (url, alias)
    assert (settings.mlx_model, settings.mlx_port) == ("auto", 8080)
    assert check_settings(settings) == []
    override = load_settings(environ={MODEL_ID: "org/Qwen3.5-4B"}, config_path=config_file_path())
    assert override.mlx_model_id == "org/Qwen3.5-4B"
    for key in (URL, MODEL_ID):
        assert cli.main(["config", "set", key, ""]) == 0
        assert load_settings().get(key) == ""


def test_mlx_choices_use_the_runtime_spelling():
    settings = load_settings(environ={MODE: "External", MODEL: "9B", REVIEW: "ALL"})
    assert (settings.mlx_mode, settings.mlx_model, settings.mlx_review) == ("external", "9b", "all")


@pytest.mark.parametrize(("key", "bad"), [
    (MODE, "on"), (MODE, "http://example.com"), (MODEL, "other/model"), (MODEL, "../9b"),
    (URL, "https://example.org/v1"), (URL, "http://localhost?"), (URL, "http://localhost/v1/models"),
    (URL, " http://localhost"), (URL, "http://localhost\t"), (URL, "http://user:SECRET@localhost"),
    (MODEL_ID, "   "), (MODEL_ID, " Alias"), (MODEL_ID, "foo bar"), (MODEL_ID, "alias\n"), (MODEL_ID, "a\x00b"),
    (MODEL_ID, "alias\x7f"), (MODEL_ID, "../model"), (MODEL_ID, "org/../id"), (MODEL_ID, "D:\\models\\q.gguf"),
    (MODEL_ID, "user:SECRET@localhost"), (MODEL_ID, "a?key=SECRET"), (MODEL_ID, "sk-SECRET"),
    (MODEL_ID, "org/hf_SECRET"), (MODEL_ID, "a" * 257),
    (PORT, "0"), (PORT, "65536"), (PORT, "8080.5"), (PORT, "SECRET"), (TIMEOUT, "0.09"), (TIMEOUT, "30.01"),
    (TIMEOUT, "nan"), (TIMEOUT, "inf"), (AUTO_UPDATE, "weekly"), (REVIEW, "yes"), (MODEL, "  "),
    (TIMEOUT, "SECRET"), (AUTO_UPDATE, "SECRET"),
])
def test_bad_config_set_is_refused_and_bad_env_uses_the_default(key, bad, capsys, caplog):
    assert cli.main(["config", "set", key, bad]) == 1
    err = capsys.readouterr().err
    assert key in err and "SECRET" not in err and not config_file_path().exists()
    loaded = load_settings(environ={key: bad})
    assert loaded.get(key) == Settings().get(key) and loaded.source_of(key) == "default"
    assert key in caplog.text and "SECRET" not in caplog.text


@pytest.mark.parametrize("key,bad", [(URL, "http://remote.example"), (MODEL_ID, "user@host")])
def test_invalid_override_does_not_redirect_external_requests_to_the_default(key, bad):
    loaded = load_settings(environ={MODE: "external", key: bad})
    assert loaded.mlx_mode == "off" and loaded.get(key) == ""
    direct = Settings(mlx_mode="external")
    direct.set(key, bad)
    assert check_settings(direct) and direct.mlx_mode == "off" and direct.get(key) == ""
    assert load_settings(environ={MODE: "managed", key: bad}).mlx_mode == "managed"


@pytest.mark.parametrize("source", ["config", ".env", "env"])
@pytest.mark.parametrize("key,bad", [
    (PORT, "65536"), (PORT, "0"), (PORT, "nan"), (PORT, "-inf"), (PORT, "8080.5"), (PORT, "SECRET-port"),
    (MODEL, "9g"), (MODEL, "SECRET-model"), (URL, "https://SECRET.invalid"), (MODEL_ID, "sk-SECRET"),
])
def test_invalid_target_turns_off_assistance_from_each_source(source, key, bad, tmp_path, caplog):
    config = tmp_path / "config.env"
    env = {}
    if source == "env":
        env[key] = bad
    else:
        path = config if source == "config" else Path(".env")
        path.write_text(f"{key}='{bad}'\n", encoding="utf-8")
    loaded = load_settings(environ={MODE: "external", **env}, config_path=config)
    assert (loaded.mlx_mode, loaded.source_of(MODE)) == ("off", "default")
    assert loaded.get(key) == Settings().get(key) and loaded.source_of(key) == "default"
    managed = load_settings(environ={MODE: "managed", **env}, config_path=config)
    assert managed.mlx_mode == ("off" if key == MODEL else "managed")
    assert key in caplog.text and f"from {source}" in caplog.text and "SECRET" not in caplog.text


def test_only_the_winning_target_fields_matter(tmp_path):
    path = tmp_path / "config.env"
    path.write_text(f"{MODE}=external\n{PORT}=66666\n{MODEL}=9g\n", encoding="utf-8")
    loaded = load_settings(environ={PORT: " 8081 ", MODEL: " 9B "}, config_path=path)
    assert (loaded.mlx_mode, loaded.mlx_port, loaded.mlx_model) == ("external", 8081, "9b")
    path.write_text(f"{MODE}=external\n{PORT}=8081\n{MODEL}=9b\n", encoding="utf-8")
    for bad in ({PORT: "bad"}, {MODEL: "9g"}):
        assert load_settings(environ=bad, config_path=path).mlx_mode == "off"


@pytest.mark.parametrize("fields,expected", [
    ({PORT: "65536"}, None), ({PORT: "bad"}, None), ({MODEL: "9g"}, None),
    ({URL: "invalid"}, None), ({MODEL_ID: "bad id"}, None),
    ({PORT: "bad", MODEL_ID: "alias"}, None), ({MODEL: "9g", URL: "http://localhost"}, None),
    ({MODE: "managed", MODEL: "9g", MODEL_ID: "alias"}, None),
    ({}, ("http://127.0.0.1:8080/v1/chat/completions", "mlx-community/Qwen3.5-4B-4bit")),
    ({PORT: "bad", MODEL: "9g", URL: "http://localhost:9123", MODEL_ID: "alias"},
     ("http://localhost:9123/v1/chat/completions", "alias")),
])
def test_review_never_uses_a_substitute_target(fields, expected, monkeypatch):
    seen = []

    async def record(url, model, prompt, **kwargs):
        seen.append((url, model, "example reply" in prompt))
        return '{"verdict":"clean"}'

    monkeypatch.setattr(mlx_support, "_external", record)
    monkeypatch.setattr(mlx_support.MLX, "_warm_up", lambda: seen.append("warmup"))
    settings = load_settings(environ={MODE: "external", REVIEW: "all", **fields})
    with serve(settings) as http:
        http.portal.call(partial(review_answer, "example reply", mode="all", tools=False))
        assert seen == ([] if expected is None else [(*expected, True)])
        assert http.get("/health").json()["mlx"]["state"] == ("off" if expected is None else "ready")


@pytest.mark.parametrize("bad", [65536, float("inf"), float("nan"), 8080.5, True, "SECRET"])
def test_startup_checks_only_effective_target_fields(bad):
    direct = Settings(mlx_mode="external", mlx_port=bad)
    problems = check_settings(direct)
    assert problems and "SECRET" not in str(problems) and direct.mlx_mode == "off"
    override = Settings(mlx_mode="external", mlx_port=bad, mlx_model="9g",
                        mlx_url="http://localhost:9000", mlx_model_id="alias")
    assert check_settings(override) and override.mlx_mode == "external"


@pytest.mark.parametrize("mode", ["external", "managed"])
def test_startup_checks_the_preset_used_by_the_runtime(mode):
    for bad in ("9g", "", None):
        settings = Settings(mlx_mode=mode, mlx_model=bad)
        assert check_settings(settings) and settings.mlx_mode == "off"
    settings = Settings(mlx_mode=mode, mlx_model="9B")
    assert check_settings(settings) == [] and settings.mlx_model == "9b"


def test_startup_check_restores_safe_values_for_bad_choices_and_ranges():
    settings = Settings(mlx_mode="unknown", mlx_model="file", mlx_port=-1, mlx_timeout=31, mlx_review="full",
                        mlx_url="http://localhost:0", mlx_model_id="user@host")
    assert {problem.split(":")[0] for problem in check_settings(settings)} == {
        MODE, MODEL, PORT, TIMEOUT, REVIEW, URL, MODEL_ID,
    }
    assert settings == Settings()


def local_rows(http):
    groups = http.get(API).json()["groups"]
    [local] = [group for group in groups if group["name"] == "Local assistance"]
    return {row["key"]: row for row in local["settings"]}


def test_hand_edited_credentials_do_not_appear_in_pending_or_config_list():
    path = config_file_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{URL}='http://user:SECRET@localhost'\n{MODEL_ID}='sk-SECRET'\n"
                    f"{PORT}=SECRET-port\n{MODEL}=SECRET-model\n", encoding="utf-8")
    with serve(load_settings()) as http:
        rows = local_rows(http)
        assert all(rows[key]["pending"] == "***" for key in (URL, MODEL_ID, PORT, MODEL))
        assert "SECRET" not in str(rows)
    for all_keys in (False, True):
        assert "SECRET" not in "\n".join(settings_store.list_lines(all_keys=all_keys))


def test_dashboard_exposes_the_local_options():
    with serve() as http:
        rows = local_rows(http)
    assert list(rows) == [MODE, MODEL, PORT, URL, MODEL_ID, TIMEOUT, AUTO_UPDATE, REVIEW]
    for key in (URL, MODEL_ID):
        assert (rows[key]["input"], rows[key]["default"], rows[key]["value"]) == ("text", "", "")
        assert "external" in rows[key]["help"].lower()
    assert all(not row["restart"] and row["label"].startswith("MLX ") for row in rows.values())  # used at once
    assert {key for key, row in rows.items() if row["locked_why"] == "not_allowed"} == set(rows) - {TIMEOUT}
    assert [c["value"] for c in rows[MODE]["choices"]] == ["off", "external", "managed"]
    assert [c["value"] for c in rows[MODEL]["choices"]] == ["auto", "4b", "9b"]
    assert [c["value"] for c in rows[REVIEW]["choices"]] == ["off", "suspicious", "all"]
    assert (rows[PORT]["min"], rows[PORT]["max"]) == (1, 65535)
    assert (rows[TIMEOUT]["min"], rows[TIMEOUT]["max"], rows[TIMEOUT]["unit"]) == (0.1, 30, "s")
    assert (rows[AUTO_UPDATE]["input"], rows[AUTO_UPDATE]["default"]) == ("toggle", "0")


def test_who_is_not_trusted_cannot_enable_redirect_update_or_clear_mlx():
    with serve() as http:
        headers = token_of(http)
        for key, value in ((MODE, "managed"), (MODE, "external"), (PORT, "9000"), (URL, "http://localhost"),
                           (MODEL_ID, "llama"), (AUTO_UPDATE, "1"), (MODEL, "9b"),
                           (REVIEW, "suspicious"), (REVIEW, "all")):
            for attempt in (value, None):
                reply = http.post(API, headers=headers, json={"key": key, "value": attempt, "confirm": True})
                assert reply.status_code == 403 and reply.json()["error"]["code"] == "not_allowed"
    assert not config_file_path().exists()


@pytest.mark.parametrize(("key", "bad", "good"), [(MODEL, "custom/model", "9b"), (TIMEOUT, "31", "0.1")])
def test_dashboard_can_save_and_clear_only_valid_values(key, bad, good):
    with TestClient(serve().app, base_url=BASE, client=("127.0.0.1", 5000)) as http:
        headers = token_of(http)
        refused = http.post(API, headers=headers, json={"key": key, "value": bad})
        assert refused.status_code == 400 and not config_file_path().exists()
        saved = http.post(API, headers=headers, json={"key": key, "value": good})
        assert saved.json()["restart"] is False and saved.json()["applied"] is True
        row = local_rows(http)[key]
        assert row["value"] == good and row["pending"] is None
        assert str(load_settings().get(key)) == good
        cleared = http.post(API, headers=headers, json={"key": key, "value": None})
        assert cleared.status_code == 200 and local_rows(http)[key]["value"] == row["default"]
        assert key not in settings_store.stored_values()
