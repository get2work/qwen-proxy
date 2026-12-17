"""Qwen-proxy config import-portal (spec §16).

Public API: ImportReport, import_portal, portal_hint.

A one-time import from ``~/.qwen-portal`` rather than a silent fallback, so every
value has exactly one source. The old files are never modified or deleted.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values

from .settings import config_dir, config_file_path

_OLD_PREFIX = "QWEN_PORTAL_"
_NEW_PREFIX = "QWEN_PROXY_"
# Only meaningful as an environment variable; inside a config file it does nothing.
_NOT_COPIED = {"QWEN_PORTAL_CONFIG"}


@dataclass
class ImportReport:
    """What ``import_portal`` did (or would do, on a dry run)."""

    copied: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    mcp: list[str] = field(default_factory=list)


def portal_dir() -> Path:
    return Path.home() / ".qwen-portal"


def _new_key(key: str) -> str:
    return _NEW_PREFIX + key[len(_OLD_PREFIX):] if key.startswith(_OLD_PREFIX) else key


def portal_hint() -> str | None:
    """The one-line startup hint when qwen-portal settings exist and qwen-proxy has none."""
    old = portal_dir()
    if not ((old / "config.env").is_file() or (old / "mcp.json").is_file()):
        return None
    if config_file_path().is_file() or (config_dir() / "mcp.json").is_file():
        return None
    return f"found qwen-portal settings in {old}; run `qwen-proxy config import-portal` to copy them"


def _import_config(old: Path, report: ImportReport, *, dry_run: bool, overwrite: bool) -> None:
    from .settings_store import _rewrite, stored_values

    if not old.is_file():
        return
    target = config_file_path()
    existing = stored_values(target)
    updates: dict[str, str | None] = {}
    for key, value in dotenv_values(old, interpolate=False).items():
        if value is None:
            continue
        if key in _NOT_COPIED:
            report.skipped.append(f"{key} (not used in a config file)")
            continue
        new = _new_key(key)
        if new in existing and not overwrite:
            report.skipped.append(f"{new} (already set)")
            continue
        updates[new] = value
        report.copied.append(new if new == key else f"{new} (was {key})")
    if updates and not dry_run:
        _rewrite(target, updates)


def _import_mcp(old: Path, report: ImportReport, *, dry_run: bool) -> None:
    from .mcp import config as mcp_config

    if not old.is_file():
        return
    entries = mcp_config.load_servers(old)
    target = mcp_config.config_path()
    is_self = [
        e.transport == "stdio" and bool(e.command) and mcp_config.is_self_command(e.command, e.args)
        for e in entries
    ]
    if not target.exists() and not any(is_self):
        # Verbatim copy keeps keys the parser does not model.
        if not dry_run:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(old, target)
        report.mcp.extend(f"{e.name}: copied" for e in entries)
        return
    candidates = [
        mcp_config.ImportCandidate(entry=e, source=str(old), status="self" if s else "new")
        for e, s in zip(entries, is_self)
    ]
    for result in mcp_config.merge_candidates(target, candidates, dry_run=dry_run):
        report.mcp.append(f"{result.entry.name}: {result.status}")


def import_portal(*, dry_run: bool = False, overwrite: bool = False) -> ImportReport:
    """Copy ``~/.qwen-portal/config.env`` (renaming ``QWEN_PORTAL_*``) and merge its ``mcp.json``.

    Keys already in the qwen-proxy config are kept unless ``overwrite``. Raises
    ConfigError for an unreadable old mcp.json.
    """
    old = portal_dir()
    report = ImportReport()
    _import_mcp(old / "mcp.json", report, dry_run=dry_run)
    _import_config(old / "config.env", report, dry_run=dry_run, overwrite=overwrite)
    return report
