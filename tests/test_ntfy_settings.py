"""ntfy settings and CLI. No notifications, browser, desktop or listening server."""

from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from qwen_proxy import cli, phone_alert, settings_store
from qwen_proxy.ntfy_config import validate_topic
from qwen_proxy.server import eventlog
from qwen_proxy.settings import Settings, check_settings, config_file_path, load_settings
from test_dashboard_api import serve, token_of

URL = "QWEN_PROXY_NTFY_URL"
TARGET = "QWEN_PROXY_NTFY_TARGET"
TOPIC = "https://notify.example:8443/Private_Alerts-X9yz"
API = "/ui/api/settings"


def test_disabled_by_default():
    for settings in (Settings(), load_settings()):
        assert (settings.ntfy_url, settings.ntfy_target) == ("", "verify")
    assert cli.main(["config", "set", URL, ""]) == 0
    assert load_settings().ntfy_url == ""


@pytest.mark.parametrize("url", ["", "https://ntfy.sh/a", TOPIC, "https://alerts/phone_1",
                                 "https://192.0.2.1:65535/t", "https://[2001:db8::1]:443/" + "a" * 64])
def test_topic_endpoint(url):
    assert validate_topic(url) == url
    assert load_settings(environ={URL: url}).ntfy_url == url


@pytest.mark.parametrize("bad", [
    "Private", "http://ntfy.sh/Private", "//ntfy.sh/Private", "https://ntfy.sh", "https://ntfy.sh/",
    TOPIC + "/", TOPIC + "/publish", TOPIC + "?", TOPIC + "#", TOPIC + "?a=b", TOPIC + "#fragment",
    TOPIC + ",x", TOPIC + ".x", TOPIC + "%2f", TOPIC + "é", "https://ntfy.sh/" + "a" * 65,
    "https://ntfy.sh//Private", "https://ntfy.sh/../Private", "https://ntfy.sh/..", "https://ntfy.sh/Private x",
    " " + TOPIC, TOPIC + "\t", TOPIC + "\n", TOPIC + "\r", TOPIC + "\x00", TOPIC + "\x7f",
    "https://us:Private@ntfy.sh/a", "https://@ntfy.sh/Private", "https://nt\tfy.sh/Private",
    *[f"https://{host}/Private" for host in ("", ".", "a..b", "-a.b", "a-.b", "a b", "a_b", "a\\b", "a%2eb",
        "a" * 64 + ".org", "127.1", "999.1.1.1", "[::1", "::1", "[::1]a", "[::zz]", "[fe80::1%eth0]",
        "a:", "a:0", "a:65536", "a:-1", "a:Private", "a:443:80")],
])
def test_bad_topic_is_refused_without_echo_and_disables_alerts(bad, capsys, caplog):
    with pytest.raises(ValueError) as exc:
        validate_topic(bad)
    assert cli.main(["config", "set", URL, bad]) == 1
    out = capsys.readouterr()
    assert not config_file_path().exists() and URL in out.err
    loaded = load_settings(environ={URL: bad})
    assert (loaded.ntfy_url, loaded.source_of(URL)) == ("", "default") and URL in caplog.text
    direct = Settings(ntfy_url=bad)
    [warning] = check_settings(direct)
    assert direct.ntfy_url == "" and URL in warning
    messages = str(exc.value) + out.out + out.err + caplog.text + warning
    assert "Private" not in messages and "ntfy.sh" not in messages and bad not in messages


def test_blank_override_does_not_deliver_to_a_stored_destination():
    Path(".env").write_text(f"{URL}=''\n{TARGET}=''\n", encoding="utf-8")
    for key, value in ((URL, TOPIC), (TARGET, "verify")):
        note = settings_store.set_value(key, value)
        assert note and ".env" in note
    loaded = load_settings()
    assert loaded.ntfy_url == "" and loaded.ntfy_target == "none"


def test_cli_never_shows_even_the_topic_suffix(capsys):
    assert cli.main(["config", "set", URL.lower(), TOPIC]) == 0
    assert cli.main(["config", "list"]) == 0
    assert cli.main(["config", "list", "--all"]) == 0
    loaded = load_settings()
    assert loaded.ntfy_url == TOPIC and loaded.source_of(URL) == "config"
    out = capsys.readouterr()
    assert out.out.count(f"{URL}=***") == 2 and "***  [config]" in out.out
    for piece in ("notify.example", "Private", "X9yz"):
        assert piece not in out.out + out.err + repr(loaded)
    assert cli.main(["config", "unset", URL]) == 0 and load_settings().ntfy_url == ""


def test_target_choices_and_invalid_value(capsys, caplog):
    for target in ("verify", "Jump", "none"):
        assert cli.main(["config", "set", TARGET, target]) == 0
        assert load_settings().ntfy_target == target.lower()
    assert cli.main(["config", "set", TARGET, TOPIC]) == 1
    assert load_settings(environ={TARGET: TOPIC}).ntfy_target == "none"
    err = capsys.readouterr().err
    assert TARGET in err and "Private" not in err + caplog.text


@pytest.mark.parametrize("bad", ["jumpp", "  ", ""])
def test_invalid_target_never_adds_a_wireguard_link(bad, caplog):
    env = {URL: TOPIC, "QWEN_PROXY_WIREGUARD": "10.77.0.5/24"}
    default = load_settings(environ=env)
    assert default.ntfy_target == "verify" and phone_alert._click(default) is not None
    loaded = load_settings(environ={**env, TARGET: bad})
    assert loaded.ntfy_target == "none" and TARGET in caplog.text
    direct = Settings(ntfy_url=TOPIC, ntfy_target=bad, wireguard=env["QWEN_PROXY_WIREGUARD"])
    [warning] = check_settings(direct)
    assert direct.ntfy_target == "none" and TARGET in warning
    for settings in (loaded, direct):
        assert phone_alert._click(settings) is None


def test_bad_hand_edited_settings_stay_private(capsys, caplog):
    path = config_file_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{URL}='{TOPIC}?key=Secret'\n{TARGET}='{TOPIC}'\n", encoding="utf-8")
    loaded = load_settings()
    assert loaded.ntfy_url == "" and loaded.ntfy_target == "none"
    assert cli.main(["config", "list"]) == cli.main(["config", "list", "--all"]) == 0
    out = capsys.readouterr()
    with serve(loaded) as http:
        response = http.get(API)
    assert response.status_code == 200
    for piece in ("Private", "X9yz", "Secret", "notify.example"):
        assert piece not in response.text + out.out + out.err + caplog.text


def test_dashboard_keeps_the_topic_from_who_is_not_trusted(caplog):
    """A trusted caller: test_setup_api.py."""
    settings_store.set_value(URL, TOPIC + "Pending")
    with serve(Settings(ntfy_url=TOPIC)) as http:
        headers = token_of(http)
        response = http.get(API)
        group = next(g for g in response.json()["groups"] if g["name"] == "Captchas")
        rows = {r["key"]: r for r in group["settings"]}
        assert rows[URL]["input"] == "secret" and rows[URL]["value"] == rows[URL]["pending"] == "set"
        assert rows[TARGET]["input"] == "select" and rows[TARGET]["default"] == "verify"
        assert [c["value"] for c in rows[TARGET]["choices"]] == ["verify", "jump", "none"]
        assert eventlog.mask(TOPIC) == "[redacted]"
        for key, value in ((URL, TOPIC + "New"), (URL, None), (TARGET, "jump")):
            assert rows[key]["locked"] and rows[key]["locked_why"] == "not_allowed" and not rows[key]["restart"]
            refused = http.post(API, headers=headers, json={"key": key, "value": value})
            assert refused.status_code == 403 and refused.json()["error"]["code"] == "not_allowed"
            assert "Private" not in refused.text
        assert "Private" not in response.text + http.get("/ui/api/logs").text + caplog.text
    assert settings_store.stored_values() == {URL: TOPIC + "Pending"}


@pytest.mark.parametrize("result,says", [(200, "took it"), (500, "HTTP 500"), (OSError(TOPIC), "could not be reached"),
                                         (TimeoutError(TOPIC), "did not answer")])
def test_notify_test_uses_one_explicit_send(monkeypatch, capsys, caplog, result, says):
    monkeypatch.setenv(URL, TOPIC)
    monkeypatch.setenv(TARGET, "jump")
    send = AsyncMock(return_value=result, side_effect=result if isinstance(result, Exception) else None)
    monkeypatch.setattr(phone_alert, "_publish", send)
    assert cli.main(["notify-test"]) == (0 if result == 200 else 1)
    send.assert_awaited_once_with(load_settings(), test=True)
    out = capsys.readouterr()
    if result == 200:
        assert "sent" in out.out.lower() and says in out.out and not out.err
    else:
        assert "failed" in out.err.lower() and says in out.err and not out.out
    assert "Private" not in out.out + out.err + caplog.text
