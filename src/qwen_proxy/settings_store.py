"""Config.env editing, quoting, masking and listing (spec §7).

Public API: quote_value, mask, set_value, set_values, unset_value, list_lines.

Values are stored as ``KEY='value'`` so python-dotenv reads them back exactly
(Windows paths, quotes and a trailing backslash included). The file is rewritten
in place: other lines and comments are kept, and the write is atomic.
"""

from __future__ import annotations

import os
import re
import tempfile
from collections.abc import Mapping
from pathlib import Path

from dotenv import dotenv_values

from .errors import ConfigError
from .settings import (
    KEY_PATTERN,
    SETTINGS,
    SPECS_BY_KEY,
    check_value,
    config_file_path,
    find_dotenv_file,
    format_value,
    layer_has_value,
    parse_value,
    read_layers,
)

_SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSWORD")
_ASSIGNMENT = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")
_HEADER = (
    "# qwen-proxy settings, written by `qwen-proxy config set KEY VALUE`.\n"
    "# Precedence: command-line flags > environment > .env > this file > defaults.\n"
)


def quote_value(value: str) -> str:
    """``value`` single-quoted for a dotenv file.

    python-dotenv unescapes only ``\\\\`` and ``\\'`` inside single quotes, so a
    backslash is doubled only where it would otherwise be read as one of those
    (before ``\\``, ``'`` or the closing quote).
    """
    out: list[str] = []
    for i, ch in enumerate(value):
        if ch == "'":
            out.append("\\'")
        elif ch == "\\":
            nxt = value[i + 1] if i + 1 < len(value) else None
            out.append("\\\\" if nxt in (None, "\\", "'") else "\\")
        else:
            out.append(ch)
    return "'" + "".join(out) + "'"


def is_secret(key: str) -> bool:
    """Whether KEY's value must be masked when shown."""
    spec = SPECS_BY_KEY.get(key)
    return bool(spec and spec.is_secret) or bool(_SECRET_NAME.search(key.upper()))


def mask(key: str, value: str) -> str:
    """``value`` as shown to the user: secrets become ``***`` (+ last 4 chars when longer than 12; never of a
    password or ntfy topic)."""
    if value and key.upper() == "QWEN_PROXY_NTFY_URL":
        return "***"
    # Hand-edited settings can contain credentials that config set would refuse.
    if value and key.startswith(("QWEN_PROXY_MLX_", "QWEN_PROXY_NTFY_")) and key in SPECS_BY_KEY:
        spec = SPECS_BY_KEY[key]
        try:
            check_value(spec, parse_value(spec, value))
        except ConfigError:
            return "***"
    if not value or not is_secret(key):
        return value
    return "***" + value[-4:] if len(value) > 12 and "PASSWORD" not in key.upper() else "***"


def _normalize_key(key: str) -> str:
    key = key.strip().upper()
    if not KEY_PATTERN.fullmatch(key):
        raise ConfigError(f"invalid key {key!r}: use letters, digits and _ (not starting with a digit)")
    return key


def _stored_form(key: str, value: str, *, force: bool) -> str:
    if "\n" in value or "\r" in value:
        raise ConfigError(f"{key}: value must be one line")
    spec = SPECS_BY_KEY.get(key)
    if spec is None:
        if not force:
            raise ConfigError(f"unknown setting {key} (use --force to store it anyway)")
        return value
    parsed = parse_value(spec, value)
    check_value(spec, parsed)
    # Paths keep what the user typed (``~`` and separators), so the file stays portable.
    return value.strip() if spec.kind == "path" else format_value(spec, parsed)


def _read_lines(path: Path) -> list[str]:
    if not path.is_file():
        return []
    return path.read_text(encoding="utf-8").splitlines()


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _rewrite(path: Path, updates: Mapping[str, str | None]) -> set[str]:
    """Set (str) or remove (None) keys in ``path``; returns the keys that were present before."""
    lines = _read_lines(path)
    created = not path.is_file()
    present: set[str] = set()
    out: list[str] = []
    for line in lines:
        match = _ASSIGNMENT.match(line)
        key = match.group(1) if match else None
        if key is None or key not in updates:
            out.append(line)
            continue
        if key in present:
            continue  # a duplicate assignment would shadow the one we write
        present.add(key)
        value = updates[key]
        if value is not None:
            out.append(f"{key}={quote_value(value)}")
    for key, value in updates.items():
        if key not in present and value is not None:
            out.append(f"{key}={quote_value(value)}")
    text = "\n".join(out) + "\n" if out else ""
    _write_atomic(path, (_HEADER if created else "") + text)
    return present


def _override_note(key: str, path: Path) -> str | None:
    """A note when a source above the config file (env, .env) also sets KEY."""
    if layer_has_value(key, os.environ.get(key)):
        return f"note: {key} is also set in the environment, which wins over {path}"
    dotenv_path = find_dotenv_file()
    if dotenv_path is not None and dotenv_path.resolve() != path.resolve():
        if layer_has_value(key, dotenv_values(dotenv_path).get(key)):
            return f"note: {key} is also set in {dotenv_path}, which wins over {path}"
    return None


def set_value(key: str, value: str, *, force: bool = False, path: Path | None = None) -> str | None:
    """Validate and store KEY=value in the config file. Returns an override note, if any.

    Raises ConfigError for a bad key, an unknown key without ``force``, or a bad value.
    """
    key = _normalize_key(key)
    stored = _stored_form(key, value, force=force)
    target = path if path is not None else config_file_path()
    _rewrite(target, {key: stored})
    return _override_note(key, target)


def set_values(updates: Mapping[str, str | None], *, path: Path | None = None) -> list[str]:
    """Store (str) or remove (None) several known settings in one write, after every value is validated
    as ``set_value`` does; nothing is written when one is bad. Returns the override notes."""
    target = path if path is not None else config_file_path()
    stored: dict[str, str | None] = {}
    for key, value in updates.items():
        key = _normalize_key(key)
        stored[key] = None if value is None else _stored_form(key, value, force=False)
    if not stored or (not target.is_file() and all(v is None for v in stored.values())):
        return []
    _rewrite(target, stored)
    return [note for key in stored if (note := _override_note(key, target))]


def unset_value(key: str, *, path: Path | None = None) -> bool:
    """Remove KEY from the config file. Returns False if it was not stored."""
    key = _normalize_key(key)
    target = path if path is not None else config_file_path()
    if not target.is_file():
        return False
    return key in _rewrite(target, {key: None})


def stored_values(path: Path | None = None) -> dict[str, str]:
    """Every key stored in the config file (known or not), uninterpolated."""
    target = path if path is not None else config_file_path()
    if not target.is_file():
        return {}
    return {k: v for k, v in dotenv_values(target, interpolate=False).items() if v is not None}


def list_lines(*, all_keys: bool = False) -> list[str]:
    """``config list``: stored ``KEY=value`` lines, or with ``all_keys`` every known
    setting as ``KEY  value  [source]``. Secrets are masked."""
    if not all_keys:
        return [f"{key}={mask(key, value)}" for key, value in stored_values().items()]
    layers = read_layers()
    width = max(len(spec.key) for spec in SETTINGS)
    lines = []
    for spec in SETTINGS:
        raw, source = layers.winner(spec.key)
        if raw is None:
            raw = format_value(spec, spec.default_value())
        lines.append(f"{spec.key:<{width}}  {mask(spec.key, raw) or '-'}  [{source}]")
    return lines
