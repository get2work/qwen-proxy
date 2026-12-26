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
from .ntfy_config import validate_topic

__all__ = [
    "Kind",
    "Source",
    "Input",
    "Choice",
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
    "layer_has_value",
    "read_layers",
    "load_settings",
    "get_settings",
    "set_settings",
    "reset_settings",
    "check_value",
    "check_settings",
    "display_url",
]

Kind = Literal["str", "secret", "int", "float", "bool", "list", "map", "path"]
Input = Literal["toggle", "select", "number", "text", "secret", "list"]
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
class Choice:
    """One allowed value of a setting with a fixed set of them, as a settings page offers it."""

    value: str
    label: str
    hint: str


@dataclass(frozen=True)
class SettingSpec:
    """One known setting: env/config key, value kind, default, and the Settings attribute.

    ``choices``, ``minimum`` and ``maximum`` are checked by :func:`check_value` (``config set``, the dashboard,
    server start); the rest only describe the setting to a settings page.
    """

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
    """Bad values warn and fall back to the default (``off`` for ntfy and QWEN_PROXY_ROTATE) when settings load, instead of
    stopping the program. ``config set`` still refuses them."""
    choices: tuple[Choice, ...] = ()
    """The only values allowed (compared case-insensitively, in their stored form: a bool as 1/0)."""
    minimum: float | None = None
    maximum: float | None = None
    step: float | None = None
    unit: str | None = None
    placeholder: str | None = None
    input: Input | None = None
    """Only where :attr:`input_type` would guess wrong (a str holding a list)."""
    separator: str | None = None
    """Only where a list's parser splits on something other than :attr:`list_separator`'s guess."""

    def default_value(self) -> Any:
        return self.default_factory() if self.default_factory else self.default

    @property
    def label(self) -> str | None:
        """The setting's name on a settings page; None: one made from its key."""
        return _LABELS.get(self.key)

    @property
    def is_secret(self) -> bool:
        return self.kind == "secret"

    @property
    def input_type(self) -> Input:
        if self.input:
            return self.input
        if self.choices:
            return "select"
        return {"secret": "secret", "bool": "toggle", "int": "number", "float": "number",
                "list": "list"}.get(self.kind, "text")  # type: ignore[return-value]

    @property
    def list_separator(self) -> str | None:
        """What a ``list`` input's items are separated by, as the setting is parsed; None for other inputs."""
        if self.input_type != "list":
            return None
        return self.separator or (";" if self.kind == "map" else ",")

    @property
    def step_size(self) -> float | None:
        if self.step is not None or self.input_type != "number":
            return self.step
        return 1 if self.kind == "int" else None


def _check_wireguard(value: str) -> None:
    from .wireguard import interface

    interface(value)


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


def _check_rotate_on(value: str) -> None:
    from .rotation import parse_events

    parse_events(value)


def _check_auto_login(value: str) -> None:
    from .relogin import check_method

    check_method(value)


def _check_update_repo(value: str) -> None:
    from .updates import parse_repo

    parse_repo(value)


def _check_code_mode(value: str) -> None:
    from .code.router import parse_mode

    parse_mode(value)


def _check_code_models(value: str) -> None:
    from .code.router import parse_models

    parse_models(value)


def _check_mlx_url(value: str) -> None:
    from .mlx_endpoint import completion_url

    if value != "":
        completion_url(value)


def _check_mlx_model_id(value: str) -> None:
    if value == "":
        return
    from .mcp.config import mask_arg

    if (not isinstance(value, str) or len(value) > 256
            or not re.fullmatch(r"(?:[A-Za-z0-9][A-Za-z0-9._-]*/)?[A-Za-z0-9][A-Za-z0-9._-]*", value)
            or any(mask_arg(part) != part for part in value.split("/"))):
        raise ValueError("expected a simple model ID or alias without credentials")


def _check_project_names(value: str | tuple[str, ...] | Mapping[str, str] | None) -> None:
    from .projects import check_project_name

    if value is None:
        return
    names = value.values() if isinstance(value, Mapping) else [value] if isinstance(value, str) else value
    for name in names:
        if name:
            check_project_name(name)


# Names for settings whose key says too little (SettingSpec.label).
_LABELS = {
    "QWEN_PROXY_WIREGUARD": "WireGuard address",
    "QWEN_PROXY_NTFY_URL": "Address of the alerts",
    "QWEN_PROXY_NTFY_TARGET": "Where a tap on an alert leads",
    "QWEN_PROXY_ROTATE": "Move at a limit",
    "QWEN_PROXY_ROTATE_ON": "Which limits",
    "QWEN_PROXY_ROTATE_CAPTCHA": "At a captcha",
    "QWEN_PROXY_ROTATE_ORDER": "Order of the accounts",
    "QWEN_PROXY_ROTATE_RETURN": "Go back to the first account",
    "QWEN_PROXY_ROTATE_RESERVE": "Count Qwen Code's reserve as a limit",
    "QWEN_PROXY_HANDOFF": "Conversations too long to move",
}

SETTINGS: tuple[SettingSpec, ...] = (
    SettingSpec("QWEN_API_KEY", "secret", "api_key",
                help="A Qwen login to use instead of the browser tab's own: base64(access|refresh), access|refresh or "
                     "a JWT. Needed when the browser is off; leave it empty to use the tab's login."),
    SettingSpec("QWEN_TOKEN", "secret", "token", help="Older name of QWEN_API_KEY; QWEN_API_KEY wins when both are set."),
    SettingSpec("QWEN_PROXY_AUTO_LOGIN", "str", "auto_login", "off",
                "What to do when the Qwen tab finds itself logged out: wait for you, or log it back in by itself.",
                check=_check_auto_login, off="off", soft=True, choices=(
                    Choice("off", "Off", "Wait for you to log the Qwen tab back in."),
                    Choice("google", "Google", "Use the browser's own Google session to log back in; nothing is typed."),
                    Choice("password", "Password", "Fill in Qwen's own login form with the email and password below."),
                )),
    SettingSpec("QWEN_PROXY_LOGIN_EMAIL", "secret", "login_email",
                help="Your Qwen account's email, used only when automatic login is set to Password."),
    SettingSpec("QWEN_PROXY_LOGIN_PASSWORD", "secret", "login_password",
                help="The password for that email. It is never logged, and once Qwen refuses it, it is not sent again."),
    SettingSpec("QWEN_HOST", "str", "host", "127.0.0.1",
                "The network address the server listens on. 127.0.0.1 keeps it on this computer.",
                placeholder="127.0.0.1"),
    SettingSpec("QWEN_PORT", "int", "port", 8090,
                "The port the server listens on. When the default port is busy, the next free one (up to +100) is used; "
                "0 lets the system pick a free port.", off=8090, minimum=0, maximum=65535),
    SettingSpec("QWEN_PROXY_WIREGUARD", "str", "wireguard", "",
                "Also listen on this computer's WireGuard IPv4 address. The prefix selects the peers trusted with the "
                "API, MCP and dashboard. Leave empty to keep sharing off.", check=_check_wireguard, off="",
                placeholder="10.77.0.5/24"),
    SettingSpec("QWEN_DEBUG", "bool", "debug", False, "Write much more detail to the log, for tracking down a problem."),
    SettingSpec("QWEN_PUBLIC_URL", "str", "public_url",
                help="The address people use to reach this server when it sits behind another proxy; it is shown in "
                     "the banner and its host is allowed.", placeholder="https://qwen.example.com"),
    SettingSpec("QWEN_PROXY_ALLOWED_HOSTS", "list", "allowed_hosts", (),
                help="Extra host names this server answers to, besides the local ones ('name' or 'name:port'; "
                     "'*' = any).", placeholder="myhost, myhost:8090"),
    SettingSpec("QWEN_PROXY_ALLOWED_ORIGINS", "list", "allowed_origins", (),
                help="Web page origins that may call the server from a browser, besides local pages ('*' = any).",
                placeholder="http://localhost:3000"),
    SettingSpec("QWEN_PROXY_UI", "bool", "ui", True, "Serve this dashboard at /ui. Off turns the whole page off."),
    SettingSpec("QWEN_BROWSER", "bool", "browser", True,
                "Send requests through a Chrome tab logged in to chat.qwen.ai (the normal way). Off sends them over "
                "plain HTTP without a browser, which needs QWEN_API_KEY or a key per request."),
    SettingSpec("QWEN_BROWSER_HEADLESS", "bool", "browser_headless", False,
                "Run the browser without a window. Captchas then cannot be solved by you."),
    SettingSpec("QWEN_PROXY_DUMP_SSE", "path", "dump_sse",
                help="A folder to save Qwen's raw answer streams in, for debugging (secrets are removed).",
                placeholder="~/qwen-sse"),
    SettingSpec("QWEN_PROJECT", "str", "project",
                help="The Qwen project new chats go into by default; it is created if it does not exist.",
                check=_check_project_names, placeholder="my-project"),
    SettingSpec("QWEN_PROJECT_ID", "str", "project_id",
                help="The id of an existing Qwen project to use as the default; it wins over the name above."),
    SettingSpec("QWEN_PROJECT_HEADER", "bool", "project_header", False,
                "Let clients pick a project per request, with an X-Qwen-Project header or a model id like "
                "qwen4-max@project."),
    SettingSpec("QWEN_PROJECT_FROM_PROMPT", "bool", "project_from_prompt", False,
                "Pick the project from the 'project directory:' line some coding tools put in the system prompt."),
    SettingSpec("QWEN_PROJECT_MAP", "map", "project_map",
                help="Which project each folder uses, as 'DIR=NAME' pairs separated by ';'.",
                default_factory=dict, check=_check_project_names, off=MappingProxyType({}),
                placeholder="D:/code/app=app;D:/code/site=site", input="list"),
    SettingSpec("QWEN_PROJECTS_ALLOWED", "list", "projects_allowed", (),
                help="Project names a header, a model@project id or the prompt may create at Qwen.",
                check=_check_project_names, off=(), placeholder="app, site"),
    SettingSpec("QWEN_PROXY_LIST_PROJECT_MODELS", "bool", "list_project_models", True,
                "While projects per request are on, also list model@project ids in /v1/models for the known "
                "project names."),
    SettingSpec("QWEN_REUSE_CHATS", "bool", "reuse_chats", True,
                "Continue the same Qwen chat for a conversation instead of sending the whole history again each turn."),
    SettingSpec("QWEN_REUSE_MAX_CHARS", "int", "reuse_max_chars", 1_500_000,
                "The largest conversation that is continued in its chat; a longer one starts a new chat. Each model's "
                "context window also caps it.", off=0, minimum=0, step=10_000, unit="chars"),
    SettingSpec("QWEN_PROXY_ROLLOVER", "str", "rollover", "summary",
                "What happens when a conversation outgrows its chat: start the new chat with a summary of the earlier "
                "part, or with the whole history.", off="full", soft=True, choices=(
                    Choice("summary", "Summary",
                           "The old chat writes a handoff summary; the new chat gets it and the latest messages."),
                    Choice("full", "Whole history",
                           "The new chat gets the whole history again (every later turn starts a new chat)."),
                )),
    SettingSpec("QWEN_PROXY_CHAT_TITLE", "str", "chat_title", "{project}{first}",
                "The title new chats get at Qwen, from {project} {first} {model} {date} {time}; 0 keeps Qwen's own "
                "title.", placeholder="{model} {date}"),
    SettingSpec("QWEN_PROXY_TITLE_SKIP", "str", "title_skip", "",
                "Extra patterns (regexes, separated by ';;') for lines or [headers] your coding tool adds, so they "
                "never become a chat title.", check=_check_title_skip, off="", placeholder="^Context:;;^\\[Env\\]",
                input="list", separator=";;"),
    SettingSpec("QWEN_PROXY_PROMPT_STYLE", "str", "prompt_style", "labeled",
                "How the conversation history is written into the message Qwen gets.",
                check=_check_prompt_style, off="labeled", choices=(
                    Choice("labeled", "Labeled blocks", "History is sent as [System] and [User] blocks."),
                    Choice("user", "Like a person", "History is written the way a person typing would write it."),
                )),
    SettingSpec("QWEN_PROXY_VIDEO_TIMEOUT", "int", "video_timeout", 600,
                "How long to wait for Qwen to finish rendering a video (0 = 600 s).", off=600, minimum=0, unit="s"),
    SettingSpec("QWEN_PROXY_STALL_TIMEOUT", "int", "stall_timeout", 120,
                "End a web chat turn when Qwen, after it started answering, sends nothing usable for this long, and "
                "send it once more in a new chat; a second stall goes to Qwen Code when its mode allows, else it fails "
                "(0 = off: wait as long as Qwen keeps the stream open).", off=120, soft=True, minimum=0, maximum=3600,
                unit="s"),
    SettingSpec("QWEN_PROXY_BACKOFF", "int", "backoff", 5,
                "After a captcha or two lost requests, wait this long between browser requests for the next 5 minutes "
                "(0 = off).", off=0, minimum=0, unit="s"),
    SettingSpec("QWEN_PROXY_BLOCK_BACKOFF", "int", "block_backoff", 300,
                "When Qwen blocks its captcha outright, answer every request with 503 for this long without sending "
                "it; reloading the Qwen tab ends it sooner (0 = off: wait for you as for other captchas).",
                off=300, soft=True, minimum=0, maximum=86400, unit="s"),
    SettingSpec("QWEN_PROXY_ACTIVITY", "int", "activity", 4,
                "Mouse movements a minute over the Qwen tab (plus one focus event) that keep its anti-bot check "
                "seeing activity; never a click or a key (0 = off).", off=4, soft=True, minimum=0, maximum=60,
                unit="per min"),
    SettingSpec("QWEN_PROXY_REFUSAL_RETRIES", "int", "refusal_retries", 1,
                "How often the same model is asked again after a refusal that no backup model takes (0 = off; at "
                "most 3 are used).", off=1, soft=True, minimum=0),
    SettingSpec("QWEN_PROXY_REFUSAL_DETECT", "str", "refusal_detect", "all",
                "Which answers are checked for a refusal (\"I can't help with that\"), which can then be retried.",
                check=_check_refusal_detect, off="off", choices=(
                    Choice("all", "All answers", "Any answer that starts like a refusal counts as one."),
                    Choice("tools", "Tool refusals only", "Only an answer that refuses to use the offered tools counts."),
                    Choice("off", "Off", "Answers are never treated as refusals."),
                )),
    SettingSpec("QWEN_PROXY_REFUSAL_PATTERNS", "str", "refusal_patterns", "",
                "Extra patterns (regexes, separated by ';;') that mark an answer as a refusal.",
                check=_check_refusal_patterns, off="", placeholder="I can't help;;无法提供", input="list",
                separator=";;"),
    SettingSpec("QWEN_PROXY_REFUSAL_UNDO", "bool", "refusal_undo", True,
                "Send a refused or failed turn again as an edit in the same Qwen chat; off always starts a new chat.",
                soft=True),
    SettingSpec("QWEN_PROXY_FALLBACK_MODELS", "str", "fallback_models", "",
                "Backup models to try when a model fails: 'a,b' for every model, or 'model=a,b;other=c;*=d' per model.",
                check=_check_fallback_models, off="", placeholder="qwen3.8-max,qwen3.7-plus"),
    SettingSpec("QWEN_PROXY_FALLBACK_ON", "str", "fallback_on", "unavailable,rate_limit,upstream,refusal",
                "When to move to a backup model: unavailable, rate_limit, upstream, refusal (comma-separated), or off.",
                check=_check_fallback_on, off="off", placeholder="unavailable,rate_limit", input="list"),
    SettingSpec("QWEN_PROXY_FALLBACK_NOTE", "bool", "fallback_note", False,
                "When a backup model answers, say which one in a line of reasoning_content before the answer (the "
                "answer itself is never changed).", soft=True),
    SettingSpec("QWEN_PROXY_REASONING", "bool", "reasoning", True,
                "Pass Qwen's thinking on to your client as reasoning_content next to the answer. Off sends only the "
                "answer."),
    SettingSpec("QWEN_PROXY_CONTEXT_LENGTH", "str", "context_length", "",
                "Context window sizes to use instead of what Qwen reports, per model ('*' = any other).",
                check=_check_context_length, off="", placeholder="qwen4-max=962000;*=200000"),
    SettingSpec("QWEN_PROXY_MAX_CONCURRENT", "int", "max_concurrent", 4,
                "How many chat turns are sent to Qwen at once; more wait their turn (0 = no limit).",
                off=4, soft=True, minimum=0),
    SettingSpec("QWEN_PROXY_MIN_INTERVAL", "float", "min_interval", 1.0,
                "The least time between the starts of two sends to Qwen; later ones wait in order (0 = off).",
                off=1.0, soft=True, minimum=0, maximum=3600, step=0.1, unit="s"),
    SettingSpec("QWEN_PROXY_NEWCHAT_JITTER", "float", "newchat_jitter", 1.0,
                "A send that opens a new chat waits a random 0.2-1.5 times this much longer after the last send, so "
                "the timing looks less mechanical (0 = off).", off=1.0, soft=True, minimum=0, maximum=60, step=0.1,
                unit="s"),
    SettingSpec("QWEN_PROXY_MAX_PER_MINUTE", "int", "max_per_minute", 0,
                "The most sends to Qwen started in any 60 seconds; more wait (0 = no cap).",
                off=0, soft=True, minimum=0, unit="per min"),
    SettingSpec("QWEN_PROXY_ACCOUNT_GAP", "float", "account_gap", 0.5,
                "With several Qwen accounts, the least time between sends of two different accounts; each account also "
                "has its own pacing, as above (0 = off).", off=0.5, soft=True, minimum=0, maximum=60, step=0.1,
                unit="s"),
    SettingSpec("QWEN_PROXY_ROTATE", "bool", "rotate", True,
                "Let a turn that meets a limit go to the next account of its group. A web chat turn's Chrome is started when it "
                "does not run; a Qwen Code turn goes to the next Qwen Code account. Without a group that has a second account it "
                "does nothing. Using several accounts to get past limits may break Qwen's terms.", off=False, soft=True),
    SettingSpec("QWEN_PROXY_ROTATE_ON", "str", "rotate_on", "chat_limit,model_limit,upload_limit,code_quota",
                "Which limits move a turn: chat_limit, model_limit, upload_limit, block, code_quota, code_rate "
                "(comma-separated), or off. block can cost the next account a block too.", check=_check_rotate_on, off="off", soft=True,
                placeholder="chat_limit,model_limit", input="list"),
    SettingSpec("QWEN_PROXY_ROTATE_CAPTCHA", "str", "rotate_captcha", "never",
                "Whether a turn moves when Qwen shows a captcha that needs you. The captcha stays open and the alert goes out "
                "either way.", off="never", soft=True, choices=(
                    Choice("never", "Never move", "As today: you get the alert, and the turn waits for you."),
                    Choice("wait", "Wait, then move", "It waits for you up to 3 minutes per request, then moves. The one to "
                                                      "pick when you turn this on."),
                    Choice("now", "Move at once", "The next account takes the turn; the captcha stays open for you."),
                )),
    SettingSpec("QWEN_PROXY_ROTATE_ORDER", "str", "rotate_order", "list",
                "Which account of a group a new conversation starts on, and which one comes next.", off="list", soft=True,
                choices=(
                    Choice("list", "Your order", "The first account of the group that works."),
                    Choice("least_used", "Least used", "The one with the fewest sends of the model in the last 24 hours (Qwen "
                                                       "Code: of any model in 7 days), or since its last limit. Needs the "
                                                       "record of sends; your order without it."),
                )),
    SettingSpec("QWEN_PROXY_ROTATE_RETURN", "bool", "rotate_return", False,
                "Bring a conversation that moved back to the group's first account once its limit is over, with your next "
                "message; its whole history is then sent again. Only with your order.", soft=True),
    SettingSpec("QWEN_PROXY_ROTATE_RESERVE", "bool", "rotate_reserve", True,
                "Count Qwen Code's reserve as a limit, so the next account's allowance is used before anyone's reserve.",
                soft=True),
    SettingSpec("QWEN_PROXY_HANDOFF", "str", "handoff", "auto",
                "What happens when a limit sends a conversation to another account or a backup model that cannot take all of "
                "it. Without a value it follows account rotation (QWEN_PROXY_ROTATE): summarize for a turn that has another "
                "account of its group to go to while that is on, else off. Set to summarize it also works for everybody else, for "
                "a backup model with a smaller context window.",
                off="off", soft=True, choices=(
                    Choice("auto", "Like rotation", "Summarize where a turn can move to another account, else off."),
                    Choice("summarize", "Summarize",
                           "It goes on there with a summary of its earlier part and the latest messages. The summary costs a "
                           "few sends."),
                    Choice("off", "Off", "It stays with its account and gets the limit error, or goes to the backup model as "
                                         "it is."),
                )),
    SettingSpec("QWEN_PROXY_ALLOW_API_RESET", "bool", "allow_api_reset", False,
                "Let POST /v1/usage/reset spend a reset card (it restores the weekly Agent limit only)."),
    SettingSpec("QWEN_PROXY_SEND_LOG", "bool", "send_log", True,
                "Keep a record on this computer of what goes to Qwen and of every limit it meets: times, models, counts "
                "and sizes, never text. Off writes nothing.", soft=True),
    SettingSpec("QWEN_PROXY_UPDATE_CHECK", "bool", "update_check", True,
                "Ask GitHub for a newer qwen-proxy at start and every 12 hours. Off never sends a request to GitHub."),
    SettingSpec("QWEN_PROXY_UPDATE_REPO", "str", "update_repo", "https://github.com/get2work/qwen-proxy",
                "The GitHub repository whose main branch the update check compares with.", check=_check_update_repo,
                off="https://github.com/get2work/qwen-proxy", placeholder="https://github.com/get2work/qwen-proxy"),
    SettingSpec("QWEN_CODE_MODE", "str", "code_mode", "off",
                "When turns go to Qwen Code (api.qwen.ai) instead of the web chat. Qwen Code uses your weekly Agent "
                "limit and has no captchas.", check=_check_code_mode, off="off", soft=True, choices=(
                    Choice("off", "Off", "Never use Qwen Code; code/<model> ids are refused."),
                    Choice("explicit", "Only code/… models", "Only requests for a code/<model> id go to Qwen Code."),
                    Choice("prefer", "Qwen Code first",
                           "Turns go to Qwen Code first, until what is left of the weekly Agent limit falls to the "
                           "reserve."),
                    Choice("fallback", "Only when the web chat is blocked",
                           "Turns go to Qwen Code only while the web chat shows a captcha or is blocked."),
                )),
    SettingSpec("QWEN_CODE_RESERVE", "int", "code_reserve", 20,
                "The part of the weekly Agent limit kept for you: at or below it, turns stay on the web chat.",
                off=20, soft=True, minimum=0, maximum=100, unit="%"),
    SettingSpec("QWEN_CODE_MODELS", "str", "code_models", "qwen4-max,qwen3.8-max,qwen3.8-flash",
                "The models Qwen Code takes, comma-separated: 'id', or 'web-id=code-id' when the names differ.",
                check=_check_code_models, off="qwen4-max,qwen3.8-max,qwen3.8-flash", soft=True,
                placeholder="qwen4-max,qwen3.8-flash", input="list"),
    SettingSpec("QWEN_CODE_CACHE", "bool", "code_cache", True,
                "Send Qwen Code's prompt-cache markers, as Qwen Code does, so the history a turn shares with the one "
                "before it is billed as a cache hit. Off sends the messages as they came.", soft=True),
    SettingSpec("QWEN_CODE_DEDUPE", "bool", "code_dedupe", False,
                "Send a tool result that repeats an earlier one word for word as a short pointer to that one. Off "
                "sends it whole and only counts what it would save.", soft=True),
    SettingSpec("QWEN_CODE_USER_AGENT", "str", "code_user_agent", "",
                "The User-Agent sent to auth.qwen.ai and api.qwen.ai. Empty sends qwen-proxy/<version> "
                "(QwenCode-compatible; <platform>; <arch>)."),
    SettingSpec("QWEN_PROXY_MLX_MODE", "str", "mlx_mode", "off",
                "External uses an existing local OpenAI-compatible server. Managed installs packages, downloads model "
                "weights and starts the server automatically on Apple Silicon only.", off="off", soft=True, choices=(
                    Choice("off", "Off", "Do not start or contact a local model."),
                    Choice("external", "External", "Use an existing local server such as llama.cpp or MLX-VLM."),
                    Choice("managed", "Managed", "Let qwen-proxy set up and run MLX-VLM on Apple Silicon."),
                )),
    SettingSpec("QWEN_PROXY_MLX_MODEL", "str", "mlx_model", "auto",
                "Which local model to use. Auto favors speed and uses the smaller 4B model.",
                off="auto", soft=True, choices=(
                    Choice("auto", "Auto", "Use mlx-community/Qwen3.5-4B-4bit for speed."),
                    Choice("4b", "Qwen3.5 4B", "Use the smaller 4-bit model."),
                    Choice("9b", "Qwen3.5 9B", "Use the larger 4-bit model, which needs more memory."),
                )),
    SettingSpec("QWEN_PROXY_MLX_PORT", "int", "mlx_port", 8080,
                "The port on 127.0.0.1 used in external mode when MLX URL is empty.",
                off=8080, soft=True, minimum=1, maximum=65535),
    SettingSpec("QWEN_PROXY_MLX_URL", "str", "mlx_url", "",
                "External mode only. The local server's HTTP or HTTPS address, optionally ending in /v1 or "
                "/v1/chat/completions. Leave empty to use the port above.",
                check=_check_mlx_url, off="", soft=True, placeholder="http://127.0.0.1:8080/v1"),
    SettingSpec("QWEN_PROXY_MLX_MODEL_ID", "str", "mlx_model_id", "",
                "External mode only. The model ID or alias served by your local server. Leave empty to use the "
                "MLX model preset.", check=_check_mlx_model_id, off="", soft=True, placeholder="local-model"),
    SettingSpec("QWEN_PROXY_MLX_TIMEOUT", "float", "mlx_timeout", 4.0,
                "How long to wait for the local model before continuing without its help.",
                off=4.0, soft=True, minimum=0.1, maximum=30, step=0.1, unit="s"),
    SettingSpec("QWEN_PROXY_MLX_AUTO_UPDATE", "bool", "mlx_auto_update", False,
                "In managed mode, check for package upgrades at startup at most once a week and install them in "
                "the private MLX virtual environment.", soft=True),
    SettingSpec("QWEN_PROXY_MLX_REVIEW", "str", "mlx_review", "off",
                "Let the local model review a limited excerpt of the assistant's reply before delivery, never the chat "
                "history. This can delay streaming.", off="off", soft=True, choices=(
                    Choice("off", "Off", "Send no reply text for review."),
                    Choice("suspicious", "Suspicious", "Review only suspicious replies when tools are enabled."),
                    Choice("all", "All", "Buffer and review every web text answer before sending it."),
                )),
    SettingSpec("QWEN_PROXY_CAPTCHA_SOUND", "bool", "captcha_sound", True, "Beep while a captcha waits for you."),
    SettingSpec("QWEN_PROXY_CAPTCHA_FOCUS", "bool", "captcha_focus", True,
                "Bring the browser window to the front when a captcha needs you."),
    SettingSpec("QWEN_PROXY_NTFY_URL", "secret", "ntfy_url", "",
                "Send alerts to ntfy web notifications or the mobile app when verification needs you. "
                "Set the full HTTPS topic URL or leave empty to disable alerts.",
                check=validate_topic, off="", soft=True),
    SettingSpec("QWEN_PROXY_NTFY_TARGET", "str", "ntfy_target", "verify",
                "Which link to include in ntfy alerts.", off="none", soft=True, choices=(
                    Choice("verify", "The verification page", "Open the verification dashboard over WireGuard."),
                    Choice("jump", "Jump Desktop", "Open Jump Desktop on the web over HTTPS without WireGuard."),
                    Choice("none", "No link", "Send the alert without a link."),
                )),
    SettingSpec("QWEN_PROXY_CAPTCHA_SOLVE", "bool", "captcha_solve", False,
                "Try dragging Qwen's slider captcha by itself before calling you; off always waits for you."),
    SettingSpec("QWEN_PROXY_CAPTCHA_SOLVE_ATTEMPTS", "int", "captcha_solve_attempts", 1,
                "How many drags each slider captcha gets before you are called.", off=1, soft=True, choices=(
                    Choice("1", "One drag", "Drag once; if that fails, call you."),
                    Choice("2", "Two drags", "Drag a second time before calling you."),
                )),
    SettingSpec("QWEN_PROXY_MCP_CONFIG", "path", "mcp_config", help="The file that lists your MCP servers.",
                default_factory=lambda: config_dir() / "mcp.json", placeholder="~/.qwen-proxy/mcp.json"),
    SettingSpec("QWEN_PROXY_URL", "str", "proxy_url", "http://127.0.0.1:8090",
                "Legacy proxy URL for the old stdio helper. Accepted for compatibility but unused by /mcp.",
                placeholder="http://127.0.0.1:8090"),
    SettingSpec("QWEN_PROXY_MCP_MODEL", "str", "mcp_model", DEFAULT_MODEL,
                "The default model for /mcp when ask_qwen or qwen_agent omits the model.", placeholder=DEFAULT_MODEL),
    SettingSpec("QWEN_PROXY_MCP_TIMEOUT", "int", "mcp_timeout", 300,
                "How long /mcp waits for each chat response from Qwen (0 = no limit).", off=300, minimum=0, unit="s"),
    # Keep accepting the old stdio helper's log levels, including aliases.
    SettingSpec("QWEN_PROXY_MCP_LOG_LEVEL", "str", "mcp_log_level", "INFO",
                "Legacy log level for the old stdio helper. Accepted for compatibility but unused by /mcp.",
                off="INFO", soft=True, choices=(
                    Choice("DEBUG", "Debug", "Everything, for tracking down a problem."),
                    Choice("INFO", "Info", "Normal progress messages."),
                    Choice("WARNING", "Warnings", "Only warnings and errors."),
                    Choice("ERROR", "Errors", "Only errors."),
                    Choice("CRITICAL", "Critical", "Only errors that stop it."),
                    Choice("WARN", "Warnings (WARN)", "The same as Warnings."),
                    Choice("FATAL", "Critical (FATAL)", "The same as Critical."),
                    Choice("NOTSET", "Not set", "Everything, like Debug."),
                )),
    SettingSpec("QWEN_PROXY_BROWSER_PATH", "str", "browser_path",
                help="Which browser to start: chrome, edge, brave, chromium or the path of a Chromium-based program "
                     "(empty = find one).", placeholder="chrome"),
    SettingSpec("QWEN_CHROME", "path", "chrome", help="Older name of the browser path setting, which wins over it."),
    SettingSpec("QWEN_BROWSER_PROFILE", "path", "browser_profile",
                help="The browser profile folder; its logins and cookies are the ones the Qwen tab uses.",
                default_factory=lambda: Path.home() / ".qwen" / "browser-profile", placeholder="~/.qwen/browser-profile"),
)
SPECS_BY_KEY: dict[str, SettingSpec] = {s.key: s for s in SETTINGS}
_SPECS_BY_ATTR: dict[str, SettingSpec] = {s.attr: s for s in SETTINGS}

# QWEN_PORTAL_* names are NOT read (spec §16).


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
    wireguard: str = ""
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
    rollover: str = "summary"
    chat_title: str = "{project}{first}"
    title_skip: str = ""
    prompt_style: str = "labeled"
    video_timeout: int = 600
    stall_timeout: int = 120
    backoff: int = 5
    block_backoff: int = 300
    activity: int = 4
    refusal_retries: int = 1
    refusal_detect: str = "all"
    refusal_patterns: str = ""
    refusal_undo: bool = True
    fallback_models: str = ""
    fallback_on: str = "unavailable,rate_limit,upstream,refusal"
    fallback_note: bool = False
    reasoning: bool = True
    context_length: str = ""
    max_concurrent: int = 4
    min_interval: float = 1.0
    newchat_jitter: float = 1.0
    max_per_minute: int = 0
    account_gap: float = 0.5
    rotate: bool = True
    rotate_on: str = "chat_limit,model_limit,upload_limit,code_quota"
    rotate_captcha: str = "never"
    rotate_order: str = "list"
    rotate_return: bool = False
    rotate_reserve: bool = True
    handoff: str = "auto"
    allow_api_reset: bool = False
    send_log: bool = True
    update_check: bool = True
    update_repo: str = "https://github.com/get2work/qwen-proxy"
    code_mode: str = "off"
    code_reserve: int = 20
    code_models: str = "qwen4-max,qwen3.8-max,qwen3.8-flash"
    code_cache: bool = True
    code_dedupe: bool = False
    code_user_agent: str = ""
    mlx_mode: str = "off"
    mlx_model: str = "auto"
    mlx_port: int = 8080
    mlx_url: str = ""
    mlx_model_id: str = ""
    mlx_timeout: float = 4.0
    mlx_auto_update: bool = False
    mlx_review: str = "off"
    captcha_sound: bool = True
    captcha_focus: bool = True
    ntfy_url: str = field(default="", repr=False)
    ntfy_target: str = "verify"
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
    rejected_overrides: dict[str, Source] = field(default_factory=dict, repr=False, compare=False)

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

    def winning_source(self, key: str) -> Source:
        """Even a bad flag or environment value that fell back to the default still overrides config.env."""
        return self.rejected_overrides.get(key, self.source_of(key))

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
        self.rejected_overrides.pop(key, None)


def _settings_attrs_match_registry() -> None:
    names = {f.name for f in fields(Settings)} - {"sources", "config_path", "rejected_overrides"}
    if names != set(_SPECS_BY_ATTR):
        raise RuntimeError(f"Settings fields and SETTINGS differ: {sorted(names ^ set(_SPECS_BY_ATTR))}")


_settings_attrs_match_registry()


def parse_value(spec: SettingSpec, raw: str) -> Any:
    """Convert a raw string to the setting's type. Raises ConfigError with the key in the message."""
    def expected(kind: str) -> ConfigError:
        detail = "" if spec.attr.startswith("mlx_") else f", got {raw!r}"
        return ConfigError(f"{spec.key}: expected {kind}{detail}")

    if not isinstance(raw, str):
        raise ConfigError(f"{spec.key}: expected a string")
    value = raw if spec.attr in ("mlx_url", "mlx_model_id", "ntfy_url") else raw.strip()
    if "\n" in value or "\r" in value:
        raise ConfigError(f"{spec.key}: value must be one line")
    if spec.kind == "bool":
        low = value.lower()
        if low in _TRUE:
            return True
        if low in _FALSE:
            return False
        raise expected("1/0/true/false/yes/no/on/off")
    if spec.kind == "int":
        try:
            return int(value)
        except ValueError:
            raise expected("an integer") from None
    if spec.kind == "float":
        try:
            number = float(value)
        except ValueError:
            number = math.nan
        if not math.isfinite(number):
            raise expected("a number")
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
    if spec.attr in ("mlx_mode", "mlx_model", "mlx_review", "ntfy_target"):
        # These choices are compared literally at run time.
        if not value:
            raise ConfigError(f"{spec.key}: expected a non-empty choice")
        return value.lower()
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


def layer_has_value(key: str, value: str | None) -> bool:
    """An explicit blank must not enable delivery or a private link from a lower layer."""
    return value is not None and (value != "" or key in ("QWEN_PROXY_NTFY_URL", "QWEN_PROXY_NTFY_TARGET"))


def read_layers(
    flags: Mapping[str, str | None] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    cwd: Path | None = None,
    config_path: Path | None = None,
) -> Layers:
    """Collect raw values for known keys from every source.

    Empty strings count as unset except for ntfy.
    Unknown keys in a flag mapping raise ConfigError; unknown keys in files are ignored.
    The config file is read without ``${VAR}`` interpolation; ``.env`` with it.
    """
    env = os.environ if environ is None else environ
    flag_values: dict[str, str] = {}
    for key, value in (flags or {}).items():
        if key not in SPECS_BY_KEY:
            raise ConfigError(f"unknown setting {key}")
        if layer_has_value(key, value):
            flag_values[key] = str(value)

    def known(src: Mapping[str, str]) -> dict[str, str]:
        return {k: v for k, v in src.items() if k in SPECS_BY_KEY and layer_has_value(k, v)}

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


def _disable_invalid_mlx(settings: Settings, invalid: set[str]) -> None:
    # A default must never redirect a request or select different weights to download.
    if settings.mlx_mode == "external":
        target = {"mlx_url", "mlx_model_id"}
        if not settings.mlx_url:
            target.add("mlx_port")
        if not settings.mlx_model_id:
            target.add("mlx_model")
    elif settings.mlx_mode == "managed":
        target = {"mlx_model"}
    else:
        return
    if target & invalid:
        logger.warning("Invalid %s assistant settings; turning off local assistance", settings.mlx_mode)
        settings.mlx_mode = "off"
        key = "QWEN_PROXY_MLX_MODE"
        if (source := settings.source_of(key)) in ("flag", "env", ".env"):
            settings.rejected_overrides[key] = source
        settings.sources[key] = "default"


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
    source of a bad value. Invalid ``soft`` settings warn and revert to defaults (off for ntfy and QWEN_PROXY_ROTATE);
    a rejected assistant destination or model also turns assistance off.
    """
    layers = read_layers(flags, environ=environ, cwd=cwd, config_path=config_path)
    values: dict[str, Any] = {}
    sources: dict[str, Source] = {}
    rejected: dict[str, Source] = {}
    invalid: set[str] = set()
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
                invalid.add(spec.attr)
                if spec.attr.startswith("ntfy_") or spec.attr == "rotate":
                    # A typo must never select a link containing the private WireGuard address, nor use another account.
                    values[spec.attr] = spec.off
                    logger.warning("%s (from %s); using %s", exc, source, format_value(spec, spec.off) or "nothing")
                else:
                    values[spec.attr] = spec.default_value()
                    logger.warning("%s (from %s); using the default %s", exc, source,
                                   format_value(spec, values[spec.attr]))
                if source in ("flag", "env", ".env"):
                    rejected[spec.key] = source
                source = "default"
        sources[spec.key] = source
    settings = Settings(**values, sources=sources, config_path=layers.config_path, rejected_overrides=rejected)
    _disable_invalid_mlx(settings, invalid)
    return settings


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


def _check_limits(spec: SettingSpec, value: Any) -> None:
    if spec.attr == "mlx_port" and type(value) is not int:
        raise ValueError("expected an integer")
    if spec.choices and value not in (None, ""):
        if format_value(spec, value).strip().lower() not in {c.value.lower() for c in spec.choices}:
            raise ValueError(f"must be one of {', '.join(c.value for c in spec.choices)}")
    if spec.kind not in ("int", "float") or not isinstance(value, (int, float)):
        return
    low, high = spec.minimum, spec.maximum
    if (low is None or value >= low) and (high is None or value <= high):
        return
    unit = "" if not spec.unit else spec.unit if spec.unit == "%" else f" {spec.unit}"
    if high is None:
        raise ValueError(f"must be {low:g}{unit} or more")
    if low is None:
        raise ValueError(f"must be {high:g}{unit} or less")
    raise ValueError(f"must be from {low:g} to {high:g}{unit}")


def check_value(spec: SettingSpec, value: Any) -> None:
    """Raise ConfigError when ``spec.check``, ``spec.choices`` or the spec's range refuses a parsed value."""
    try:
        if spec.check is not None:
            spec.check(value)
        _check_limits(spec, value)
    except ValueError as exc:
        raise ConfigError(f"{spec.key}: {exc}") from None


def check_settings(settings: Settings) -> list[str]:
    """Turn off each feature whose setting its ``check`` refuses; returns one message per value replaced.

    The server calls this at start: a bad backup-model or refusal setting must not stop it.
    """
    problems = []
    invalid: set[str] = set()
    for spec in SETTINGS:
        try:
            if spec.attr in ("mlx_model", "ntfy_target"):
                setattr(settings, spec.attr, parse_value(spec, getattr(settings, spec.attr)))
            check_value(spec, getattr(settings, spec.attr))
        except ConfigError as exc:
            setattr(settings, spec.attr, spec.off)
            invalid.add(spec.attr)
            problems.append(f"{exc} ({settings.source_of(spec.key)}); using {format_value(spec, spec.off) or 'nothing'} "
                            "until it is fixed")
    _disable_invalid_mlx(settings, invalid)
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

