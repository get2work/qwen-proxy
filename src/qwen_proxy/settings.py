"""Settings registry, the :class:`Settings` object and the precedence loader (spec §7).

Precedence, highest first::

    flags  >  real environment  >  .env (cwd, then each parent)  >  config file  >  defaults

The config file is ``~/.qwen-proxy/config.env``, or ``$QWEN_PROXY_CONFIG`` when set.

Typical use::

    settings = load_settings({"QWEN_PORT": "9000"})   # flags as KEY -> raw string
    set_settings(settings)                             # the CLI does this once
    ...
    get_settings().reuse_chats                         # lanes read it at use time

Lanes read settings at USE time through :func:`get_settings` (never cache a value
in a module global), so a live update (``settings.project = "x"``) takes effect.
Writing the config file (``config set``), masking and ``config list`` belong to
``settings_store.py``; it builds on :data:`SETTINGS`, :func:`parse_value`,
:func:`format_value` and :func:`read_layers` here.

Nothing here mutates ``os.environ``.
"""

from __future__ import annotations

import logging
import math
import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, fields
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal

from dotenv import dotenv_values

from .contracts import DEFAULT_MODEL
from .errors import ConfigError

__all__ = [
    "Kind",
    "Source",
    "SettingSpec",
    "SETTINGS",
    "SPECS_BY_KEY",
    "Settings",
    "Layers",
    "CONFIG_ENV_VAR",
    "KEY_PATTERN",
    "config_dir",
    "config_file_path",
    "find_dotenv_file",
    "parse_value",
    "format_value",
    "read_layers",
    "load_settings",
    "get_settings",
    "set_settings",
    "reset_settings",
    "legacy_env_vars",
    "check_value",
    "check_settings",
    "display_url",
]

Kind = Literal["str", "secret", "int", "float", "bool", "list", "map", "path"]
Source = Literal["flag", "env", ".env", "config", "default"]
SOURCES: tuple[Source, ...] = ("flag", "env", ".env", "config", "default")

CONFIG_ENV_VAR = "QWEN_PROXY_CONFIG"
KEY_PATTERN = re.compile(r"[A-Z_][A-Z0-9_]*")

logger = logging.getLogger(__name__)

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


def config_dir() -> Path:
    """``~/.qwen-proxy`` (resolved now, so tests that move HOME see the move)."""
    return Path.home() / ".qwen-proxy"


@dataclass(frozen=True)
class SettingSpec:
    """One known setting: env/config key, value kind, default, and the Settings attribute."""

    key: str
    kind: Kind
    attr: str
    default: Any = None
    help: str = ""
    default_factory: Callable[[], Any] | None = None
    check: Callable[[str], object] | None = None
    """Raises ValueError for a value the feature cannot use (``config set`` refuses it)."""
    off: Any = None
    """What the server uses instead of a value ``check`` refuses at start: the feature turned off."""
    soft: bool = False
    """A value that does not parse, or that ``check`` refuses, is logged and replaced by the default when
    settings load, instead of stopping the program (``config set`` still refuses it)."""

    def default_value(self) -> Any:
        return self.default_factory() if self.default_factory else self.default

    @property
    def is_secret(self) -> bool:
        return self.kind == "secret"


def _check_fallback_models(value: str) -> None:
    from .fallback import parse_chain

    parse_chain(value)


def _check_fallback_on(value: str) -> None:
    from .fallback import parse_reasons

    parse_reasons(value)


def _check_refusal_patterns(value: str) -> None:
    from .refusals import parse_patterns

    parse_patterns(value)


def _check_title_skip(value: str) -> None:
    from .context_blocks import parse_skip

    parse_skip(value)


def _check_prompt_style(value: str) -> None:
    from .context_blocks import parse_style

    parse_style(value)


def _check_refusal_detect(value: str) -> None:
    from .refusals import parse_detect

    parse_detect(value)


def _check_context_length(value: str) -> None:
    from .model_info import parse_overrides

    parse_overrides(value)


def _check_not_negative(value: int) -> None:
    if value < 0:
        raise ValueError("must be 0 (unlimited) or more")


def _check_interval(value: float) -> None:
    if not 0 <= value <= 3600:
        raise ValueError("must be from 0 (off) to 3600 seconds")


def _check_activity(value: int) -> None:
    if not 0 <= value <= 60:
        raise ValueError("must be from 0 (off) to 60 a minute")


def _check_jitter(value: float) -> None:
    if not 0 <= value <= 60:
        raise ValueError("must be from 0 (off) to 60 seconds")


def _check_block_backoff(value: int) -> None:
    if not 0 <= value <= 86400:
        raise ValueError("must be from 0 (off) to 86400 seconds")


def _check_solve_attempts(value: int) -> None:
    if not 1 <= value <= 2:
        raise ValueError("must be 1 or 2")


def _check_retries(value: int) -> None:
    if value < 0:
        raise ValueError("must be 0 (off) or more; at most 3 are used")


def _check_auto_login(value: str) -> None:
    from .relogin import check_method

    check_method(value)


def _check_update_repo(value: str) -> None:
    from .updates import parse_repo

    parse_repo(value)


def _check_code_mode(value: str) -> None:
    from .code.router import parse_mode

    parse_mode(value)


def _check_code_reserve(value: int) -> None:
    from .code.router import check_reserve

    check_reserve(value)


def _check_code_models(value: str) -> None:
    from .code.router import parse_models

    parse_models(value)


def _check_project_names(value: str | tuple[str, ...] | Mapping[str, str] | None) -> None:
    from .projects import check_project_name

    if value is None:
        return
    names = value.values() if isinstance(value, Mapping) else [value] if isinstance(value, str) else value
    for name in names:
        if name:
            check_project_name(name)


SETTINGS: tuple[SettingSpec, ...] = (
    SettingSpec("QWEN_API_KEY", "secret", "api_key", help="Qwen API key: base64(access|refresh), access|refresh or a JWT"),
    SettingSpec("QWEN_TOKEN", "secret", "token", help="alias of QWEN_API_KEY (QWEN_API_KEY wins)"),
    SettingSpec("QWEN_PROXY_AUTO_LOGIN", "str", "auto_login", "off",
                "log the Chrome tab back in after a logout: off, google (Chrome's Google session, nothing typed) or "
                "password (Qwen's own form)", check=_check_auto_login, off="off", soft=True),
    SettingSpec("QWEN_PROXY_LOGIN_EMAIL", "secret", "login_email", help="Qwen account email for QWEN_PROXY_AUTO_LOGIN=password"),
    SettingSpec("QWEN_PROXY_LOGIN_PASSWORD", "secret", "login_password",
                help="its password (never logged; once refused, never sent again)"),
    SettingSpec("QWEN_HOST", "str", "host", "127.0.0.1", "address the server binds"),
    SettingSpec("QWEN_PORT", "int", "port", 8090, "port; when it is the default and busy, the next free one up to +100"),
    SettingSpec("QWEN_DEBUG", "bool", "debug", False, "debug logging"),
    SettingSpec("QWEN_PUBLIC_URL", "str", "public_url", help="base URL shown in the banner, if behind a proxy (its host is allowed)"),
    SettingSpec("QWEN_PROXY_ALLOWED_HOSTS", "list", "allowed_hosts", (),
                help="extra Host header values the server answers ('name' or 'name:port'; '*' = any)"),
    SettingSpec("QWEN_PROXY_ALLOWED_ORIGINS", "list", "allowed_origins", (),
                help="web page origins allowed to call the server besides loopback ('*' = any)"),
    SettingSpec("QWEN_PROXY_UI", "bool", "ui", True, "web dashboard at /ui (0 = off)"),
    SettingSpec("QWEN_BROWSER", "bool", "browser", True, "1 = browser transport, 0 = plain HTTP (needs QWEN_API_KEY)"),
    SettingSpec("QWEN_BROWSER_HEADLESS", "bool", "browser_headless", False, "headless browser (captchas cannot be solved)"),
    SettingSpec("QWEN_PROXY_DUMP_SSE", "path", "dump_sse", help="folder to dump raw SSE streams to (secrets redacted)"),
    SettingSpec("QWEN_PROJECT", "str", "project", help="default Qwen project name, created if missing",
                check=_check_project_names),
    SettingSpec("QWEN_PROJECT_ID", "str", "project_id", help="pinned existing project id; beats QWEN_PROJECT"),
    SettingSpec("QWEN_PROJECT_HEADER", "bool", "project_header", False, "allow X-Qwen-Project and model@project"),
    SettingSpec("QWEN_PROJECT_FROM_PROMPT", "bool", "project_from_prompt", False, "read 'project directory:' from the system prompt"),
    SettingSpec("QWEN_PROJECT_MAP", "map", "project_map", help="'DIR=NAME;DIR=NAME' directory to project name",
                default_factory=dict, check=_check_project_names, off=MappingProxyType({})),
    SettingSpec("QWEN_PROJECTS_ALLOWED", "list", "projects_allowed", (), help="project names that header/suffix/prompt may create",
                check=_check_project_names, off=()),
    SettingSpec("QWEN_PROXY_LIST_PROJECT_MODELS", "bool", "list_project_models", True,
                "with QWEN_PROJECT_HEADER, /v1/models also lists model@project for the known project names"),
    SettingSpec("QWEN_REUSE_CHATS", "bool", "reuse_chats", True, "continue Qwen chats instead of resending history"),
    SettingSpec("QWEN_REUSE_MAX_CHARS", "int", "reuse_max_chars", 1_500_000,
                "largest chat that is reused (each model is also capped by its context window)"),
    SettingSpec("QWEN_PROXY_CHAT_TITLE", "str", "chat_title", "{project}{first}",
                "title of new chats: {project} {first} {model} {date} {time}; 0 = keep Qwen's own title"),
    SettingSpec("QWEN_PROXY_TITLE_SKIP", "str", "title_skip", "",
                "extra regexes, separated by ';;', for lines or [headers] a harness wrote: skipped in titles",
                check=_check_title_skip, off=""),
    SettingSpec("QWEN_PROXY_PROMPT_STYLE", "str", "prompt_style", "labeled",
                "how the history is written to Qwen: labeled ([System]/[User] blocks) or user (like a person typing)",
                check=_check_prompt_style, off="labeled"),
    SettingSpec("QWEN_PROXY_VIDEO_TIMEOUT", "int", "video_timeout", 600, "how long to wait for a video to render (s)"),
    SettingSpec("QWEN_PROXY_BACKOFF", "int", "backoff", 5,
                "after a captcha or two lost requests: seconds between browser requests for 5 min (0 = off)"),
    SettingSpec("QWEN_PROXY_BLOCK_BACKOFF", "int", "block_backoff", 300,
                "after Qwen hard-blocks its captcha: seconds every request is answered 503 at once, without "
                "sending it (a reload of the Qwen tab ends it sooner; 0 = off, wait for you as for other captchas)",
                check=_check_block_backoff, off=300, soft=True),
    SettingSpec("QWEN_PROXY_ACTIVITY", "int", "activity", 4,
                "mouse movements a minute over the Qwen tab (and a focus event a minute) that keep its anti-bot "
                "behaviour log fed; never a click or a key (0 = off)", check=_check_activity, off=4, soft=True),
    SettingSpec("QWEN_PROXY_REFUSAL_RETRIES", "int", "refusal_retries", 1,
                "same-model retries after a refusal no backup model takes (0 = off, at most 3)",
                check=_check_retries, off=1, soft=True),
    SettingSpec("QWEN_PROXY_REFUSAL_DETECT", "str", "refusal_detect", "all", "refusal detection: all, tools or off",
                check=_check_refusal_detect, off="off"),
    SettingSpec("QWEN_PROXY_REFUSAL_PATTERNS", "str", "refusal_patterns", "", "extra refusal regexes, separated by ';;'",
                check=_check_refusal_patterns, off=""),
    SettingSpec("QWEN_PROXY_REFUSAL_UNDO", "bool", "refusal_undo", True,
                "re-send a refused or failed turn as an edit in the same Qwen chat; 0 = always a new chat", soft=True),
    SettingSpec("QWEN_PROXY_FALLBACK_MODELS", "str", "fallback_models", "",
                "backup models: 'a,b' for every model, or 'model=a,b;other=c;*=d'", check=_check_fallback_models, off=""),
    SettingSpec("QWEN_PROXY_FALLBACK_ON", "str", "fallback_on", "unavailable,rate_limit,upstream,refusal",
                "when to move to a backup model; 'off' disables", check=_check_fallback_on, off="off"),
    SettingSpec("QWEN_PROXY_REASONING", "bool", "reasoning", True,
                "pass Qwen's thinking on as reasoning_content; off = the answer only"),
    SettingSpec("QWEN_PROXY_CONTEXT_LENGTH", "str", "context_length", "",
                "context window overrides, e.g. 'qwen4-max=962000;*=200000'", check=_check_context_length, off=""),
    SettingSpec("QWEN_PROXY_MAX_CONCURRENT", "int", "max_concurrent", 4,
                "chat turns sent to Qwen at once; more wait in order (0 = unlimited)", check=_check_not_negative, off=4,
                soft=True),
    SettingSpec("QWEN_PROXY_MIN_INTERVAL", "float", "min_interval", 1.0,
                "least seconds between the starts of two sends to Qwen; later ones wait in order (0 = off)",
                check=_check_interval, off=1.0, soft=True),
    SettingSpec("QWEN_PROXY_NEWCHAT_JITTER", "float", "newchat_jitter", 1.0,
                "a send that creates a new chat waits a random 0.2-1.5 x this many seconds more after the last "
                "send (0 = off)", check=_check_jitter, off=1.0, soft=True),
    SettingSpec("QWEN_PROXY_MAX_PER_MINUTE", "int", "max_per_minute", 0,
                "most sends to Qwen started in any 60 s; more wait (0 = no cap)", check=_check_not_negative, off=0,
                soft=True),
    SettingSpec("QWEN_PROXY_ALLOW_API_RESET", "bool", "allow_api_reset", False,
                "allow POST /v1/usage/reset to use a reset card (restores the weekly Agent limit only)"),
    SettingSpec("QWEN_PROXY_UPDATE_CHECK", "bool", "update_check", True,
                "look for a newer qwen-proxy commit on GitHub at start and every 12 h (off = no request at all)"),
    SettingSpec("QWEN_PROXY_UPDATE_REPO", "str", "update_repo", "https://github.com/get2work/qwen-proxy",
                "GitHub repository the update check compares with (its main branch)", check=_check_update_repo,
                off="https://github.com/get2work/qwen-proxy"),
    SettingSpec("QWEN_CODE_MODE", "str", "code_mode", "off",
                "Qwen Code route (api.qwen.ai, draws on the weekly Agent limit): off, explicit (code/<model> "
                "ids only), prefer (first, down to QWEN_CODE_RESERVE) or fallback (only while the web route "
                "has a captcha or a block)", check=_check_code_mode, off="off", soft=True),
    SettingSpec("QWEN_CODE_RESERVE", "int", "code_reserve", 20,
                "% of the weekly Agent limit kept for you: at or below it turns stay on the web route",
                check=_check_code_reserve, off=20, soft=True),
    SettingSpec("QWEN_CODE_MODELS", "str", "code_models", "qwen4-max,qwen3.8-max,qwen3.8-flash",
                "models the Qwen Code route takes: 'id' or 'web-id=code-id', comma-separated",
                check=_check_code_models, off="qwen4-max,qwen3.8-max,qwen3.8-flash", soft=True),
    SettingSpec("QWEN_CODE_USER_AGENT", "str", "code_user_agent", "",
                "User-Agent for auth.qwen.ai and api.qwen.ai (empty = qwen-proxy/<version> "
                "(QwenCode-compatible; <platform>; <arch>))"),
    SettingSpec("QWEN_PROXY_CAPTCHA_SOUND", "bool", "captcha_sound", True, "beep while a captcha waits"),
    SettingSpec("QWEN_PROXY_CAPTCHA_FOCUS", "bool", "captcha_focus", True, "bring the browser to the front for a captcha"),
    SettingSpec("QWEN_PROXY_CAPTCHA_SOLVE", "bool", "captcha_solve", False,
                "drag the baxia slider captcha once by itself before calling you (off = always wait for you)"),
    SettingSpec("QWEN_PROXY_CAPTCHA_SOLVE_ATTEMPTS", "int", "captcha_solve_attempts", 1,
                "drags per slider captcha (1 or 2)", check=_check_solve_attempts, off=1, soft=True),
    SettingSpec("QWEN_PROXY_MCP_CONFIG", "path", "mcp_config", help="MCP servers file",
                default_factory=lambda: config_dir() / "mcp.json"),
    SettingSpec("QWEN_PROXY_URL", "str", "proxy_url", "http://127.0.0.1:8090", "server URL used by qwen-proxy-mcp"),
    SettingSpec("QWEN_PROXY_MCP_MODEL", "str", "mcp_model", DEFAULT_MODEL, "default model for qwen-proxy-mcp"),
    SettingSpec("QWEN_PROXY_MCP_TIMEOUT", "int", "mcp_timeout", 300, "qwen-proxy-mcp request timeout (s)"),
    SettingSpec("QWEN_PROXY_MCP_LOG_LEVEL", "str", "mcp_log_level", "INFO", "qwen-proxy-mcp log level"),
    SettingSpec("QWEN_PROXY_BROWSER_PATH", "str", "browser_path",
                help="browser to launch: chrome, edge, brave, chromium or a Chromium-based executable (unset = auto)"),
    SettingSpec("QWEN_CHROME", "path", "chrome", help="older name of QWEN_PROXY_BROWSER_PATH (that one wins)"),
    SettingSpec("QWEN_BROWSER_PROFILE", "path", "browser_profile", help="browser profile folder (user-data-dir)",
                default_factory=lambda: Path.home() / ".qwen" / "browser-profile"),
)
SPECS_BY_KEY: dict[str, SettingSpec] = {s.key: s for s in SETTINGS}
_SPECS_BY_ATTR: dict[str, SettingSpec] = {s.attr: s for s in SETTINGS}

# QWEN_PORTAL_* names are NOT read (spec §16); the CLI warns once if any is set.
_LEGACY_SUFFIXES = (
    "CONFIG", "DUMP_SSE", "CAPTCHA_SOUND", "CAPTCHA_FOCUS", "MCP_CONFIG",
    "URL", "MCP_MODEL", "MCP_TIMEOUT", "MCP_LOG_LEVEL",
)


@dataclass
class Settings:
    """Typed settings. Attribute names are listed in :data:`SETTINGS` (``spec.attr``).

    Mutable on purpose: live updates assign attributes. ``sources`` records where
    each KEY's value came from (``"flag"``, ``"env"``, ``".env"``, ``"config"``,
    ``"default"``); a default-constructed object reports ``"default"`` for all.
    """

    api_key: str | None = None
    token: str | None = None
    auto_login: str = "off"
    login_email: str | None = field(default=None, repr=False)
    login_password: str | None = field(default=None, repr=False)
    host: str = "127.0.0.1"
    port: int = 8090
    debug: bool = False
    public_url: str | None = None
    allowed_hosts: tuple[str, ...] = ()
    allowed_origins: tuple[str, ...] = ()
    ui: bool = True
    browser: bool = True
    browser_headless: bool = False
    dump_sse: Path | None = None
    project: str | None = None
    project_id: str | None = None
    project_header: bool = False
    project_from_prompt: bool = False
    project_map: dict[str, str] = field(default_factory=dict)
    projects_allowed: tuple[str, ...] = ()
    list_project_models: bool = True
    reuse_chats: bool = True
    reuse_max_chars: int = 1_500_000
    chat_title: str = "{project}{first}"
    title_skip: str = ""
    prompt_style: str = "labeled"
    video_timeout: int = 600
    backoff: int = 5
    block_backoff: int = 300
    activity: int = 4
    refusal_retries: int = 1
    refusal_detect: str = "all"
    refusal_patterns: str = ""
    refusal_undo: bool = True
    fallback_models: str = ""
    fallback_on: str = "unavailable,rate_limit,upstream,refusal"
    reasoning: bool = True
    context_length: str = ""
    max_concurrent: int = 4
    min_interval: float = 1.0
    newchat_jitter: float = 1.0
    max_per_minute: int = 0
    allow_api_reset: bool = False
    update_check: bool = True
    update_repo: str = "https://github.com/get2work/qwen-proxy"
    code_mode: str = "off"
    code_reserve: int = 20
    code_models: str = "qwen4-max,qwen3.8-max,qwen3.8-flash"
    code_user_agent: str = ""
    captcha_sound: bool = True
    captcha_focus: bool = True
    captcha_solve: bool = False
    captcha_solve_attempts: int = 1
    mcp_config: Path = field(default_factory=lambda: config_dir() / "mcp.json")
    proxy_url: str = "http://127.0.0.1:8090"
    mcp_model: str = DEFAULT_MODEL
    mcp_timeout: int = 300
    mcp_log_level: str = "INFO"
    browser_path: str | None = None
    chrome: Path | None = None
    browser_profile: Path = field(default_factory=lambda: Path.home() / ".qwen" / "browser-profile")
    sources: dict[str, Source] = field(default_factory=dict, repr=False, compare=False)
    config_path: Path | None = field(default=None, repr=False, compare=False)

    @property
    def effective_api_key(self) -> str | None:
        """QWEN_API_KEY, else its alias QWEN_TOKEN."""
        return self.api_key or self.token

    @property
    def browser_choice(self) -> str | None:
        """QWEN_PROXY_BROWSER_PATH, else the older QWEN_CHROME; None = auto-detect."""
        if self.browser_path:
            return self.browser_path
        return str(self.chrome) if self.chrome else None

    def source_of(self, key: str) -> Source:
        """Where KEY's value came from."""
        if key not in SPECS_BY_KEY:
            raise KeyError(key)
        return self.sources.get(key, "default")

    def get(self, key: str) -> Any:
        """Value by setting KEY (``"QWEN_PORT"``)."""
        return getattr(self, SPECS_BY_KEY[key].attr)

    def set(self, key: str, raw: str, source: Source = "flag") -> None:
        """Parse and assign a raw string for KEY (live apply). Raises ConfigError."""
        spec = SPECS_BY_KEY.get(key)
        if spec is None:
            raise ConfigError(f"unknown setting {key}")
        setattr(self, spec.attr, parse_value(spec, raw))
        self.sources[key] = source


def _settings_attrs_match_registry() -> None:
    names = {f.name for f in fields(Settings)} - {"sources", "config_path"}
    if names != set(_SPECS_BY_ATTR):
        raise RuntimeError(f"Settings fields and SETTINGS differ: {sorted(names ^ set(_SPECS_BY_ATTR))}")


_settings_attrs_match_registry()


def parse_value(spec: SettingSpec, raw: str) -> Any:
    """Convert a raw string to the setting's type. Raises ConfigError with the key in the message."""
    value = raw.strip()
    if "\n" in value or "\r" in value:
        raise ConfigError(f"{spec.key}: value must be one line")
    if spec.kind == "bool":
        low = value.lower()
        if low in _TRUE:
            return True
        if low in _FALSE:
            return False
        raise ConfigError(f"{spec.key}: expected 1/0/true/false/yes/no/on/off, got {raw!r}")
    if spec.kind == "int":
        try:
            return int(value)
        except ValueError:
            raise ConfigError(f"{spec.key}: expected an integer, got {raw!r}") from None
    if spec.kind == "float":
        try:
            number = float(value)
        except ValueError:
            number = math.nan
        if not math.isfinite(number):
            raise ConfigError(f"{spec.key}: expected a number, got {raw!r}")
        return number
    if spec.kind == "list":
        return tuple(part.strip() for part in value.split(",") if part.strip())
    if spec.kind == "map":
        result: dict[str, str] = {}
        for item in value.split(";"):
            if not item.strip():
                continue
            if "=" not in item:
                raise ConfigError(f"{spec.key}: item {item.strip()!r} needs KEY=VALUE")
            k, v = item.split("=", 1)
            result[k.strip()] = v.strip()
        return result
    if spec.kind == "path":
        return Path(os.path.expanduser(value))
    return value


def format_value(spec: SettingSpec, value: Any) -> str:
    """Inverse of :func:`parse_value`: the string stored in config.env (bool as 1/0)."""
    if value is None:
        return ""
    if spec.kind == "bool":
        return "1" if value else "0"
    if spec.kind == "list":
        return ",".join(value)
    if spec.kind == "map":
        return ";".join(f"{k}={v}" for k, v in value.items())
    return str(value)


def config_file_path(environ: Mapping[str, str] | None = None) -> Path:
    """``$QWEN_PROXY_CONFIG`` if set, else ``~/.qwen-proxy/config.env``."""
    env = os.environ if environ is None else environ
    override = env.get(CONFIG_ENV_VAR)
    return Path(os.path.expanduser(override)) if override else config_dir() / "config.env"


def find_dotenv_file(cwd: Path | None = None) -> Path | None:
    """The nearest ``.env`` in ``cwd`` or one of its parents."""
    start = Path.cwd() if cwd is None else Path(cwd)
    for folder in (start, *start.parents):
        candidate = folder / ".env"
        if candidate.is_file():
            return candidate
    return None


def _read_env_file(path: Path | None, *, interpolate: bool) -> dict[str, str]:
    if path is None or not path.is_file():
        return {}
    return {k: v for k, v in dotenv_values(path, interpolate=interpolate).items() if v is not None}


@dataclass(frozen=True)
class Layers:
    """Raw strings for known keys per source, before typing. For ``config list --all``."""

    flag: dict[str, str]
    env: dict[str, str]
    dotenv: dict[str, str]
    config: dict[str, str]
    dotenv_path: Path | None
    config_path: Path

    def winner(self, key: str) -> tuple[str | None, Source]:
        """The raw value that wins for KEY and its source (``(None, "default")`` if unset)."""
        for source, layer in (("flag", self.flag), ("env", self.env), (".env", self.dotenv), ("config", self.config)):
            if key in layer:
                return layer[key], source  # type: ignore[return-value]
        return None, "default"


def read_layers(
    flags: Mapping[str, str | None] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    cwd: Path | None = None,
    config_path: Path | None = None,
) -> Layers:
    """Collect raw values for known keys from every source.

    Empty strings count as unset (Windows cannot hold an empty env var anyway).
    Unknown keys in a flag mapping raise ConfigError; unknown keys in files are ignored.
    The config file is read without ``${VAR}`` interpolation; ``.env`` with it.
    """
    env = os.environ if environ is None else environ
    flag_values: dict[str, str] = {}
    for key, value in (flags or {}).items():
        if key not in SPECS_BY_KEY:
            raise ConfigError(f"unknown setting {key}")
        if value is not None and value != "":
            flag_values[key] = str(value)

    def known(src: Mapping[str, str]) -> dict[str, str]:
        return {k: v for k, v in src.items() if k in SPECS_BY_KEY and v != ""}

    dotenv_path = find_dotenv_file(cwd)
    path = config_path if config_path is not None else config_file_path(env)
    return Layers(
        flag=flag_values,
        env=known(env),
        dotenv=known(_read_env_file(dotenv_path, interpolate=True)),
        config=known(_read_env_file(path, interpolate=False)),
        dotenv_path=dotenv_path,
        config_path=path,
    )


def load_settings(
    flags: Mapping[str, str | None] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    cwd: Path | None = None,
    config_path: Path | None = None,
) -> Settings:
    """Build Settings from all sources (see module docstring for precedence).

    ``flags`` maps setting KEYs to raw strings (None = flag not given); the CLI
    converts its options to keys. ``environ``/``cwd``/``config_path`` default to the
    real process values and exist for tests. Raises ConfigError naming the key and
    source of a bad value; a bad value of a ``soft`` setting is logged (WARNING) and the default used.
    """
    layers = read_layers(flags, environ=environ, cwd=cwd, config_path=config_path)
    values: dict[str, Any] = {}
    sources: dict[str, Source] = {}
    for spec in SETTINGS:
        raw, source = layers.winner(spec.key)
        if raw is None:
            values[spec.attr] = spec.default_value()
        else:
            try:
                values[spec.attr] = parse_value(spec, raw)
                if spec.soft:
                    check_value(spec, values[spec.attr])
            except ConfigError as exc:
                if not spec.soft:
                    raise ConfigError(f"{exc} (from {source})") from None
                logger.warning("%s (from %s); using the default %s", exc, source,
                               format_value(spec, spec.default_value()))
                values[spec.attr] = spec.default_value()
                source = "default"
        sources[spec.key] = source
    return Settings(**values, sources=sources, config_path=layers.config_path)


_current: Settings | None = None


def get_settings() -> Settings:
    """The process-wide Settings; loaded from the real sources on first use."""
    global _current
    if _current is None:
        _current = load_settings()
    return _current


def set_settings(settings: Settings | None) -> None:
    """Install the process-wide Settings (the CLI, after parsing flags; tests)."""
    global _current
    _current = settings


def reset_settings() -> None:
    """Forget the process-wide Settings so the next :func:`get_settings` reloads."""
    set_settings(None)


def check_value(spec: SettingSpec, value: Any) -> None:
    """Raise ConfigError when ``spec.check`` refuses a parsed value."""
    if spec.check is None:
        return
    try:
        spec.check(value)
    except ValueError as exc:
        raise ConfigError(f"{spec.key}: {exc}") from None


def check_settings(settings: Settings) -> list[str]:
    """Turn off each feature whose setting its ``check`` refuses; returns one message per value replaced.

    The server calls this at start: a bad backup-model or refusal setting must not stop it.
    """
    problems = []
    for spec in SETTINGS:
        try:
            check_value(spec, getattr(settings, spec.attr))
        except ConfigError as exc:
            setattr(settings, spec.attr, spec.off)
            problems.append(f"{exc} ({settings.source_of(spec.key)}); using {format_value(spec, spec.off) or 'nothing'} "
                            "until it is fixed")
    return problems


def display_url(settings: Settings) -> str:
    """The server's base URL for people: QWEN_PUBLIC_URL, else ``http://host:port`` (a wildcard host as 127.0.0.1)."""
    if settings.public_url:
        return settings.public_url.rstrip("/")
    host = settings.host
    if host in ("", "0.0.0.0", "::"):
        host = "127.0.0.1"
    elif ":" in host:
        host = f"[{host}]"
    return f"http://{host}:{settings.port}"


def legacy_env_vars(environ: Mapping[str, str] | None = None) -> list[tuple[str, str]]:
    """``(old, new)`` for each ``QWEN_PORTAL_*`` variable set; they are not read."""
    env = os.environ if environ is None else environ
    return [
        (f"QWEN_PORTAL_{suffix}", f"QWEN_PROXY_{suffix}")
        for suffix in _LEGACY_SUFFIXES
        if f"QWEN_PORTAL_{suffix}" in env
    ]
