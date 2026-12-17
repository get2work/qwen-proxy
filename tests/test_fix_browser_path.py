"""QWEN_PROXY_BROWSER_PATH / --browser: which Chromium-based browser is launched, and attaching ignores it."""

from __future__ import annotations

import logging
from pathlib import Path, PureWindowsPath

import pytest

from qwen_proxy import cdp, cli
from qwen_proxy.browser import BrowserTransport
from qwen_proxy.errors import TransportError
from qwen_proxy.settings import Settings, load_settings
from test_b_browser import FakeChrome, fast, quiet_captcha  # noqa: F401  (autouse fixture)

WIN_ENV = {
    "PROGRAMFILES": r"C:\Program Files",
    "PROGRAMFILES(X86)": r"C:\Program Files (x86)",
    "LOCALAPPDATA": r"C:\Users\u\AppData\Local",
}


@pytest.fixture
def fs(monkeypatch):
    """A fake filesystem: ``files`` exist, ``path_hits`` are what PATH lookup finds."""

    state = {"files": set(), "path_hits": {}}
    monkeypatch.setattr(cdp, "_is_file", lambda path: str(path) in state["files"])
    monkeypatch.setattr(cdp, "_which", lambda name: state["path_hits"].get(name))
    return state


# -- name resolution per OS ---------------------------------------------------------------------


def test_windows_candidates_per_name(fs):
    edge = str(Path(WIN_ENV["PROGRAMFILES(X86)"]) / r"Microsoft\Edge\Application\msedge.exe")
    brave = str(Path(WIN_ENV["LOCALAPPDATA"]) / r"BraveSoftware\Brave-Browser\Application\brave.exe")
    fs["files"] |= {edge, brave}
    find = lambda name=None: [str(p) for p in cdp.chrome_candidates(name, platform="win32", environ=WIN_ENV)]  # noqa: E731
    assert find("edge") == [edge]
    assert find("brave") == [brave]
    assert find("chrome") == [] and find("chromium") == []
    assert find() == [edge, brave]  # auto: chrome, chromium, edge, brave


def test_macos_candidates_include_the_user_applications_folder(fs):
    brave = Path("/Applications/Brave Browser.app/Contents/MacOS/Brave Browser")
    chromium = Path.home() / "Applications" / "Chromium.app/Contents/MacOS/Chromium"
    fs["files"] |= {str(brave), str(chromium)}
    assert cdp.chrome_candidates("brave", platform="darwin") == [brave]
    assert cdp.chrome_candidates("chromium", platform="darwin") == [chromium]
    assert cdp.chrome_candidates(platform="darwin") == [brave, chromium]  # /Applications before ~/Applications
    assert cdp.chrome_candidates("edge", platform="darwin") == []


def test_linux_candidates_come_from_path(fs):
    fs["path_hits"] = {"chromium-browser": "/usr/bin/chromium-browser", "google-chrome-stable": "/opt/chrome"}
    fs["files"] |= {str(Path("/usr/bin/chromium-browser")), str(Path("/opt/chrome"))}
    assert cdp.chrome_candidates("chromium", platform="linux") == [Path("/usr/bin/chromium-browser")]
    assert cdp.chrome_candidates(platform="linux") == [Path("/opt/chrome"), Path("/usr/bin/chromium-browser")]
    assert cdp.chrome_candidates("brave", platform="linux") == []


# -- find_browser ----------------------------------------------------------------------------------------


@pytest.fixture
def detected(monkeypatch):
    chrome = Path(PureWindowsPath(r"C:\Chrome\chrome.exe"))
    found = {"chrome": [chrome], "edge": [], "brave": [], "chromium": []}

    def candidates(name=None):
        return found[name] if name else [p for paths in found.values() for p in paths]

    monkeypatch.setattr(cdp, "chrome_candidates", candidates)
    return found


def test_unset_means_auto_detection(detected):
    assert cdp.find_browser(None) == detected["chrome"][0]
    assert cdp.find_browser("  ") == detected["chrome"][0]


def test_short_name_uses_only_that_browser(detected):
    detected["edge"] = [Path("msedge.exe")]
    assert cdp.find_browser("Edge") == Path("msedge.exe")


def test_short_name_not_found_names_it_and_lists_what_was_detected(detected):
    with pytest.raises(TransportError) as info:
        cdp.find_browser("brave")
    message = str(info.value)
    assert "QWEN_PROXY_BROWSER_PATH=brave" in message and "not found" in message and "chrome.exe" in message


def test_explicit_path(detected, tmp_path):
    exe = tmp_path / "my browser" / "thorium.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"")
    assert cdp.find_browser(str(exe)) == exe


def test_missing_path_names_it_and_lists_what_was_detected(detected, tmp_path):
    missing = tmp_path / "nope" / "chrome.exe"
    with pytest.raises(TransportError) as info:
        cdp.find_browser(str(missing))
    assert str(missing) in str(info.value) and "no such executable" in str(info.value) and "chrome.exe" in str(info.value)


def test_missing_browser_set_explicitly_is_never_replaced_by_auto_detection(detected):
    with pytest.raises(TransportError):
        cdp.find_browser("edge")


@pytest.mark.parametrize("choice", ["firefox", "Safari", r"C:\Program Files\Mozilla Firefox\firefox.exe",
                                    "/Applications/Safari.app/Contents/MacOS/Safari"])
def test_non_chromium_browsers_are_refused_with_the_reason(detected, choice):
    with pytest.raises(TransportError, match="Chrome DevTools Protocol"):
        cdp.find_browser(choice)


async def test_launch_resolves_the_setting_before_starting(detected, tmp_path, monkeypatch):
    started = []
    monkeypatch.setattr(cdp.subprocess, "Popen", lambda args, **kw: started.append(args))
    with pytest.raises(TransportError, match="brave"):
        await cdp.launch_chrome(port=9333, profile=tmp_path / "p", headless=False, executable="brave")
    assert started == []


# -- the transport: launch with the setting, attach ignoring it ------------------------------------------


async def test_attach_to_a_running_browser_ignores_the_setting(monkeypatch, caplog):
    async def no_launch(**kwargs):
        raise AssertionError("must not launch: a browser is already listening")

    monkeypatch.setattr(cdp, "launch_chrome", no_launch)
    async with FakeChrome() as chrome:
        chrome.add_tab("https://chat.qwen.ai/")
        t = fast(BrowserTransport(Settings(browser_path="definitely-missing-browser"), port=chrome.port))
        try:
            with caplog.at_level(logging.INFO, logger="qwen_proxy.browser"):
                assert await t.logged_in()
                await t.logged_in()
        finally:
            await t.close()
    assert "QWEN_PROXY_BROWSER_PATH=definitely-missing-browser is not used" in caplog.text
    assert caplog.text.count("using FakeChrome/1.0") == 1


async def test_launch_passes_the_setting_and_logs_the_browser(monkeypatch, caplog):
    launches = []
    async with FakeChrome() as chrome:
        chrome.alive = False

        async def fake_launch(*, port, profile, headless, executable):
            launches.append(executable)
            chrome.alive = True
            chrome.add_tab("https://chat.qwen.ai/")
            return None

        monkeypatch.setattr(cdp, "launch_chrome", fake_launch)
        t = fast(BrowserTransport(Settings(browser_path="brave", chrome=Path("ignored.exe")), port=chrome.port))
        try:
            with caplog.at_level(logging.INFO, logger="qwen_proxy.browser"):
                await t.start()
        finally:
            await t.close()
    assert launches == ["brave"]
    assert "using FakeChrome/1.0" in caplog.text


# -- settings and CLI -------------------------------------------------------------------------------------


def test_setting_beats_the_older_qwen_chrome():
    assert Settings(chrome=Path("old.exe")).browser_choice == "old.exe"
    assert Settings(browser_path="edge", chrome=Path("old.exe")).browser_choice == "edge"
    assert Settings().browser_choice is None
    assert load_settings({"QWEN_PROXY_BROWSER_PATH": "brave"}).browser_path == "brave"


@pytest.mark.parametrize("command", [["serve"], ["warmup"]])
def test_browser_flag(command):
    args = cli._build_parser().parse_args([*command, "--browser", r"C:\Apps\chrome.exe"])
    settings = cli.settings_from_args(args)
    assert settings.browser_path == r"C:\Apps\chrome.exe" and settings.source_of("QWEN_PROXY_BROWSER_PATH") == "flag"


def test_config_list_all_shows_the_setting(capsys):
    assert cli.main(["config", "list", "--all"]) == 0
    assert "QWEN_PROXY_BROWSER_PATH" in capsys.readouterr().out
