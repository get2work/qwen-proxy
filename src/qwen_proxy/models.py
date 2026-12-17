"""Model catalog fallback and the model-id grammar; pure (spec §2.10, §3.2).

Public API: DEFAULT_MODEL, FALLBACK_MODELS, VARIANT_SUFFIXES, ModelRef, parse_model_id, expand_variants,
project_variants.

Model ids follow ``base[-suffix...][@project]``: ``-thinking``, ``-fast`` and ``-nothink`` set the
reasoning effort (``high``, ``low``, ``none``), the other suffixes pick a Qwen chat type, and ``@project``
names a Qwen project (allowed only when project header routing is on; the
server checks that).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from .contracts import DEFAULT_MODEL

__all__ = [
    "DEFAULT_MODEL",
    "FALLBACK_MODELS",
    "VARIANT_SUFFIXES",
    "ModelRef",
    "parse_model_id",
    "expand_variants",
    "project_variants",
]

# Served by /v1/models when the live catalog cannot be read (data from spec §2.10).
FALLBACK_MODELS: tuple[str, ...] = (
    "qwen4-max", "qwen3.8-max", "qwen3.7-plus", "qwen3.8-omni-flash",
    "qwen3.8-max-preview", "qwen3.7-max", "qwen3.6-plus", "qwen3.6-max-preview", "qwen3.6-27b",
    "qwen-latest-series-invite-beta-v24", "qwen-latest-series-invite-beta-v16", "qwen3.5-plus",
    "qwen3.5-omni-plus", "qwen3.6-35b-a3b", "qwen3.5-flash", "qwen3.5-max-2026-03-08", "qwen3.6-plus-preview",
    "qwen3.5-397b-a17b", "qwen3.5-122b-a10b", "qwen3.5-omni-flash", "qwen3.5-27b", "qwen3.5-35b-a3b",
    "qwen3-max-2026-01-23", "qwen-plus-2025-07-28", "qwen3-coder-plus", "qwen3-vl-plus",
    "qwen3-omni-flash-2025-12-01",
)

# Variants listed next to every base model in /v1/models.
VARIANT_SUFFIXES: tuple[str, ...] = (
    "-search", "-thinking", "-search-thinking", "-fast", "-nothink", "-web-dev", "-deep-research", "-artifacts",
    "-slides",
)

_EFFORT_SUFFIXES: dict[str, str] = {
    "-thinking": "high",
    "-fast": "low",
    "-nothink": "none",
}
_CHAT_TYPE_SUFFIXES: dict[str, str] = {
    "-deep-research": "deep_research",
    "-deepresearch": "deep_research",
    "-web-dev": "web_dev",
    "-webdev": "web_dev",
    "-full-stack": "web_dev",
    "-fullstack": "web_dev",
    "-artifacts": "artifacts",
    "-artifact": "artifacts",
    "-slides": "slides",
    "-slide": "slides",
    "-learn": "learn",
    "-travel": "travel",
    "-search": "search",
    "-image": "t2i",
    "-t2i": "t2i",
    "-video": "t2v",
    "-t2v": "t2v",
}


@dataclass(frozen=True)
class ModelRef:
    """A parsed model id. ``None`` fields mean "not set by the id"; ``project`` is ``""`` for a bare ``@``."""

    base: str
    chat_type: str | None = None
    reasoning_effort: str | None = None
    project: str | None = None


def _strip_suffix(name: str) -> tuple[str, str] | None:
    low = name.lower()
    for suffix in (*_EFFORT_SUFFIXES, *_CHAT_TYPE_SUFFIXES):
        # Never strip the whole id: "-search" alone stays a (bad) base name.
        if low.endswith(suffix) and len(name) > len(suffix):
            return name[: -len(suffix)], suffix
    return None


def parse_model_id(model: str) -> ModelRef:
    """Split ``model`` into base id, chat type, reasoning effort and project.

    The project is split off at the FIRST ``@``; suffixes are then stripped
    repeatedly from the end. When two chat-type suffixes, or two effort
    suffixes, are stacked, the outermost (last) one wins.
    """
    text = model.strip()
    project: str | None = None
    if "@" in text:
        text, project = text.split("@", 1)
        project = project.strip()
    chat_type: str | None = None
    effort: str | None = None
    while (found := _strip_suffix(text)) is not None:
        text, suffix = found
        if suffix in _EFFORT_SUFFIXES:
            if effort is None:
                effort = _EFFORT_SUFFIXES[suffix]
        elif chat_type is None:
            chat_type = _CHAT_TYPE_SUFFIXES[suffix]
    return ModelRef(base=text, chat_type=chat_type, reasoning_effort=effort, project=project)


def expand_variants(base_ids: Iterable[str]) -> list[str]:
    """Every base id followed by its :data:`VARIANT_SUFFIXES` variants, without duplicates."""
    seen: dict[str, None] = {}
    for base in base_ids:
        for model_id in (base, *(base + suffix for suffix in VARIANT_SUFFIXES)):
            seen.setdefault(model_id, None)
    return list(seen)


def project_variants(base_ids: Iterable[str], projects: Iterable[str]) -> list[str]:
    """``base@project`` plus its ``-thinking``, ``-fast`` and ``-nothink`` variants for every base id and project
    name, without duplicates.

    Only the thinking modes: every variant times every project would multiply the model list.
    """
    names = list(dict.fromkeys(p.strip() for p in projects if p and p.strip()))
    seen: dict[str, None] = {}
    for base in base_ids:
        for name in names:
            seen.setdefault(f"{base}@{name}", None)
            for suffix in _EFFORT_SUFFIXES:
                seen.setdefault(f"{base}{suffix}@{name}", None)
    return list(seen)
