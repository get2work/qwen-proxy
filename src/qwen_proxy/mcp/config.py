"""Mcp.json reading/writing and `mcp import claude` (spec §8, §9).

Public API: ServerEntry, config_path, load_servers, save_server, remove_server, set_disabled,
expand_vars, is_self_command, ImportCandidate, claude_candidates, merge_candidates.
Extra public helpers (for the CLI's ``mcp`` subcommand): validate, entry_from_json, log_path_for,
mask_arg, mask_url, describe_target, list_lines, candidate_line, select_candidates,
probe_tools, tool_lines.

The file format is Claude Code's: ``{"mcpServers": {NAME: {...}}}``. Saves rewrite only the
keys this module manages and keep everything else, in the entry and at the top level.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from ..errors import ConfigError
from ..settings import get_settings

if TYPE_CHECKING:
    from .manager import ToolInfo

log = logging.getLogger(__name__)

TransportName = Literal["stdio", "http", "sse"]
ImportStatus = Literal["new", "self", "duplicate", "conflict", "shadowed"]

DEFAULT_TIMEOUT = 120.0
STATUS_MARKS: dict[str, str] = {"new": "+", "duplicate": "=", "conflict": "!", "self": "x", "shadowed": "x"}

_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
_HTTP_TYPES = {"http", "streamable-http", "streamable_http", "streamablehttp"}
_MANAGED_KEYS = (
    "command", "args", "env", "cwd", "url", "headers",
    "allowedTools", "autoApprove", "disabled", "timeout",
)
_TYPE_KEYS = ("type", "transport")


@dataclass
class ServerEntry:
    """One MCP server. ``extra`` holds the entry's unknown keys, written back on save."""

    name: str
    transport: TransportName
    command: str | None = None
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    cwd: str | None = None
    url: str | None = None
    headers: dict[str, str] = field(default_factory=dict)
    allowed_tools: list[str] | None = None
    auto_approve: list[str] = field(default_factory=list)
    disabled: bool = False
    timeout: float = DEFAULT_TIMEOUT
    extra: dict = field(default_factory=dict)

    def same_server(self, other: ServerEntry) -> bool:
        """Same thing to run: transport plus command+args, or URL."""
        if self.transport != other.transport:
            return False
        if self.transport == "stdio":
            return self.command == other.command and list(self.args) == list(other.args)
        return (self.url or "").rstrip("/") == (other.url or "").rstrip("/")


# ---------------------------------------------------------------------------
# Paths


def config_path(explicit: Path | None = None) -> Path:
    """``--mcp-config`` > ``QWEN_PROXY_MCP_CONFIG`` > ``~/.qwen-proxy/mcp.json``."""
    if explicit is not None:
        return Path(os.path.expanduser(str(explicit)))
    return Path(get_settings().mcp_config)


def log_path_for(path: Path) -> Path:
    """Where MCP servers' stderr goes: ``mcp-servers.log`` next to the config."""
    return path.parent / "mcp-servers.log"


# ---------------------------------------------------------------------------
# Parsing and validation


def _transport_of(name: str, raw: Mapping[str, Any]) -> TransportName:
    declared = None
    for key in _TYPE_KEYS:
        value = raw.get(key)
        if isinstance(value, str) and value.strip():
            declared = value.strip().lower()
            break
    has_url, has_command = bool(raw.get("url")), bool(raw.get("command"))
    if has_url and has_command:
        raise ConfigError(f"{name}: give either command or url, not both")
    if declared == "stdio" or (declared is None and has_command):
        if not has_command:
            raise ConfigError(f"{name}: a stdio server needs command")
        return "stdio"
    if declared == "sse" or declared in _HTTP_TYPES or (declared is None and has_url):
        if has_command:
            raise ConfigError(f"{name}: {declared or 'http'} needs url, not command")
        if not has_url:
            raise ConfigError(f"{name}: {declared} needs url")
        return "sse" if declared == "sse" else "http"
    if declared is not None:
        raise ConfigError(f"{name}: unknown type {declared!r}")
    raise ConfigError(f"{name}: needs command (stdio) or url (http/sse)")


def _str_list(name: str, key: str, value: Any) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ConfigError(f"{name}: {key} must be a list of strings")
    return list(value)


def _str_map(name: str, key: str, value: Any) -> dict[str, str]:
    if not isinstance(value, dict) or not all(isinstance(v, str) for v in value.values()):
        raise ConfigError(f"{name}: {key} must be an object of strings")
    return {str(k): v for k, v in value.items()}


def entry_from_json(name: str, raw: Any, *, approvals: bool = True) -> ServerEntry:
    """Build an entry from its JSON object. ``approvals=False`` drops autoApprove (imports)."""
    if not isinstance(raw, dict):
        raise ConfigError(f"{name}: entry must be an object")
    transport = _transport_of(name, raw)
    timeout = raw.get("timeout", DEFAULT_TIMEOUT)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise ConfigError(f"{name}: timeout must be a number of seconds")
    allowed = raw.get("allowedTools")
    disabled = raw.get("disabled", False)
    if not isinstance(disabled, bool):
        raise ConfigError(f"{name}: disabled must be true or false")
    cwd = raw.get("cwd")
    if cwd is not None and not isinstance(cwd, str):
        raise ConfigError(f"{name}: cwd must be a string")
    entry = ServerEntry(
        name=name,
        transport=transport,
        command=raw.get("command") if transport == "stdio" else None,
        args=_str_list(name, "args", raw.get("args", [])) if transport == "stdio" else [],
        env=_str_map(name, "env", raw.get("env", {})),
        cwd=cwd if transport == "stdio" else None,
        url=raw.get("url") if transport != "stdio" else None,
        headers=_str_map(name, "headers", raw.get("headers", {})) if transport != "stdio" else {},
        allowed_tools=None if allowed is None else _str_list(name, "allowedTools", allowed),
        auto_approve=_str_list(name, "autoApprove", raw.get("autoApprove", [])) if approvals else [],
        disabled=disabled,
        timeout=float(timeout),
        extra={k: v for k, v in raw.items() if k not in _MANAGED_KEYS and k not in _TYPE_KEYS},
    )
    if not approvals:
        entry.extra.pop("alwaysAllow", None)
    validate(entry)
    return entry


def validate(entry: ServerEntry) -> None:
    """Raise ConfigError when the entry cannot be run or saved as given."""
    name = entry.name
    if not name or not _NAME_RE.fullmatch(name):
        raise ConfigError(f"bad server name {name!r}: use letters, digits, '_', '-' or '.'")
    if entry.transport == "stdio":
        if not entry.command or not isinstance(entry.command, str):
            raise ConfigError(f"{name}: a stdio server needs a command")
        if entry.url:
            raise ConfigError(f"{name}: a stdio server cannot have a url")
        if entry.headers:
            raise ConfigError(f"{name}: headers apply only to http/sse servers")
    elif entry.transport in ("http", "sse"):
        if entry.command:
            raise ConfigError(f"{name}: --{entry.transport} needs a url, not a command")
        if not entry.url or not isinstance(entry.url, str):
            raise ConfigError(f"{name}: an {entry.transport} server needs a url")
        if urlsplit(entry.url).scheme not in ("http", "https") and "${" not in entry.url:
            raise ConfigError(f"{name}: url must start with http:// or https://")
        if entry.cwd or entry.args:
            raise ConfigError(f"{name}: cwd and args apply only to stdio servers")
    else:
        raise ConfigError(f"{name}: unknown transport {entry.transport!r}")
    if not isinstance(entry.timeout, (int, float)) or isinstance(entry.timeout, bool) or entry.timeout <= 0:
        raise ConfigError(f"{name}: timeout must be a positive number of seconds")
    for key, value in (("env", entry.env), ("headers", entry.headers)):
        for k, v in value.items():
            if not k or not isinstance(v, str):
                raise ConfigError(f"{name}: {key} needs KEY=VALUE strings")


def _read_doc(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return {"mcpServers": {}}
    except OSError as exc:
        raise ConfigError(f"{path}: {exc}") from None
    if not text.strip():
        return {"mcpServers": {}}
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{path}: invalid JSON ({exc})") from None
    if not isinstance(doc, dict) or not isinstance(doc.get("mcpServers"), dict):
        raise ConfigError(f'{path}: needs an "mcpServers" object')
    return doc


def load_servers(path: Path, *, errors: list[str] | None = None) -> list[ServerEntry]:
    """Every valid entry in ``path`` (no file = none). ConfigError on a bad file.

    A bad ENTRY is skipped: its message goes to ``errors`` when given, else to the log.
    """
    entries = []
    for name, raw in _read_doc(path)["mcpServers"].items():
        try:
            entries.append(entry_from_json(name, raw))
        except ConfigError as exc:
            if errors is not None:
                errors.append(str(exc))
            else:
                log.error("mcp server skipped: %s", exc)
    return entries


# ---------------------------------------------------------------------------
# Writing


def _write_doc(path: Path, doc: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".mcp-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(doc, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _type_value_kind(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    low = value.strip().lower()
    if low in _HTTP_TYPES:
        return "http"
    return low if low in ("stdio", "sse") else None


def _entry_json(entry: ServerEntry, old: Mapping[str, Any] | None) -> dict[str, Any]:
    raw: dict[str, Any] = dict(old or {})
    raw.update(entry.extra)
    for key in _MANAGED_KEYS:
        raw.pop(key, None)
    for key in _TYPE_KEYS:
        if key in raw and _type_value_kind(raw[key]) != entry.transport:
            del raw[key]
    if entry.transport == "stdio":
        raw["command"] = entry.command
        raw["args"] = list(entry.args)
        if entry.cwd:
            raw["cwd"] = entry.cwd
    else:
        if not any(key in raw for key in _TYPE_KEYS):
            raw["type"] = entry.transport
        raw["url"] = entry.url
        if entry.headers:
            raw["headers"] = dict(entry.headers)
    if entry.env:
        raw["env"] = dict(entry.env)
    if entry.allowed_tools is not None:
        raw["allowedTools"] = list(entry.allowed_tools)
    if entry.auto_approve:
        raw["autoApprove"] = list(entry.auto_approve)
    if entry.disabled:
        raw["disabled"] = True
    if entry.timeout != DEFAULT_TIMEOUT:
        raw["timeout"] = int(entry.timeout) if float(entry.timeout).is_integer() else entry.timeout
    return raw


def save_server(path: Path, entry: ServerEntry) -> None:
    """Add or replace ``entry`` atomically.

    Replacing keeps the old entry's unknown keys (and a matching type/transport) and
    every other top-level key; keys that no longer apply (``url`` on stdio) are dropped.
    """
    validate(entry)
    doc = _read_doc(path)
    servers = doc["mcpServers"]
    old = servers.get(entry.name)
    servers[entry.name] = _entry_json(entry, old if isinstance(old, dict) else None)
    _write_doc(path, doc)


def remove_server(path: Path, name: str) -> bool:
    """Remove ``name``; False if it was not there."""
    if not path.exists():
        return False
    doc = _read_doc(path)
    if name not in doc["mcpServers"]:
        return False
    del doc["mcpServers"][name]
    _write_doc(path, doc)
    return True


def set_disabled(path: Path, name: str, disabled: bool) -> bool:
    """Enable or disable ``name`` in place; False if it was not there."""
    if not path.exists():
        return False
    doc = _read_doc(path)
    raw = doc["mcpServers"].get(name)
    if not isinstance(raw, dict):
        return False
    if disabled:
        raw["disabled"] = True
    else:
        raw.pop("disabled", None)
    _write_doc(path, doc)
    return True


def set_auto_approve(path: Path, name: str, tools: Sequence[str], approve: bool) -> list[str] | None:
    """Add ``tools`` to (or remove them from) ``name``'s autoApprove in place; the new list, or None if not there."""
    if not path.exists():
        return None
    doc = _read_doc(path)
    raw = doc["mcpServers"].get(name)
    if not isinstance(raw, dict):
        return None
    current = _str_list(name, "autoApprove", raw.get("autoApprove", []))
    if approve:
        current += [t for t in dict.fromkeys(tools) if t not in current]
    else:
        current = [t for t in current if t not in tools]
    if current:
        raw["autoApprove"] = current
    else:
        raw.pop("autoApprove", None)
    _write_doc(path, doc)
    return current


# ---------------------------------------------------------------------------
# ${VAR} expansion

_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


def expand_vars(entry: ServerEntry, environ: Mapping[str, str] | None = None) -> ServerEntry:
    """Expand ``${VAR}`` / ``${VAR:-default}`` in command, args, env, cwd, url and headers.

    An unset variable without a default stays literal, with a warning.
    """
    env = os.environ if environ is None else environ
    missing: set[str] = set()

    def sub(text: str | None) -> str | None:
        if text is None:
            return None

        def one(match: re.Match[str]) -> str:
            name, default = match.group(1), match.group(2)
            if name in env:
                return env[name]
            if default is not None:
                return default
            missing.add(name)
            return match.group(0)

        return _VAR_RE.sub(one, text)

    expanded = replace(
        entry,
        command=sub(entry.command),
        args=[sub(a) or "" for a in entry.args],
        env={k: sub(v) or "" for k, v in entry.env.items()},
        cwd=sub(entry.cwd),
        url=sub(entry.url),
        headers={k: sub(v) or "" for k, v in entry.headers.items()},
    )
    for name in sorted(missing):
        log.warning("mcp server %s: ${%s} is not set; left as is", entry.name, name)
    return expanded


# ---------------------------------------------------------------------------
# Recursion guard

_SELF_PROGRAMS = {"qwen-proxy-mcp", "qwen-portal-mcp"}
_SELF_MODULES = {"qwen_proxy.mcp.server", "qwen_proxy.mcp_server", "qwen_portal.mcp_server"}
_SELF_SCRIPTS = ("qwen_proxy/mcp/server.py", "qwen_proxy/mcp_server.py", "qwen_portal/mcp_server.py")
_LAUNCHERS = {"uvx", "pipx", "npx", "bunx", "pnpx", "uv"}
_LAUNCHER_VERBS = {"run", "tool", "exec", "dlx", "x"}
_LAUNCHER_VALUE_FLAGS = {
    "--from", "--spec", "--with", "--python", "-p", "--index-url", "--extra-index-url",
    "--package", "--registry", "--cache", "--directory", "--index", "-w", "--with-editable",
}
_PY_VALUE_FLAGS = {"-X", "-W", "-Q"}


def _program(token: str) -> str:
    """A command or package token reduced to a bare program name."""
    base = re.split(r"[\\/]", token.strip().strip("\"'"))[-1].lower()
    for suffix in (".exe", ".cmd", ".bat", ".py"):
        if base.endswith(suffix):
            base = base[: -len(suffix)]
    base = re.split(r"\[|==|>=|<=|~=|!=|@", base, maxsplit=1)[0]
    return base.replace("_", "-")


def _is_python(program: str) -> bool:
    return program in ("py", "pythonw") or re.fullmatch(r"python(\d+(\.\d+)*)?w?", program) is not None


def _script_is_self(token: str) -> bool:
    norm = token.replace("\\", "/").lower()
    return any(norm.endswith(s) for s in _SELF_SCRIPTS) or _program(PurePosixPath(norm).name) in _SELF_PROGRAMS


def _python_target_is_self(args: Sequence[str]) -> bool:
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "-c":
            return False
        if arg == "-m":
            return i + 1 < len(args) and args[i + 1] in _SELF_MODULES
        if arg.startswith("-m") and len(arg) > 2:
            return arg[2:] in _SELF_MODULES
        if arg in _PY_VALUE_FLAGS:
            i += 2
            continue
        if arg.startswith("-"):
            i += 1
            continue
        return _script_is_self(arg)
    return False


def _launcher_target_is_self(args: Sequence[str]) -> bool:
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in _LAUNCHER_VERBS:
            i += 1
            continue
        if arg in _LAUNCHER_VALUE_FLAGS:
            i += 2
            continue
        if arg.startswith("-"):
            i += 1
            continue
        program = _program(arg)
        if _is_python(program):
            return _python_target_is_self(args[i + 1:])
        return program in _SELF_PROGRAMS or _script_is_self(arg)
    return False


def is_self_command(command: str, args: Sequence[str]) -> bool:
    """True when the command would run qwen-proxy-mcp (or qwen-portal-mcp) itself.

    Only what is executed is checked: the program, a launcher's package, python's
    ``-m`` module or script. Other argument values never match.
    """
    if not command:
        return False
    program = _program(command)
    if program in _SELF_PROGRAMS or _script_is_self(command):
        return True
    if _is_python(program):
        return _python_target_is_self(list(args))
    if program in _LAUNCHERS:
        return _launcher_target_is_self(list(args))
    return False


# ---------------------------------------------------------------------------
# Masking for listings

_SECRET_WORD = re.compile(
    r"(key|token|secret|passw(or)?d|pwd|auth|credential|bearer|cookie|session|signature|sig)", re.I
)
_SECRET_VALUE = re.compile(
    r"^(sk-|sk_|pk_|rk_|ghp_|gho_|ghu_|ghs_|github_pat_|glpat-|xox[abpr]-|AKIA|ASIA|eyJ|AIza|hf_|npm_)"
)


def _mask_value(value: str) -> str:
    return "***" + value[-4:] if len(value) > 12 else "***"


def mask_url(url: str) -> str:
    """The URL with a userinfo password and every query value masked."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    if not parts.scheme or not parts.netloc:
        return url
    netloc = parts.netloc
    if "@" in netloc:
        userinfo, host = netloc.rsplit("@", 1)
        user = userinfo.split(":", 1)[0]
        netloc = f"{user}:***@{host}" if ":" in userinfo else f"***@{host}"
    query = parts.query
    if query:
        pairs = parse_qsl(query, keep_blank_values=True)
        query = urlencode([(k, _mask_value(v) if v else v) for k, v in pairs], safe="*")
    return urlunsplit((parts.scheme, netloc, parts.path, query, parts.fragment))


def mask_arg(arg: str, previous: str | None = None) -> str:
    """Mask one argument when it looks secret (see :func:`describe_target`)."""
    if "://" in arg:
        return mask_url(arg)
    if previous is not None and previous.startswith("-") and "=" not in previous and _SECRET_WORD.search(previous):
        return _mask_value(arg)
    if "=" in arg:
        key, value = arg.split("=", 1)
        if value and _SECRET_WORD.search(key):
            return f"{key}={_mask_value(value)}"
        if "://" in value:
            return f"{key}={mask_url(value)}"
    if _SECRET_VALUE.match(arg):
        return _mask_value(arg)
    return arg


def describe_target(entry: ServerEntry) -> str:
    """Command line or URL for display, with secret-looking args and URL query values masked."""
    if entry.transport != "stdio":
        return mask_url(entry.url or "")
    parts = [entry.command or ""]
    previous = None
    for arg in entry.args:
        parts.append(mask_arg(arg, previous))
        previous = arg
    return " ".join(_quote(p) for p in parts)


def _quote(text: str) -> str:
    return f'"{text}"' if (" " in text or not text) else text


def list_lines(entries: Sequence[ServerEntry]) -> list[str]:
    """``mcp list`` rows: name, transport, on/off, auto-approve count, tool filter, target."""
    rows = []
    for e in entries:
        tools = "all tools" if e.allowed_tools is None else f"{len(e.allowed_tools)} allowed"
        rows.append((e.name, e.transport, "off" if e.disabled else "on", f"auto {len(e.auto_approve)}", tools,
                     describe_target(e)))
    if not rows:
        return []
    widths = [max(len(r[i]) for r in rows) for i in range(5)]
    return ["  ".join(r[i].ljust(widths[i]) for i in range(5)) + "  " + r[5] for r in rows]


# ---------------------------------------------------------------------------
# Import from Claude Code / Claude Desktop


@dataclass
class ImportCandidate:
    """One server found in a Claude config. ``source`` names the file and scope."""

    entry: ServerEntry
    source: str
    status: ImportStatus = "new"
    reason: str = ""


def _claude_json_path() -> Path:
    override = os.environ.get("CLAUDE_CONFIG_DIR")
    base = Path(os.path.expanduser(override)) if override else Path.home()
    return base / ".claude.json"


def _desktop_paths() -> list[Path]:
    home = Path.home()
    if sys.platform == "win32":
        paths = []
        appdata = os.environ.get("APPDATA")
        if appdata:
            paths.append(Path(appdata) / "Claude" / "claude_desktop_config.json")
        local = os.environ.get("LOCALAPPDATA")
        if local:
            packages = Path(local) / "Packages"
            if packages.is_dir():
                paths.extend(sorted(packages.glob("Claude_*/LocalCache/Roaming/Claude/claude_desktop_config.json")))
        return paths
    if sys.platform == "darwin":
        return [home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"]
    xdg = os.environ.get("XDG_CONFIG_HOME")
    return [(Path(xdg) if xdg else home / ".config") / "Claude" / "claude_desktop_config.json"]


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError) as exc:
        log.warning("cannot read %s: %s", path, exc)
        return None


def _servers_in(obj: Any) -> dict[str, Any]:
    servers = obj.get("mcpServers") if isinstance(obj, dict) else None
    return servers if isinstance(servers, dict) else {}


def _raw_sources(projects: Sequence[Path], cwd: Path) -> list[tuple[str, dict[str, Any]]]:
    found: list[tuple[str, dict[str, Any]]] = []
    claude = _claude_json_path()
    doc = _read_json(claude)
    if isinstance(doc, dict):
        found.append((f"{claude} (user)", _servers_in(doc)))
        project_map = doc.get("projects")
        if isinstance(project_map, dict):
            for folder, data in project_map.items():
                found.append((f"{claude} (project {folder})", _servers_in(data)))
    seen: set[str] = set()
    for folder in (cwd, *projects):
        mcp_json = Path(folder).expanduser() / ".mcp.json"
        key = os.path.normcase(str(mcp_json.resolve()))
        if key in seen:
            continue
        seen.add(key)
        found.append((str(mcp_json), _servers_in(_read_json(mcp_json))))
    for desktop in _desktop_paths():
        found.append((f"{desktop} (Claude Desktop)", _servers_in(_read_json(desktop))))
    return found


def _status_against(
    candidate: ImportCandidate, ours: Sequence[ServerEntry], earlier: Sequence[ImportCandidate]
) -> tuple[ImportStatus, str]:
    entry = candidate.entry
    if entry.transport == "stdio" and is_self_command(entry.command or "", entry.args):
        return "self", "runs qwen-proxy-mcp itself"
    for mine in ours:
        if mine.name == entry.name:
            if mine.same_server(entry):
                return "duplicate", "already configured"
            return "conflict", "a different server has this name"
    for mine in ours:
        if mine.same_server(entry):
            return "duplicate", f"already configured as {mine.name}"
    for prior in earlier:
        if prior.entry.name == entry.name:
            return "shadowed", f"same name in {prior.source}"
    return "new", ""


def claude_candidates(
    *, projects: Sequence[Path] = (), cwd: Path | None = None, path: Path | None = None
) -> list[ImportCandidate]:
    """Every server in Claude Code/Desktop configs, in source order, each with a status.

    Statuses are judged against our config at ``path`` (default :func:`config_path`)
    and the candidates before it. Claude's autoApprove/alwaysAllow are not copied.
    """
    ours = load_servers(config_path(path), errors=[])
    candidates: list[ImportCandidate] = []
    for source, servers in _raw_sources(projects, Path.cwd() if cwd is None else Path(cwd)):
        for name, raw in servers.items():
            try:
                entry = entry_from_json(name, raw, approvals=False)
            except ConfigError as exc:
                log.warning("skipped %s from %s: %s", name, source, exc)
                continue
            candidate = ImportCandidate(entry, source)
            candidate.status, candidate.reason = _status_against(candidate, ours, candidates)
            candidates.append(candidate)
    return candidates


def select_candidates(
    candidates: Sequence[ImportCandidate], names: Sequence[str] = (), *, all_new: bool = False
) -> tuple[list[ImportCandidate], list[str]]:
    """Pick candidate OBJECTS: the first new one per requested name (or every new one).

    Returns ``(chosen, problems)``; a problem names a request that cannot be imported.
    """
    chosen: list[ImportCandidate] = []
    problems: list[str] = []
    if all_new:
        chosen = [c for c in candidates if c.status == "new"]
    for name in names:
        same = [c for c in candidates if c.entry.name == name]
        new = [c for c in same if c.status == "new"]
        if new:
            if not any(c is new[0] for c in chosen):
                chosen.append(new[0])
        elif same:
            problems.append(f"{name}: {same[0].status} ({same[0].reason})")
        else:
            problems.append(f"{name}: not found in any Claude config")
    return chosen, problems


def merge_candidates(
    path: Path, candidates: Sequence[ImportCandidate], *, dry_run: bool = False
) -> list[ImportCandidate]:
    """Import the given candidate objects into ``path``, re-checking each against the file.

    Returns fresh copies with their status as of the write; those still ``new`` were
    imported (or would be, with ``dry_run``). Values are copied verbatim.
    """
    ours = load_servers(path, errors=[])
    done: list[ImportCandidate] = []
    for candidate in candidates:
        fresh = ImportCandidate(replace(candidate.entry), candidate.source)
        fresh.status, fresh.reason = _status_against(fresh, ours, [d for d in done if d.status == "new"])
        if fresh.status == "new":
            if not dry_run:
                save_server(path, fresh.entry)
            ours.append(fresh.entry)
        done.append(fresh)
    return done


def candidate_line(index: int, candidate: ImportCandidate) -> str:
    """``mcp import claude`` row: number, mark, name, target (masked), source, reason."""
    mark = STATUS_MARKS[candidate.status]
    reason = f"  [{candidate.status}: {candidate.reason}]" if candidate.reason else ""
    return f"{index:>3} {mark} {candidate.entry.name}  {describe_target(candidate.entry)}  ({candidate.source}){reason}"


# ---------------------------------------------------------------------------
# Probing


async def probe_tools(entry: ServerEntry, *, timeout: float = 20, log_path: Path | None = None
                      ) -> tuple[list[ToolInfo], str]:
    """Start ``entry`` alone and return all its tools (blocked ones too) and its state."""
    from .manager import McpManager

    manager = McpManager([replace(entry, disabled=False)], log_path=log_path, connect_timeout=timeout)
    try:
        await manager.start()
        return manager.tools(include_blocked=True), manager.report().get(entry.name, "")
    finally:
        await manager.close()


def tool_lines(tools: Sequence[ToolInfo]) -> list[str]:
    """``mcp tools`` rows: ``A`` auto-approved, ``-`` not in allowedTools, then name and description."""
    lines = []
    for tool in tools:
        flag = "-" if not tool.allowed else ("A" if tool.auto_approve else " ")
        first = (tool.description or "").strip().splitlines()[0:1]
        lines.append(f"{flag} {tool.tool}" + (f"  {first[0][:100]}" if first else ""))
    return lines
