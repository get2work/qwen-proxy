"""Context windows and output limits for ``/v1/models`` and chat reuse; no network.

Public API: ModelLimits, DEFAULT_CONTEXT, BUILTIN_LIMITS, LIVE, LiveModels, live_entries, entry_for,
context_for, model_card, parse_overrides, overrides_from, largest_context, reuse_limit, prompt_cap, prompt_chars.

:data:`LIVE` holds the last live list ``client.fetch_models`` read; everything else is pure.

Qwen's ``GET /api/v2/models/`` puts the limits in ``info.meta``: ``max_context_length``,
``max_generation_length``, ``max_thinking_generation_length`` and
``max_summary_generation_length`` (tokens), next to ``capabilities`` and ``modality``.
Clients read different names for the same number, so a card carries all the common ones.

Precedence: an override for the exact id or its base > the live entry > the built-in table >
the ``*`` override > :data:`DEFAULT_CONTEXT`. ``*`` only replaces the default, so it never
hides a real number.
"""

from __future__ import annotations

import re
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from .contracts import JsonDict
from .models import parse_model_id

__all__ = [
    "ModelLimits",
    "DEFAULT_CONTEXT",
    "BUILTIN_LIMITS",
    "live_entries",
    "entry_for",
    "context_for",
    "model_card",
    "parse_overrides",
    "overrides_from",
    "largest_context",
    "reuse_limit",
    "prompt_cap",
    "prompt_chars",
    "LIVE",
    "LiveModels",
]

# Every Qwen3+ chat model on chat.qwen.ai takes at least this; clients compact early rather than overflow.
DEFAULT_CONTEXT = 131_072

WILDCARD = "*"
# Text of about a token per character: anything but ASCII (Chinese, ...), numbers and hex (a digit is a token), base64.
_DENSE = re.compile(r"[^\x00-\x7f]+|[A-Za-z0-9+/=_-]{40,}|[A-Za-z]{0,8}[0-9][A-Za-z0-9]*")
# Chat reuse leaves room for the answer and for the prompt the proxy adds (tool definitions, system).
REUSE_OUTPUT_DEFAULT = 32_000
REUSE_MARGIN = 82_000
REUSE_CHARS_PER_TOKEN = 2      # prose and code average 3-4; 2 still leaves room
REUSE_FLOOR = 100_000
REUSE_UNKNOWN = 400_000        # a model whose window is unknown: every chat.qwen.ai model takes this much


@dataclass(frozen=True)
class ModelLimits:
    """Token limits of one model. ``source`` is ``override``, ``live``, ``builtin`` or ``default``;
    ``max_output`` (the answer, not the thinking) is ``None`` when unknown."""

    context: int
    max_output: int | None
    source: str


# The logged-in live list of 2026-12-17 (tests/fixtures/models/live_models.json). The other
# FALLBACK_MODELS ids were not in it and get the default.
BUILTIN_LIMITS: dict[str, ModelLimits] = {
    "qwen4-max": ModelLimits(1_000_000, 131_072, "builtin"),
    "qwen3.8-max": ModelLimits(1_000_000, 131_072, "builtin"),
    "qwen3.8-omni-flash": ModelLimits(1_000_000, 131_076, "builtin"),
    "qwen3.7-max": ModelLimits(1_000_000, 65_536, "builtin"),
    "qwen3.7-plus": ModelLimits(1_000_000, 65_536, "builtin"),
    "qwen3.5-omni-plus": ModelLimits(262_144, 65_536, "builtin"),
}

_SIZE = re.compile(r"(\d[\d_]*)\s*([km]?)", re.IGNORECASE)
_SCALE = {"": 1, "k": 1_000, "m": 1_000_000}


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and value > 0:
        return int(value)
    if isinstance(value, str) and value.strip().isdigit() and int(value) > 0:
        return int(value)
    return None


def _meta(entry: Mapping[str, Any] | None) -> Mapping[str, Any]:
    info = entry.get("info") if isinstance(entry, Mapping) else None
    meta = info.get("meta") if isinstance(info, Mapping) else None
    return meta if isinstance(meta, Mapping) else {}


def live_entries(answer: Any) -> dict[str, JsonDict]:
    """The models of a live list by id: ``answer`` is the raw ``/api/v2/models/`` answer, its
    ``data``, the item list, or an already built mapping. Anything else gives ``{}``."""
    data: Any = answer
    for _ in range(2):  # {"data": {"data": [...]}} or {"data": [...]}
        if isinstance(data, Mapping) and "data" in data:
            data = data["data"]
    if isinstance(data, Mapping):
        return {str(k): v for k, v in data.items() if isinstance(v, Mapping)}
    if not isinstance(data, list):
        return {}
    return {str(item["id"]): item for item in data if isinstance(item, Mapping) and item.get("id")}


def entry_for(model_id: str, entries: Mapping[str, JsonDict] | None) -> JsonDict | None:
    """The live entry of ``model_id`` or of its base model (variants and ``@project`` stripped)."""
    if not entries:
        return None
    for key in _keys(model_id):
        if key in entries:
            return entries[key]
        for name, entry in entries.items():
            if name.lower() == key.lower():
                return entry
    return None


def _keys(model_id: str) -> list[str]:
    text = model_id.strip()
    base = parse_model_id(text).base
    return [text] if base == text else [text, base]


def _override(model_id: str, overrides: Mapping[str, int] | None) -> int | None:
    if not overrides:
        return None
    lowered = {k.lower(): v for k, v in overrides.items()}
    for key in _keys(model_id):
        if key.lower() in lowered:
            return lowered[key.lower()]
    return None


def _live_limits(entry: Mapping[str, Any] | None) -> ModelLimits | None:
    meta = _meta(entry)
    context = _positive_int(meta.get("max_context_length"))
    if context is None:
        return None
    output = _positive_int(meta.get("max_generation_length")) or _positive_int(meta.get("max_summary_generation_length"))
    return ModelLimits(context, output, "live")


def context_for(
    model_id: str, live: Mapping[str, Any] | None, *, overrides: Mapping[str, int] | None = None,
) -> ModelLimits:
    """Limits of ``model_id`` (any variant); ``live`` is that model's live entry (see :func:`entry_for`) or ``None``."""
    found = _live_limits(live)
    if found is None:
        found = next((BUILTIN_LIMITS[k.lower()] for k in _keys(model_id) if k.lower() in BUILTIN_LIMITS), None)
    forced = _override(model_id, overrides)
    if forced is not None:
        return ModelLimits(forced, found.max_output if found else None, "override")
    if found is not None:
        return found
    default = _override(WILDCARD, overrides)
    return ModelLimits(default or DEFAULT_CONTEXT, None, "override" if default else "default")


def _capabilities(meta: Mapping[str, Any]) -> dict[str, bool] | None:
    caps = meta.get("capabilities")
    if not isinstance(caps, Mapping):
        return None
    return {str(k): v for k, v in caps.items() if isinstance(v, bool)} or None


def model_card(
    model_id: str,
    live_entry: Mapping[str, Any] | None,
    *,
    overrides: Mapping[str, int] | None = None,
    created: int = 0,
    owned_by: str = "qwen-proxy",
) -> JsonDict:
    """The OpenAI model object for ``model_id`` with its context window under every common name."""
    limits = context_for(model_id, live_entry, overrides=overrides)
    card: JsonDict = {
        "id": model_id,
        "object": "model",
        "created": created,
        "owned_by": owned_by,
        "context_length": limits.context,        # OpenRouter, Enma-style clients
        "context_window": limits.context,
        "max_context_length": limits.context,    # LM Studio, Qwen's own name
        "max_input_tokens": limits.context,      # LiteLLM
        "top_provider": {"context_length": limits.context, "max_completion_tokens": limits.max_output},
        "context_source": limits.source,
    }
    if limits.max_output is not None:
        card["max_output_tokens"] = limits.max_output
        card["max_completion_tokens"] = limits.max_output
    meta = _meta(live_entry)
    caps = _capabilities(meta)
    if caps:
        card["capabilities"] = caps
    modality = meta.get("modality")
    if isinstance(modality, list) and modality:
        card["architecture"] = {"input_modalities": [str(m) for m in modality], "output_modalities": ["text"]}
    return card


def parse_overrides(text: str | None) -> dict[str, int]:
    """Parse ``QWEN_PROXY_CONTEXT_LENGTH``: ``id=tokens`` pairs split by ``;``, ``,`` or newlines.

    ``*`` sets the default for models with no known limit. Sizes may use ``_`` and a ``k`` or ``m``
    suffix (``200k``, ``1m``). Raises ``ValueError`` naming the bad pair.
    """
    result: dict[str, int] = {}
    for pair in re.split(r"[;,\n]+", text or ""):
        pair = pair.strip()
        if not pair:
            continue
        name, sep, size = pair.partition("=")
        match = _SIZE.fullmatch(size.strip())
        if not sep or not name.strip() or match is None:
            raise ValueError(f"bad context length {pair!r}: use model=tokens, e.g. qwen4-max=962000;*=200000")
        tokens = int(match.group(1).replace("_", "")) * _SCALE[match.group(2).lower()]
        if tokens <= 0:
            raise ValueError(f"bad context length {pair!r}: the size must be positive")
        result[name.strip()] = tokens
    return result


def overrides_from(settings: Any) -> dict[str, int]:
    """``QWEN_PROXY_CONTEXT_LENGTH`` of ``settings``, parsed; a bad value counts as none (the server
    logs it at start)."""
    try:
        return parse_overrides(getattr(settings, "context_length", "") or "")
    except ValueError:
        return {}


def reuse_limit(model_id: str, live_entry: Mapping[str, Any] | None, *, overrides: Mapping[str, int] | None = None) -> int:
    """The largest chat, in characters, that may be continued with ``model_id``.

    For a known window (live, built-in or overridden): the context, less the answer (``max_output``,
    else 32 000) and an 82 000-token margin for the prompt, at :data:`REUSE_CHARS_PER_TOKEN`
    characters per token, and never below :data:`REUSE_FLOOR`. For an unknown window,
    :data:`REUSE_UNKNOWN`. The caller takes the smaller of this and ``QWEN_REUSE_MAX_CHARS``.
    """
    limits = context_for(model_id, live_entry, overrides=overrides)
    if limits.source == "default":
        return REUSE_UNKNOWN
    tokens = limits.context - (limits.max_output or REUSE_OUTPUT_DEFAULT) - REUSE_MARGIN
    return max(REUSE_FLOOR, REUSE_CHARS_PER_TOKEN * tokens)


def prompt_cap(model_id: str, live: LiveModels, settings: Any) -> int:
    """The most of :func:`prompt_chars` sent to ``model_id`` in one chat: the size at which a chat is left
    (:func:`reuse_limit`), not QWEN_REUSE_MAX_CHARS, which is only a preference.
    It comes from the context window: nothing shows that Qwen takes ONE prompt that long (1.57 million characters
    for qwen4-max), it was never tried. One that Qwen refuses is a 502 ``upstream_error`` with its words."""
    return reuse_limit(model_id, live.entry(model_id), overrides=overrides_from(settings))


def prompt_chars(text: str) -> int:
    """The length of ``text`` in the characters :func:`reuse_limit` counts, :data:`REUSE_CHARS_PER_TOKEN` to a token:
    dense text counts double. An estimate on the safe side for most text; Qwen's tokenizer is not here to ask."""
    return 2 * len(text) - len(_DENSE.sub("", text))


class LiveModels:
    """The last non-empty live model list (raw items by id), kept for the process."""

    def __init__(self) -> None:
        self._entries: dict[str, JsonDict] = {}
        self.fetched: float | None = None

    def remember(self, answer: Any) -> None:
        entries = live_entries(answer)
        if entries:
            self._entries = entries
            self.fetched = time.time()

    def entries(self) -> dict[str, JsonDict]:
        return dict(self._entries)

    def entry(self, model_id: str) -> JsonDict | None:
        return entry_for(model_id, self._entries)

    def clear(self) -> None:
        self._entries = {}
        self.fetched = None


LIVE = LiveModels()


def largest_context(live: Any, *, overrides: Mapping[str, int] | None = None) -> tuple[str, int]:
    """The model with the largest context window in the live list (any form :func:`live_entries`
    takes), or in the built-in table when the list is missing or empty. Ties keep the first."""
    entries = live_entries(live)
    ids: Iterable[str] = entries or BUILTIN_LIMITS
    best = ("", 0)
    for model_id in ids:
        tokens = context_for(model_id, entries.get(model_id), overrides=overrides).context
        if tokens > best[1]:
            best = (model_id, tokens)
    return best
