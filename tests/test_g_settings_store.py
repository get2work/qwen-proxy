import random
from pathlib import Path

import pytest
from dotenv import dotenv_values

from qwen_proxy import settings as s
from qwen_proxy import settings_store as store
from qwen_proxy.errors import ConfigError


@pytest.fixture
def config(isolated_home, monkeypatch) -> Path:
    path = isolated_home / ".qwen-proxy" / "config.env"
    monkeypatch.setenv("QWEN_PROXY_CONFIG", str(path))
    return path


def round_trip(tmp_path: Path, value: str) -> str:
    path = tmp_path / "rt.env"
    path.write_text(f"K={store.quote_value(value)}\n", encoding="utf-8")
    return dotenv_values(path, interpolate=False)["K"]


@pytest.mark.parametrize(
    "value",
    [
        "plain",
        r"C:\Users\me\chrome.exe",
        "C:\\trailing\\",
        "\\",
        "\\\\server\\share",
        "it's",
        "\\'",
        "a\\\\b",
        "${HOME} $x # not a comment",
        "  spaced  ",
        "",
        "ünïcødé",
        "\"double\"",
    ],
)
def test_quote_value_round_trips_through_dotenv(tmp_path, value):
    assert round_trip(tmp_path, value) == value


def test_quote_value_fuzz(tmp_path):
    rng = random.Random(7)
    alphabet = "ab\\'\" $#=x"
    for _ in range(300):
        value = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 10)))
        assert round_trip(tmp_path, value) == value, repr(value)


def test_quote_value_shape():
    assert store.quote_value("abc") == "'abc'"
    assert store.quote_value("C:\\x\\") == "'C:\\x\\\\'"
    assert store.quote_value("it's") == "'it\\'s'"


@pytest.mark.parametrize(
    ("key", "value", "shown"),
    [
        ("QWEN_API_KEY", "abcdefghijklmnop", "***mnop"),
        ("QWEN_API_KEY", "short", "***"),
        ("QWEN_API_KEY", "exactly12chr", "***"),
        ("QWEN_TOKEN", "abcdefghijklmn", "***klmn"),
        ("MY_PASSWORD", "hunter2hunter2", "***"),  # no part of a password, however long
        ("SOME_SECRET", "x", "***"),
        ("QWEN_PORT", "8090", "8090"),
        ("QWEN_PROJECT", "averyveryverylongname", "averyveryverylongname"),
        ("QWEN_API_KEY", "", ""),
    ],
)
def test_mask(key, value, shown):
    assert store.mask(key, value) == shown


def test_set_creates_file_with_header_and_reads_back(config):
    assert store.set_value("QWEN_CHROME", "C:\\Program Files\\Chrome\\") is None
    text = config.read_text(encoding="utf-8")
    assert text.startswith("#")
    assert "QWEN_CHROME='C:\\Program Files\\Chrome\\\\'" in text
    assert s.load_settings().source_of("QWEN_CHROME") == "config"
    assert dotenv_values(config)["QWEN_CHROME"] == "C:\\Program Files\\Chrome\\"


def test_set_rewrites_in_place_and_keeps_other_lines(config):
    config.parent.mkdir(parents=True)
    config.write_text("# mine\nQWEN_PORT=1\nOTHER=keep # c\nexport QWEN_PORT=2\nQWEN_HOST=h\n", encoding="utf-8")
    store.set_value("qwen_port", "9000")
    assert config.read_text(encoding="utf-8") == "# mine\nQWEN_PORT='9000'\nOTHER=keep # c\nQWEN_HOST=h\n"


@pytest.mark.parametrize(("raw", "stored"), [("yes", "1"), ("OFF", "0"), ("true", "1")])
def test_bools_are_stored_as_1_0(config, raw, stored):
    store.set_value("QWEN_BROWSER", raw)
    assert store.stored_values()["QWEN_BROWSER"] == stored


def test_paths_keep_what_was_typed(config):
    store.set_value("QWEN_BROWSER_PROFILE", "~/profile")
    assert store.stored_values()["QWEN_BROWSER_PROFILE"] == "~/profile"


@pytest.mark.parametrize(
    ("key", "value", "match"),
    [
        ("QWEN_PORT", "eighty", "QWEN_PORT"),
        ("QWEN_BROWSER", "maybe", "QWEN_BROWSER"),
        ("QWEN_PROJECT_MAP", "nodir", "KEY=VALUE"),
        ("QWEN_PROJECT", "a\nb", "one line"),
        ("1BAD", "x", "invalid key"),
        ("BAD-KEY", "x", "invalid key"),
        ("QWEN_NOPE", "x", "--force"),
    ],
)
def test_set_validates(config, key, value, match):
    with pytest.raises(ConfigError, match=match):
        store.set_value(key, value)
    assert not config.exists()


def test_force_stores_unknown_key_verbatim(config):
    store.set_value("my_extra", "anything goes\\", force=True)
    assert store.stored_values() == {"MY_EXTRA": "anything goes\\"}
    with pytest.raises(ConfigError, match="one line"):
        store.set_value("MY_EXTRA", "a\rb", force=True)


def test_unset(config):
    assert store.unset_value("QWEN_PORT") is False
    store.set_value("QWEN_PORT", "1")
    store.set_value("QWEN_HOST", "h")
    assert store.unset_value("qwen_port") is True
    assert store.stored_values() == {"QWEN_HOST": "h"}
    assert store.unset_value("QWEN_PORT") is False


def test_override_note_for_env_and_dotenv(config, monkeypatch):
    monkeypatch.setenv("QWEN_PORT", "7")
    assert "environment" in store.set_value("QWEN_PORT", "1")
    (Path.cwd() / ".env").write_text("QWEN_HOST=x\n", encoding="utf-8")
    note = store.set_value("QWEN_HOST", "y")
    assert note and ".env" in note
    assert store.set_value("QWEN_PROJECT", "p") is None


def test_explicit_path(tmp_path, config):
    other = tmp_path / "elsewhere.env"
    store.set_value("QWEN_PORT", "5", path=other)
    assert dotenv_values(other)["QWEN_PORT"] == "5" and not config.exists()
    assert store.unset_value("QWEN_PORT", path=other)


def test_list_lines_masks_secrets(config):
    store.set_value("QWEN_API_KEY", "abcdefghijklmnopqrst")
    store.set_value("QWEN_PORT", "9000")
    assert store.list_lines() == ["QWEN_API_KEY=***qrst", "QWEN_PORT=9000"]


def test_list_all_shows_every_setting_with_source(config, monkeypatch):
    store.set_value("QWEN_PORT", "9000")
    store.set_value("QWEN_API_KEY", "abcdefghijklmnopqrst")
    monkeypatch.setenv("QWEN_HOST", "0.0.0.0")
    (Path.cwd() / ".env").write_text("QWEN_PROJECT=dot\n", encoding="utf-8")
    lines = store.list_lines(all_keys=True)
    assert len(lines) == len(s.SETTINGS)
    by_key = {line.split()[0]: line for line in lines}
    assert by_key["QWEN_PORT"].split()[1:] == ["9000", "[config]"]
    assert by_key["QWEN_HOST"].split()[1:] == ["0.0.0.0", "[env]"]
    assert by_key["QWEN_PROJECT"].split()[1:] == ["dot", "[.env]"]
    assert by_key["QWEN_API_KEY"].split()[1:] == ["***qrst", "[config]"]
    assert by_key["QWEN_REUSE_CHATS"].split()[1:] == ["1", "[default]"]
    assert by_key["QWEN_PUBLIC_URL"].split()[1:] == ["-", "[default]"]
