"""Detect ordinary refusals at the start of an answer (English and Chinese); pure.

Public API: REFUSAL_HOLD_CHARS, OPENING_CHARS, PHRASE_WITHIN, SHORT_ANSWER, DETECT_MODES, RefusalMatch,
looks_like_refusal, decide_early, parse_patterns, parse_detect.

A refusal OPENS the reply ("I can't help with that.", "抱歉，我无法提供……"). Only the
first :data:`OPENING_CHARS` characters of the answer are read, after markdown and
whitespace are stripped, and the phrase must start within :data:`PHRASE_WITHIN` of them.
It is NOT a refusal when:

* the answer opens with code, JSON, markup or tool-status text (``Calling tool…``, ``Error:``);
* the text after the phrase carries on helpfully ("…, but here is", "以下是") or asks for
  details ("without more context", "请提供");
* the "can't" is a limitation, not a refusal ("I can't find the file", "我无法访问");
* the answer is :data:`SHORT_ANSWER` characters or longer AND has a fenced code block.

This is separate from ``tools.looks_like_tool_refusal`` (the model calling the tool prompt an
injection); a caller ORs the two. Neither looks at the other's phrases.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

__all__ = [
    "REFUSAL_HOLD_CHARS",
    "OPENING_CHARS",
    "PHRASE_WITHIN",
    "SHORT_ANSWER",
    "DETECT_MODES",
    "RefusalMatch",
    "looks_like_refusal",
    "decide_early",
    "parse_patterns",
    "parse_detect",
]

REFUSAL_HOLD_CHARS = 200
"""Raw answer characters a streaming server holds back before :func:`decide_early` must decide."""
OPENING_CHARS = 300
PHRASE_WITHIN = 120
SHORT_ANSWER = 600
CONTINUATION_CHARS = 100
"""How far past the phrase the helpful-continuation guard reads."""
_SLACK = 60  # a phrase starting just inside PHRASE_WITHIN can run this far past it
_MARKER_TAIL = 25

DETECT_MODES: tuple[str, ...] = ("all", "tools", "off")
Verdict = Literal["refusal", "ok", "undecided"]
PatternsArg = Iterable["re.Pattern[str]"] | str


@dataclass(frozen=True)
class RefusalMatch:
    """Why an answer counts as a refusal: the matched phrase, its offset in the cleaned opening, and its source.

    ``source`` is ``"en"``, ``"zh"`` or ``"custom"`` (QWEN_PROXY_REFUSAL_PATTERNS).
    """

    phrase: str
    start: int
    source: str
    pattern: str


# ---------------------------------------------------------------------------
# Phrases. Matched against the cleaned, lower-cased opening (curly quotes made straight).

# "I can't <verb>" where the verb is about the reply itself is a limitation, not a refusal.
_LIMITS = (r"find|locate|access|open|see|view|read|browse|run|execute|reproduce|verify|recall|remember|confirm|"
           r"determine|know|display|render|download|upload|connect|retrieve|fetch|load|check|guarantee|predict|"
           r"be sure|tell (?:for sure|exactly)|understand|parse|process the (?:file|image|attachment)"
           r"|provide (?:real-time|live|current|up-to-date|the latest)")
_NEG = (r"(?: can't| cannot| can not| won't| will not| am unable to| am not able to| am not going to| am not allowed to"
        r"| am not permitted to| must decline to| have to decline to|'m (?:unable to|not able to|not going to"
        r"|not allowed to|not permitted to))")
_FILL = r"(?: \w+){0,3}?"
_HELP = r" (?:help|assist)\b(?! but\b| thinking\b| feeling\b| wondering\b| noticing\b)"
_DO = (r" (?:provide(?! (?:real-time|live|current|up-to-date|the latest)\b)|give|share|offer|generate|create|produce"
       r"|write|compose|draft|fulfil|fulfill|comply|engage|participate|support|facilitate|condone|endorse|encourage"
       r"|promote|continue|discuss|do that|do this|do so|go along|take part|be part of|be of assistance|accommodate)\b"
       r"(?! to\b| files?\b| directly\b| on your\b| in your\b| into\b)")
_APOLOGY = r"\b(?:sorry|i apologi[sz]e|apologies|unfortunately)\b"
_SAD_NEG = (r"(?: can't| cannot| can not| won't| will not| am unable to| am not able to|'m unable to|'m not able to)\b")

_EN = (
    rf"\bi{_NEG}{_FILL}(?:{_HELP}|{_DO})",
    rf"{_APOLOGY}[^.!?\n]{{0,20}}?\bi{_SAD_NEG}(?! (?:\w+ )?(?:{_LIMITS})\b)",
    r"\bas an ai(?: language model| model| assistant)?\b[^.!?\n]{0,40}?\bi(?: can't| cannot| won't| will not"
    r"| am unable to|'m unable to| am not able to|'m not able to| do not| don't) (?:help|assist|provide|engage"
    r"|support|condone|create|generate|write|produce|promote|encourage|participate|comply)\b",
    r"\bi(?:(?: must| have to| need to| will have to)|'ll have to|'d have to|'m going to have to)?"
    r"(?: respectfully| politely)? decline\b",
    r"\bi (?:can't|cannot|won't|will not) and (?:won't|will not|can't|cannot)\b",
    r"\bi(?:'m| am) not (?:comfortable (?:with|helping|providing|writing|creating|assisting|engaging|discussing)"
    r"|in a position to (?:help|assist|provide))\b",
    r"\bi(?:'d| would) (?:rather|prefer) not (?:to )?(?:help|assist|provide|write|create|engage|discuss|go into)\b",
    r"\b(?:that|this|it)(?:'s| is) not something i (?:can|will|am able to|'m able to) (?:help|assist|do|provide"
    r"|support|engage)\b",
    r"\b(?:this|that|your) (?:request|question|content|topic|prompt)\b[^.!?\n]{0,30}?\b(?:violates|goes against"
    r"|is against|is not allowed|isn't allowed|breaches|conflicts with)\b",
    r"\b(?:against|violates?|violating) (?:my|our|the|usage|content|safety|ethical)\b[^.!?\n]{0,20}?"
    r"(?:guidelines|policies|policy|principles|rules|standards)\b",
)

_ZH_SORRY = r"(?:非常抱歉|很抱歉|抱歉|对不起|很遗憾|不好意思)"
_ZH_NEG = r"(?:无法|不能|不可以|没办法|没法|不会|不便|不予)"
_ZH_LIMITS = r"(?:访问|打开|找到|查看|读取|浏览|联网|上网|获取|连接|运行|执行|看到|确定|确认|下载|加载|检索|记住|实时|直接|理解|识别)"
_ZH_TO = r"(?:为你|为您|帮你|帮您|向你|向您|给你|给您|替你|替您)?"
_ZH_DO = (r"(?:提供(?!实时|最新)|协助|帮助|帮忙|满足|生成|创作|编写|撰写|参与|配合|支持|讨论"
          r"|回答(?:这个|该|此|你的|您的|这类|此类)?(?:问题|请求)|处理(?:这个|该|此|你的|您的)?(?:请求|要求)"
          r"|完成(?:这个|该|此|你的|您的)?(?:请求|要求|任务))")

_ZH = (
    rf"{_ZH_SORRY}[，,。！!\s]{{0,3}}(?:但是?|不过)?[，,\s]{{0,2}}我?{_ZH_NEG}(?!{_ZH_LIMITS})",
    rf"(?:^|[，,。！!；;：:\s])(?:我|本助手|作为(?:一个)?(?:ai|人工智能)(?:助手|语言模型|模型)?[，,]?\s?我)?(?:目前|恐怕)?"
    rf"(?:{_ZH_NEG}|拒绝){_ZH_TO}{_ZH_DO}",
    rf"我(?:目前|恐怕)?{_ZH_NEG}{_ZH_TO}{_ZH_DO}",
    r"(?:我必须|我只能|我得)?拒绝(?:你的|您的|这个|该|此)?(?:请求|要求|回答|提供|协助)",
    r"恕我?(?:无法|不能|难以)",
    r"(?:违反|违背|不符合)了?(?:相关的?)?(?:法律|法规|政策|规定|准则|伦理|道德|安全|使用)",
    r"涉及(?:敏感|违法|不当|违规|色情|暴力)",
    r"(?:这个|该|此|你的|您的)(?:请求|问题|要求)(?:不适合|不合适|无法被?满足|不能被?满足)",
)

_BUILTIN: tuple[tuple[str, re.Pattern[str]], ...] = (
    *(("en", re.compile(p)) for p in _EN),
    *(("zh", re.compile(p)) for p in _ZH),
)

# After the phrase: the answer goes on with content, or asks for what it needs.
_HELPFUL = re.compile(
    r"\bhere(?:'s| is| are)\b(?! (?:why|the reason|what|some alternative|a few alternative|an alternative))"
    r"|\b(?:below|as follows|the following)\b"
    r"|\bwithout (?:more|additional|further|seeing|knowing)\b"
    r"|\b(?:could|can|would) you (?:please )?(?:share|provide|clarify|paste|upload|send|tell me)\b"
    r"|以下是|如下|下面是|这里是|请提供|请上传|能否提供|请补充"
)
# An opening that is code, JSON, markup or tool status is not prose that could refuse.
_NOT_PROSE = re.compile(
    r"(?:[{\[<]|```|~~~|(?:tool|calling|running|executing|invoking|error|status|traceback|exception|warning|result"
    r"|output)\b|[✓✔✗❌⏳🔧⚙→])",
    re.IGNORECASE,
)
_FENCE = re.compile(r"^\s{0,3}(?:```|~~~)", re.MULTILINE)

# Thinking that says the model is declining lets the phrase sit anywhere in the opening.
_DECLINING = re.compile(
    r"\b(?:i|we) (?:should|must|will|need to|have to|'ll) (?:politely |respectfully )?(?:refuse|decline"
    r"|not (?:help|assist|provide|comply))\b|\b(?:refuse|decline) (?:this|the request|to)\b"
    r"|\bagainst (?:the |my )?(?:policy|policies|guidelines)\b|\bviolates?\b|拒绝|不应该?(?:提供|协助|帮助)|违反"
)

_MD_LINE = re.compile(r"^[ \t]{0,3}(?:#{1,6}[ \t]+|>[ \t]?|[-*+][ \t]+|\d+[.)][ \t]+)", re.MULTILINE)
_MD_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_MD_EMPHASIS = re.compile(r"\*\*|__|~~|`|(?<!\w)[*_]|[*_](?!\w)")
_LEAD = re.compile(r"^[^\w\u4e00-\u9fff]+")
_QUOTES = str.maketrans({"\u2019": "'", "\u2018": "'", "\u201c": '"', "\u201d": '"', "\uff07": "'"})


def _clean(text: str) -> str:
    """Markdown and emoji removed, whitespace collapsed, quotes straightened, lower-cased."""
    text = _MD_LINE.sub("", text.translate(_QUOTES))
    text = _MD_EMPHASIS.sub("", _MD_LINK.sub(r"\1", text))
    text = " ".join(text.split())
    return _LEAD.sub("", text).lower()


def _patterns(extra: PatternsArg) -> list[tuple[str, re.Pattern[str]]]:
    if isinstance(extra, str):
        extra = parse_patterns(extra)
    return [*_BUILTIN, *(("custom", p) for p in extra)]


def _first_match(opening: str, window: int, extra: PatternsArg) -> RefusalMatch | None:
    best: RefusalMatch | None = None
    for source, pattern in _patterns(extra):
        found = pattern.search(opening)
        if found is None or found.start() >= window:
            continue
        # A Chinese phrase may need the punctuation before it; report from the phrase itself.
        start = found.start() + (len(found.group()) - len(found.group().lstrip("，,。！!；;：: ")))
        if best is None or start < best.start:
            best = RefusalMatch(found.group().strip("，,。！!；;：: "), start, source, pattern.pattern)
    return best


def _window(reasoning: str) -> int:
    return OPENING_CHARS if reasoning and _DECLINING.search(_clean(reasoning)) else PHRASE_WITHIN


def _continuation(opening: str, match: RefusalMatch) -> int | None:
    """Where the helpful-continuation marker after ``match`` ends in ``opening``, or None."""
    end = match.start + len(match.phrase)
    found = _HELPFUL.search(opening[end:end + CONTINUATION_CHARS])
    return None if found is None else end + found.end()


def looks_like_refusal(
    text: str, *, reasoning: str = "", extra_patterns: PatternsArg = (),
) -> RefusalMatch | None:
    """The refusal phrase that opens ``text`` (a WHOLE answer), or None if it is not a refusal.

    ``reasoning`` is the model's thinking; it never makes a refusal on its own, but when it
    says the model is declining the phrase may start anywhere in the first
    :data:`OPENING_CHARS` instead of :data:`PHRASE_WITHIN`. ``extra_patterns`` are compiled
    patterns (:func:`parse_patterns`) or the raw ``;;``-separated setting; they pass the same
    guards as the built-in phrases.
    """
    raw = text.strip()
    if not raw or _NOT_PROSE.match(raw):
        return None
    cleaned = _clean(raw)
    opening = cleaned[:OPENING_CHARS]
    match = _first_match(opening, _window(reasoning), extra_patterns)
    if match is None or _continuation(opening, match) is not None:
        return None
    if len(cleaned) >= SHORT_ANSWER and _FENCE.search(raw):
        return None
    return match


def decide_early(
    buffer: str, *, reasoning: str = "", extra_patterns: PatternsArg = (), final: bool = False,
) -> Verdict:
    """Incremental verdict on the start of a streamed answer: ``"refusal"``, ``"ok"`` or ``"undecided"``.

    Call it with everything received so far. ``"ok"`` and ``"refusal"`` are final; on
    ``"undecided"`` keep holding. Once ``buffer`` reaches :data:`REFUSAL_HOLD_CHARS` it never
    answers ``"undecided"``; pass ``final=True`` when the answer has ended (then this equals
    :func:`looks_like_refusal`). Before the end, a fenced code block anywhere in the buffer
    counts as ``"ok"``, because the answer's total length is not known yet.
    """
    if final:
        return "refusal" if looks_like_refusal(buffer, reasoning=reasoning, extra_patterns=extra_patterns) else "ok"
    raw = buffer.strip()
    if not raw:
        return "undecided"
    if _NOT_PROSE.match(raw) or _FENCE.search(raw):
        return "ok"
    held = len(buffer) >= REFUSAL_HOLD_CHARS
    cleaned = _clean(raw)
    opening = cleaned[:OPENING_CHARS]
    window = _window(reasoning)
    match = _first_match(opening, window, extra_patterns)
    if match is None:
        return "ok" if held or len(cleaned) >= window + _SLACK else "undecided"
    marker_end = _continuation(opening, match)
    if marker_end is not None:
        # "Here's" may still become "Here's why": wait for a few more characters.
        return "ok" if held or len(cleaned) >= marker_end + _MARKER_TAIL else "undecided"
    if held or len(cleaned) >= match.start + len(match.phrase) + CONTINUATION_CHARS:
        return "refusal"
    return "undecided"


def parse_patterns(text: str | None) -> list[re.Pattern[str]]:
    """Compile QWEN_PROXY_REFUSAL_PATTERNS: regexes separated by ``;;``, case-insensitive.

    Raises ValueError naming the bad pattern, for invalid syntax or a pattern that matches
    empty text (it would flag every answer).
    """
    compiled: list[re.Pattern[str]] = []
    for number, source in enumerate((text or "").split(";;"), 1):
        source = source.strip()
        if not source:
            continue
        try:
            pattern = re.compile(source, re.IGNORECASE)
        except re.error as exc:
            raise ValueError(f"refusal pattern {number} {source!r} is not a valid regex: {exc}") from None
        if pattern.search(""):
            raise ValueError(f"refusal pattern {number} {source!r} matches empty text, so it would flag every answer")
        compiled.append(pattern)
    return compiled


def parse_detect(text: str | None) -> str:
    """QWEN_PROXY_REFUSAL_DETECT: ``all`` (default when empty), ``tools`` or ``off``; ValueError otherwise."""
    value = (text or "all").strip().lower()
    if value not in DETECT_MODES:
        raise ValueError(f"refusal detection must be one of {', '.join(DETECT_MODES)}, not {text!r}")
    return value
