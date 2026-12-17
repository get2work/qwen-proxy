"""What a harness wrote into a user message, told apart from what the person typed.

Public API: MACHINE_HEADERS, USER_HEADERS, METADATA_LINES, CONTEXT_TAGS, REQUEST_STARTS, STYLES, Block, Split,
parse_skip, parse_style, skip_patterns, split_text, request_sentence, cut_words.

Agent harnesses such as Enma Studio put context into the user's message: bracketed headers
(``[Project context updated - written by Enma ...]``, ``[Standing brief for this project]``,
``[Automatic note from the harness - not from the user]``, ``[git] ...``) with the block each one
introduces, XML-tagged context (``<project-guides>...</project-guides>``) and metadata lines
(``Local time on this machine: ...``). Chat titles skip all of it, and ``QWEN_PROXY_PROMPT_STYLE=user``
moves it into a background section. :func:`split_text` drops nothing but the header lines themselves:
every other line ends up either in the request or in a background block.

The patterns are data: extend the tuples below, or ``QWEN_PROXY_TITLE_SKIP`` at run time.
"""

from __future__ import annotations

import functools
import re
from dataclasses import dataclass, field

__all__ = [
    "MACHINE_HEADERS", "USER_HEADERS", "METADATA_LINES", "CONTEXT_TAGS", "REQUEST_STARTS", "STYLES", "Block", "Split",
    "parse_skip", "parse_style", "skip_patterns", "split_text", "request_sentence", "cut_words",
]

# The text between the brackets of a header line, matched from its start, case-insensitive: a harness wrote the
# block it introduces. Any other header of three words or more counts too.
MACHINE_HEADERS: tuple[str, ...] = (
    r"project (?:context|memory|guides?|state|notes?)\b",
    r"standing brief\b",
    r"automatic note\b",
    r"steering from\b",
    r"note from (?:the )?(?:harness|core|system|orchestrator)\b",
    r".*\bnot from the user\b",
    r".*\bwritten by\b",
    r"(?:clock|time|date|git|agents|tasks|context|memory|reminder|system|environment|env|cwd)\b",
)
# Headers that introduce what the person typed: only the header line goes (matched whole).
USER_HEADERS: tuple[str, ...] = (
    r"(?:mid-run |new |follow-up )?message from the user",
    r"from the user",
    r"user(?: message| request)?",
    r"request",
)
# Whole lines that are only metadata (matched whole, stripped, case-insensitive).
METADATA_LINES: tuple[str, ...] = (
    r"local time on this machine:.*",
    r"(?:current |local )?(?:date|time|timestamp|today)(?: is)?\s*[:=].*",
    r"\d{4}-\d{2}-\d{2}(?:[ t]\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:z|\s?[+-]\d{2}:?\d{2})?)?",
    r"\d{1,2}:\d{2}(?::\d{2})?",
    r"(?:cwd|working directory|project (?:dir|directory|folder|root))\s*:.*",
    r"(?:[a-z]:[\\/]|\\\\|/|~[\\/])\S*",
)
# XML elements outside a header's block that are context: these names, and any name with '-' or '_'.
CONTEXT_TAGS: tuple[str, ...] = (
    "context", "system", "reminder", "memory", "instructions", "env", "environment", "guides", "brief", "note", "notes",
)
# A sentence that starts with one of these words (or ends with a question mark) reads like a request.
REQUEST_STARTS: tuple[str, ...] = (
    "add", "analyze", "analyse", "build", "can", "change", "check", "clean", "compare", "continue", "convert", "could",
    "create", "debug", "delete", "describe", "design", "do", "draft", "explain", "find", "fix", "generate", "give",
    "help", "how", "i'd", "i need", "i want", "i would like", "implement", "improve", "investigate", "is", "let's",
    "list", "look", "make", "move", "optimize", "please", "port", "refactor", "remove", "rename", "replace", "review",
    "rewrite", "run", "set", "show", "summarize", "summarise", "tell", "test", "translate", "update", "use", "what",
    "when", "where", "which", "who", "why", "would", "write",
)
_REQUEST_CJK = re.compile(r"^(?:请|帮|麻烦|能否|能不能|可以|可否|怎么|怎样|如何|为什么|为何|给我|写|修|添加|解释|翻译|总结)|[吗呢]$")

STYLES = ("labeled", "user")

_HEADER = re.compile(r"[ \t]*\[([^\[\]\n]{2,160})\](?!\()[ \t]*(.*)")
_FENCE = re.compile(r"[ \t]*(`{3,}|~{3,})")
_XML_OPEN = re.compile(r"[ \t]*<([A-Za-z][\w:.-]*)(?:\s[^>]*)?>")
_LETTER = re.compile(r"[^\W\d_]")
_BLOCK_START = re.compile(r"(?:[ \t]{2,}|\t|#|[-*+][ \t]|\||>|<|\d+[.)][ \t])")
_HEADING = re.compile(r"[ \t]*#{1,6}[ \t]")


def parse_style(value: str | None) -> str:
    """``labeled`` or ``user`` (QWEN_PROXY_PROMPT_STYLE). Raises ValueError for anything else."""
    style = (value or "labeled").strip().lower()
    if style not in STYLES:
        raise ValueError(f"prompt style {value!r}: use {' or '.join(STYLES)}")
    return style


def parse_skip(text: str | None) -> tuple[re.Pattern[str], ...]:
    """Compile QWEN_PROXY_TITLE_SKIP: regexes separated by ``;;``, case-insensitive. Raises ValueError naming
    the bad one (invalid, or matching empty text, which would skip every line)."""
    compiled: list[re.Pattern[str]] = []
    for number, source in enumerate((text or "").split(";;"), 1):
        source = source.strip()
        if not source:
            continue
        try:
            pattern = re.compile(source, re.IGNORECASE)
        except re.error as exc:
            raise ValueError(f"title skip pattern {number} {source!r} is not a valid regex: {exc}") from None
        if pattern.search(""):
            raise ValueError(f"title skip pattern {number} {source!r} matches empty text, so it would skip every line")
        compiled.append(pattern)
    return tuple(compiled)


@functools.lru_cache(maxsize=8)
def skip_patterns(text: str | None) -> tuple[re.Pattern[str], ...]:
    """:func:`parse_skip`, cached; a bad value (refused when the server starts) skips nothing."""
    try:
        return parse_skip(text)
    except ValueError:
        return ()


def _any(patterns: tuple[str, ...], text: str, *, whole: bool) -> bool:
    flags = re.IGNORECASE
    return any((re.fullmatch if whole else re.match)(p, text, flags) for p in patterns)


@dataclass
class Block:
    """Machine-written text: ``label`` is its header (None for a bare XML element or metadata lines)."""

    label: str | None
    parts: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n\n".join(p.strip("\n") for p in self.parts if p.strip())


@dataclass
class Split:
    request: str
    background: list[Block]


@dataclass
class _Unit:
    kind: str  # header, fence, xml, para
    lines: list[str]
    label: str = ""
    rest: str = ""
    tag: str = ""

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


def _units(text: str) -> list[_Unit]:
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    units: list[_Unit] = []
    para: list[str] = []

    def end_para() -> None:
        if para:
            units.append(_Unit("para", para[:]))
            para.clear()

    i, n = 0, len(lines)
    while i < n:
        line = lines[i]
        if not line.strip():
            end_para()
            i += 1
            continue
        header = _HEADER.fullmatch(line)
        if header and _LETTER.search(header.group(1)):
            end_para()
            units.append(_Unit("header", [line], label=header.group(1).strip(), rest=header.group(2).strip()))
            i += 1
            continue
        fence = _FENCE.match(line)
        if fence:
            end_para()
            mark = fence.group(1)
            close = re.compile(rf"[ \t]*{re.escape(mark[0])}{{{len(mark)},}}[ \t]*")
            j = i + 1
            while j < n and not close.fullmatch(lines[j]):
                j += 1
            units.append(_Unit("fence", lines[i:j + 1]))
            i = j + 1
            continue
        opener = _XML_OPEN.match(line)
        if opener:
            tag = opener.group(1)
            end = next((j for j in range(i, n) if f"</{tag}>" in lines[j]), None)
            if end is not None:
                end_para()
                units.append(_Unit("xml", lines[i:end + 1], tag=tag))
                i = end + 1
                continue
        para.append(line)
        i += 1
    end_para()
    return units


def _header_kind(unit: _Unit, skip: tuple[re.Pattern[str], ...]) -> str:
    label = unit.label
    if _any(USER_HEADERS, label, whole=True):
        return "user"
    if (_any(MACHINE_HEADERS, label, whole=False) or len(label.split()) >= 3 or not unit.rest
            or any(p.search(unit.lines[0]) for p in skip)):
        return "machine"
    return "text"  # "[WIP] fix the build": the person's own words


def _is_metadata(line: str, skip: tuple[re.Pattern[str], ...]) -> bool:
    stripped = line.strip()
    return _any(METADATA_LINES, stripped, whole=True) or any(p.search(stripped) for p in skip)


def _block_shaped(unit: _Unit, skip: tuple[re.Pattern[str], ...]) -> bool:
    if unit.kind != "para":
        return True
    return bool(_BLOCK_START.match(unit.lines[0])) or all(_is_metadata(line, skip) for line in unit.lines)


def _introduces(unit: _Unit) -> bool:
    """The unit asks for the next one: it ends with ':' or is only a heading."""
    last = unit.lines[-1].rstrip()
    return unit.kind == "para" and (last.endswith(":") or all(_HEADING.match(line) for line in unit.lines))


def _context_tag(tag: str) -> bool:
    low = tag.lower()
    return "-" in low or "_" in low or low in CONTEXT_TAGS


def split_text(text: str, skip: tuple[re.Pattern[str], ...] = ()) -> Split:
    """The person's request and the machine-written blocks of one user message. Only header lines are left out.

    A machine header takes the rest of its line, the next paragraph, and every following unit that is
    block-shaped (a fence, an XML element, a heading, a list, a table, an indented or metadata paragraph); the
    first plain paragraph after it is the person's again. A user header (``[Mid-run message from the user]``)
    only goes itself. Outside a header's block, a context XML element and metadata lines are background too.
    """
    background: list[Block] = []
    mine: list[str] = []
    current: Block | None = None
    take_next = False
    for unit in _units(text or ""):
        if unit.kind == "header":
            kind = _header_kind(unit, skip)
            if kind == "machine":
                rest = unit.rest
                while (more := _HEADER.fullmatch(rest)) and _LETTER.search(more.group(1)):
                    rest = more.group(2).strip()  # "[Automatic note ...] [Steering from Core] text": headers in a row
                unit.rest = rest
                current = Block(unit.label, [unit.rest] if unit.rest else [])
                background.append(current)
                take_next = not unit.rest or unit.rest.endswith(":")
                continue
            current = None
            mine.append(unit.rest if kind == "user" else unit.text)
            continue
        if current is not None and (take_next or _block_shaped(unit, skip)):
            current.parts.append(unit.text)
            take_next = _introduces(unit)
            continue
        current, take_next = None, False
        if unit.kind == "xml" and _context_tag(unit.tag):
            background.append(Block(None, [unit.text]))
        elif unit.kind == "para":
            meta = [line for line in unit.lines if _is_metadata(line, skip)]
            own = [line for line in unit.lines if not _is_metadata(line, skip)]
            if meta:
                background.append(Block(None, ["\n".join(meta)]))
            if own:
                mine.append("\n".join(own))
        else:
            mine.append(unit.text)
    return Split("\n\n".join(m for m in mine if m.strip()).strip(), [b for b in background if b.text])


# ---------------------------------------------------------------------------
# The sentence a title is made of

_FENCED = re.compile(r"^[ \t]*(`{3,}|~{3,})[^\n]*\n.*?(?:^[ \t]*\1[ \t]*$|\Z)", re.MULTILINE | re.DOTALL)
_MARKDOWN = (
    (re.compile(r"!\[[^\]]*\]\([^)]*\)"), ""),                      # images
    (re.compile(r"\[([^\]]+)\]\([^)]*\)"), r"\1"),                  # links
    (re.compile(r"`([^`\n]*)`"), r"\1"),                            # inline code
    (re.compile(r"^[ \t]*#{1,6}[ \t]+", re.MULTILINE), ""),         # headings
    (re.compile(r"^[ \t]*>[ \t]?", re.MULTILINE), ""),              # quotes
    (re.compile(r"^[ \t]*(?:[-*+]|\d+[.)])[ \t]+", re.MULTILINE), ""),  # list items
    (re.compile(r"(\*\*|__|~~)(.+?)\1"), r"\2"),                    # bold, strike
    (re.compile(r"(?<![\w*])\*(?!\s)([^*\n]+?)(?<!\s)\*(?![\w*])"), r"\1"),  # *emphasis*
    (re.compile(r"(?<!\w)_(?!\s)([^_\n]+?)(?<!\s)_(?!\w)"), r"\1"),  # _emphasis_
    (re.compile(r"</?[A-Za-z][\w:.-]*(?:\s[^>]*)?/?>"), ""),         # stray tags
)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=\S)|(?<=[。！？])")


def _plain(text: str) -> str:
    text = _FENCED.sub("", text.replace("\r\n", "\n"))
    for pattern, replacement in _MARKDOWN:
        text = pattern.sub(replacement, text)
    return text


def _is_request(sentence: str) -> bool:
    text = sentence.strip()
    if text.endswith(("?", "？")) or _REQUEST_CJK.search(text):
        return True
    low = text.lower().lstrip("\"'(")
    return any(low == word or low.startswith(word + " ") or low.startswith(word + ",") for word in REQUEST_STARTS)


def cut_words(text: str, limit: int) -> str:
    """``text`` cut to ``limit`` characters with an ellipsis, at a word when one ends in the second half."""
    if len(text) <= limit:
        return text
    head = text[: limit - 1]
    space = head.rfind(" ")
    if space >= limit // 2:
        head = head[:space]
    return head.rstrip(" ,;:-") + "…"


def request_sentence(text: str, limit: int = 200) -> str:
    """The sentence of ``text`` (a request, as :func:`split_text` returns it) that reads like what the person
    asked, as plain text: markdown and code fences out, whitespace collapsed, cut at a word to ``limit``.

    Paragraphs are searched from the last (a request usually follows its context); the first sentence there
    that ends with '?' or starts like a request (:data:`REQUEST_STARTS`) wins, else the first sentence of all.
    "" when nothing is left.
    """
    paragraphs = [p for p in re.split(r"\n[ \t]*\n", _plain(text or "")) if p.strip()]
    sentences = [[" ".join(s.split()) for line in p.split("\n") for s in _SENTENCE_END.split(line) if s.strip()]
                 for p in paragraphs]
    for group in reversed(sentences):
        found = next((s for s in group if _is_request(s)), None)
        if found:
            return cut_words(found, limit)
    first = next((s for group in sentences for s in group), "")
    return cut_words(first, limit)
