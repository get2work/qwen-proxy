"""Phone alerts, WireGuard, the browser and the local model set up from the dashboard: real routes and settings. No alert is
sent, nothing is installed or downloaded, no browser starts and no network address is touched."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from qwen_proxy import cdp, mlx_managed, mlx_support, mlx_worker, phone_alert, restarting, settings_store
from qwen_proxy.mlx_support import MLX
from qwen_proxy.server import control_api, dashboard, eventlog, setup_api
from qwen_proxy.settings import Settings, config_file_path, get_settings, load_settings
from qwen_proxy.tunnel import TUNNEL
from test_dashboard_api import BASE, fresh_state, serve as served, token_of  # noqa: F401  (autouse fixture)
from test_mlx_managed import fake  # noqa: F401  (the managed worker's real pipes over a fake venv, pip and model)

SETTINGS, ALERTS, MODEL = "/ui/api/settings", "/ui/api/alerts", "/ui/api/local-model"
URL, TARGET, WIREGUARD, BROWSER = "QWEN_PROXY_NTFY_URL", "QWEN_PROXY_NTFY_TARGET", "QWEN_PROXY_WIREGUARD", "QWEN_PROXY_BROWSER_PATH"
MODE = "QWEN_PROXY_MLX_MODE"
TOPIC = "https://notify.example/Private_Alerts-X9yz"
TUNNEL_ADDRESS = "10.77.0.5/24"
PEER = "http://10.77.0.5:8090"
OPENED = {WIREGUARD: TUNNEL_ADDRESS, BROWSER: "edge", URL: TOPIC, TARGET: "jump", MODE: "external", "QWEN_PROXY_MLX_PORT": "9000",
          "QWEN_PROXY_MLX_URL": "http://localhost:9000", "QWEN_PROXY_MLX_MODEL_ID": "llama", "QWEN_PROXY_MLX_AUTO_UPDATE": "1",
          "QWEN_PROXY_MLX_REVIEW": "all", "QWEN_PROXY_MLX_MODEL": "9b"}


class Page:
    """The dashboard as one browser sees it: of this computer, of a WireGuard peer, or behind somebody's reverse proxy."""

    def __init__(self, http, headers=None):
        self.http, self.extra = http, headers or {}
        self.headers = {**token_of(http), **self.extra}
        if str(http.base_url).startswith(PEER):
            self.headers["Origin"] = PEER

    def get(self, path):
        return self.http.get(path, headers=self.extra).raise_for_status().json()

    def post(self, path, **body):
        return self.http.post(path, headers=self.headers, json=body)

    def save(self, key, value, **more):
        return self.post(SETTINGS, key=key, value=value, **more)

    def rows(self):
        return {row["key"]: row for group in self.get(SETTINGS)["groups"] for row in group["settings"]}


@pytest.fixture
def page(request):
    """``page(settings, who)``; the app runs with its lifespan, so the local model follows."""
    opened = []

    def open_(settings=None, who="local"):
        app = served(settings).app
        http = TestClient(app, base_url=PEER if who == "peer" else BASE, raise_server_exceptions=False,
                          client=("10.77.0.7" if who == "peer" else "127.0.0.1", 5000))
        http.__enter__()
        opened.append(http)
        return Page(http, {"X-Forwarded-For": "203.0.113.5"} if who == "stranger" else None)

    yield open_
    for http in opened:
        http.__exit__(None, None, None)


@pytest.fixture(autouse=True)
def outside(monkeypatch):
    """This computer has no tunnel address, every browser and no ntfy server."""
    monkeypatch.setattr(setup_api, "has_address", lambda address: False)
    monkeypatch.setattr(control_api, "has_address", lambda address: False)
    monkeypatch.setattr(cdp, "chrome_candidates", lambda name=None: ["found"])

    async def nothing(*args, **kwargs):
        pytest.fail("a test sends no alert")

    monkeypatch.setattr(phone_alert, "_publish", nothing)


def refused(answer, status, code):
    error = answer.json()["error"]
    assert (answer.status_code, error["code"]) == (status, code), error
    return error["message"]


# ---------------------------------------------------------------------------
# Who may, and what is asked first


@pytest.mark.parametrize("who", ["local", "peer"])
def test_a_trusted_caller_changes_what_was_opened(page, who, monkeypatch):
    monkeypatch.setattr(mlx_worker, "supported", lambda: False)
    settings = Settings(wireguard=TUNNEL_ADDRESS) if who == "peer" else Settings()
    here = page(settings, who)
    rows = here.rows()
    assert set(OPENED) == setup_api.TRUSTED and not setup_api.TRUSTED & dashboard.LOCKED
    assert not any(rows[key]["locked"] or rows[key]["locked_why"] for key in OPENED)
    for key, value in {**OPENED, WIREGUARD: "10.77.0.9/24"}.items():
        answer = here.save(key, value, confirm=True)
        assert answer.status_code == 200, (key, answer.text)
        assert answer.json()["restart"] == rows[key]["restart"] == (key in (WIREGUARD, BROWSER)) != answer.json()["applied"]
    assert {key: settings_store.stored_values()[key] for key in OPENED} == {**OPENED, WIREGUARD: "10.77.0.9/24"}
    assert get_settings().ntfy_target == "jump" and get_settings().wireguard == settings.wireguard


def test_who_is_not_trusted_changes_none_of_it_and_sees_no_input(page):
    here = page(Settings(ntfy_url=TOPIC), "stranger")
    rows = here.rows()
    assert {key for key, row in rows.items() if row["locked_why"] == "not_allowed"} == set(OPENED)
    for key, value in OPENED.items():
        for attempt in (value, None):
            assert key in refused(here.save(key, attempt, confirm=True), 403, "not_allowed")
    for path in (ALERTS + "/topic", ALERTS + "/subscribe", ALERTS + "/test", ALERTS + "/off", MODEL, MODEL + "/test"):
        message = refused(here.post(path, mode="off", confirm=True), 403, "not_allowed")
        assert "this computer or a trusted WireGuard peer" in message
    refused(here.post(MODEL, timeout=1), 403, "not_allowed")
    alerts, model = here.get(ALERTS), here.get(MODEL)
    assert alerts["on"] and not alerts["changeable"] and alerts["server"] is None and "WireGuard peer" in alerts["message"]
    assert not model["changeable"] and "WireGuard peer" in model["message"]
    assert "Private" not in json.dumps([alerts, model, rows]) and not config_file_path().exists()
    assert get_settings().ntfy_url == TOPIC


def test_setup_labels_and_defaults(page):
    here = page(load_settings())
    rows = here.rows()
    assert rows[WIREGUARD]["label"] == "WireGuard address" and rows[WIREGUARD]["placeholder"] == TUNNEL_ADDRESS
    assert rows[URL]["label"] == "Address of the alerts" and rows[TARGET]["label"] == "Where a tap on an alert leads"
    assert here.get(ALERTS)["targets"][0]["label"] == "The verification page"
    assert rows[WIREGUARD]["value"] == "" and rows[BROWSER]["value"] is None
    assert not here.get(ALERTS)["on"] and here.get(ALERTS)["target"] == "verify"
    assert here.get(MODEL)["settings"] == {"mode": "off", "port": 8080, "url": "", "model": "auto", "model_id": "",
                                         "review": "off", "auto_update": False, "timeout": 4.0}
    assert not config_file_path().exists()


def test_the_experts_settings_stay_locked_for_everybody(page):
    here = page()
    body = here.get(SETTINGS)
    assert "Only for experts" in body["locked_note"]
    rows = here.rows()
    assert {key for key, row in rows.items() if row["locked"]} == dashboard.LOCKED - {"QWEN_PROXY_URL"}
    assert len(dashboard.LOCKED) == 12 and "QWEN_PROXY_URL" not in rows
    for key in dashboard.LOCKED:
        refused(here.save(key, "x", confirm=True), 403, "setting_locked")
    assert not config_file_path().exists()


@pytest.mark.parametrize("key,value,running,names", [
    ("QWEN_PROXY_MLX_AUTO_UPDATE", "1", {}, ("PyPI", "once a week")),
    ("QWEN_PROXY_MLX_REVIEW", "all", {}, ("excerpts", "private", "held back")),
    ("QWEN_PROXY_MLX_REVIEW", "suspicious", {}, ("excerpts",)),
    (MODE, "managed", {}, ("PyPI", "gigabytes", "Hugging Face", "Qwen3.5-4B")),
    ("QWEN_PROXY_MLX_MODEL", "9b", {"mlx_mode": "managed"}, ("gigabytes", "Qwen3.5-9B")),
    (URL, "https://ntfy.sh/other", {"ntfy_url": TOPIC}, ("subscribe",)),
    (BROWSER, "edge", {}, ("Microsoft Edge", "sign in")),
])
def test_a_slip_that_costs_something_is_asked_about(page, monkeypatch, key, value, running, names):
    monkeypatch.setattr(mlx_worker, "supported", lambda: True)
    monkeypatch.setattr(mlx_managed.ManagedMLX, "start", lambda self, **kw: asyncio.sleep(0))
    here = page(Settings(**running))
    for confirm in ({}, {"confirm": False}, {"confirm": "yes"}):
        question = refused(here.save(key, value, **confirm), 409, "needs_confirmation")
    assert all(name in question for name in names), question
    assert "Private" not in question and "other" not in question.replace("another", "").replace("A browser other", "")
    assert not config_file_path().exists()
    assert here.save(key, value, confirm=True).status_code == 200


@pytest.mark.parametrize("key,value,running", [
    ("QWEN_PROXY_MLX_REVIEW", "off", {"mlx_review": "all"}), ("QWEN_PROXY_MLX_REVIEW", "suspicious", {"mlx_review": "all"}),
    ("QWEN_PROXY_MLX_AUTO_UPDATE", "0", {"mlx_auto_update": True}), (MODE, "external", {}), (MODE, "off", {"mlx_mode": "external"}),
    ("QWEN_PROXY_MLX_MODEL", "9b", {}), (URL, TOPIC, {}), (URL, TOPIC, {"ntfy_url": TOPIC}), (URL, None, {"ntfy_url": TOPIC}),
    (TARGET, "none", {}), (WIREGUARD, TUNNEL_ADDRESS, {"wireguard": TUNNEL_ADDRESS}), (BROWSER, "edge", {"browser_path": "Edge"}),
    ("QWEN_PROXY_MLX_PORT", "8081", {}), ("QWEN_PORT", "9000", {}),
])
def test_what_costs_nothing_is_not_asked_about(page, key, value, running):
    assert page(Settings(**running)).save(key, value).status_code == 200


# ---------------------------------------------------------------------------
# The browser


@pytest.mark.parametrize("path", ["/usr/bin/evil", r"C:\evil.exe", "evil", "chrome.exe", "./chrome", "chrome --flag"])
def test_a_program_cannot_be_chosen_on_the_page(page, path):
    assert "path of a program" in refused(page().save(BROWSER, path, confirm=True), 400, "invalid_request")
    assert not config_file_path().exists()


def test_a_program_in_the_file_is_shown_and_not_lost_by_a_slip(page):
    program = "/opt/my browser/run"
    settings_store.set_value(BROWSER, program)
    here = page(load_settings())
    row = here.rows()[BROWSER]
    assert (row["input"], row["value"], row["pending"]) == ("select", program, None)
    assert [choice["value"] for choice in row["choices"]] == ["chrome", "edge", "brave", "chromium", program]
    for value in ("brave", None):
        question = refused(here.save(BROWSER, value), 409, "needs_confirmation")
        assert program in question and "cannot set it again" in question
    refused(here.save(BROWSER, program, confirm=True), 400, "invalid_request")
    assert settings_store.stored_values()[BROWSER] == program
    assert here.save(BROWSER, "brave", confirm=True).json()["restart"] is True
    row = here.rows()[BROWSER]
    assert (row["value"], row["pending"]) == (program, "brave")


def test_a_browser_that_is_not_installed_is_refused(page, monkeypatch):
    monkeypatch.setattr(cdp, "chrome_candidates", lambda name=None: [])
    here = page(Settings(browser_path="Edge"))
    assert "Brave was not found" in refused(here.save(BROWSER, "brave", confirm=True), 400, "invalid_request")
    assert here.rows()[BROWSER]["value"] == "edge" and len(here.rows()[BROWSER]["choices"]) == 4


# ---------------------------------------------------------------------------
# WireGuard


@pytest.mark.parametrize("bad", ["10.77.0.5", "0.0.0.0/0", "8.8.8.8/24", "10.77.0.0/24", "10.77.0.5/16", "127.0.0.1/24", "x"])
def test_an_address_that_cannot_be_used_is_refused_before_the_save(page, bad):
    assert "10.77.0.5/24" in refused(page().save(WIREGUARD, bad, confirm=True), 400, "invalid_request")
    assert not config_file_path().exists()


def test_the_question_says_where_the_dashboard_will_be_and_who_gets_in(page):
    here = page()
    question = refused(here.save(WIREGUARD, TUNNEL_ADDRESS), 409, "needs_confirmation")
    assert "http://10.77.0.5:8090/ui" in question and "10.77.0.0/24" in question and "MCP servers" in question
    assert "does not have the address 10.77.0.5 now" in question and "no longer" not in question and "/32" not in question
    assert "no other device: use the size" in refused(here.save(WIREGUARD, "10.77.0.5/32"), 409, "needs_confirmation")
    here.save("QWEN_PORT", "9000")
    assert "http://10.77.0.5:9000/ui" in refused(here.save(WIREGUARD, TUNNEL_ADDRESS), 409, "needs_confirmation")
    here.save("QWEN_PORT", "0")
    assert ":0" not in refused(here.save(WIREGUARD, TUNNEL_ADDRESS), 409, "needs_confirmation")


def test_an_address_that_is_here_gets_no_warning_but_a_taken_port_does(page, monkeypatch):
    monkeypatch.setattr(setup_api, "has_address", lambda address: True)
    monkeypatch.setattr(setup_api, "_taken", lambda address, port: (address, port) == ("10.77.0.9", 8090))
    here = page()
    question = refused(here.save(WIREGUARD, TUNNEL_ADDRESS), 409, "needs_confirmation")
    assert "does not have" not in question and "Another program" not in question
    assert "Another program uses port 8090" in refused(here.save(WIREGUARD, "10.77.0.9/24"), 409, "needs_confirmation")


def test_a_device_that_cuts_itself_off_is_told(page, monkeypatch):
    monkeypatch.setattr(setup_api, "has_address", lambda address: address == "10.77.0.5")
    monkeypatch.setattr(restarting.App, "listens", True)
    peer = page(Settings(wireguard=TUNNEL_ADDRESS), "peer")
    question = refused(peer.save(WIREGUARD, "10.77.0.9/24"), 409, "needs_confirmation")
    assert "no longer at 10.77.0.5, which this device uses now" in question and "10.77.0.5 is kept" in question
    assert "this one included" in refused(peer.save(WIREGUARD, None), 409, "needs_confirmation")
    local = page(Settings(wireguard=TUNNEL_ADDRESS))
    question = refused(local.save(WIREGUARD, ""), 409, "needs_confirmation")
    assert "no other device" in question and "this one" not in question
    peer = page(Settings(wireguard=TUNNEL_ADDRESS), "peer")
    assert peer.save(WIREGUARD, "10.77.0.9/24", confirm=True).json()["restart"]
    after = peer.get("/ui/api/control")["after"]
    assert after["url"] == "http://10.77.0.9:8090/ui" and "10.77.0.5 is kept" in after["message"]


@pytest.mark.parametrize("address", ["10.77.0.5/30", "10.77.0.5/31", "10.77.0.5/32"])
def test_a_prefix_can_cut_off_the_peer_without_moving_the_address(page, monkeypatch, address):
    monkeypatch.setattr(setup_api, "has_address", lambda address: True)
    peer = page(Settings(wireguard=TUNNEL_ADDRESS), "peer")  # .7 is the broadcast address with /30
    question = refused(peer.save(WIREGUARD, address), 409, "needs_confirmation")
    assert peer.save(WIREGUARD, address, confirm=True).json()["restart"]
    after = peer.get("/ui/api/control")["after"]
    assert after["moves"] and after["url"] is None
    assert "this device (10.77.0.7) cannot open the dashboard" in after["message"] and after["message"] in question


def test_a_smaller_network_that_keeps_the_peer_still_has_the_same_link(page):
    peer = page(Settings(wireguard=TUNNEL_ADDRESS), "peer")
    assert "cannot open" not in refused(peer.save(WIREGUARD, "10.77.0.5/28"), 409, "needs_confirmation")
    assert peer.save(WIREGUARD, "10.77.0.5/28", confirm=True).json()["restart"]
    assert peer.get("/ui/api/control")["after"] == {"url": PEER + "/ui", "moves": False, "message": None}


def test_an_open_host_and_a_tunnel_do_not_go_together(page):
    here = page(Settings(host="0.0.0.0"))
    assert "QWEN_HOST" in refused(here.save(WIREGUARD, TUNNEL_ADDRESS, confirm=True), 400, "invalid_request")


def test_the_status_says_that_the_tunnel_is_waited_for(page):
    settings = Settings(wireguard=TUNNEL_ADDRESS)
    here, stranger = page(settings), page(settings, "stranger")
    assert here.get("/ui/api/status")["server"]["wireguard"] is None  # not started by `serve`
    TUNNEL.begin("10.77.0.5", 8090, None, lambda *a: None)
    shown = here.get("/ui/api/status")["server"]["wireguard"]
    assert (shown["address"], shown["url"], shown["state"]) == ("10.77.0.5", PEER + "/ui", "waiting")
    assert "does not have the WireGuard address 10.77.0.5 yet" in shown["message"]
    assert stranger.get("/ui/api/status")["server"]["wireguard"] is None
    TUNNEL.state = "listening"
    assert here.get("/ui/api/status")["server"]["wireguard"]["message"] is None


# ---------------------------------------------------------------------------
# Phone alerts


def test_a_new_topic_is_random_works_at_once_and_is_shown_only_when_asked_for(page, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    here = page()
    assert here.get(ALERTS)["on"] is False
    for path in ("/subscribe", "/test"):
        assert "off" in refused(here.post(ALERTS + path), 409, "alerts_off")
    first = here.post(ALERTS + "/topic").json()
    assert first["on"] and first["server"] == "ntfy.sh" and first["changeable"]
    topic = first["subscribe"]["topic"]
    assert first["subscribe"] == {"topic": topic, "server": "https://ntfy.sh", "web": f"https://ntfy.sh/{topic}",
                                  "app": f"ntfy://ntfy.sh/{topic}"} == here.post(ALERTS + "/subscribe").json()
    assert get_settings().ntfy_url == settings_store.stored_values()[URL] == f"https://ntfy.sh/{topic}"
    assert "subscribe" in refused(here.post(ALERTS + "/topic"), 409, "needs_confirmation")
    assert get_settings().ntfy_url.endswith(topic)
    second = here.post(ALERTS + "/topic", confirm=True).json()["subscribe"]["topic"]
    assert second != topic and all(len(name) >= 32 for name in (topic, second))
    monkeypatch.setattr(phone_alert, "_publish", lambda *a, **k: (_ for _ in ()).throw(OSError(f"https://ntfy.sh/{second}")))
    failed = here.post(ALERTS + "/test")
    logging.getLogger("qwen_proxy.test").warning("posting to %s", get_settings().ntfy_url)  # whoever logs it by mistake
    quiet = [failed.text, *(json.dumps(here.get(path)) for path in (
        ALERTS, SETTINGS, "/ui/api/status", "/ui/api/logs?limit=500", "/ui/api/control", "/health", MODEL))]
    assert not any(name[5:] in text for text in quiet for name in (topic, second))
    lines = [r.getMessage() for r in caplog.records if r.name != "qwen_proxy.test"]
    assert not any(name[5:] in line for line in lines for name in (topic, second))
    off = here.post(ALERTS + "/off").json()
    assert not off["on"] and get_settings().ntfy_url == "" and URL not in settings_store.stored_values()


def test_the_masked_topic_is_masked_in_the_live_log(page):
    links = page().post(ALERTS + "/topic").json()["subscribe"]
    for name in ("web", "app", "topic"):
        assert eventlog.mask(f"x {links[name]} y") == "x [redacted] y"


@pytest.mark.parametrize("url", ["https://[Private/SECRET", "https://Private@ntfy.sh/SECRET"])
async def test_a_malformed_topic_is_not_echoed_on_failure(caplog, url):
    ok, message = await phone_alert.send_test(Settings(ntfy_url=url))
    assert not ok and "cannot be used" in message
    assert all(piece not in message + caplog.text for piece in ("Private", "SECRET"))


@pytest.mark.parametrize("result,ok,says", [
    (200, True, "every device that subscribed"), (403, False, "another topic"), (429, False, "Try again later"), (500, False, "HTTP 500"),
    (307, False, "HTTP 307"), (asyncio.TimeoutError("Private"), False, "did not answer within 4 seconds"),
    (OSError("Private"), False, "could not be reached"),
])
def test_a_test_alert_says_what_became_of_it(page, monkeypatch, result, ok, says):
    sent = []

    async def publish(settings, account=None, *, test=False, login=False):
        sent.append((settings.ntfy_url, test))
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(phone_alert, "_publish", publish)
    answer = page(Settings(ntfy_url=TOPIC)).post(ALERTS + "/test")
    assert answer.status_code == 200 and answer.json()["ok"] is ok and sent == [(TOPIC, True)]
    assert says in answer.json()["message"] and "notify.example" in answer.json()["message"] and "Private" not in answer.text


def test_a_topic_of_the_environment_is_not_covered_up(page, monkeypatch):
    monkeypatch.setenv(URL, TOPIC)
    here = page(load_settings())
    alerts = here.get(ALERTS)
    assert not alerts["changeable"] and "in the environment" in alerts["message"]
    for path in ("/topic", "/off"):
        assert "in the environment" in refused(here.post(ALERTS + path, confirm=True), 409, "overridden")
    assert not config_file_path().exists()
    assert here.post(ALERTS + "/subscribe").json()["topic"] == "Private_Alerts-X9yz"
    refused(page(load_settings(), "stranger").post(ALERTS + "/topic"), 403, "not_allowed")  # and not where it is set


@pytest.mark.parametrize("source", ["env", ".env", "flag"])
def test_invalid_override_still_wins_over_a_new_topic(page, monkeypatch, source, caplog):
    bad = "Private-Invalid-Topic"
    if source == "env":
        monkeypatch.setenv(URL, bad)
    elif source == ".env":
        Path(".env").write_text(f"{URL}={bad}\n", encoding="utf-8")
    flags = {URL: bad} if source == "flag" else {}
    here = page(load_settings(flags))
    alerts = here.get(ALERTS)
    assert not alerts["on"] and not alerts["changeable"]
    for path in ("/topic", "/off"):
        assert refused(here.post(ALERTS + path), 409, "overridden") == alerts["message"]
    assert not config_file_path().exists()
    saved = here.save(URL, TOPIC).json()
    assert not saved["applied"] and not saved["restart"] and saved["note"]
    row = here.rows()[URL]
    assert row["source"] == source and row["overridden"] and row["pending"] == "set"
    assert here.get("/ui/api/control")["waiting"] == []
    assert not here.get(ALERTS)["on"] and not load_settings(flags).ntfy_url
    assert bad not in caplog.text + json.dumps([row, saved, alerts])


def test_the_three_places_a_tap_can_lead_to(page):
    here = page()
    targets = {target["value"]: target for target in here.get(ALERTS)["targets"]}
    assert list(targets) == ["verify", "jump", "none"] and all(target["needs"] for target in targets.values())
    assert not targets["verify"]["ready"] and "no WireGuard address" in targets["verify"]["note"]
    assert targets["jump"]["ready"] and targets["none"]["ready"]
    assert here.save(TARGET, "jump").json()["applied"] and here.get(ALERTS)["target"] == "jump"
    here = page(Settings(wireguard=TUNNEL_ADDRESS))
    assert here.get(ALERTS)["targets"][0]["ready"]
    TUNNEL.begin("10.77.0.5", 8090, None, lambda *a: None)
    assert "yet" in here.get(ALERTS)["targets"][0]["note"]


# ---------------------------------------------------------------------------
# The local model


def test_elsewhere_the_managed_model_is_not_offered(page, monkeypatch):
    monkeypatch.setattr(mlx_worker, "supported", lambda: False)
    here = page()
    shown = here.get(MODEL)
    assert shown["managed"] == {"possible": False, "message": "The managed local model needs a Mac with Apple silicon.", "installed": False}
    assert shown["state"] == "off" and shown["progress"] is None and shown["running"] is None
    assert "Apple silicon" in refused(here.post(MODEL, mode="managed", confirm=True), 409, "not_here")
    assert "Apple silicon" in refused(here.save(MODE, "managed", confirm=True), 409, "not_here")
    assert not config_file_path().exists()


def test_an_own_server_is_used_at_once_in_one_save(page, monkeypatch):
    asked = []

    async def offline(url, model, prompt, *, standard):
        asked.append((url, model, standard))
        raise ConnectionError

    monkeypatch.setattr(mlx_support, "_external", offline)
    here = page()
    shown = here.post(MODEL, mode="external", url="http://127.0.0.1:1/v1", model_id="my-model", timeout=0.5).json()
    assert (shown["state"], shown["running"]["model"]) == ("ready", "my-model") and "shows a test" in shown["says"]
    assert here.get("/health")["mlx"]["mode"] == "external" and here.get("/ui/api/control")["waiting"] == []
    assert settings_store.stored_values() == {MODE: "external", "QWEN_PROXY_MLX_URL": "http://127.0.0.1:1/v1",
                                              "QWEN_PROXY_MLX_MODEL_ID": "my-model", "QWEN_PROXY_MLX_TIMEOUT": "0.5"}
    answer = here.post(MODEL + "/test").json()
    assert asked == [("http://127.0.0.1:1/v1/chat/completions", "my-model", True)]
    assert not answer["ok"] and "Check that your local server runs" in answer["message"]
    assert here.save("QWEN_PROXY_MLX_TIMEOUT", "7").json()["applied"] and MLX._timeout == 7
    shown = here.get(MODEL)
    assert shown["state"] == "unavailable" and shown["error"] == shown["says"] == answer["message"]
    assert here.get("/health")["mlx"]["attempts"] == 0  # a test is no repair
    shown = here.post(MODEL, mode="off").json()
    assert shown["state"] == "off" and shown["settings"]["mode"] == "off" and shown["error"] is None
    assert "off" in here.post(MODEL + "/test").json()["message"]


def test_one_bad_field_changes_nothing(page):
    here = page()
    answer = here.post(MODEL, mode="external", url="http://example.com", port=0, timeout=True, model_id="sk-SECRET", nonsense=1)
    assert set(answer.json()["error"]["fields"]) == {"url", "port", "timeout", "model_id", "nonsense"}
    assert answer.status_code == 400 and "SECRET" not in answer.text and not config_file_path().exists()
    assert "http://127.0.0.1:8080/v1" in answer.json()["error"]["fields"]["url"]
    refused(here.post(MODEL), 400, "invalid_request")
    refused(here.post(MODEL, confirm=True), 400, "invalid_request")


def test_one_question_for_the_whole_form(page, monkeypatch):
    monkeypatch.setattr(mlx_worker, "supported", lambda: True)
    question = refused(page().post(MODEL, mode="managed", model="9b", review="all", auto_update=True), 409, "needs_confirmation")
    for name in ("PyPI", "Qwen3.5-9B", "gigabytes", "once a week", "excerpts"):
        assert name in question


def test_a_model_setting_of_the_environment_is_named(page, monkeypatch):
    monkeypatch.setenv("QWEN_PROXY_MLX_REVIEW", "all")
    here = page(load_settings())
    assert here.get(MODEL)["overridden"] == {"review": "in the environment"} and here.get(MODEL)["settings"]["review"] == "all"
    assert "QWEN_PROXY_MLX_REVIEW" in refused(here.post(MODEL, review="off", mode="external"), 409, "overridden")
    assert here.post(MODEL, mode="external").status_code == 200


def until(look, seconds=60):
    end = time.monotonic() + seconds
    while not (found := look()):
        assert time.monotonic() < end
        time.sleep(0.02)
    return found


@pytest.fixture
def failed_install(monkeypatch):
    calls = []

    async def fail(self, root, candidate, *, upgrade):
        calls.append(candidate.name)
        raise RuntimeError

    monkeypatch.setattr(mlx_worker, "supported", lambda: True)
    monkeypatch.setattr(mlx_managed.ManagedMLX, "_install", fail)
    return calls


@pytest.mark.parametrize("who", ["local", "stranger"])
def test_timeout_does_not_retry_an_installation(page, failed_install, who):
    here = page(Settings(mlx_mode="managed"), who)
    until(lambda: here.get(MODEL)["state"] == "unavailable")
    assert len(failed_install) == 1
    if who == "stranger":
        refused(here.post(MODEL, timeout=5), 403, "not_allowed")
        refused(here.save(MODE, "managed", confirm=True), 403, "not_allowed")
    for raw, expected in (("5", 5), (None, 4)):
        assert here.save("QWEN_PROXY_MLX_TIMEOUT", raw, confirm=True).json()["applied"]
        until(lambda: here.get(MODEL)["state"] == "unavailable")
        assert len(failed_install) == 1 and MLX._timeout == expected
    if who == "local":
        assert here.post(MODEL, timeout=6, review="off").json()["state"] == "unavailable"
        assert len(failed_install) == 1 and MLX._timeout == 6


def test_managed_retry_needs_its_own_confirmation(page, failed_install):
    here = page(Settings(mlx_mode="managed"))
    until(lambda: here.get(MODEL)["state"] == "unavailable")
    for answer in (here.post(MODEL, mode="managed"), here.save(MODE, "managed", confirm="yes")):
        assert answer.status_code == 409
        question = refused(answer, 409, "needs_confirmation")
        assert "PyPI" in question and "gigabytes" in question
    assert not here.post(MODEL + "/test").json()["ok"]
    assert len(failed_install) == 1 and not config_file_path().exists()
    assert here.post(MODEL, mode="managed", confirm=True).status_code == 200
    until(lambda: here.get(MODEL)["state"] == "unavailable")
    assert len(failed_install) == 2


@pytest.mark.parametrize("missing", ["python", "ownership"])
def test_a_stale_slot_marker_is_not_an_installation(page, failed_install, missing):
    root = mlx_managed._folder()
    (root / "a/bin").mkdir(parents=True)
    (root / "current").write_text("a", encoding="ascii")
    (root / ("a.managed" if missing == "python" else "a/bin/python")).touch()
    here = page()
    question = refused(here.post(MODEL, mode="managed"), 409, "needs_confirmation")
    assert "PyPI" in question and "Hugging Face" in question
    assert not here.get(MODEL)["managed"]["installed"] and not failed_install
    assert here.post(MODEL, mode="managed", confirm=True).status_code == 200
    until(lambda: here.get(MODEL)["state"] == "unavailable")
    assert failed_install == ["b"]


def test_invalid_override_of_a_model_field_is_not_lost(page, monkeypatch):
    monkeypatch.setenv(MODE, "external")
    monkeypatch.setenv("QWEN_PROXY_MLX_PORT", "bad")
    here = page(load_settings())
    shown = here.get(MODEL)
    assert shown["state"] == "off" and shown["overridden"] == {"mode": "in the environment", "port": "in the environment"}
    refused(here.post(MODEL, port=9000), 409, "overridden")
    refused(here.post(MODEL, mode="external"), 409, "overridden")
    assert not config_file_path().exists()


def test_the_managed_model_is_followed_stopped_and_tried_again(fake, page, monkeypatch):  # noqa: F811
    """The real worker and its pipes, over a fake venv, pip and model."""
    for name in ("HF_HOME", "HF_HUB_CACHE", "XDG_CACHE_HOME"):
        monkeypatch.delenv(name, raising=False)
    here = page(Settings(mlx_review="all"))
    hub = mlx_managed.Path.home() / ".cache/huggingface/hub/models--mlx-community--Qwen3.5-4B-4bit/blobs"
    hub.mkdir(parents=True)
    (hub / "abc.incomplete").write_bytes(b"x" * 1000)
    fake.fail = "stall-pip"
    started = here.post(MODEL, mode="managed", confirm=True).json()
    assert started["state"] == "starting"
    shown = until(lambda: (now := here.get(MODEL))["progress"] and now["progress"]["step"] == "packages" and now)
    assert (shown["progress"]["number"], shown["progress"]["of"], shown["progress"]["downloaded"]) == (2, 3, None)
    assert "PyPI" in shown["says"] and shown["managed"] == {"possible": True, "message": None, "installed": False}
    until((fake.root / "waiting").exists)
    began = time.monotonic()
    assert here.post(MODEL, mode="off").json()["state"] == "off" and time.monotonic() - began < 10
    assert all(child.returncode is not None for child in fake.children)

    (fake.root / "waiting").unlink()
    fake.fail = "pip"
    here.post(MODEL, mode="managed", confirm=True)
    shown = until(lambda: (now := here.get(MODEL))["state"] == "unavailable" and now)
    assert "packages" in shown["error"] and "internet connection" in shown["error"] and shown["progress"] is None

    fake.fail = "stall-worker"
    again = here.post(MODEL, mode="managed", confirm=True)
    assert again.status_code == 200
    shown = until(lambda: (now := here.get(MODEL))["progress"] and now["progress"]["step"] == "model" and now)
    assert shown["progress"]["downloaded"] == 1000 and "gigabytes" in shown["says"]
    until((fake.root / "waiting").exists)
    here.post(MODEL, mode="off")
    fake.fail = ""
    here.post(MODEL, mode="managed", confirm=True)
    shown = until(lambda: (now := here.get(MODEL))["state"] == "ready" and now)
    assert shown["running"] == {"model": "mlx-community/Qwen3.5-4B-4bit", "version": "0.8.5"} and shown["managed"]["installed"]
    workers = len(fake.calls)
    changed = here.post(MODEL, review="suspicious", timeout=9, auto_update=True, confirm=True).json()
    assert changed["state"] == "ready" and len(fake.calls) == workers  # the loaded model stays
    assert (MLX._review, MLX._timeout, MLX._worker.auto_update) == ("suspicious", 9.0, True)
    assert here.post(MODEL + "/test").json() == {"ok": True, "message": "The local model answered."}
    assert here.save("QWEN_PROXY_MLX_MODEL", "9b", confirm=True).json()["applied"]
    shown = until(lambda: (now := here.get(MODEL))["state"] == "ready" and now)
    assert shown["running"]["model"].endswith("9B-4bit") and fake.children[-2].returncode is not None


def test_what_is_set_already_starts_as_ever(page):
    settings_store.set_values({"QWEN_PROXY_MLX_REVIEW": "all", MODE: "external", "QWEN_PROXY_MLX_PORT": "8099"})
    before = config_file_path().read_bytes()
    here = page(load_settings())
    assert here.get("/health")["mlx"]["review"] == "all" and here.get(MODEL)["settings"]["port"] == 8099
    assert here.get("/ui/api/control")["waiting"] == [] and config_file_path().read_bytes() == before


async def test_a_change_during_the_shutdown_starts_nothing(monkeypatch):
    MLX.start(Settings())
    asked, ends = [], MLX._end

    async def ending():
        await ends()
        await asyncio.sleep(0)

    monkeypatch.setattr(MLX, "_end", ending)
    monkeypatch.setattr(MLX, "_warm_up", lambda: asked.append("started"))
    following = asyncio.ensure_future(MLX.follow(Settings(mlx_mode="managed"), start_managed=True))
    await asyncio.sleep(0)
    await MLX.close()
    await following
    assert not asked and MLX.snapshot()["state"] == "off"
    await MLX.follow(Settings(mlx_mode="managed"), start_managed=True)
    assert not asked
