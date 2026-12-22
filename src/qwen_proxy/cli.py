"""The qwen-proxy command: serve (default), config, mcp, warmup, chats, doctor, usage, update, code, tray, notify-test.

Public API: main, pick_port, settings_from_args.

``qwen-proxy`` with no subcommand (or only flags) runs the headless server.
Per-run flags become the highest settings layer for this process only.
"""

from __future__ import annotations

import argparse
import asyncio
import ipaddress
import json
import logging
import re
import socket
import sys
import time
from collections import deque
from collections.abc import Iterator, Sequence
from contextlib import ExitStack, contextmanager
from copy import copy
from pathlib import Path
from typing import TYPE_CHECKING

from . import __version__
from .errors import BindError, ConfigError
from .settings import (
    SPECS_BY_KEY,
    Settings,
    check_value,
    config_file_path,
    load_settings,
    set_settings,
)
from .terminal import banner as _banner

if TYPE_CHECKING:
    import uvicorn

SERVER_APP = "qwen_proxy.server.app:app"
PORT_SEARCH = 100
_COMMANDS = ("serve", "config", "mcp", "warmup", "chats", "doctor", "usage", "update", "code", "tray", "notify-test")
_LOG_LEVELS = ("critical", "error", "warning", "info", "debug", "trace")


class UsageError(Exception):
    """Bad command-line usage that argparse cannot express (exit code 2)."""


def _err(message: str) -> None:
    print(message, file=sys.stderr)


def _isatty() -> bool:
    return sys.stdin.isatty()


# ---------------------------------------------------------------------------
# Parser


def _add_browser_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--browser", metavar="PATH", dest="browser_path",
                        help="browser to launch: chrome, edge, brave, chromium or an executable path (QWEN_PROXY_BROWSER_PATH)")


def _add_run_flags(parser: argparse.ArgumentParser) -> None:
    _add_browser_flag(parser)
    parser.add_argument("--host", help="address to bind (QWEN_HOST)")
    parser.add_argument("--port", type=int, help="port; used as is, no fallback (QWEN_PORT)")
    parser.add_argument("--wireguard", metavar="IP/PREFIX",
                        help="also listen on this WireGuard IPv4 address and trust its subnet (QWEN_PROXY_WIREGUARD)")
    parser.add_argument("--log-level", choices=_LOG_LEVELS,
                        help="enable uvicorn and app logs in the terminal (quiet by default; QWEN_DEBUG=1 enables debug)")
    parser.add_argument("--no-captcha-sound", action="store_true", help="no beep while a captcha waits")
    parser.add_argument("--no-captcha-focus", action="store_true", help="do not bring the browser to the front for a captcha")
    parser.add_argument("--project", help="default Qwen project name for this run (clears QWEN_PROJECT_ID)")
    parser.add_argument("--project-id", help="pinned project id for this run (clears QWEN_PROJECT)")
    parser.add_argument("--project-from-prompt", action=argparse.BooleanOptionalAction, default=None,
                        help="read 'project directory:' from the system prompt")
    parser.add_argument("--project-header", action=argparse.BooleanOptionalAction, default=None,
                        help="allow X-Qwen-Project and model@project")
    parser.add_argument("--projects-allowed", metavar="A,B", help="project names that requests may create")
    parser.add_argument("--project-map", metavar="'DIR=NAME;...'", help="directory to project name")
    parser.add_argument("--fallback-models", metavar="'A,B'",
                        help="backup models for this run: 'a,b', or 'model=a,b;*=c' (QWEN_PROXY_FALLBACK_MODELS)")
    parser.add_argument("--no-ui", action="store_true", help="no web dashboard at /ui (QWEN_PROXY_UI=0)")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="qwen-proxy", description="Headless, OpenAI-compatible local proxy to chat.qwen.ai.")
    parser.add_argument("--version", action="version", version=f"qwen-proxy {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="{" + ",".join(_COMMANDS) + "}")

    _add_run_flags(sub.add_parser("serve", help="run the server (the default)"))
    warmup_help = "open the browser at chat.qwen.ai to log in or finish a captcha"
    _add_browser_flag(sub.add_parser("warmup", help=warmup_help, description=warmup_help[0].upper() + warmup_help[1:] + "."))

    config = sub.add_parser("config", help="show or edit ~/.qwen-proxy/config.env")
    csub = config.add_subparsers(dest="action", metavar="{set,unset,list,path,import-portal}", required=True)
    cset = csub.add_parser("set", help="store KEY=VALUE")
    cset.add_argument("key")
    cset.add_argument("value")
    cset.add_argument("--force", action="store_true", help="store a key that is not a known setting")
    csub.add_parser("unset", help="remove KEY").add_argument("key")
    clist = csub.add_parser("list", help="stored values (--all: every setting with its source)")
    clist.add_argument("--all", action="store_true")
    csub.add_parser("path", help="print the config file path")
    cimp = csub.add_parser("import-portal", help="copy settings and MCP servers from ~/.qwen-portal")
    cimp.add_argument("--dry-run", action="store_true")
    cimp.add_argument("--overwrite", action="store_true", help="replace keys already set here")

    mcp = sub.add_parser("mcp", help="manage MCP servers (mcp.json)")
    mcp.add_argument("--mcp-config", type=Path, metavar="PATH")
    msub = mcp.add_subparsers(dest="action", required=True,
                              metavar="{list,add,remove,enable,disable,approve,unapprove,tools,path,import}")
    msub.add_parser("list", help="list servers")
    madd = msub.add_parser("add", help="add or replace a server: NAME -- CMD ARGS... | NAME --url URL")
    madd.add_argument("name")
    madd.add_argument("--env", action="append", default=[], metavar="K=V")
    madd.add_argument("--timeout", type=float)
    madd.add_argument("--disabled", action="store_true")
    madd.add_argument("--url")
    madd.add_argument("--header", action="append", default=[], metavar="K=V")
    madd.add_argument("--sse", action="store_true", help="legacy HTTP+SSE instead of streamable HTTP")
    madd.add_argument("--auto-approve", action="append", default=[], metavar="TOOL",
                      help="run this tool without asking (repeatable)")
    for name in ("remove", "enable", "disable"):
        msub.add_parser(name, help=f"{name} a server").add_argument("name")
    mapp = msub.add_parser("approve", help="auto-approve tools of a server: NAME TOOL... | NAME --all")
    mapp.add_argument("name")
    mapp.add_argument("tools", nargs="*", metavar="TOOL")
    mapp.add_argument("--all", action="store_true", help="every tool the server reports (starts it)")
    mapp.add_argument("--timeout", type=float, default=20)
    munapp = msub.add_parser("unapprove", help="stop auto-approving tools: NAME TOOL... | NAME --all")
    munapp.add_argument("name")
    munapp.add_argument("tools", nargs="*", metavar="TOOL")
    munapp.add_argument("--all", action="store_true", help="clear the server's autoApprove list")
    mtools = msub.add_parser("tools", help="start a server and list its tools")
    mtools.add_argument("name")
    mtools.add_argument("--timeout", type=float, default=20)
    msub.add_parser("path", help="print the mcp.json path")
    mimp = msub.add_parser("import", help="import servers from Claude Code / Claude Desktop")
    mimp.add_argument("source", choices=["claude"])
    mimp.add_argument("names", nargs="*")
    mimp.add_argument("--all", action="store_true", help="every new server")
    mimp.add_argument("--project", action="append", default=[], type=Path, metavar="DIR")
    mimp.add_argument("--dry-run", action="store_true")

    chats = sub.add_parser("chats", help="list or delete the Qwen chats qwen-proxy created (chats.json)")
    chsub = chats.add_subparsers(dest="action", metavar="{list,prune,retitle,forget,path}", required=True)
    chlist = chsub.add_parser("list", help="recorded chats of the current login, least recently used first")
    chlist.add_argument("--older-than", metavar="AGE", help="only chats unused for AGE: 7d, 12h, 30m")
    chlist.add_argument("--project", metavar="NAME", help="only chats in this Qwen project (name or id)")
    chlist.add_argument("--all", action="store_true", help="chats of every login, not only the current one")
    chprune = chsub.add_parser("prune", help="delete recorded chats of the current login unused for AGE (default 7d)")
    chprune.add_argument("--older-than", metavar="AGE", default="7d", help="7d, 12h, 30m (default 7d)")
    chprune.add_argument("--project", metavar="NAME", help="only chats in this Qwen project (name or id)")
    chprune.add_argument("--dry-run", action="store_true", help="show what would be deleted")
    chprune.add_argument("--yes", "-y", action="store_true", help="delete without asking")
    _add_browser_flag(chprune)
    chretitle = chsub.add_parser("retitle", help="title again recorded chats of the current login that are untitled "
                                 "or named after a [harness header]")
    chretitle.add_argument("--older-than", metavar="AGE", help="only chats unused for AGE: 7d, 12h, 30m")
    chretitle.add_argument("--dry-run", action="store_true", help="show the new titles, rename nothing")
    chretitle.add_argument("--yes", "-y", action="store_true", help="rename without asking")
    _add_browser_flag(chretitle)
    chforget = chsub.add_parser("forget", help="drop chats from the record without deleting them on Qwen")
    chforget.add_argument("ids", nargs="+", metavar="ID", help="chat id, or a unique start of one")
    chsub.add_parser("path", help="print the chats.json path")

    doctor_help = "check the login and the Qwen account settings qwen-proxy recommends (changes nothing)"
    _add_browser_flag(sub.add_parser("doctor", help=doctor_help, description=doctor_help[0].upper() + doctor_help[1:] + "."))

    usage = sub.add_parser("usage", help="Qwen's usage and limits: plan, weekly Agent limit, credits, reset cards")
    usage.add_argument("--json", action="store_true", help="print the /v1/usage object")
    _add_browser_flag(usage)
    usub = usage.add_subparsers(dest="action", metavar="{reset}")
    ureset = usub.add_parser("reset", help="use a reset card: restores the weekly Agent limit only (asks first)")
    ureset.add_argument("grant_id", nargs="?", metavar="GRANT_ID", help="the card to use (default: the only one)")
    ureset.add_argument("--yes", "-y", action="store_true", help="use it without asking")
    update = sub.add_parser("update", help="is a newer qwen-proxy on GitHub? prints the pip command (never updates)")
    update.add_argument("--check", action="store_true", help="ask GitHub now")
    code = sub.add_parser("code", help="the Qwen Code login of the code route (api.qwen.ai, weekly Agent limit)")
    cosub = code.add_subparsers(dest="action", metavar="{login,status,logout}", required=True)
    clogin = cosub.add_parser("login", help="log in with Qwen Code's device flow (approve the code in a browser)")
    clogin.add_argument("--no-browser", action="store_true",
                        help="only print the link; do not open it in the proxy's Chrome or your browser")
    cosub.add_parser("status", help="logged in or not, the plan and the token's expiry (no request)")
    cosub.add_parser("logout", help="revoke the login at auth.qwen.ai and delete it here")

    sub.add_parser("notify-test", help="send one test alert to the configured ntfy topic")
    tray = sub.add_parser("tray", help="macOS menu bar or Windows notification area controller",
                          description="Run the controller in the foreground (requires the [tray] extra).")
    tsub = tray.add_subparsers(dest="action", metavar="{install,uninstall}")
    tsub.add_parser("install", help="create a launcher without starting it or enabling launch at login")
    tsub.add_parser("uninstall", help="remove the launcher, keeping your settings")
    return parser


# ---------------------------------------------------------------------------
# Settings and port


def _bool_flag(value: bool | None) -> str | None:
    return None if value is None else ("1" if value else "0")


def settings_from_args(args: argparse.Namespace) -> Settings:
    """Settings with this run's flags as the top layer (missing attributes count as not given)."""
    flag = lambda name: getattr(args, name, None)  # noqa: E731
    port = flag("port")
    project, project_id = flag("project"), flag("project_id")
    flags = {
        "QWEN_HOST": flag("host"),
        "QWEN_PROXY_WIREGUARD": flag("wireguard"),
        "QWEN_PORT": None if port is None else str(port),
        "QWEN_PROJECT": project,
        "QWEN_PROJECT_ID": project_id,
        "QWEN_PROJECT_FROM_PROMPT": _bool_flag(flag("project_from_prompt")),
        "QWEN_PROJECT_HEADER": _bool_flag(flag("project_header")),
        "QWEN_PROJECTS_ALLOWED": flag("projects_allowed"),
        "QWEN_PROJECT_MAP": flag("project_map"),
        "QWEN_PROXY_CAPTCHA_SOUND": "0" if flag("no_captcha_sound") else None,
        "QWEN_PROXY_CAPTCHA_FOCUS": "0" if flag("no_captcha_focus") else None,
        "QWEN_PROXY_BROWSER_PATH": flag("browser_path"),
        "QWEN_PROXY_FALLBACK_MODELS": flag("fallback_models"),
        "QWEN_PROXY_UI": "0" if flag("no_ui") else None,
    }
    settings = load_settings(flags)
    if flag("wireguard") == "":  # An explicit empty flag must not re-enable a stored listener.
        settings.set("QWEN_PROXY_WIREGUARD", "")
    if flag("fallback_models"):
        # A typo on the command line is refused now, not turned into "no backups" at start.
        check_value(SPECS_BY_KEY["QWEN_PROXY_FALLBACK_MODELS"], settings.fallback_models)
    # A project chosen on the command line replaces the stored one entirely: name and id
    # are two ways to say the same thing, and a stored id would otherwise win over --project.
    if project is not None:
        settings.project = project or None
        settings.sources["QWEN_PROJECT"] = "flag"
        if project_id is None:
            settings.project_id = None
            settings.sources["QWEN_PROJECT_ID"] = "flag"
    if project_id is not None:
        settings.project_id = project_id or None
        settings.sources["QWEN_PROJECT_ID"] = "flag"
        if project is None:
            settings.project = None
            settings.sources["QWEN_PROJECT"] = "flag"
    return settings


def _port_free(host: str, port: int) -> bool:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    try:
        with socket.socket(family, socket.SOCK_STREAM) as sock:
            sock.bind((host, port))
    except OSError:
        return False
    return True


def pick_port(host: str, port: int, *, explicit: bool) -> int:
    """``port`` when explicit or free, else the next free one up to ``port + 100``.

    Raises ConfigError when none is free.
    """
    if explicit:
        return port
    for candidate in range(port, min(port + PORT_SEARCH, 65535) + 1):
        if _port_free(host, candidate):
            return candidate
    raise ConfigError(f"ports {port}-{port + PORT_SEARCH} on {host} are all in use; pass --port")


# ---------------------------------------------------------------------------
# serve / warmup


class _AccessHandler(logging.StreamHandler):
    def emit(self, record: logging.LogRecord) -> None:
        # Uvicorn builds the request line from args, not the formatted message.
        args = record.args
        if not isinstance(args, tuple) or len(args) != 5 or not isinstance(args[2], str):
            return
        client, method, target, version, status = args
        record = copy(record)
        record.args = (client, method, target.partition("?")[0], version, status)
        super().emit(record)


@contextmanager
def _serve_logging(level: str | None) -> Iterator[None]:
    """Filter only our console, not the dashboard's handler or an embedding application's logs."""
    from uvicorn.config import LOG_LEVELS
    from uvicorn.logging import AccessFormatter

    from .mcp.manager import allow_transport_log

    root = logging.getLogger()
    app = logging.getLogger("qwen_proxy")
    access = logging.getLogger("uvicorn.access")
    loggers = (app, access, logging.getLogger("uvicorn.error"), logging.getLogger("uvicorn.asgi"))
    levels = {logger: logger.level for logger in loggers}
    handlers, propagate = access.handlers, access.propagate
    console = logging.StreamHandler()
    requests = _AccessHandler(sys.stdout)
    requests.setFormatter(AccessFormatter('%(levelprefix)s %(client_addr)s - "%(request_line)s" %(status_code)s'))
    threshold = LOG_LEVELS[level] if level else logging.CRITICAL
    failures: deque[str] = deque(maxlen=2)
    mlx_reported = False

    def show(record: logging.LogRecord) -> bool:
        nonlocal mlx_reported
        if record.levelno >= threshold:
            return True
        # Uvicorn logs both failed requests and fatal startup errors as ERROR. Only replay on a failed exit.
        if record.name == "uvicorn.error" and record.levelno >= logging.ERROR:
            failures.append(console.format(record))
        if not level and record.name == "qwen_proxy.mlx" and not mlx_reported:
            # _prepare can run again after an inference failure. Only announce the initial startup.
            if ((record.funcName == "_prepare" and record.levelno >= logging.INFO)
                    or (record.funcName in ("start", "_configure_external") and record.levelno >= logging.WARNING)):
                mlx_reported = True
                return True
        if record.name == "qwen_proxy.mcp.http" and record.levelno >= logging.WARNING:
            return True
        return (record.name == "qwen_proxy.server" and record.levelno >= logging.WARNING
                and record.funcName in ("lifespan", "_start_browser"))

    if level:
        console.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    console.addFilter(allow_transport_log)
    console.addFilter(show)
    app_level = logging.DEBUG if threshold <= logging.DEBUG else logging.INFO
    if not root.handlers and level:
        levels[root] = root.level
        root.setLevel(app_level)
    root.addHandler(console)
    try:
        app.setLevel(app_level)
        if level:
            access.handlers, access.propagate = [requests], False
        yield
    except SystemExit as exc:
        if exc.code:
            for message in failures:
                _err(message)
        raise
    finally:
        root.removeHandler(console)
        access.handlers, access.propagate = handlers, propagate
        for logger, old_level in levels.items():
            logger.setLevel(old_level)
        requests.close()
        console.close()


def _wireguard_host(settings: Settings) -> str | None:
    from .wireguard import interface

    try:
        tunnel = interface(settings.wireguard)
    except ValueError as exc:
        raise ConfigError(f"QWEN_PROXY_WIREGUARD: {exc}") from None
    if tunnel is None:
        return None
    try:
        local = ipaddress.ip_address(settings.host).is_loopback and "%" not in settings.host
    except ValueError:
        local = False
    if not local:
        raise ConfigError("QWEN_PROXY_WIREGUARD requires a loopback IP for QWEN_HOST (for example 127.0.0.1)")
    return str(tunnel.ip)


def _reserve_sockets(stack: ExitStack, settings: Settings, tunnel: str | None) -> list[socket.socket]:
    """Reserve the chosen port before the banner or any guard sees it."""
    if settings.port and tunnel is None:
        return []  # Let uvicorn bind as usual.
    sockets = []
    for host in (settings.host, tunnel):
        if host is None:
            continue
        family = socket.AF_INET6 if ":" in host else socket.AF_INET
        try:
            sock = stack.enter_context(socket.socket(family, socket.SOCK_STREAM))
            if sys.platform == "darwin":  # Rebind over TIME_WAIT. Elsewhere this lets two servers bind one port.
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((host, settings.port))
            if settings.port == 0:
                settings.port = sock.getsockname()[1]
        except OSError as exc:
            hint = "; check the WireGuard tunnel or unset QWEN_PROXY_WIREGUARD" if host == tunnel else ""
            raise BindError(f"cannot bind {host} on port {settings.port}: {exc}{hint}",
                            host=host, port=settings.port, wireguard=host == tunnel) from exc
        sockets.append(sock)
    return sockets


def _serve(args: argparse.Namespace, *, server_type: type[uvicorn.Server] | None = None) -> int:
    settings = settings_from_args(args)
    from .migrate import portal_hint

    hint = portal_hint()
    if hint:
        _err(hint)
    # The server's own check comes after the socket is bound: a bad port is refused here instead.
    check_value(SPECS_BY_KEY["QWEN_PORT"], settings.port)
    tunnel = _wireguard_host(settings)
    explicit = settings.source_of("QWEN_PORT") != "default"
    port = pick_port(settings.host, settings.port, explicit=explicit)
    if port != settings.port:
        _err(f"port {settings.port} is busy; using {port}")
        settings.port = port
    if not settings.browser and not settings.effective_api_key:
        _err("note: QWEN_BROWSER=0 without QWEN_API_KEY: every request must carry an API key")
    from .server.guard import loopback_host

    if not loopback_host(settings.host) and not settings.allowed_hosts:
        _err(f"note: QWEN_HOST={settings.host}: requests to a non-loopback Host are refused "
             "unless it is listed in QWEN_PROXY_ALLOWED_HOSTS")
    import uvicorn

    level = args.log_level or ("debug" if settings.debug else None)
    try:
        with ExitStack() as stack:
            sockets = _reserve_sockets(stack, settings, tunnel)
            set_settings(settings)
            stack.enter_context(_serve_logging(level))
            if server_type is None:
                print(_banner(settings), flush=True)
            options = dict(host=settings.host, port=settings.port, log_config=None, access_log=bool(level),
                           log_level="error" if level == "critical" else level or "info")
            if not sockets and server_type is None:
                uvicorn.run(SERVER_APP, **options)
            else:
                config = uvicorn.Config(SERVER_APP, workers=1, proxy_headers=tunnel is None, **options)
                server = (server_type or uvicorn.Server)(config)
                server.run(sockets=sockets or None)
                if not server.started:  # Older uvicorn returns on startup failure.
                    raise SystemExit(3)
    except KeyboardInterrupt:
        pass
    return 0


def _warmup(args: argparse.Namespace) -> int:
    from .warmup import warmup

    settings = settings_from_args(args)
    set_settings(settings)
    return asyncio.run(warmup(settings))


# ---------------------------------------------------------------------------
# config


def _config(args: argparse.Namespace) -> int:
    from . import settings_store

    path = config_file_path()
    if args.action == "path":
        print(path)
        return 0
    if args.action == "list":
        lines = settings_store.list_lines(all_keys=args.all)
        if not lines:
            print(f"(nothing stored in {path})")
        for line in lines:
            print(line)
        return 0
    if args.action == "set":
        note = settings_store.set_value(args.key, args.value, force=args.force)
        key = args.key.strip().upper()
        stored = settings_store.stored_values().get(key, "")
        print(f"set {key}={settings_store.mask(key, stored)} in {path}")
        if note:
            print(note)
        print("takes effect the next time qwen-proxy starts")
        return 0
    if args.action == "unset":
        key = args.key.strip().upper()
        if not settings_store.unset_value(key):
            print(f"{key} is not set in {path}")
            return 0
        print(f"removed {key} from {path}")
        note = settings_store._override_note(key, path)
        if note:
            print(note)
        print("takes effect the next time qwen-proxy starts")
        return 0
    return _import_portal(args)


def _import_portal(args: argparse.Namespace) -> int:
    from .migrate import import_portal, portal_dir

    old = portal_dir()
    if not old.is_dir():
        _err(f"nothing to import: {old} does not exist")
        return 1
    report = import_portal(dry_run=args.dry_run, overwrite=args.overwrite)
    prefix = "would copy" if args.dry_run else "copied"
    for key in report.copied:
        print(f"{prefix} {key}")
    for key in report.skipped:
        print(f"skipped {key}")
    for line in report.mcp:
        print(f"mcp {line}")
    if not (report.copied or report.skipped or report.mcp):
        print(f"nothing to import in {old}")
    elif args.dry_run:
        print("dry run: nothing was written")
    print(f"{old} was left unchanged")
    return 0


# ---------------------------------------------------------------------------
# mcp


def _pairs(items: Sequence[str], option: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for item in items:
        if "=" not in item:
            raise UsageError(f"{option} needs K=V, got {item!r}")
        key, value = item.split("=", 1)
        result[key.strip()] = value
    return result


def _mcp(args: argparse.Namespace, command: list[str] | None) -> int:
    from .mcp import config as mcp_config

    if command is not None and args.action != "add":
        raise UsageError("'--' is only valid with `mcp add NAME -- CMD ARGS...`")
    path = mcp_config.config_path(args.mcp_config)
    action = args.action
    if action == "path":
        print(path)
        return 0
    if action == "list":
        problems: list[str] = []
        entries = mcp_config.load_servers(path, errors=problems)
        for problem in problems:
            _err(f"skipped: {problem}")
        if not entries:
            print(f"no MCP servers in {path}")
            return 0
        for line in mcp_config.list_lines(entries):
            print(line)
        return 0
    if action == "add":
        return _mcp_add(args, command, path, mcp_config)
    if action in ("remove", "enable", "disable"):
        if action == "remove":
            done = mcp_config.remove_server(path, args.name)
        else:
            done = mcp_config.set_disabled(path, args.name, action == "disable")
        if not done:
            _err(f"no MCP server named {args.name!r} in {path}")
            return 1
        print(f"{action}d {args.name}" if action != "remove" else f"removed {args.name}")
        return 0
    if action in ("approve", "unapprove"):
        return _mcp_approve(args, path, mcp_config)
    if action == "tools":
        return _mcp_tools(args, path, mcp_config)
    return _mcp_import(args, path, mcp_config)


def _mcp_add(args: argparse.Namespace, command: list[str] | None, path: Path, mcp_config) -> int:
    if bool(command) == bool(args.url):
        raise UsageError("mcp add needs exactly one of --url URL or -- CMD ARGS...")
    if command and (args.header or args.sse):
        raise UsageError("--header and --sse only apply to --url servers")
    fields: dict = {"name": args.name, "env": _pairs(args.env, "--env"), "disabled": args.disabled}
    if command:
        fields.update(transport="stdio", command=command[0], args=list(command[1:]))
    else:
        fields.update(transport="sse" if args.sse else "http", url=args.url, headers=_pairs(args.header, "--header"))
    if args.timeout is not None:
        fields["timeout"] = args.timeout
    if args.auto_approve:
        fields["auto_approve"] = list(dict.fromkeys(args.auto_approve))
    entry = mcp_config.ServerEntry(**fields)
    if args.url and (reason := mcp_config.self_reason(entry)):
        raise ConfigError(f"{entry.name}: {reason} (recursion guard)")
    existed = path.exists() and any(e.name == args.name for e in mcp_config.load_servers(path))
    mcp_config.save_server(path, entry)
    print(f"{'replaced' if existed else 'added'} {args.name} ({entry.transport}) in {path}")
    return 0


def _mcp_approve(args: argparse.Namespace, path: Path, mcp_config) -> int:
    approve = args.action == "approve"
    if bool(args.tools) == bool(args.all):
        raise UsageError(f"mcp {args.action} needs tool names or --all, not both")
    tools = list(args.tools)
    if args.all and approve:
        listed = _probe(args, path, mcp_config)
        if listed is None:
            return 1
        tools = [t.tool for t in listed if t.allowed]
    elif args.all:
        entry = next((e for e in mcp_config.load_servers(path, errors=[]) if e.name == args.name), None)
        tools = list(entry.auto_approve) if entry else []
    result = mcp_config.set_auto_approve(path, args.name, tools, approve)
    if result is None:
        _err(f"no MCP server named {args.name!r} in {path}")
        return 1
    print(f"{args.name}: {'approved' if approve else 'unapproved'} {', '.join(tools) or 'nothing'}; "
          f"auto-approved now: {', '.join(result) or 'none'}")
    return 0


def _probe(args: argparse.Namespace, path: Path, mcp_config) -> list | None:
    """Start the server ``args.name`` and return all its tools; None (reported) when that fails."""
    entry = next((e for e in mcp_config.load_servers(path, errors=[]) if e.name == args.name), None)
    if entry is None:
        _err(f"no MCP server named {args.name!r} in {path}")
        return None
    probe = mcp_config.probe_tools(entry, timeout=args.timeout, log_path=mcp_config.log_path_for(path))
    try:
        # The manager has its own connect timeout; this one also bounds a hung close.
        tools, state = asyncio.run(asyncio.wait_for(probe, args.timeout + 15))
    except asyncio.TimeoutError:
        _err(f"{args.name}: no answer within {args.timeout:g}s")
        return None
    if not tools:
        _err(f"{args.name}: {state or 'no tools'}")
        return None
    return tools


def _mcp_tools(args: argparse.Namespace, path: Path, mcp_config) -> int:
    tools = _probe(args, path, mcp_config)
    if tools is None:
        return 1
    for line in mcp_config.tool_lines(tools):
        print(line)
    print("A = auto-approved, - = not in allowedTools")
    return 0


def _pick_interactively(candidates: list, mcp_config) -> tuple[list, list[str]]:
    for number, cand in enumerate(candidates, 1):
        print(mcp_config.candidate_line(number, cand))
    answer = input("import which? numbers or names, comma separated; 'all' = every new one; empty = none: ").strip()
    if not answer:
        return [], []
    if answer.lower() == "all":
        return mcp_config.select_candidates(candidates, all_new=True)
    chosen, names = [], []
    for token in (t.strip() for t in answer.replace(" ", ",").split(",")):
        if token.isdigit() and 1 <= int(token) <= len(candidates):
            # A number picks that exact row, whatever its status; merge_candidates re-checks it.
            chosen.append(candidates[int(token) - 1])
        elif token:
            names.append(token)
    by_name, problems = mcp_config.select_candidates(candidates, names)
    chosen.extend(c for c in by_name if not any(c is x for x in chosen))
    return chosen, problems


def _mcp_import(args: argparse.Namespace, path: Path, mcp_config) -> int:
    candidates = mcp_config.claude_candidates(projects=args.project, cwd=Path.cwd(), path=path)
    if not candidates:
        print("no MCP servers found in Claude Code or Claude Desktop configs")
        return 0
    if args.names or args.all:
        selected, problems = mcp_config.select_candidates(candidates, args.names, all_new=args.all)
    elif _isatty() and not args.dry_run:
        selected, problems = _pick_interactively(candidates, mcp_config)
    else:
        for number, cand in enumerate(candidates, 1):
            print(mcp_config.candidate_line(number, cand))
        if args.dry_run:
            return 0
        _err("name the servers to import, or pass --all")
        return 2
    skipped = [f"{c.entry.name}: {c.status} ({c.reason})" for c in candidates if c.status != "new"] if args.all else []
    for problem in [*problems, *skipped]:
        _err(f"not imported: {problem}")
    if not selected:
        print("nothing selected")
        return 2 if problems else 0
    results = mcp_config.merge_candidates(path, selected, dry_run=args.dry_run)
    for number, cand in enumerate(results, 1):
        print(mcp_config.candidate_line(number, cand))
    imported = sum(c.status == "new" for c in results)
    verb = "would import" if args.dry_run else "imported"
    print(f"{verb} {imported} server(s) into {path}")
    return 0


# ---------------------------------------------------------------------------
# chats


def _login_of(settings: Settings) -> tuple[str | None, str | None]:
    from .apikey import default_login

    return default_login(settings)


def _age(seconds: float) -> str:
    seconds = max(0.0, seconds)
    if seconds >= 86400:
        return f"{seconds / 86400:.0f}d"
    if seconds >= 3600:
        return f"{seconds / 3600:.0f}h"
    return f"{seconds / 60:.0f}m"


def _chat_line(record, now: float, *, show_login: bool = False) -> str:
    login = ""
    if show_login:
        login = f"{'browser' if record.account is None else 'key ' + record.account[:6]:<10}  "
    project = record.project or record.project_id or "-"
    return f"{_age(now - record.last_used):>5}  {record.id[:8]}  {login}{project[:20]:<20}  {record.title or '(no title)'}"


def _select_chats(args: argparse.Namespace, account: str | None) -> list:
    from .chat_log import CHATS, parse_age, select

    older = None
    if args.older_than is not None:  # "" is an error, not "no age filter"; zero must be written (0m)
        try:
            older = parse_age(args.older_than)
        except ValueError as exc:
            raise UsageError(f"--older-than: {exc}") from None
    return select(CHATS.records(), account=account, older_than=older, project=getattr(args, "project", None),
                  every=getattr(args, "all", False))


def _chats(args: argparse.Namespace) -> int:
    from .chat_log import CHATS, chats_path

    if args.action == "path":
        print(chats_path())
        return 0
    if args.action == "forget":
        return _chats_forget(args)
    settings = settings_from_args(args)
    set_settings(settings)
    account, key = _login_of(settings)
    if args.action == "retitle":
        return _chats_retitle(args, settings, key, _select_chats(args, account))
    chats = _select_chats(args, account)
    now = time.time()
    whose = "every login" if getattr(args, "all", False) else ("the browser login" if account is None else "QWEN_API_KEY")
    if not chats:
        print(f"no recorded chats match ({whose}; {CHATS.path})")
        return 0
    for record in chats:
        print(_chat_line(record, now, show_login=getattr(args, "all", False)))
    if args.action == "list":
        print(f"{len(chats)} chat(s) of {whose}")
        return 0
    return _chats_prune(args, settings, key, chats)


def _chats_prune(args: argparse.Namespace, settings: Settings, key: str | None, chats: list) -> int:
    from .chat_log import CHATS
    from .contracts import is_chat_uuid

    # Only UUID-shaped ids are ever deleted: a hand-edited id such as `batch_delete` could name a route.
    skipped = [r.id for r in chats if not is_chat_uuid(r.id)]
    for chat_id in skipped:
        _err(f"skipped {chat_id!r}: not a Qwen chat id (a UUID), nothing was sent for it "
             "(`qwen-proxy chats forget ID` drops a chat from the record)")
    chats = [r for r in chats if is_chat_uuid(r.id)]
    count = len(chats)
    print(f"{count} chat(s) unused for {args.older_than} or longer")
    if not chats:
        return 1 if skipped else 0
    if args.dry_run:
        print("dry run: nothing was deleted")
        return 0
    if not settings.browser and not key:
        _err("error: QWEN_BROWSER=0 needs QWEN_API_KEY to delete chats")
        return 1
    if not args.yes:
        if not _isatty():
            _err("not a terminal: pass --yes to delete without a prompt")
            return 2
        if input(f"Delete {count} chats? [y/N] ").strip().lower() not in ("y", "yes"):
            print("nothing was deleted")
            return 0
    from .errors import QwenError

    try:
        report = asyncio.run(_delete_recorded(settings, key, [r.id for r in chats]))
    except QwenError as exc:
        _err(f"error: {exc.message}")
        return 1
    CHATS.remove(report.removed)
    print(f"deleted {len(report.deleted)}, already gone {len(report.gone)}, failed {len(report.failed)}"
          + (f", skipped {len(skipped)}" if skipped else "")
          + (f", not tried {count - len(report.removed) - len(report.failed)}" if report.stopped else ""))
    for chat_id, why in report.failed.items():
        _err(f"  {chat_id}: {why}")
    if report.stopped:
        _err(f"stopped: {report.stopped}")
    return 1 if report.failed or report.stopped or skipped else 0


async def _delete_recorded(settings: Settings, key: str | None, ids: list[str]):
    from .apikey import KEYS
    from .chats import delete_chats
    from .client import make_transport

    transport = make_transport(settings)
    try:
        token = (await KEYS.access_token(key, transport)).access if key else None
        return await delete_chats(transport, ids, token=token)
    finally:
        await transport.close()


def _chats_retitle(args: argparse.Namespace, settings: Settings, key: str | None, chats: list) -> int:
    from .chat_log import CHATS, chat_title, needs_title
    from .contracts import is_chat_uuid

    if chat_title(settings.chat_title, source="x", project=None, model="") is None:
        _err("QWEN_PROXY_CHAT_TITLE is off: there is no title to set")
        return 1
    candidates = [r for r in chats if needs_title(r) and is_chat_uuid(r.id)]
    old = [r for r in candidates if r.title_source is None]
    titles = {r.id: chat_title(settings.chat_title, source=r.title_source, project=r.project, model=r.model,
                               now=r.created) for r in candidates if r.title_source is not None}
    titles = {chat_id: title for chat_id, title in titles.items() if title}
    now = time.time()
    for record in candidates:
        if record.id in titles:
            print(f"{_chat_line(record, now)}  ->  {titles[record.id]}")
    print(f"{len(titles)} chat(s) to title again")
    if old:
        print(f"skipped {len(old)} older record(s) that do not keep what was asked (made before titles were "
              "recorded); rename them on chat.qwen.ai")
    if not titles:
        return 0
    if args.dry_run:
        print("dry run: nothing was renamed")
        return 0
    if not settings.browser and not key:
        _err("error: QWEN_BROWSER=0 needs QWEN_API_KEY to rename chats")
        return 1
    if not args.yes:
        if not _isatty():
            _err("not a terminal: pass --yes to rename without a prompt")
            return 2
        if input(f"Rename {len(titles)} chats? [y/N] ").strip().lower() not in ("y", "yes"):
            print("nothing was renamed")
            return 0
    from .errors import QwenError

    try:
        report = asyncio.run(_rename_recorded(settings, key, titles))
    except QwenError as exc:
        _err(f"error: {exc.message}")
        return 1
    for chat_id in report.renamed:
        CHATS.set_title(chat_id, titles[chat_id])
    CHATS.flush_quietly()
    print(f"renamed {len(report.renamed)}, failed {len(report.failed)}"
          + (f", not tried {len(titles) - len(report.renamed) - len(report.failed)}" if report.stopped else ""))
    for chat_id, why in report.failed.items():
        _err(f"  {chat_id}: {why}")
    if report.stopped:
        _err(f"stopped: {report.stopped}")
    return 1 if report.failed or report.stopped else 0


async def _rename_recorded(settings: Settings, key: str | None, titles: dict[str, str]):
    from .apikey import KEYS
    from .chats import rename_chats
    from .client import make_transport

    transport = make_transport(settings)
    try:
        token = (await KEYS.access_token(key, transport)).access if key else None
        return await rename_chats(transport, titles, token=token)
    finally:
        await transport.close()


def _chats_forget(args: argparse.Namespace) -> int:
    from .chat_log import CHATS

    known = [r.id for r in CHATS.records()]
    ids, problems = [], 0
    for given in args.ids:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", given):
            _err(f"{given!r}: not a Qwen chat id")
            problems += 1
            continue
        matches = [given] if given in known else [i for i in known if i.startswith(given)]
        if len(matches) != 1:
            _err(f"{given}: {'matches several recorded chats' if matches else 'not a recorded chat'}")
            problems += 1
            continue
        ids.append(matches[0])
    count = CHATS.remove(ids) if ids else 0
    print(f"forgot {count} chat(s); they are still on chat.qwen.ai")
    return 1 if problems else 0


# ---------------------------------------------------------------------------
# doctor


def _doctor(args: argparse.Namespace) -> int:
    settings = settings_from_args(args)
    set_settings(settings)
    return asyncio.run(_doctor_report(settings))


async def _doctor_report(settings: Settings) -> int:
    """Print one line per finding; 1 when something is not as the README recommends. Only GETs reach Qwen."""
    from .account import AccountState, findings
    from .apikey import KEYS
    from .client import QwenClient, make_transport
    from .errors import QwenError
    from .updates import UPDATES

    problems = 0

    def say(ok: bool | None, text: str) -> None:
        nonlocal problems
        problems += ok is False
        mark = {True: "ok", False: "NO", None: "??"}[ok]
        print(f"{mark:<3} {text}")

    path = settings.config_path or config_file_path()
    say(True, f"config: {path}" + ("" if path.is_file() else " (not created; defaults in use)"))
    if settings.update_check:
        status = await UPDATES.check(settings)
        say(True if status["behind"] == 0 else None,
            UPDATES.summary() + (f"; update with: {status['command']}" if status["behind"] else ""))
    else:
        say(None, "update check: off (QWEN_PROXY_UPDATE_CHECK=off)")
    _, key = _login_of(settings)
    transport = make_transport(settings)
    try:
        try:
            if settings.browser:
                await transport.start()
            token = (await KEYS.access_token(key, transport)).access if key else None
            logged_in = await QwenClient(transport, settings=settings).logged_in(token)
        except (QwenError, OSError) as exc:
            say(False, f"{'browser' if settings.browser else 'browser-less mode'}: {getattr(exc, 'message', None) or exc}")
            return 1
        if settings.browser:
            say(True, f"browser: {settings.browser_choice or 'auto-detected'}, DevTools port 9222")
        else:
            say(True, "browser-less mode (QWEN_BROWSER=0)")
        login = "QWEN_API_KEY" if key else "the browser's login"
        say(logged_in, f"logged in ({login})" if logged_in else
            f"not logged in ({login}): log in at chat.qwen.ai (`qwen-proxy warmup`) or set a fresh QWEN_API_KEY")
        if not logged_in:
            return 1
        account = AccountState()
        await account.check(transport, token, force=True)
    finally:
        await transport.close()
    for finding in findings(account):
        say({"ok": True, "bad": False}.get(finding.state), finding.text)
    print("see README: Recommended Qwen account settings" if problems else "all as recommended")
    return 1 if problems else 0


# ---------------------------------------------------------------------------
# usage and update


def _until(iso: str | None) -> str:
    """``in 2d 4h`` until an ISO time, or ``""``."""
    from datetime import datetime

    if not iso:
        return ""
    try:
        seconds = (datetime.fromisoformat(iso) - datetime.now().astimezone()).total_seconds()
    except ValueError:
        return ""
    if seconds <= 0:
        return "now"
    minutes = int(seconds // 60)
    days, hours, mins = minutes // 1440, minutes // 60 % 24, minutes % 60
    return "in " + (f"{days}d {hours}h" if days else f"{hours}h {mins}m" if hours else f"{mins}m")


def _num(value: float | None) -> str:
    return "?" if value is None else f"{value:g}"


def usage_lines(summary: dict) -> list[str]:
    """``qwen-proxy usage``: the /v1/usage object for people."""
    lines = []
    plan = summary.get("plan")
    if plan:
        lines.append(f"plan          {plan['tier']}" + (f", expires {plan['expires']}" if plan.get("expires") else ""))
    agent = summary.get("agent")
    if agent:
        left = "?" if agent["remaining_percent"] is None else f"{agent['remaining_percent']:g}% left"
        resets = f", resets {_until(agent['resets_at'])} ({agent['resets_at']})" if agent.get("resets_at") else ""
        lines.append(f"agent limit   {left}{resets}" + (" - low" if agent.get("low") else "")
                     + "  (weekly: Qwen Code, Agent, Coder, Deep Research)")
    credits_ = summary.get("credits")
    if credits_:
        left = {True: "yes", False: "no", None: "?"}[credits_.get("any_left")]
        lines.append(f"credits       {_num(credits_.get('total'))} (subscription {_num(credits_.get('subscription'))}, "
                     f"bonus {_num(credits_.get('bonus'))}); any left: {left}")
    cards = summary.get("reset_cards")
    if cards is not None:
        lines.append(f"reset cards   {len(cards)}" + "".join(
            f"\n              {c['id']}  {c['period'] or '?'}, expires {c['expires'] or '?'}" for c in cards))
    chat = summary.get("chat") or {}
    lines.append("chat limit    " + (f"reached, back at {chat.get('recovers_at') or 'an unknown time'}"
                                    if chat.get("exhausted") else "not reached (as far as qwen-proxy has seen)"))
    for part, message in (summary.get("errors") or {}).items():
        lines.append(f"not read      {part}: {message}")
    if summary.get("updated_at"):
        lines.append(f"read at       {summary['updated_at']}")
    return lines


def _usage(args: argparse.Namespace) -> int:
    settings = settings_from_args(args)
    set_settings(settings)
    return asyncio.run(_usage_run(args, settings))


async def _usage_run(args: argparse.Namespace, settings: Settings) -> int:
    from .client import make_transport
    from .errors import QwenError
    from .usage import UsageState, login_token

    transport = make_transport(settings)
    state = UsageState()
    try:
        token = await login_token(transport, settings)
        summary = await state.read(transport, token, refresh=True)
        if args.action == "reset":
            return await _usage_reset(args, state, transport, token, summary)
        print(json.dumps(summary, indent=2, ensure_ascii=False) if args.json else "\n".join(usage_lines(summary)))
        return 0 if summary["available"] else 1
    except QwenError as exc:
        _err(f"error: {exc.message}")
        return 1
    finally:
        await transport.close()


async def _usage_reset(args: argparse.Namespace, state, transport, token: str | None, summary: dict) -> int:
    from .usage import AGENT_ONLY

    cards = summary["reset_cards"]
    if cards is None:
        _err(f"error: could not read the reset cards: {summary['errors'].get('reset_cards', 'unknown error')}")
        return 1
    for card in cards:
        print(f"reset card {card['id']}  {card['period'] or '?'}, expires {card['expires'] or '?'}")
    if not cards:
        print("the account has no reset cards")
        return 1 if args.grant_id else 0
    if args.grant_id:
        card = next((c for c in cards if c["id"] == args.grant_id), None)
        if card is None:
            _err(f"error: the account has no reset card {args.grant_id!r}")
            return 1
    elif len(cards) == 1:
        card = cards[0]
    else:
        _err("the account has several reset cards: name one, `qwen-proxy usage reset GRANT_ID`")
        return 2
    if not args.yes:
        if not _isatty():
            _err("not a terminal: pass --yes to use the reset card without a prompt")
            return 2
        question = (f"Use reset card {card['id']} ({card['period'] or '?'}, expires {card['expires'] or '?'})? "
                    "It restores the weekly Agent limit only. [y/N] ")
        answer = await asyncio.to_thread(input, question)
        if answer.strip().lower() not in ("y", "yes"):
            print("the reset card was not used")
            return 0
    result = await state.use_reset_card(transport, card["id"], token)
    agent = result["usage"].get("agent") or {}
    print(f"used reset card {card['id']}. {AGENT_ONLY}")
    if agent.get("remaining_percent") is not None:
        print(f"agent limit now {agent['remaining_percent']:g}% left")
    return 0


def _update(args: argparse.Namespace) -> int:
    from .updates import UPDATES

    settings = settings_from_args(args)
    set_settings(settings)
    if not settings.update_check:
        print("the update check is off (QWEN_PROXY_UPDATE_CHECK=off): nothing was asked")
        status = UPDATES.status(settings)
    else:
        status = asyncio.run(UPDATES.check(settings, force=args.check))
    mine = status["installed"]
    print(f"installed  qwen-proxy {mine['version']}" + (f", commit {mine['short']}" if mine["short"] else "")
          + f" ({mine['kind']})")
    latest = status["latest"]
    if latest:
        print(f"latest     {latest['short']}  {latest.get('date') or ''}  {latest.get('message') or ''}".rstrip())
    if settings.update_check:
        print(f"status     {UPDATES.summary()}")
    print(f"to update  {status['command']}")
    return 0


# ---------------------------------------------------------------------------
# code


def _code(args: argparse.Namespace) -> int:
    set_settings(settings_from_args(args))
    return asyncio.run(_code_run(args))


async def _code_run(args: argparse.Namespace, auth=None) -> int:
    from .code.auth import CodeAuth
    from .errors import QwenError

    auth = auth or CodeAuth()
    try:
        if args.action == "status":
            status = auth.status()
            if not status["logged_in"]:
                print("not logged in to Qwen Code (qwen-proxy code login)")
                return 1
            left = status["expires_in"]
            print(f"logged in to Qwen Code, plan {status['plan'] or 'unknown'}")
            print(f"access token expires {status['expires_at']}"
                  + (f" (in {left} s)" if left > 0 else " (expired; renewed at the next request)"))
            print(f"credentials {status['path']}")
            return 0
        if args.action == "logout":
            try:
                had = await auth.logout()
            except QwenError as exc:
                print(f"logged out here; revoking at auth.qwen.ai failed: {exc.message}")
                return 1
            print("logged out of Qwen Code" if had else "not logged in to Qwen Code")
            return 0

        async def show(device) -> None:
            from .code.tab import open_in_chrome

            opened = None if getattr(args, "no_browser", False) else await open_in_chrome(device.authorization_url)
            if opened == "chrome":
                print("Opened the approval page in a new Chrome window.")
            elif opened == "browser":
                print("Opened the approval page in your browser.")
            elif opened == "none":
                print("Could not open a browser; open this link yourself:")
            print(f"Open {device.authorization_url}")
            print(f"and approve the code {device.user_code} (expires in {round(device.expires_at - time.time())} s).")
            print("The browser must be signed in to chat.qwen.ai with the Plus or Pro account.")
            print("Waiting...", flush=True)

        plan = await auth.login(show)
        print(f"logged in to Qwen Code: plan {plan}")
        return 0
    except QwenError as exc:
        _err(f"error: {exc.message}")
        return 1
    finally:
        await auth.close()


def _notify_test() -> int:
    from . import phone_alert

    try:
        sent = asyncio.run(phone_alert.send(load_settings(), test=True))
    except Exception:
        # Transport exceptions may include the secret topic URL.
        sent = False
    if not sent:
        _err("Test notification failed. Check QWEN_PROXY_NTFY_URL and your connection.")
        return 1
    print("Test notification sent.")
    return 0


def _tray(args: argparse.Namespace) -> int:
    try:
        if args.action == "install":
            from .tray_install import install

            print(f"Created launcher: {install()}")
            print("Open the launcher to start the controller. Installation does not enable launch at login.")
        elif args.action == "uninstall":
            from .tray_install import uninstall

            print(f"Removed launcher: {uninstall()}")
            print("Your settings are unchanged. Quit the controller if it is still running.")
        else:
            from .tray import main

            return main()
    except (RuntimeError, OSError) as exc:
        _err(f"error: {exc}")
        return 1
    return 0


# ---------------------------------------------------------------------------
# entry point


def _split_command(argv: list[str]) -> tuple[list[str], list[str] | None]:
    """Split ``mcp add NAME -- CMD ARGS`` so the server's own flags never reach argparse."""
    if argv and argv[0] == "mcp" and "--" in argv:
        index = argv.index("--")
        return argv[:index], argv[index + 1:]
    return argv, None


def main(argv: list[str] | None = None) -> int:
    """Run the qwen-proxy command line; returns the exit code."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or (argv[0].startswith("-") and argv[0] not in ("-h", "--help", "--version")):
        argv = ["serve", *argv]
    argv, command = _split_command(argv)

    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code or 0)

    try:
        if args.command == "serve":
            return _serve(args)
        if args.command == "warmup":
            return _warmup(args)
        if args.command == "config":
            return _config(args)
        if args.command == "mcp":
            return _mcp(args, command)
        if args.command == "chats":
            return _chats(args)
        if args.command == "doctor":
            return _doctor(args)
        if args.command == "usage":
            return _usage(args)
        if args.command == "update":
            return _update(args)
        if args.command == "code":
            return _code(args)
        if args.command == "notify-test":
            return _notify_test()
        if args.command == "tray":
            return _tray(args)
        parser.print_help()
        return 2
    except UsageError as exc:
        _err(f"qwen-proxy: {exc}")
        return 2
    except ConfigError as exc:
        _err(f"error: {exc}")
        return 1
    except OSError as exc:
        if args.command not in ("chats", "doctor", "usage", "code"):
            raise
        _err(f"error: {exc}")
        return 1
