"""The qwen-proxy command: serve (default), config, mcp, warmup (spec §8).

Public API: main, pick_port, settings_from_args.

``qwen-proxy`` with no subcommand (or only flags) runs the headless server.
Per-run flags become the highest settings layer for this process only.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import socket
import sys
from collections.abc import Sequence
from pathlib import Path

from . import __version__
from .contracts import DEFAULT_MODEL
from .errors import ConfigError
from .settings import Settings, config_file_path, legacy_env_vars, load_settings, set_settings

SERVER_APP = "qwen_proxy.server.app:app"
PORT_SEARCH = 100
_COMMANDS = ("serve", "config", "mcp", "warmup")
_LOG_LEVELS = ("critical", "error", "warning", "info", "debug", "trace")
_ENDPOINTS = (
    "/v1/chat/completions", "/v1/completions", "/v1/models", "/v1/embeddings",
    "/v1/images/generations", "/v1/images/edits", "/v1/videos/generations",
    "/v1/audio/speech", "/v1/audio/voices", "/health",
)


class UsageError(Exception):
    """Bad command-line usage that argparse cannot express (exit code 2)."""


def _err(message: str) -> None:
    print(message, file=sys.stderr)


def _isatty() -> bool:
    return sys.stdin.isatty()


# ---------------------------------------------------------------------------
# Parser


def _add_run_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--host", help="address to bind (QWEN_HOST)")
    parser.add_argument("--port", type=int, help="port; used as is, no fallback (QWEN_PORT)")
    parser.add_argument("--log-level", choices=_LOG_LEVELS, help="uvicorn and app log level")
    parser.add_argument("--no-captcha-sound", action="store_true", help="no beep while a captcha waits")
    parser.add_argument("--no-captcha-focus", action="store_true", help="do not bring Chrome to the front for a captcha")
    parser.add_argument("--project", help="default Qwen project name for this run (clears QWEN_PROJECT_ID)")
    parser.add_argument("--project-id", help="pinned project id for this run (clears QWEN_PROJECT)")
    parser.add_argument("--project-from-prompt", action=argparse.BooleanOptionalAction, default=None,
                        help="read 'project directory:' from the system prompt")
    parser.add_argument("--project-header", action=argparse.BooleanOptionalAction, default=None,
                        help="allow X-Qwen-Project and model@project")
    parser.add_argument("--projects-allowed", metavar="A,B", help="project names that requests may create")
    parser.add_argument("--project-map", metavar="'DIR=NAME;...'", help="directory to project name")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="qwen-proxy", description="Headless, OpenAI-compatible local proxy to chat.qwen.ai.")
    parser.add_argument("--version", action="version", version=f"qwen-proxy {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="{serve,config,mcp,warmup}")

    _add_run_flags(sub.add_parser("serve", help="run the server (the default)"))
    sub.add_parser("warmup", help="open Chrome at chat.qwen.ai to log in or finish a captcha")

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
    msub = mcp.add_subparsers(dest="action", metavar="{list,add,remove,enable,disable,tools,path,import}", required=True)
    msub.add_parser("list", help="list servers")
    madd = msub.add_parser("add", help="add or replace a server: NAME -- CMD ARGS... | NAME --url URL")
    madd.add_argument("name")
    madd.add_argument("--env", action="append", default=[], metavar="K=V")
    madd.add_argument("--timeout", type=float)
    madd.add_argument("--disabled", action="store_true")
    madd.add_argument("--url")
    madd.add_argument("--header", action="append", default=[], metavar="K=V")
    madd.add_argument("--sse", action="store_true", help="legacy HTTP+SSE instead of streamable HTTP")
    for name in ("remove", "enable", "disable"):
        msub.add_parser(name, help=f"{name} a server").add_argument("name")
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
        "QWEN_PORT": None if port is None else str(port),
        "QWEN_PROJECT": project,
        "QWEN_PROJECT_ID": project_id,
        "QWEN_PROJECT_FROM_PROMPT": _bool_flag(flag("project_from_prompt")),
        "QWEN_PROJECT_HEADER": _bool_flag(flag("project_header")),
        "QWEN_PROJECTS_ALLOWED": flag("projects_allowed"),
        "QWEN_PROJECT_MAP": flag("project_map"),
        "QWEN_PROXY_CAPTCHA_SOUND": "0" if flag("no_captcha_sound") else None,
        "QWEN_PROXY_CAPTCHA_FOCUS": "0" if flag("no_captcha_focus") else None,
    }
    settings = load_settings(flags)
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


def _display_url(settings: Settings) -> str:
    if settings.public_url:
        return settings.public_url.rstrip("/")
    host = settings.host
    if host in ("", "0.0.0.0", "::"):
        host = "127.0.0.1"
    elif ":" in host:
        host = f"[{host}]"
    return f"http://{host}:{settings.port}"


def _banner(settings: Settings) -> str:
    base = _display_url(settings)
    transport = "Chrome (DevTools)" if settings.browser else "HTTP (no browser)"
    lines = [
        f"qwen-proxy {__version__} - {transport} transport",
        f"  base URL   {base}/v1",
        f"  endpoints  {'  '.join(_ENDPOINTS[:4])}",
        f"             {'  '.join(_ENDPOINTS[4:7])}",
        f"             {'  '.join(_ENDPOINTS[7:])}",
        f"  model      {DEFAULT_MODEL}",
    ]
    if settings.project_id or settings.project:
        lines.append(f"  project    {settings.project_id or settings.project}")
    return "\n".join(lines)


def _serve(args: argparse.Namespace) -> int:
    settings = settings_from_args(args)
    from .migrate import portal_hint

    hint = portal_hint()
    if hint:
        _err(hint)
    explicit = settings.source_of("QWEN_PORT") != "default"
    port = pick_port(settings.host, settings.port, explicit=explicit)
    if port != settings.port:
        _err(f"port {settings.port} is busy; using {port}")
        settings.port = port
    if not settings.browser and not settings.effective_api_key:
        _err("note: QWEN_BROWSER=0 without QWEN_API_KEY: every request must carry an API key")
    set_settings(settings)

    log_level = getattr(args, "log_level", None) or ("debug" if settings.debug else "info")
    logging.basicConfig(
        level=logging.DEBUG if log_level == "trace" else log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    print(_banner(settings), flush=True)

    import uvicorn

    try:
        uvicorn.run(SERVER_APP, host=settings.host, port=port, log_level=log_level)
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
    entry = mcp_config.ServerEntry(**fields)
    existed = path.exists() and any(e.name == args.name for e in mcp_config.load_servers(path))
    mcp_config.save_server(path, entry)
    print(f"{'replaced' if existed else 'added'} {args.name} ({entry.transport}) in {path}")
    return 0


def _mcp_tools(args: argparse.Namespace, path: Path, mcp_config) -> int:
    entry = next((e for e in mcp_config.load_servers(path, errors=[]) if e.name == args.name), None)
    if entry is None:
        _err(f"no MCP server named {args.name!r} in {path}")
        return 1
    probe = mcp_config.probe_tools(entry, timeout=args.timeout, log_path=mcp_config.log_path_for(path))
    try:
        # The manager has its own connect timeout; this one also bounds a hung close.
        tools, state = asyncio.run(asyncio.wait_for(probe, args.timeout + 15))
    except asyncio.TimeoutError:
        _err(f"{args.name}: no answer within {args.timeout:g}s")
        return 1
    if not tools:
        _err(f"{args.name}: {state or 'no tools'}")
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

    for old, new in legacy_env_vars():
        _err(f"warning: {old} is no longer read; rename it to {new}")
    try:
        if args.command == "serve":
            return _serve(args)
        if args.command == "warmup":
            return _warmup(args)
        if args.command == "config":
            return _config(args)
        if args.command == "mcp":
            return _mcp(args, command)
        parser.print_help()
        return 2
    except UsageError as exc:
        _err(f"qwen-proxy: {exc}")
        return 2
    except ConfigError as exc:
        _err(f"error: {exc}")
        return 1
