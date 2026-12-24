"""OpenAI tools <-> Qwen's text protocol, as pure functions (spec §5, §2.4 step 2).

Qwen's web chat has no tool API, so tools are described in a system prompt and
calls are parsed back out of the reply text. The parser accepts, in any mix:

* Qwen's native markup ``<tool_call><function=NAME><parameter=K>V</parameter></function></tool_call>``
  (the outer tags are optional);
* the legacy history form ``[Tool call: NAME] (id=X)`` + ``Arguments: {json}``;
* JSON: a ``{"tool_calls": [...]}`` wrapper or a bare ``{"name", "arguments"}`` object,
  found by scanning balanced braces (a reply that is a JSON list works too); a wrapper that does not parse
  is read call by call only when it ends the reply, starting a line (:func:`_salvage`).

Examples are not calls: JSON must start a statement (a ``tool_calls`` wrapper may also
end a line of prose), a fenced block followed by long prose is an example, and a JSON
call followed by long prose is dropped. Call markup inside a JSON value, or inside a call
that is not valid JSON but whose brackets close, is data. Anything left in the text that
still looks like a call to an offered tool is logged as a WARNING.
"""

from __future__ import annotations

import bisect
import json
import logging
import math
import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from functools import partial
from typing import Any, NamedTuple

from .contracts import Message, OpenAITool, ToolCall

__all__ = [
    "PROSE_LIMIT",
    "tool_names",
    "tool_prompt",
    "inject_tools",
    "tool_reminder",
    "preprocess",
    "render_history",
    "parse_tool_calls",
    "split_tool_calls",
    "native_tool_call",
    "content_text",
    "looks_like_tool_refusal",
]

log = logging.getLogger(__name__)

PROSE_LIMIT = 1000
"""More prose than this after a fence or after the last JSON call marks it as an example."""

_FORMAT = '{"tool_calls": [{"name": "TOOL_NAME", "arguments": {"param": "value"}}]}'

_NATIVE = re.compile(
    r"(?:<tool_call>\s*)?<function=([^>\s]+)>(.*?)</function>(?:\s*</tool_call>)?",
    re.DOTALL,
)
# A parameter may lose its closing tag when the model is cut off; the next tag or the end closes it.
_PARAM = re.compile(r"<parameter=([^>\s]+)>(.*?)(?:</parameter>|(?=<parameter=)|\Z)", re.DOTALL)
_LEGACY = re.compile(r"\[Tool call:\s*([^\]\s]+)\]\s*(?:\(id=[^)\n]*\))?\s*Arguments:\s*(?=\{)")
_FENCE = re.compile(r"^[ \t]*```[^\n]*$", re.MULTILINE)
_STRAY_TAG = re.compile(r"</?tool_call>|</?function(?:=[^>\s]*)?>|</?parameter(?:=[^>\s]*)?>")
# Beside a kept call: an empty <tool_call> line (or an empty pair) with no function inside.
_BARE_TAG = re.compile(r"^[ \t]*(?:<tool_call>\s*</tool_call>|</?tool_call>)[ \t]*(?:\r?\n|\Z)", re.MULTILINE)
_CALL_TAG = re.compile(r"<(/?)tool_call>")
_OPENER_LINE = re.compile(r"[ \t]*<tool_call>[ \t]*(?:\r?\n|\Z)")
_ENVELOPE = re.compile(r'\{[\s,]*"tool_calls"\s*:')
# A marker for keeping a broken batch together, not a parser for its arguments.
_DIRECT = re.compile(r'\{\s*"name"\s*:\s*"(?:[^"\\]|\\.)*"\s*:\s*\{')
_MISSING_ARGS_OPEN = re.compile(r'"(?:arguments|parameters)"\s*:\s*(?="(?:[^"\\]|\\.)*(?:"\s*:|\\?\Z))')
_MISSING_ITEM = re.compile(r'\{\s*"name"\s*:\s*"([^"\\\x00-\x1f]+)"\s*,\s*"arguments"\s*:\s*')
# The arguments of an item without their `{`: strings and plain values up to the first `}`, so nothing nested.
_FLAT_ARGS = re.compile(r'[^"{}]*(?:"[^"\\]*(?:\\.[^"\\]*)*"[^"{}]*)*\}', re.DOTALL)
_BATCH_HEAD = re.compile(r'^\{[ \t\r\n]*"tool_calls"[ \t\r\n]*:[ \t\r\n]*\[[ \t\r\n]*', re.MULTILINE)
_BATCH_TAIL = re.compile(r"\][ \t\r\n]*(?:\}[ \t\r\n]*)?\Z")
_CALL_CLOSE = re.compile(r"[ \t\r\n]*\}")
# For the end of a broken batch: a string, a lone quote or escape, or a bracket.
_BATCH_PART = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"|["\\{}\[\]]', re.DOTALL)
_LAST_ITEM = re.compile(r"\}(?:[\s,]|null\b)*\]")
# More of the batch, or of a string, after that end.
_BATCH_MORE = re.compile(r'[}\]]*\w|[ \t}\]]*["\\{\[]|[\s}\]]*,\s*(?:[,"{}\[\]]|null)')
_NEXT_ITEM = re.compile(r'\s*(?=\{\s*"name")')
# A null item after a call without its `}` stands in that call.
_NULL_ITEM = re.compile(r'("[^"\\]*(?:\\.[^"\\]*)*")|,\s*null\s*(?=[,}])', re.DOTALL)
_PAIR = re.compile(r'"name"\s*:\s*"(?:[^"\\]|\\.)*"\s*,\s*"arguments"\s*:\s*(?=\{)')
# After a _PAIR's arguments: another pair, or the text cut inside one or inside a repeated key.
_PAIR_AGAIN = re.compile(
    r'\s*,\s*"(?:name"\s*:\s*"(?:[^"\\]|\\.)*"\s*,\s*"arguments"|name"[^{}\[\]]*\Z|(?:'
    + "|".join(key[:n] for key in ("name", "arguments") for n in range(1, len(key) + 1)) + r')(?:\\[^{}\[\]]*|"\s*)?\Z)')
# In an object: a string (a key with the ":"), a stray escape, a bracket or a quote that never closes.
_MEMBER = re.compile(r'"([^"\\]*(?:\\.[^"\\]*)*)"(\s*:\s*)?|\\[^{}\[\]]|["{}\[\]]', re.DOTALL)
# In the text before an object (\Z): a bracket of a JSON list, not of prose; a quote closes on its line or is prose.
# Escapes are skipped as in a string, so only one quote of a line can fail to close: linear.
_LIST_MARK = re.compile(r'\\[^{}\[\]\n]|"(?:[^"\\\n]|\\.)*"|\[(?=\s*(?:[\[\]{",\d-]|null|true|false|\Z))|[\]{]')
_RAW_PATH = re.compile(r'"path"\s*:\s*"([A-Za-z]:(?:\\(?![bfnrtu])[^"\\/:*?<>|\x00-\x1f]+)+)"')
_TOOL_END = re.compile(r"</tool>|(?:</tool|</too|</to|</t|</|<)\s*\Z")
_ENCODED_BATCH = re.compile(r'\{(?:[\s,]|\\[rnt])*\\"tool_calls\\"(?:\s|\\[rnt])*:[^"\\]*(?:\\.[^"\\]*)*')
# A file, path or symbol: code, or a word with an extension. Code with a brace, tag, quote or list may be a call; an
# index follows a name.
_TAG_NAME = re.compile(r"`(?:[^`\n{}\[\]<>\"]|(?<=[\w)\]])\[[^`\n{}\[\]<>\"]*\])+`|"
                       r"(?<![\w./\\-])(?:[a-z]:(?=[\\/]))?[\w./\\-]*\w\.[a-z]\w{0,4}\b(?::\d+)*")
_TAG_VERB = re.compile(
    r"(?:check|read|review|inspect|look (?:at|up|for|into)|take a(?:nother)? (?:(?:quick|closer) )?look(?: at|(?=[,.:]))|"
    r"search|fetch|analy[sz]e|compare|trace|investigate|find|grep|open|examine|verify|run(?! through\b)|"
    r"view|list|get|gather|update|edit|fix|write|create|add|batch|query|decompile)(?=[ ,.:])")
# What these verbs make can be the text that follows.
_TAG_MADE = re.compile(
    r"(?:view|list|get|gather|update|edit|fix|write|create|add|document|paraphrase|recap|repeat|share|give|"
    r"batch(?:ing)?|query(?:ing)?|decompil(?:e|ing)) "
    r"[^.:]*\b(?:(?:below|here|following|out|down|leaked|repl(?:y|ies)|envelopes?|batch(?:es)?|calls?(?! (?:sites?|to)\b))\b|(?:responses?|messages?|outputs?|formats?)\b[^.:]*:)")
_TAG_ADVERB = r"(?:(?:also|first|next|now|then|just|quickly) ){0,2}"
# "I need to" often states a goal ("I need to understand it."), so it counts only with one of the verbs.
_TAG_INTENT = re.compile(
    r"(?:^|[.,] +)(?:(?:now|next|first|then|ok|okay|good|great|right|alright|so|also|and|finally),? +){0,3}"
    rf"(?:i'll|i will|let me|i need to(?= {_TAG_ADVERB}{_TAG_VERB.pattern})) {_TAG_ADVERB}")
_TAG_STATUS = re.compile(r"(?:ready|(?:checking|reading|reviewing|inspecting|looking (?:at|up)|searching|"
                         r"fetching|analy[sz]ing|running(?! through\b)|batching|querying|decompiling)\b[^.,]*)[.:]")
# Captured or broken output: the damage (at most two words) before the noun, or after it ("the reply that leaked"). Not
# the code that handles it ("the raw response handler").
_DAMAGED = r"(?:leaked|raw|captured|broken|malformed|failed|garbled|dumped|truncated|corrupt(?:ed)?|mangled|damaged)"
_OUTPUT = r"(?:repl(?:y|ies)|responses?|outputs?|messages?|envelopes?|batch(?:es)?|calls?(?! to\b)|texts?)"
_TAG_CAPTURED = (
    rf"(?:{_DAMAGED}|following)(?: (?!(?:and|or|in|to|for|on|with|because|when|while|as|the|a|tests?|builds?)\b)[\w-]+){{0,2}}"
    rf" {_OUTPUT}\b(?!'| (?:files?|code|paths?|types?|fields?|sites?|tests?|class(?:es)?|modules?|functions?|helpers?|"
    r"buffers?|queues?|readers?|writers?|handl\w+|pars\w+|render\w*|encod\w*)\b)|"
    rf"{_OUTPUT} (?:below|captured|dumped|garbled|(?:(?:that|which)(?: (?:i|we|you|it|they|the [\w-]+))?|i|we|you|it|they|"
    rf"the [\w-]+)(?: (?:was|were|is|are|has|have|had|been|got|just)){{0,3}} {_DAMAGED})")
_TAG_EXAMPLE = re.compile(
    rf"^if |\bhere(?:'s| is| are) [^.:]{{0,80}}:$|\b(?:{_TAG_CAPTURED}|"
    r"no|not|never|without|cannot|avoid|skip|refrain|(?:do|wo|ca|should|must|would|could)n't|"
    r"examples?|samples?|demo\w*|illustrat\w*|quot\w*|hypothetical\w*|pretend\w*|simulat\w*|"
    r"mock\w*|dry run|syntax|show|explain\w*|would|said|wrote|reported|replied|responded|verbatim|"
    r"for reference|json|payloads?|schemas?|(?:tool|function) calls?|transcrib\w*|print\w*|paste\w*|display\w*)\b"
)
_INLINE = re.compile(r"`[^`\n]+`|\"[^\"\n]+\"|“[^”\n]+”")
# A colon, tag, quote or fence that introduces something, once each _INLINE quote is out.
_INTRODUCES = re.compile(r":[^\w:]*$|</?[a-z!]|^\s*>|~~~|[`\"“„«]|(?<!\w)'", re.MULTILINE)
# A blank line doesn't distinguish an action from a displayed example. Accept only a plain action lead-in.
_ACTION = re.compile(
    r"(?:ready|(?:checking|reading|reviewing|inspecting|looking up|searching|fetching|"
    r"(?:i['’]ll|i will|let me) (?:check|read|review|inspect|look up|search|fetch))"
    r"(?: (?:it|this|that|them|both|these|those|the|all|two|three|first|next|current|relevant|"
    r"files?|entries|items?|notes?|pages?|results?|sources?|details|code|tests?|data|settings)){0,5}(?: now)?)\.",
    re.IGNORECASE,
)
_FENCE_OPENER = re.compile(r"[ \t]*```[\w+-]*[ \t]*")
_LINE_END = re.compile(r"[ \t]*(?:```[ \t]*)?(?:\r?\n|\Z)")
_SPACE = re.compile(r"\s*")
_GAP = re.compile(r"[\s,]*")
_SLOTS = re.compile(r"\s*[ \t\r\n,]*")
_ITEM_GAP = re.compile(r"[\s,\]}]*")
# Closers that end the reply, or its last fence, after an envelope: Qwen wrote `]}}`, `}]` and a lone `}` line
# (live 2026-12-18).
_SURPLUS = re.compile(r"(\s*[}\]](?:[\s}\]]*[}\]])?)\s*(```\s*)?\Z")
_FENCE_END = re.compile(r"```[ \t]*\s*\Z")
_JSON_FENCE = re.compile(r"```(?:json\w*)?[ \t]*", re.IGNORECASE)
_BRACKET = re.compile(r"[{}\[\]]")
_LIST_CLOSE = re.compile(r"\s*</tool_calls>")
_CALL_START = re.compile(r'\{[\s,]*"(?:tool_calls|name|tool|function)"\s*:')
_CLOSERS = re.compile(r"[\s}\]]*")
_RAW = re.compile(r'\\.|["{}\[\]]', re.DOTALL)
# Quotes that no backslash escapes; the first only where a string can end.
_CLOSING = re.compile(r'(?<!\\)(?:\\\\)*"(?=\s*[,}\]])')
_STRAY = re.compile(r'(?<!\\)((?:\\\\)*)"')
_STRING = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"', re.DOTALL)
_COLON = re.compile(r"\s*:\s*")
_ESCAPE = re.compile(r"\\.", re.DOTALL)
_LIST_END = re.compile(r"[ \t}\]]*(?:\r?\n|\Z)")
# How a batch puts blanks after a colon and a comma. Other blanks before a string with stray quotes can be its own start:
# its first quote was lost, and a later one took its place.
_SPACING = re.compile(r'"name"\s*:([ \t]*)"[^"\\]*"\s*,([ \t]*)"')
# In a string with stray quotes: a colon with no key before it, which was lost.
_KEY_LOST = re.compile(r'"\s*[,:]\s*:|:\s*,\s*"')
# The same: a key and its value, also with one of the key's quotes lost or a character too many, or
# a quote that can be the string's real first one.
_KEY_INSIDE = re.compile(r'\A\s+"|"\s*:\s*(?:["{\[\d-]|true|false|null)|"[\s}\]]*,[\s{]*"[^"\n]{0,64}:\s*"')
# The same for a list item, or for a key that no schema names: a quote where a string could start or end.
_ITEM_INSIDE = re.compile(r'"\s*["\],}:]|[,\[{]\s*"')
# Two list items whose comma became another character, a backslash too.
_ITEM_SEAM = re.compile(r'"\s*(?:\\?[^\s"]\s*)?"')
# The same at the end. A line break is only layout.
_BLANK_END = re.compile(r'"[ \t]+[,}\]]')
_KEY = re.compile(_STRING.pattern + r"\s*:", re.DOTALL)
_VALUE = re.compile(r'["{\[\d-]|true|false|null')
# Single backslashes of a string that was never escaped: C:\temp (but `x:\n    y` breaks the line), \\srv\temp, src\tests,
# and \b, \f or \/, which nobody means as JSON.
_NOT_ESCAPED = re.compile(r'(?:(?<!\w)|(?<=\\[nrt]))[A-Za-z]:\\(?!\\|[nr](?!\w))|(?:\A|[\s"\'=(]|\\[nrt])\\\\[\w.$-]{2,}\\(?!\\)|'
                          r'(?<=\w)(?<!\\[nrt])\\[rt]\w|(?<!\\)(?:\\\\)*\\[bf/]')
# What two bare quotes enclose; an escape outside them is skipped. In a short one a line break or tab is code ("a\nb").
_LITERAL = re.compile(r'\\.|"([^"\\]*(?:\\.[^"\\]*)*)"', re.DOTALL)
_CONTROL = re.compile(r'(?<!\\)(?:\\\\)*\\(?:["nrt]|u00[01])')
_SCALAR = re.compile(r"-?\d[\d.eE+-]*|true|false|null|NaN|-?Infinity")
# The first name of a call or batch, and a name that may be logged.
_FIRST_NAME = re.compile(r'(?P<batch>\{[\s,]*"tool_calls"\s*:\s*\[[\s,]*)?\{\s*"name"\s*:\s*"(?P<name>[^"\\]+)"')
_IDENTIFIER = re.compile(r"[A-Za-z_][\w.-]*", re.ASCII)
_ITEM_AFTER = re.compile(r"\s*[,\]]")
# A whole JSON string, a plain value, or a mark. Anything else, a stray quote too, is damage that marks alone don't repair.
_TOKEN = re.compile(r'[ \t\r\n]*("[^"\\\x00-\x1f]*(?:\\.[^"\\\x00-\x1f]*)*"|'
                    r"(?:-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?|true|false|null)(?![\w.+-])|[{}\[\],:])")
_MARKS = frozenset("{}[],:")
_JSON_TYPES = frozenset(("array", "object", "string", "integer", "number", "boolean"))
# After a batch's end: its next call, or what is left of one. Another batch is none of it.
_GOES_ON = re.compile(r'[\s}\]]*,[\s,}\]]*(?:"|\{(?!\s*"tool_calls"))|[ \t}\]]*(?:"(?:name|arguments)"|\{\s*"name")')
_NEXT_ENVELOPE = re.compile(r'\{[\s,]*"tool_calls"\s*:')
# The end of a batch in the text after a quote that never closes: that quote's string lost its end, the reply was not cut.
_BATCH_ENDS = re.compile(r"\}[\s,]*\][ \t,}\]]*(?:</tool>)?[ \t\r]*(?=\n|\Z)")
_CUT_VALUE = re.compile(r"-|-?\d[\d.eE+-]*|[.eE][\deE+-]*|t(?:ru?)?|f(?:a(?:ls?)?)?|n(?:ul?)?|\\?[uU]?[\da-fA-F]{0,4}")
_BATCH_CLOSE = re.compile(r"\][ \t,}\]]*(?:</tool>)?[ \t\r]*(?=\n|\Z)")
_ARGUMENTS_WORD = re.compile(r"\barguments\b")
# A string, a mark or a plain value of JSON that decodes.
_PIECE = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"|[{}\[\],:]|[^\s{}\[\],:"]+', re.DOTALL)
_BLANK_LINE = re.compile(r"\n\s*\n")
_QUOTES = re.compile("[\"'`]*")
_MORE = re.compile(r'["{}\[\]]')
_SALVAGES = 4
"""Broken envelopes per reply read call by call: each read may run to the end of the text."""

_CALL_KEYS = frozenset({"name", "tool", "arguments", "parameters", "id", "type", "function"})
_UNWRAP = 2
"""Wrapper levels around a call that are removed ({"name": "UseTool", "arguments": {CALL}})."""
_REPAIRS = 3
"""Missing brackets added to a ``{"tool_calls": ...}`` envelope; more and it is not taken for a call."""
_QUOTE_STEPS = 60_000
"""Work per reply on batches with unescaped quotes; a batch that needs more stays text."""
_READINGS = 16
"""Readings of one such batch that are looked at; one with more stays text."""
_SHORT_LITERAL = 200
"""Characters between two bare quotes that can be one literal in code; longer ones are more likely text."""
_EDITS = 6
"""Marks put in or left out to read a damaged batch; one that needs more stays text."""
_MARGIN = 2
"""A second reading with at most this many edits more makes the first one a guess."""
_READING_STEPS = 12_000
"""Work per reply on such a batch; one that needs more stays text."""
_READING_TOKENS = 4_000
"""Strings, values and marks of the longest batch that is read this way."""
_CLOSER = {"{": "}", "[": "]"}
_ARGUMENT_KEYS = ("arguments", "parameters", "function")
_REPEATED = "it gives a name or arguments twice in one object, and it is not one batch that checks out"
_SHORT = "its calls lack their closing brace, and it is not one batch that checks out"
_QUOTED = "it is not valid JSON, and its quotes do not leave exactly one reading that checks out"
_SEPARATOR = "it is not valid JSON: a comma or colon is missing, and it is not one batch that checks out at the reply's end"
_TORN = "a call beside it is damaged, and the batch has no single reading that checks out"
_MISREAD = "it is not valid JSON, and with its brackets or commas repaired it does not check out"
_WHOLE = (_REPEATED, _SHORT, _QUOTED, _SEPARATOR, _MISREAD)  # a batch rejected as one piece
_MID_SENTENCE = "it sits mid-sentence, so it was taken for an example"


# ---------------------------------------------------------------------------
# Prompt side


def _function(tool: OpenAITool) -> dict[str, Any]:
    fn = tool.get("function")
    return fn if isinstance(fn, dict) else tool


def tool_names(tools: list[OpenAITool]) -> list[str]:
    """Names of the offered tools, in order, without duplicates (OpenAI or bare ``{"name"}`` shape)."""
    names: list[str] = []
    for tool in tools or []:
        if not isinstance(tool, dict):
            continue
        name = _function(tool).get("name")
        if isinstance(name, str) and name and name not in names:
            names.append(name)
    return names


def _schemas(tools: list[OpenAITool], *, unique: bool = False) -> dict[str, dict[str, Any] | None]:
    out: dict[str, dict[str, Any] | None] = {}
    for tool in tools or []:
        if not isinstance(tool, dict):
            continue
        fn = _function(tool)
        name = fn.get("name")
        if not isinstance(name, str) or not name:
            continue
        if unique and (name in out or tool.get("type", "function") != "function"):
            out[name] = None
        elif name not in out:
            params = fn.get("parameters")
            out[name] = params if isinstance(params, dict) else None
    return out


def tool_prompt(tools: list[OpenAITool], *, results: str = "headed [Tool response: NAME (id=...)]") -> str:
    """The system prompt that teaches the model the call format and lists the tools. ``results`` says how a
    tool result is headed (QWEN_PROXY_PROMPT_STYLE=user writes it as "Result of NAME (id=...):")."""
    names = tool_names(tools)
    schemas = _schemas(tools)
    # Declarative, like an API reference: qwen4-max called imperative wording "prompt injection" and skipped the call.
    lines = [
        "Tool interface of this conversation: the calling application provides the functions listed "
        "below and runs them on its side. They are separate from the assistant's built-in tools, so a "
        "call is written in the reply text as a JSON object of this form: " + _FORMAT,
        "Each call is one JSON object in the tool_calls array. Its name is one of the tool names listed below, "
        "spelled as listed, with no wrapper object around the call and no call nested inside another call's "
        "arguments.",
        f"A reply may contain any number of calls. Each result arrives in a later message {results}. "
        "A reply that needs no function is plain text (Markdown is fine).",
        "",
        "Available tools: " + ", ".join(names),
    ]
    bare = [name for name in names if _no_parameters(schemas.get(name))]
    if bare:
        lines.append("Calls without parameters: " + " ".join(
            json.dumps({"tool_calls": [{"name": name, "arguments": {}}]}) for name in bare))
    described = []
    for tool in tools or []:
        if isinstance(tool, dict):
            fn = _function(tool)
            desc = fn.get("description")
            if fn.get("name") in names and isinstance(desc, str) and desc.strip():
                described.append(f"- {fn['name']}: {desc.strip()}")
    if described:
        lines += ["", "Tool descriptions:", *described]
    lines += ["", "Parameter schemas (JSON Schema): " + json.dumps(schemas, ensure_ascii=False)]
    return "\n".join(lines)


def _no_parameters(schema: dict[str, Any] | None) -> bool:
    if not schema:
        return True
    props = schema.get("properties")
    return not props and not schema.get("required")


# Said by qwen4-max when it took the tool prompt for an attack (live, 2026-12-17). Specific on purpose:
# a normal answer that needs no tool, or reasoning that finds "no malicious instructions", must not match.
_REFUSAL_PHRASES = (
    "prompt injection", "injected instruction", "injection attempt", "disguised directive",
    "deceptive instruction", "deceptive user-supplied", "masquerading as a system", "masquerade as a system",
    "embedded instruction attempting", "embedded commands hold no authority", "fabricated constraints",
    "not part of my actual toolset", "not part of my toolset", "non-existent utility", "non-existent tool",
    "the tools i have access to are", "the tools i actually have",
)
_QUOTE = "[`'\"]?"


def looks_like_tool_refusal(content: str, reasoning: str, names: list[str] | tuple[str, ...] = ()) -> bool:
    """True when a reply WITHOUT a tool call shows the model rejected the offered tools.

    That is, it called the tool prompt an injection or said an offered tool does not
    exist. ``names`` are the offered tool names. Only meaningful for a reply that made
    no call; a plain answer that needs no tool is not a refusal.
    """
    text = " ".join(f"{content}\n{reasoning}".lower().replace("\u2019", "'").split())
    if any(phrase in text for phrase in _REFUSAL_PHRASES):
        return True
    for name in names:
        tool = _QUOTE + re.escape(name.lower()) + _QUOTE
        if re.search(rf"(?:don't|do not|doesn't|does not)(?: actually)? have (?:a |an |the |any |access to (?:a |an |the )?)?"
                     rf"{tool} (?:tool|function)", text):
            return True
        if re.search(rf"{tool} (?:tool |function )?(?:is not available|isn't available|is unavailable|does not exist|"
                     rf"doesn't exist)", text):
            return True
    return False


def tool_reminder(tools: list[OpenAITool]) -> str:
    """The short format reminder appended to the prompt of every turn that offers tools."""
    return (
        f"[Tool format] To call tools ({', '.join(tool_names(tools))}), reply with {_FORMAT}, "
        "listing one or more calls. Otherwise answer normally."
    )


def _text(content: Any) -> str:
    """Plain text of an OpenAI message content (string or list of parts)."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and part.get("type") in ("text", "input_text", "output_text"):
                parts.append(str(part.get("text") or ""))
        return "\n".join(p for p in parts if p)
    return str(content)


content_text = _text


def inject_tools(messages: list[Message], tools: list[OpenAITool]) -> list[Message]:
    """Put :func:`tool_prompt` before the first system/developer message, or add a system message.

    Returns a new list; the input messages are not modified.
    """
    out = [dict(m) if isinstance(m, dict) else m for m in messages]
    if not tool_names(tools):
        return out
    prompt = tool_prompt(tools)
    for msg in out:
        if isinstance(msg, dict) and msg.get("role") in ("system", "developer"):
            existing = _text(msg.get("content"))
            msg["content"] = prompt + ("\n\n" + existing if existing else "")
            return out
    return [{"role": "system", "content": prompt}, *out]


def _arguments(raw: Any) -> Any:
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except ValueError:
            return raw
    return {} if raw is None else raw


def _assistant_calls(msg: Message) -> list[tuple[str, str, Any]]:
    """``(id, name, arguments)`` for each call an assistant message made (``tool_calls`` or legacy ``function_call``)."""
    calls = []
    for item in msg.get("tool_calls") or []:
        if not isinstance(item, dict):
            continue
        fn = item.get("function") if isinstance(item.get("function"), dict) else item
        calls.append((str(item.get("id") or ""), str(fn.get("name") or ""), _arguments(fn.get("arguments"))))
    legacy = msg.get("function_call")
    if isinstance(legacy, dict):
        calls.append(("", str(legacy.get("name") or ""), _arguments(legacy.get("arguments"))))
    return calls


def preprocess(messages: list[Message]) -> list[Message]:
    """Reduce OpenAI messages to system/user/assistant text messages Qwen understands.

    * system/developer text becomes ONE system message just before the next user or tool message;
    * assistant tool calls are rendered as ``{"tool_calls": [{"name", "arguments"}]}``;
    * tool results become user messages headed ``[Tool response: NAME (id=ID)]``.
    """
    out: list[Message] = []
    pending: list[str] = []
    call_names: dict[str, str] = {}

    def with_system(text: str) -> str:
        if pending:
            out.append({"role": "system", "content": "\n".join(pending)})
            pending.clear()
        return text

    for msg in messages:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        text = _text(msg.get("content"))
        if role in ("system", "developer"):
            if text.strip():
                pending.append(text)
        elif role == "assistant":
            calls = _assistant_calls(msg)
            for call_id, name, _ in calls:
                if call_id:
                    call_names[call_id] = name
            if calls:
                rendered = json.dumps(
                    {"tool_calls": [{"name": name, "arguments": args} for _, name, args in calls]},
                    ensure_ascii=False,
                )
                text = text + "\n" + rendered if text else rendered
            out.append({"role": "assistant", "content": text})
        elif role in ("tool", "function"):
            call_id = str(msg.get("tool_call_id") or "")
            name = msg.get("name") or call_names.get(call_id) or "tool"
            header = f"[Tool response: {name} (id={call_id})]" if call_id else f"[Tool response: {name}]"
            out.append({"role": "user", "content": with_system(header + "\n" + text)})
        else:
            out.append({"role": "user", "content": with_system(text)})
    with_system("")
    return out


_HEADERS = {"system": "[System]\n", "user": "[User]\n", "assistant": "[Assistant]\n"}


def render_history(messages: list[Message]) -> str:
    """Merge preprocessed messages into one text: ``[System]\\n...\\n\\n[User]\\n...\\n\\n[Assistant]\\n...``.

    System text is its own section, never nested in a user turn. Only system, user
    and assistant messages with text are kept; run :func:`preprocess` first.
    """
    parts = []
    for msg in messages:
        if not isinstance(msg, dict) or msg.get("role") not in _HEADERS:
            continue
        text = _text(msg.get("content"))
        if text.strip():
            parts.append(_HEADERS[msg["role"]] + text)
    return "\n\n".join(parts)


# ---------------------------------------------------------------------------
# Parser


@dataclass
class _Found:
    start: int
    end: int
    name: str
    arguments: dict[str, Any]
    native: bool = False


_SCANNED = re.compile(r'["\\{}]')
_OUT, _IN, _ESC = 0, 1, 2  # outside a string, inside one, after a backslash inside one


class _Scanner:
    """The bracket scans of one reply. Every ``{`` is tried as a start, and from inside an unclosed object or
    envelope each scan would run to the end of the text: quadratic (a cut 96 KB reply took 41 s, 2026-12-17).

    :meth:`object_end` scans once and remembers the answer. A second distinct start pays for a table built in
    one backward pass. :meth:`envelope` remembers the envelope starts that a failed scan proved fail too."""

    def __init__(self, text: str, repair: bool = False) -> None:
        self.text = text
        self.repair = repair  # a batch may lack the } of any number of calls
        self.failed: set[int] = set()
        self.guarded: set[int] = set()  # broken batches that must not be rescanned item by item
        self.short: set[int] = set()  # batches with calls that lack their }, past _REPAIRS: all of one or nothing
        self.repaired = ""  # the last envelope read, with the brackets put back
        self.steps = _QUOTE_STEPS
        self._closing: list[int] | None = None
        self._first_start: int | None = None
        self._pos: list[int] | None = None
        self._pairs: list[int] | None = None

    def envelope(self, start: int) -> tuple[int, str] | None:
        if start in self.failed:
            return None
        return _balanced(self.text, start, self.failed, self.guarded, self.short, self.repair)

    def repeats(self, start: int) -> bool:
        """Whether an object in the ``{...}`` at ``start`` gives a name and arguments and then another pair (the text
        may end inside it). One inside a pair's arguments is data."""
        if self._pairs is None:
            self._pairs, i = [], 0
            while pair := _PAIR.search(self.text, i):
                end = self.object_end(pair.end())
                i = pair.end() if end is None or end[1] else end[0]
                if _PAIR_AGAIN.match(self.text, i):
                    self._pairs.append(pair.start())
        k = bisect.bisect_left(self._pairs, start)
        stop = self.object_end(start)
        return k < len(self._pairs) and (not stop or self._pairs[k] < stop[0])

    def closing(self) -> list[int]:
        """Every quote that can end a string."""
        if self._closing is None:
            self._closing = [m.end() - 1 for m in _CLOSING.finditer(self.text)]
        return self._closing

    def object_end(self, start: int) -> tuple[int, int] | None:
        """End (exclusive) of the ``{...}`` at ``start`` and how many ``}`` are missing at the end of text.

        None when the text ends inside a string."""
        if self._pos is None:
            if self._first_start is None:
                self._first_end = self._scan(start)
                self._first_start = start
            if start == self._first_start:
                return self._first_end
            self._build()
        assert self._pos is not None
        succ = self._succ[3 * bisect.bisect_left(self._pos, start) + _OUT]
        if succ < 0:
            return len(self.text), 1
        close = self._close[succ]
        if close >= 0:
            return self._pos[close // 3] + 1, 0
        return None if self._in_string[succ] else (len(self.text), 1 + self._sum[succ])

    def _scan(self, start: int) -> tuple[int, int] | None:
        text = self.text
        depth, in_string, skip = 1, False, -1
        for match in _SCANNED.finditer(text, start + 1):
            i = match.start()
            if i == skip:
                continue
            ch = text[i]
            if ch == '"':
                in_string = not in_string
            elif in_string:
                if ch == "\\":
                    skip = i + 1
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return i + 1, 0
        return None if in_string else (len(text), depth)

    def _build(self) -> None:
        """For each (bracket/quote/backslash, string state) node: the next node, the ``{``-minus-``}`` sum from
        it to the end, whether the text ends in a string, and the first node where that sum reaches -1."""
        text = self.text
        pos = [m.start() for m in _SCANNED.finditer(text)]
        size = 3 * len(pos)
        succ, total, close, in_string = [-1] * size, [0] * size, [-1] * size, [False] * size
        for k in range(len(pos) - 1, -1, -1):
            ch = text[pos[k]]
            last = k + 1 == len(pos)
            adjacent = not last and pos[k + 1] == pos[k] + 1  # an escape lasts one character
            for state in (_OUT, _IN, _ESC):
                weight = 0
                if state == _OUT:
                    after = _IN if ch == '"' else _OUT
                    weight = 1 if ch == "{" else -1 if ch == "}" else 0
                elif state == _IN:
                    after = _OUT if ch == '"' else _ESC if ch == "\\" else _IN
                else:
                    after = _IN
                if after == _ESC and not adjacent:
                    after = _IN
                node = 3 * k + state
                if last:
                    total[node], in_string[node] = weight, after != _OUT
                    close[node] = node if weight < 0 else -1
                    continue
                nxt = succ[node] = 3 * (k + 1) + after
                total[node], in_string[node] = weight + total[nxt], in_string[nxt]
                if weight < 0:
                    close[node] = node
                elif weight == 0:
                    close[node] = close[nxt]
                else:  # past the ``}`` that closes this ``{``, the next one that goes below
                    inner = close[nxt]
                    close[node] = -1 if inner < 0 or succ[inner] < 0 else close[succ[inner]]
        self._pos, self._succ, self._sum, self._close, self._in_string = pos, succ, total, close, in_string


def _strip_commas(raw: str, *, slots: bool = False) -> str:
    """Drop ``,`` before ``}``/``]`` outside strings; with ``slots`` also a ``,`` after ``[``, ``{`` or ``,``."""
    out: list[str] = []
    in_string = escaped = False
    last = ""  # the last character kept outside whitespace
    closer = 0  # where the one is that the last dropped comma stands before
    for i, ch in enumerate(raw):
        if in_string:
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == ",":
            if i < closer or slots and last in ("[", "{", ","):
                continue
            stop = (_SLOTS if slots else _SPACE).match(raw, i + 1).end()
            if raw[stop:stop + 1] in ("}", "]"):
                closer = stop if slots else 0
                continue
        out.append(ch)
        if not ch.isspace():
            last = ch
    return "".join(out)


def _loads(raw: str) -> Any:
    """Lenient JSON: raw control characters in strings and trailing commas are tolerated, and in a
    ``{"tool_calls": ...}`` envelope also empty slots and doubled commas (``[, {...}]``, live 2026-12-17)."""
    try:
        return json.loads(raw, strict=False)
    except ValueError:
        pass
    try:
        return json.loads(_strip_commas(raw, slots=bool(_ENVELOPE.match(raw))), strict=False)
    except ValueError:
        return None


class _Frame:
    """An open bracket in :func:`_balanced`."""

    __slots__ = ("opener", "pos", "added", "inside", "key", "done", "call", "args")

    def __init__(self, opener: str, pos: int, added: int, inside: bool, call: bool = False) -> None:
        self.opener, self.pos, self.added, self.inside, self.call = opener, pos, added, inside, call
        self.key: str | None = None  # the object's current key
        self.done = False  # a call's arguments (or function) value is complete
        self.args = False  # an "arguments" (or "parameters") key came, here or in its "function" object


def _balanced(text: str, start: int, failed: set[int] | None = None,
              guarded: set[int] | None = None, short: set[int] | None = None,
              repair: bool = False) -> tuple[int, str] | None:
    """End of the ``{"tool_calls": ...}`` envelope at ``start`` and its text with up to :data:`_REPAIRS` missing
    ``}``/``]`` added: before a ``]`` or ``}`` that closes an outer bracket, before the ``,`` of a ``{`` that follows
    a comma inside an object (the next call), and at the end. None when that is not enough or the text ends in a
    string. Qwen closed only two of a wrapper call's three objects (``"}}, , ]}``, live 2026-12-17).

    A reply cut inside the list is closed only when its last call has a complete ``arguments`` value: it would
    otherwise become a call with no or half its arguments, so a last call without that key keeps it all text. A
    closed list missing only the envelope's ``}`` is closed whatever its calls hold (tools with no arguments).
    ``repair`` adds any number when only the calls' own ``}`` (and the envelope's) are missing. ``short`` collects a
    start that needs more than :data:`_REPAIRS`, a call's own ``}`` among them, repaired or not.
    ``failed`` collects the ``{`` still open at the end of a failed scan whose own scan fails the same way."""
    out: list[str] = []
    stack: list[_Frame] = []
    last_call: _Frame | None = None

    def pop() -> _Frame:
        nonlocal last_call
        frame = stack.pop()
        if frame.args and stack and stack[-1].key == "function":
            stack[-1].args = True
        if frame.call:
            last_call = frame
        return frame

    def too_many() -> None:
        if own and short is not None:
            short.add(start)

    added = 0
    own = 0  # of these, a call's own }
    in_string = escaped = False
    last = ""  # the last character outside strings and whitespace (a string counts as its closing ")
    comma = 0  # where in ``out`` the last run of commas starts
    opened = 0  # where the last string starts
    key_start = False
    item: dict[str, Any] = {}  # only the current list item's keys, including its function's
    said: str | None = None  # the last short string: a key when a ":" follows
    for i in range(start, len(text)):
        ch = text[i]
        out.append(ch)
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
                said = text[opened + 1:i] if i - opened <= 20 else None
            continue
        if ch == '"':
            in_string, opened = True, i
            key_start = last in ("{", ",")
        elif ch == ":" and stack and stack[-1].opener == "{":
            frame = stack[-1]
            # Keep the batch together even if cut inside a value or a duplicate key hides it.
            if guarded is not None and start not in guarded and key_start and last == '"':
                inner = len(stack) == 4 and stack[-2].call and stack[-2].key == "function"
                if frame.call or inner:
                    fields = item["function"] if inner else item
                    key = said or ""  # a long key cannot be a call key
                    if key in fields:
                        guarded.add(start)
                    fields[key] = None
                    if _misplaced(item):
                        guarded.add(start)
                elif len(stack) == 1 and frame.key is not None and said == "tool_calls":
                    guarded.add(start)
            frame.key = said
            if said in ("arguments", "parameters"):
                stack[-1].args = True
        elif ch == "," and last != ",":
            comma = len(out) - 1
            if stack and stack[-1].key in _ARGUMENT_KEYS:
                stack[-1].done = True
        elif ch == "{" and last == "," and stack[-1].opener == "{":
            # A "{" can follow a comma in an object only as the next call: the one before was left open.
            out.insert(comma, "}")
            own += pop().call
            added += 1
        elif ch in "}]":
            opener = "{" if ch == "}" else "["
            if not any(frame.opener == opener for frame in stack):
                if own > _REPAIRS:
                    too_many()
                return None
            while stack[-1].opener != opener:
                frame = pop()
                out.insert(len(out) - 1, _CLOSER[frame.opener])
                own += frame.call
                added += 1
            pop()
        if ch in "{[":
            parent = stack[-1] if stack else None
            inside = parent is not None and (parent.inside or parent.key in ("arguments", "parameters"))
            call = ch == "{" and len(stack) == 2 and stack[1].opener == "["  # an item of the tool_calls list
            if call:
                item = {}
            elif ch == "{" and parent and parent.call and parent.key == "function":
                item["function"] = {}
                if guarded is not None and _misplaced(item):
                    guarded.add(start)
            stack.append(_Frame(ch, i, added, inside, call))
        if added > _REPAIRS and not (repair and added == own):
            too_many()
            if failed is not None:  # not the last three brackets: a batch, its list and its call can read alone
                failed.update(frame.pos for frame in stack[:-3] if added - frame.added > _REPAIRS)
            return None
        if not ch.isspace():
            last = ch
        if not stack:
            if added > _REPAIRS and short is not None:
                short.add(start)
            return i + 1, "".join(out)
    listed = len(stack) == 1 and not in_string  # only the envelope's } is missing
    if listed and repair and added == own and added + 1 > _REPAIRS and short is not None:
        short.add(start)
    elif in_string or len(stack) + added > _REPAIRS:
        own += any(frame.call and (frame.done or frame is stack[-1] and last == "}") for frame in stack)
        if listed or own > _REPAIRS:  # else the reply is cut: the whole calls before the cut still run
            too_many()
        if failed is not None:
            failed.update(frame.pos for depth, frame in enumerate(stack)
                          if in_string or len(stack) - depth + added - frame.added > _REPAIRS)
        return None
    inner = stack[-1]
    if any(frame.inside for frame in stack) or (len(stack) > 1 and inner.opener == "{" and not (
            inner.done or (inner.key in _ARGUMENT_KEYS and last not in ":,"))):
        return None
    open_call = next((depth for depth, frame in enumerate(stack) if frame.call), None)
    if len(stack) > 1 and not (any(frame.args for frame in stack[open_call:]) if open_call is not None
            else last_call is None or last_call.args):
        return None
    return len(text), "".join(out) + "".join(_CLOSER[frame.opener] for frame in reversed(stack))


def _batch_end(text: str, start: int) -> int:
    """End of the rejected batch at ``start``: past its list's ``]`` and the envelope's ``}``. The end of the text unless
    that is certain: up to there only calls' own ``}`` are missing, and nothing after it can belong to the batch. A
    misplaced ``]`` or a lost quote would put later items, or markup in their strings, outside it (they ran)."""
    stack: list[str] = []
    last = start  # the bracket before this one
    for part in _BATCH_PART.finditer(text, start):
        ch = part[0]
        if ch in "{[":
            stack.append(ch)
        elif ch in "}]":
            opener = "{" if ch == "}" else "["
            if opener not in stack:
                break
            while stack.pop() != opener:
                pass
            if len(stack) < 2:
                if ch == "}" or not stack or not _LAST_ITEM.match(text, last):
                    break
                close = _CALL_CLOSE.match(text, part.end())
                end = close.end() if close else part.end()
                more = _BATCH_MORE.match(text, end)
                if more and not more[0].lstrip("}]") == '"' == text[start - 1:start]:
                    break
                read = _balanced(text[start:end], 0, short=set(), repair=True)
                item = None if close else _NEXT_ITEM.match(text, end)
                try:
                    if item:  # the list's next item, unless it stands alone
                        after = _SPACE.match(text, _DIRECT_DECODER.raw_decode(text, item.end())[1]).end()
                        if text[after:after + 1] in (",", "]", "}", "{"):
                            break
                    if read and read[0] == end - start and _loads(_NULL_ITEM.sub(lambda m: m[1] or "", read[1])):
                        return end
                except (ValueError, RecursionError):
                    pass
                break
        elif len(ch) == 1:
            break
        if ch in "{}[]":
            last = part.start()
    return len(text)


def _read_object(text: str, start: int, scanner: _Scanner | None = None) -> tuple[int, Any] | None:
    """Parse the JSON object at ``start``; returns (end, value). One missing final ``}`` is allowed, and in a
    ``{"tool_calls": ...}`` envelope a few missing brackets anywhere (:func:`_balanced`)."""
    scanner = scanner or _Scanner(text)
    if _ENVELOPE.match(text, start):
        balanced = scanner.envelope(start)
        if balanced is None:
            return None
        end, raw = balanced
        scanner.repaired = raw
        if start in scanner.short:
            try:
                value = _DIRECT_DECODER.decode(raw)
            except (ValueError, RecursionError):
                return None
        else:
            value = _loads(raw)
        return (end, value) if isinstance(value, dict) else None
    scanned = scanner.object_end(start)
    if scanned is None:
        return None
    end, missing = scanned
    if missing > 1:
        return None
    value = _loads(text[start:end] + "}" * missing)
    return (end, value) if isinstance(value, dict) else None


def _no_constant(name: str) -> Any:
    raise ValueError(name)


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate key")
    return obj


def _call_run(runs: list[tuple[dict[str, Any], ...]], pairs: list[tuple[str, Any]]) -> Any:
    """As :func:`_unique_object`, but ``"name": X, "arguments": {...}`` given over and over is a tuple of calls
    (no JSON value reads as one), also added to ``runs``: the ``}, {`` between them is missing (live 2026-12-21)."""
    if len(pairs) < 4 or len(pairs) % 2 or not all(
            key == ("name", "arguments")[n % 2] and isinstance(value, (str, dict)[n % 2])
            for n, (key, value) in enumerate(pairs)):
        return _unique_object(pairs)
    run = tuple(dict(pairs[n:n + 2]) for n in range(0, len(pairs), 2))
    runs.append(run)
    return run


def _finite_number(raw: str) -> float:
    value = float(raw)
    # Compare decimal values as written and as JSON will send them, not the binary approximation of e.g. 0.1.
    try:
        if not math.isfinite(value) or Decimal(raw) != Decimal(str(value)):
            raise ValueError("lossy number")
    except InvalidOperation as exc:
        raise ValueError("number out of range") from exc
    return value


_DECODER = json.JSONDecoder(strict=False, parse_constant=_no_constant)
_DIRECT_DECODER = json.JSONDecoder(object_pairs_hook=_unique_object, parse_constant=_no_constant, parse_float=_finite_number)
_QUOTED_DECODER = json.JSONDecoder(strict=False, object_pairs_hook=_unique_object, parse_constant=_no_constant,
                                   parse_float=_finite_number)


def _valid_strings(value: Any) -> bool:
    # JSON accepts isolated surrogate escapes, but the cache and the response need UTF-8.
    if isinstance(value, str):
        return value.isascii() or not re.search(r"[\ud800-\udfff]", value)
    if isinstance(value, list):
        return all(_valid_strings(v) for v in value)
    if isinstance(value, dict):
        return all(_valid_strings(k) and _valid_strings(v) for k, v in value.items())
    return True


def _holds_object(value: Any) -> bool:
    return isinstance(value, dict) or (isinstance(value, list) and any(_holds_object(v) for v in value))


def _salvage_call(text: str, i: int) -> tuple[dict[str, Any], int] | None:
    """The call object at ``i`` (a ``{``) read pair by pair, and where it ends. Its ``}`` may be missing (before the
    next item or the ``]``), and a ``:`` may stand for the ``,`` between pairs (``"name": "x": "arguments"``,
    live 2026-12-18). Each value must be valid JSON, without NaN/Infinity, and no key may come twice."""
    obj: dict[str, Any] = {}
    i += 1
    while True:
        try:
            key, i = _DECODER.raw_decode(text, _SPACE.match(text, i).end())
            i = _SPACE.match(text, i).end()
            if not isinstance(key, str) or key not in _CALL_KEYS or key in obj or not text.startswith(":", i):
                return None
            obj[key], i = _DECODER.raw_decode(text, _SPACE.match(text, i + 1).end())
        except ValueError:
            return None
        i = _SPACE.match(text, i).end()
        sep = text[i:i + 1]
        after = _SPACE.match(text, i + 1).end()
        if sep == "}":
            return obj, i + 1
        if sep in (",", ":") and text.startswith('"', after):
            i += 1
        elif sep in (",", "]") and isinstance(args := obj.get("arguments"), dict) and not any(
                _holds_object(v) for v in args.values()):
            # Left open. With an object inside the arguments, a `}` lost in there would read the same, with the
            # pairs after it moved into that object: other arguments than were written.
            return obj, i
        else:
            return None


def _kinds(value: Any) -> set[str]:
    """The JSON Schema types ``value`` is an instance of."""
    if isinstance(value, bool):
        return {"boolean"}
    if isinstance(value, int):
        return {"integer", "number"}
    if isinstance(value, float):
        return {"number"}
    if isinstance(value, str):
        return {"string"}
    if isinstance(value, list):
        return {"array"}
    return {"object"} if isinstance(value, dict) else {"null"}


def _fits(value: Any, prop: Any) -> bool:
    """Whether a parameter's schema declares a type ``value`` has (also in ``anyOf``/``oneOf``) and, with an
    ``enum``, lists it. No declared type is no evidence, so it fits nothing."""
    if not isinstance(prop, dict):
        return False
    declared = _types(prop)
    for key in ("anyOf", "oneOf"):
        if isinstance(prop.get(key), list):
            declared |= {kind for branch in prop[key] for kind in _types(branch)}
    enum = prop.get("enum")
    if isinstance(enum, list) and not any(type(e) is type(value) and e == value for e in enum):
        return False
    return bool(declared & _kinds(value))


def _flat_call(text: str, i: int, schemas: dict[str, dict[str, Any] | None],
               direct: bool = False, mixed: bool = False) -> tuple[dict[str, Any], int] | None:
    """The call at ``i`` written without its ``arguments`` object, and where it ends:
    ``{"name": "fetch_url": "https://...", "max_chars": 10000}`` (live 2026-12-18, qwen3.8-max). The arguments are
    rebuilt only when the offered tool's schema leaves one reading (:func:`_flat_arguments`), else None.

    ``name`` comes first, a ``:`` may stand for the ``,`` only after it, and the ``}`` must be there. A member is
    ``"key": value``, or a bare value (one no ``:`` follows). In a direct batch, ``"name":"X":{...}`` may instead
    give the entire argument dictionary. Never assign it to a parameter or combine it with other members."""
    decoder = _DIRECT_DECODER if direct else _DECODER
    members: list[tuple[str | None, Any]] = []
    fused = False
    try:
        key, i = decoder.raw_decode(text, _SPACE.match(text, i + 1).end())
        i = _SPACE.match(text, i).end()
        if key != "name" or not text.startswith(":", i):
            return None
        name, i = decoder.raw_decode(text, _SPACE.match(text, i + 1).end())
        while True:
            i = _SPACE.match(text, i).end()
            sep = text[i:i + 1]
            if sep == "}":
                break
            if sep != "," and not (sep == ":" and not members):
                return None
            fused = fused or sep == ":"
            value, i = decoder.raw_decode(text, _SPACE.match(text, i + 1).end())
            i = _SPACE.match(text, i).end()
            if isinstance(value, str) and text.startswith(":", i):
                key = value
                value, i = decoder.raw_decode(text, _SPACE.match(text, i + 1).end())
                members.append((key, value))
            else:
                members.append((None, value))
    except ValueError:
        return None
    if not isinstance(name, str) or name not in schemas or not members:
        return None
    if not fused and all(key is not None for key, _ in members):
        # Intact keyed items only go through the checked reader, never a lenient retry.
        return None
    schema = schemas[name]
    if direct:
        if not schema or schema.get("type") != "object":
            return None
        key, value = members[0]
        if mixed and fused and len(members) == 1 and key == "arguments" and isinstance(value, dict):
            call = _checked_call({"name": name, "arguments": value}, schemas)
            return (call, i + 1) if call else None
        if len(members) == 1 and fused and key is None and isinstance(value, dict):
            props = schema.get("properties")
            # Even an optional object slot (or an untyped one) could take the whole value.
            if not value or not isinstance(props, dict) or any(
                    not _types(p) or "object" in _types(p) or "anyOf" in p or "oneOf" in p for p in props.values()):
                return None
            members = list(value.items())
            schema = {"required": [], **schema}
        required = schema.get("required")
        if not isinstance(required, list) or not all(isinstance(k, str) for k in required):
            return None
    args = _flat_arguments(members, schema, fused)
    if direct and args and (not _valid_strings(args) or not _checked_value(args, schema)):
        return None
    return ({"name": name, "arguments": args}, i + 1) if args is not None else None


def _checked_value(value: Any, prop: Any, *, open_arguments: bool = False) -> bool:
    """Check declared array items and nested object fields too, without coercing their values."""
    if not _fits(value, prop):
        return False
    # A union's type alone says nothing about the branch's enum or array items.
    for key in ("anyOf", "oneOf"):
        if key in prop:
            if not isinstance(prop[key], list):
                return False
            matches = sum(_checked_value(value, branch) for branch in prop[key])
            if not matches or key == "oneOf" and matches != 1:
                return False
    if "type" in prop and not _types(prop) & _kinds(value):
        return False
    if isinstance(value, list) and "items" in prop:
        return all(_checked_value(item, prop["items"]) for item in value)
    if isinstance(value, dict):
        props, required = prop.get("properties"), prop.get("required", [])
        return (isinstance(props, dict) and isinstance(required, list)
                and all(isinstance(k, str) and k in value for k in required)
                and all((open_arguments and k == "arguments" and isinstance(v, dict) and props.get(k) == {"type": "object"})
                        or _checked_value(v, props.get(k)) for k, v in value.items()))
    return True


def _flat_arguments(members: list[tuple[str | None, Any]], schema: dict[str, Any] | None,
                    fused: bool) -> dict[str, Any] | None:
    """Arguments from flattened members, or None unless the schema maps every one with no choice left: each key a
    parameter (not a call key) whose type it has; each bare scalar the ONE parameter, required or not, whose type it
    has, and that one required; every required parameter given once.

    The first member after the name's ``:`` (``fused``) is the argument whose key the name took, so only parameters
    no key gives compete for it. Any other bare value may be a string's tail split off by a quote or a stray note:
    every parameter competes."""
    props = schema.get("properties") if schema else None
    required = schema.get("required") if schema else None
    if not isinstance(props, dict) or not isinstance(required, list):
        return None
    keyed = {key for key, _ in members if key is not None}
    args: dict[str, Any] = {}
    for n, (key, value) in enumerate(members):
        if key is None:
            # An object could be the arguments themselves with the key lost; a list or null says too little; (the
            # start of) a parameter's or call key's name is a key whose value was lost (`"argum"}]}`).
            if not isinstance(value, (str, int, float)) or isinstance(value, str) and any(
                    known.startswith(value) for known in (*props, *_CALL_KEYS)):
                return None
            fits = [p for p in props if (n or not fused or p not in keyed) and _fits(value, props[p])]
            if len(fits) != 1 or fits[0] not in required:
                return None
            key = fits[0]
        elif key in _CALL_KEYS or not _fits(value, props.get(key)):
            return None
        if key in args:
            return None
        args[key] = value
    return args if all(p in args for p in required) else None


def _salvage(text: str, start: int, names: set[str], fenced: bool,
             schemas: dict[str, dict[str, Any] | None], mode: str = "") -> tuple[int, Any] | None:
    """A ``{"tool_calls": [...]}`` envelope that does not parse, read call by call (:func:`_salvage_call`), when it
    is the tail of the reply (see :func:`_salvage_site` for where it may start).

    qwen3.8-max dropped every call's ``}``, wrote ``:`` for a ``,``, empty items and too many or too few closers
    (``]}}``, ``]}}]``, ``]``; live 2026-12-18), always as the last thing in the reply. Only commas may lie between
    the calls; after them the list's ``]`` must come, then only whitespace and closers to the end of the reply (or
    of a ``fenced`` block that ends it). Every call must name an offered tool and have an ``arguments`` object, or
    be a flattened call the tool's schema reads one way only (:func:`_flat_call`); otherwise None.

    Direct argument dictionaries need their own unfenced paragraph and an intact list. Only the outer ``}`` may
    be absent; every sibling must pass the same schema checks. Keyed calls require the outer brace too, even
    when mixed with a bare scalar or colon-for-comma sibling. Inline and fenced forms stay text.

    ``pairs`` reads a keyed batch in which at least one object holds several calls (:func:`_call_run`). It may follow
    prose that announces an action (:func:`_shown`), and the outer ``}`` may be absent. ``bare`` is the same for a list
    or one object without the wrapper: nothing may be absent."""
    bare = mode == "bare"
    head = _ENVELOPE.match(text, start)
    i = start if bare else _SPACE.match(text, head.end()).end() if head else -1
    if not bare and not text.startswith("[", i):
        return None
    if mode:
        previous = text[text.rfind("\n", 0, start - 1) + 1:start] if start else ""
        prefix = text[:start].strip()
        shown = _shown(prefix) if bare or mode == "pairs" else (
            previous.strip() or prefix and not _ACTION.fullmatch(prefix))
        if fenced or shown or "," in text[start:i]:
            return None
    calls = []
    if bare or mode == "pairs":
        runs: list[tuple[dict[str, Any], ...]] = []
        decoder = json.JSONDecoder(object_pairs_hook=partial(_call_run, runs), parse_constant=_no_constant,
                                   parse_float=_finite_number)
        try:
            items, end = decoder.raw_decode(text, i)
        except ValueError:
            return None
        items = items if isinstance(items, list) else [items]
        # A run that is not an item of the list itself sits in some call's arguments.
        if not runs or sum(isinstance(item, tuple) for item in items) != len(runs) or text[end:].strip() not in (
                ("",) if bare else ("", "}")):
            return None
        for item in items:
            for member in item if isinstance(item, tuple) else (item,):
                call = _checked_call(member, schemas)
                if call is None:
                    return None
                calls.append(call)
        return len(text.rstrip()), {"tool_calls": calls}
    if mode == "keyed":
        # Re-read the original, not the comma/bracket-repaired or last-key-wins version.
        try:
            value, end = _DIRECT_DECODER.raw_decode(text, start)
        except ValueError:
            return None
        if text[end:].strip() or not _is_wrapper(value) or value.keys() != {"tool_calls"}:
            return None
        for item in value["tool_calls"]:
            call = _checked_call(item, schemas)
            if call is None:
                return None
            calls.append(call)
        return end, {"tool_calls": calls}
    end = i + 1
    mixed = mode == "mixed"
    saw_keyed = False
    while True:
        i = _GAP.match(text, end).end()
        if not text.startswith("{", i):
            break
        if mode:
            if text[end:i].strip() != ("," if calls else ""):
                return None
            if not _DIRECT.match(text, i):
                try:
                    item, end = _DIRECT_DECODER.raw_decode(text, i)
                except json.JSONDecodeError:
                    pass  # A bare scalar or a colon for a comma still needs the flat reader.
                except ValueError:
                    return None
                else:
                    call = _checked_call(item, schemas)
                    if call is None:
                        return None
                    saw_keyed |= _misplaced(item)
                    calls.append(call)
                    continue
            read = _flat_call(text, i, schemas, direct=True, mixed=mixed)
        else:
            read = _salvage_call(text, i) or _flat_call(text, i, schemas)
        if read is None:
            return None
        call, end = read
        name = call.get("name")
        if (_misplaced(call) or not isinstance(name, str) or not isinstance(call.get("arguments"), dict)
                or _resolve(name, names) is None):
            return None
        calls.append(call)
    i = _ITEM_GAP.match(text, end).end()
    gap = text[end:i]
    if mixed and not saw_keyed:
        return None
    if saw_keyed and not gap.rstrip().endswith("}"):
        return None
    if mode and not re.fullmatch(r"\s*\]\s*\}?\s*", gap):
        return None
    if not calls or "]" not in gap or "," in gap[gap.index("]"):]:
        return None
    if i < len(text):
        line = text.rfind("\n", end, i)
        if not fenced or line < 0 or text[line:i].strip() or not _FENCE_END.match(text, i):
            return None
    while i > end and text[i - 1].isspace():
        i -= 1
    return i, {"tool_calls": calls}


def _salvage_site(text: str, pos: int, fences: list[tuple[int, int]]) -> bool | None:
    """Whether a broken envelope at ``pos`` may be read call by call, and if so whether it is in a fence; None if not.

    It must begin its line (no quote, diff or list marker, no indentation) outside a fenced block, or begin the
    line right below a ``` / ```json opener. A call only shown in an answer must never run."""
    if pos and text[pos - 1] != "\n":
        return None
    k = bisect.bisect_left(fences, (pos,))
    if k % 2 == 0:
        return False
    start, end = fences[k - 1]
    if end + 1 != pos or not _JSON_FENCE.fullmatch(text[start:end].rstrip("\r")):
        return None
    return True


def _shown(prefix: str) -> bool:
    """Whether the prose before a batch may be showing it: its last paragraph does not announce an action, or an
    earlier one introduces quoted material."""
    if not prefix:
        return False
    *earlier, last = re.split(r"\n\s*\n", prefix)
    said = [_INLINE.sub("x", part.lower().replace("’", "'")) for part in earlier]
    return not _tagged_action(last.strip()) or any(_INTRODUCES.search(part) or _TAG_EXAMPLE.search(part) for part in said)


def _brackets_closed(text: str, end: int, skip: list[tuple[int, int]], *, strays: bool = False) -> bool:
    """Whether ``text[:end]``, less the ``skip`` spans (parsed calls), closes every ``{`` and ``[`` it opens, in order.
    With ``strays``, a closer that closes nothing does not count."""
    stack: list[str] = []
    cursor = 0
    for start, stop in [*sorted(span for span in skip if span[0] < end), (end, end)]:
        for match in _BRACKET.finditer(text, cursor, max(cursor, start)):
            ch = match.group()
            if ch in _CLOSER:
                stack.append(_CLOSER[ch])
            elif stack and stack[-1] == ch:
                stack.pop()
            elif not strays:
                return False
        cursor = max(cursor, stop)
    return not stack


def _misplaced(obj: Any, schemas: dict[str, Any] | None = None) -> bool:
    """Would the ordinary call reader ignore fields or choose between two argument sources?"""
    if not isinstance(obj, dict):
        return False
    fn = obj.get("function")
    if isinstance(fn, dict):
        if obj.keys() - {"function", "id", "type"} or fn.keys() - {"name", "tool", "arguments", "parameters"}:
            return True
        obj = fn
    elif obj.keys() & {"name", "tool", "function"} and obj.keys() - _CALL_KEYS:
        return True
    if len(obj.keys() & {"name", "tool", "function"}) > 1 or "arguments" in obj and "parameters" in obj:
        return True
    if schemas is None:
        return False
    if "arguments" in obj or "parameters" in obj:
        raw = obj.get("arguments", obj.get("parameters"))
        return not isinstance(_loads(raw) if isinstance(raw, str) else raw, dict)
    # A flattened id/type could instead be call metadata. Don't silently turn it into {}.
    name = obj.get("name")
    schema = schemas.get(name) if isinstance(name, str) else None
    props = schema.get("properties") if schema else None
    return isinstance(props, dict) and bool(obj.keys() & props.keys() & {"id", "type"})


def _checked_call(item: Any, schemas: dict[str, dict[str, Any] | None]) -> dict[str, Any] | None:
    """One exact name and one location for all arguments. Never merge inner and outer fields."""
    if not isinstance(item, dict):
        return None
    fields = item.copy()
    if "function" in fields:
        fn = fields.pop("function")
        if not isinstance(fn, dict) or fields.keys() - {"id", "type", "arguments"}:
            return None
        if not isinstance(fields.get("id", ""), str) or fields.get("type", "function") != "function":
            return None
        if "arguments" in fields and fn.keys() != {"name"}:
            return None
        fields = {**fn, "arguments": fields["arguments"]} if "arguments" in fields else fn.copy()
    name = fields.pop("name", None)
    schema = schemas.get(name) if isinstance(name, str) else None
    if not schema or schema.get("type") != "object":
        return None
    if fields.keys() == {"arguments"}:
        args = fields["arguments"]
        if isinstance(args, str):
            try:
                args = _DIRECT_DECODER.decode(args)
            except (ValueError, RecursionError):
                return None
    elif fields.keys() & _CALL_KEYS:
        return None
    else:
        args = fields
    if not isinstance(args, dict) or not _valid_strings(args) or not _checked_value(args, schema):
        return None
    return {"name": name, "arguments": args}


def _offered_call(item: dict[str, Any], schemas: dict[str, dict[str, Any] | None]) -> dict[str, Any] | None:
    """:func:`_checked_call`, also for a call in ``UseTool``: kept in it when that is offered, else taken out."""
    args = item["arguments"]
    if item["name"] != "UseTool" or not _nested_call(args):
        return _checked_call(item, schemas)
    if "UseTool" not in schemas:
        return _checked_call(args, schemas)
    schema = schemas["UseTool"]
    props = schema.get("properties") if schema else None
    if not isinstance(props, dict) or args.get("name") in schemas and not _checked_call(args, schemas):
        return None
    slot = props.get("arguments")
    if isinstance(slot, dict) and slot.get("type") == "object" and slot.keys() <= {"type", "description", "additionalProperties"}:
        schema = {**schema, "properties": {**props, "arguments": {"type": "object"}}}
    return item if _valid_strings(args) and _checked_value(args, schema, open_arguments=True) else None


def _all_offered(value: dict[str, Any], schemas: dict[str, dict[str, Any] | None]) -> bool:
    """Whether a batch holds nothing but calls that pass :func:`_offered_call`."""
    return _is_wrapper(value) and value.keys() == {"tool_calls"} and all(
        isinstance(item, dict) and item.keys() == {"name", "arguments"} and isinstance(item["arguments"], dict)
        and _offered_call(item, schemas) for item in value["tool_calls"])


def _missing_args_batch(text: str, tools: list[OpenAITool]) -> tuple[list[ToolCall], str]:
    """The batch that ends the reply when calls in it lack the ``{`` of their arguments (live 2026-12-22), and the prose
    before it. Any call may lack its own ``}``: a ``, {`` or ``]`` after complete arguments can only follow a whole call.
    Everything else is read strictly, never a subset. With every ``{`` in place :func:`_balanced` repairs it."""
    first = _CALL_START.search(text)
    head = _BATCH_HEAD.match(text, first.start()) if first else None
    if not head:
        return [], ""
    i = head.end()
    items: list[dict[str, Any]] = []
    repaired = False
    while text.startswith("{", i):
        opened = closed = True
        prefix = _MISSING_ITEM.match(text, i)
        if prefix:
            item, end = _DIRECT_DECODER.decode(prefix[0] + "{}}"), prefix.end()
            opened = not text.startswith('"', end)
            if opened:
                args, end = _DIRECT_DECODER.raw_decode(text, end)
            else:
                flat = _FLAT_ARGS.match(text, end)
                args = _DIRECT_DECODER.decode("{" + flat[0]) if flat else {}
                if not flat or args.keys() & (_CALL_KEYS | {"tool_calls"}):
                    return [], ""
                end = flat.end()
            item["arguments"] = args
            close = _CALL_CLOSE.match(text, end)
            closed, end = bool(close), close.end() if close else end
        else:
            item, end = _DIRECT_DECODER.raw_decode(text, i)
        if item.keys() != {"name", "arguments"} or not isinstance(item["arguments"], dict):
            return [], ""
        repaired = repaired or not opened
        items.append(item)
        i = _GAP.match(text, end).end()
        if text.startswith("]", i):
            # Only one item, short of nothing but the `{`, can end in empty slots (`}}, , ]`).
            slots = "," in text[end:i] and (not closed or len(items) > 1)
            if not repaired or slots or not _BATCH_TAIL.match(text, i):
                return [], ""
            break
        if text[end:i].strip(" \t\r\n") != ",":
            return [], ""
    else:
        return [], ""
    schemas = _schemas(tools, unique=True)
    calls: dict[tuple[str, str], ToolCall] = {}
    for item in items:
        call = _offered_call(item, schemas)
        if call is None:
            return [], ""
        key = (call["name"], json.dumps(call["arguments"], sort_keys=True, ensure_ascii=False))
        if key not in calls:
            calls[key] = ToolCall(call["name"], call["arguments"])
    return list(calls.values()), re.sub(r"\n{3,}", "\n\n", text[:head.start()]).strip()


def _quote_readings(text: str, start: int, scanner: _Scanner) -> list[Any] | None:
    """Every way to read ``text[start:]`` as one envelope when any quote in a string of some call's arguments may be a
    literal one; None when that takes more than :data:`_QUOTE_STEPS` or :data:`_READINGS`.

    A reading is a chain ``(before, start, end, put)`` of changes, last first: ``put`` replaces the text; None is the
    inside of a string, False of one in a list. Keys and strings outside the arguments must be intact, and spare commas
    may stand only between calls: `"say "hi",}` can as well be a last quote that became a comma."""
    size = len(text)

    def structure(i: int, frame: Any, fresh: bool, edits: Any) -> tuple[int, Any, Any] | None:
        """Read on from inside ``frame`` (bracket, in arguments, parent) to the next string that may hold quotes, or to
        the end. ``fresh``: nothing in the bracket yet."""
        while True:
            scanner.steps -= 1
            gap = _GAP.match(text, i)
            commas, at, i = gap[0].count(","), i, gap.end()
            ch = text[i:i + 1]
            if not ch:  # the envelope's } may be missing
                return (size, None, (edits, size, size, "}")) if not (frame[2] or fresh or commas) else None
            if frame[1] and commas > (not fresh and ch not in "}]"):
                return None
            if ch in "}]":
                if ch != _CLOSER[frame[0]]:
                    return None
                if commas:
                    edits = (edits, at, i, "")
                i, frame, fresh = i + 1, frame[2], False
                if frame is None:
                    return (size, None, edits) if _SPACE.match(text, i).end() == size else None
                continue
            if not fresh and not commas:
                return None
            if commas > (not fresh):
                edits = (edits, at, i, "" if fresh else ",")
            inside = frame[1]
            if frame[0] == "{":
                key = _STRING.match(text, i)
                colon = key and _COLON.match(text, key.end())
                if not colon:
                    return None
                inside = inside or key[0] in ('"arguments"', '"parameters"')
                i = colon.end()
                ch = text[i:i + 1]
            if ch in ("{", "["):
                i, frame, fresh = i + 1, (ch, inside, frame), True
                continue
            if ch == '"' and frame[1]:
                return i, frame, edits
            value = (_STRING if ch == '"' else _SCALAR).match(text, i)
            if not value:
                return None
            i, fresh = value.end(), False

    readings: list[Any] = []
    first = structure(start + 1, ("{", False, None), True, None)
    todo = [first] if first else []
    while todo:
        i, frame, edits = todo.pop()
        if i == size:
            readings.append(edits)
            if len(readings) > _READINGS:
                return None
            continue
        closing = scanner.closing()
        for k in range(bisect.bisect_right(closing, i), len(closing)):
            if scanner.steps <= 0:
                return None
            node = structure(closing[k] + 1, frame, False, (edits, i + 1, closing[k], None if frame[0] == "{" else False))
            if node:
                todo.append(node)
    return readings


def _lacks(value: Any, schema: Any) -> bool:
    """Whether a required key is missing, or a string is not in its enum, anywhere in ``value``."""
    if not isinstance(schema, dict):
        return False
    if isinstance(value, str):
        return isinstance(schema.get("enum"), list) and value not in schema["enum"]
    if isinstance(value, list):
        return any(_lacks(item, schema.get("items")) for item in value)
    if not isinstance(value, dict):
        return False
    props, required = schema.get("properties"), schema.get("required")
    return isinstance(required, list) and any(isinstance(key, str) and key not in value for key in required) or (
        isinstance(props, dict) and any(_lacks(item, props.get(key)) for key, item in value.items()))


def _declared(value: Any, schema: Any, keys: set[str]) -> bool:
    """Whether every object in ``value`` has declared properties; their names go to ``keys``."""
    if isinstance(value, list):
        items = schema.get("items") if isinstance(schema, dict) else None
        return all([_declared(item, items, keys) for item in value])
    if not isinstance(value, dict):
        return True
    props = schema.get("properties") if isinstance(schema, dict) else None
    if not isinstance(props, dict):
        return False
    keys.update(props)
    return all([_declared(item, props.get(key), keys) for key, item in value.items()])


def _spans(reading: Any) -> Iterator[tuple[int, int, bool]]:
    """Inside of each argument string of a reading (:func:`_quote_readings`), last first, and whether it is in a list."""
    while reading:
        reading, start, end, put = reading
        if not isinstance(put, str):
            yield start, end, put is False


def _never_escaped(inside: str) -> bool:
    """Whether the backslashes in a string with bare quotes look like its own text: then its escapes would change it."""
    return bool(_NOT_ESCAPED.search(inside)) or any(
        m[1] and len(m[1]) <= _SHORT_LITERAL and _CONTROL.search(m[1]) for m in _LITERAL.finditer(inside.replace('"""', "")))


def _checked_calls(items: list[Any], names: set[str],
                   schemas: dict[str, dict[str, Any] | None]) -> list[tuple[str, dict[str, Any]]]:
    """Every item as a call that passes :func:`_offered_call`, else none."""
    calls = []
    for item in items:
        call = _as_call(item, names, bare=False)
        checked = _offered_call({"name": call[0], "arguments": call[1]}, schemas) if call else None
        if not checked:
            return []
        calls.append((checked["name"], checked["arguments"]))
    return calls


def _with_separator(raw: str) -> tuple[list[Any], str | None] | None:
    """The items of an envelope with its missing separator put back: a colon after a key (then also the string it goes
    before), a comma before a quoted key, or the commas between calls (then None if each of those starts its line). No
    items when it is damaged in another way too, None when a missing separator is not the first damage."""
    i = _SPACE.match(raw, _ENVELOPE.match(raw).end()).end() + 1
    items: list[Any] = []
    between = inside = False
    value: str | None = None
    try:
        while not raw.startswith("]", at := _GAP.match(raw, i).end()):
            if items and "," not in raw[i:at] and raw.startswith("{", at):
                between = True
                value = value if "\n" in raw[i:at] else ""
            try:
                item, i = _QUOTED_DECODER.raw_decode(raw, at)
            except json.JSONDecodeError as exc:
                colon = exc.msg.startswith("Expecting ':'")
                if inside or not colon and not (exc.msg.startswith("Expecting ','") and _VALUE.match(raw, exc.pos)):
                    raise
                if not colon and not _KEY.match(raw, exc.pos):
                    # In a list, or the key's colon is gone as well. After a quote it is one only if a whole value stands there.
                    if raw[:exc.pos].rstrip().endswith('"'):
                        _QUOTED_DECODER.raw_decode(raw, exc.pos)
                    return [], ""
                inside = True
                word = _STRING.match(raw, exc.pos) if colon else None
                value = word[0][1:-1] if word else ""
                raw = raw[:exc.pos] + (":" if colon else ",") + raw[exc.pos:]
                item, i = _QUOTED_DECODER.raw_decode(raw, at)
            items.append(item)
    except (ValueError, RecursionError):
        return ([], "") if between or inside else None
    if not between and not inside:
        return None
    return (items if between != inside and raw[at + 1:].strip(" \t\r\n,") in ("", "}") else []), value


def _known_keys(calls: list[tuple[str, dict[str, Any]]], schemas: dict[str, dict[str, Any] | None]) -> set[str]:
    """The keys these calls can have."""
    keys = set(_CALL_KEYS)
    for call in calls:
        while call:
            _declared(call[1], schemas.get(call[0]), keys)
            call = _nested_call(call[1])
    return keys


def _two_places(items: list[Any], names: set[str], schemas: dict[str, dict[str, Any] | None]) -> bool:
    """Whether the ``}`` a batch lost can also have closed the object at the end of some call's arguments earlier: its last
    members are arguments of the call as well."""
    for item in items:
        call = _name_args(item, bare=False)
        name, args = (_resolve(call[0], names, quiet=True), call[1]) if call else (None, {})
        key, last = next(reversed(args.items()), ("", None))
        members = list(last.items()) if isinstance(last, dict) else []
        props = (schemas.get(name or "") or {}).get("properties")
        for k in range(len(members) - 1, 0, -1):
            if members[k][0] in args or not isinstance(props, dict) or members[k][0] not in props:
                break
            moved = {**args, key: dict(members[:k]), **dict(members[k:])}
            if _checked_call({"name": name, "arguments": moved}, schemas):
                return True
    return False


def _inner_quotes(text: str, start: int, names: set[str], schemas: dict[str, dict[str, Any] | None],
                  scanner: _Scanner) -> list[tuple[str, dict[str, Any]]] | None:
    """The calls of the envelope at ``start`` that ends the reply, when unescaped quotes in its argument strings are its
    only damage (``decode("latin1")``, live 2026-12-23). Empty when it must stay text, None when it is no such batch.

    A string can always run on over the strings after it, so nearly every batch has other readings. Only one in which a
    call lacks a required argument, or has a string its enum does not list, is ruled out. A key the schema does not know
    rules out nothing. The one reading left is still refused when a string in it holds what looks like the next key,
    item or call: those were damaged in another way, and the string ran on over them. So is one with other blanks around
    any argument string than the batch has elsewhere: it can have lost its own first or last quote. And one whose strings
    look as if nothing in them was escaped (:func:`_never_escaped`)."""
    tail = text.rstrip()
    if not tail.endswith("]") and not (tail.endswith("}") and tail[:-1].rstrip().endswith("]")):
        return None
    readings = _quote_readings(text, start, scanner)
    if readings is not None and not all(any(_STRAY.search(text, a, b) for a, b, _ in _spans(r)) for r in readings or [None]):
        return None  # it reads without a stray quote, or not at all: the damage is something else
    only: tuple[Any, Any, set[str], bool] | None = None
    for reading in readings or []:
        pieces, stop, edits = [], len(text), reading
        while edits:
            edits, a, b, put = edits
            pieces += [text[b:stop], put if isinstance(put, str) else _STRAY.sub(r'\1\\"', text[a:b])]
            stop = a
        pieces.append(text[start:stop])
        try:
            value = _QUOTED_DECODER.decode("".join(reversed(pieces)))
        except (ValueError, RecursionError):
            return []
        keys = {"name", "arguments", "parameters"}
        fits = known = True
        for item in value["tool_calls"] if _is_wrapper(value) else []:
            call = _name_args(item, bare=False)
            while call:
                schema = schemas.get(_resolve(call[0], names, quiet=True) or "") or {}
                fits = fits and not _lacks(call[1], schema)
                declared = _declared(call[1], schema, keys)
                call = _nested_call(call[1])
                known = known and (declared or call is not None)  # a wrapper's arguments are checked as the inner call's
        if fits:
            if only:
                return []
            only = value, reading, keys, known
    if not only or not _is_wrapper(only[0]) or only[0].keys() != {"tool_calls"}:
        return []
    value, reading, keys, known = only
    alt = "|".join(re.escape(key) for key in keys)
    swallowed = re.compile(rf'"(?:[\s}}\]]*,[\s,{{}}\[\]]*|\s+)(?:"(?:{alt})\b|(?:{alt})\s*[":])|"(?:tool_calls|arguments|parameters)"'
                           rf'|"\s*"(?:{alt})"\s*(?:{_VALUE.pattern})')
    blanks = dict(zip(":,", spacing.groups() if (spacing := _SPACING.search(text, start)) else "  ")) | {"[": ""}
    for a, b, listed in _spans(reading):
        i = a - 1
        while text[i - 1] in " \t":
            i -= 1
        if text[i:a - 1] != blanks.get(text[i - 1], text[i:a - 1]) or _BLANK_END.match(text, b):
            return []
        inside = text[a:b]
        if _never_escaped(inside):
            return []
        if _STRAY.search(inside):
            # A comma where a string could end and the next begin: that one's key can be lost. `split(",")` is code, as
            # long as the batch itself puts a blank there.
            if any(m[1] and m[1].strip() == "," and (m[1] != "," or not blanks[","]) for m in _LITERAL.finditer(inside)):
                return []
            inside = _ESCAPE.sub("_", inside)  # an escaped quote is text for certain
            # A single one at one end can be the string's own, twice.
            if inside.count('"') == 1 < len(inside) and '"' in (inside[0], inside[-1]) or _KEY_LOST.search(inside):
                return []
            if (_KEY_INSIDE.search(inside) or swallowed.search(inside)
                    or (listed or not known) and _ITEM_INSIDE.search(inside) or listed and _ITEM_SEAM.search(text, a, b)):
                return []
    return _checked_calls(value["tool_calls"], names, schemas)


def _items_whole(text: str, start: int) -> bool:
    """Whether every item of the envelope at ``start`` reads on its own up to the list's end and that ends the line: then
    no quote of it is damaged, only what stands between or after the items."""
    i = _SPACE.match(text, _ENVELOPE.match(text, start).end()).end() + 1
    try:
        while not text.startswith("]", i := _GAP.match(text, i).end()):
            _, i = _DECODER.raw_decode(text, i)
    except (ValueError, RecursionError):
        return False
    return _LIST_END.match(text, i) is not None


def _later_batch(text: str, start: int, pairs: bool) -> int:
    """Where a later batch starts that reads whole to the end of the reply, else ``start``."""
    at = text.rfind("{", start + 1, max(text.rfind('"tool_calls"'), 0))
    if at >= 0 and _ENVELOPE.match(text, at):
        read = _read_object(text, at, _Scanner(text, pairs))
        if read and _CLOSERS.fullmatch(text, read[0]):
            return at
    at = text.rfind("\n[", start) + 1
    if at:
        try:
            _DECODER.decode(text[at:])
            return at
        except (ValueError, RecursionError):
            pass
    return start


def _tagged_head(text: str) -> re.Match[str] | None:
    """Find a possible batch terminator, ignoring literal tags inside argument strings."""
    if "<" not in text or not (head := _ENVELOPE.search(text)):
        return None
    scanner = _Scanner(text)
    start, quoted = head.end(), False
    for tag in _TOOL_END.finditer(text, start):
        quoted, _ = _raw_state(text, start, tag.start(), quoted, 0)
        start = tag.end()
        if quoted and _SPACE.match(text, start).end() < len(text):
            stop = scanner.object_end(head.start())
            if not stop or stop[1] or tag.start() < stop[0]:
                continue
        return head
    return None


def _tag_in_prose(text: str, head: re.Match[str], tools: list[OpenAITool]) -> bool:
    """Only an intact, independent envelope may return to the ordinary reader before a tag mention."""
    try:
        value, end = _DIRECT_DECODER.raw_decode(text, head.start())
        if not _is_wrapper(value) or value.keys() != {"tool_calls"} or not value["tool_calls"]:
            return False
        tag = _TOOL_END.search(text, end)
        if not tag or tag.group() != "</tool>" or _GAP.fullmatch(text, end, tag.start()):
            return False
        # A continuation or another batch must not expose individual siblings to _find.
        tail = text[end:]
        if "{" in tail or not _brackets_closed(tail, len(tail), []) or _NATIVE.search(tail) or _LEGACY.search(tail):
            return False
        prefix = text[:head.start()].rstrip()
        if prefix and not _tagged_action(prefix):
            return False
        schemas = _schemas(tools, unique=True)
        seen = set()
        for item in value["tool_calls"]:
            call = _checked_call(item, schemas)
            if not call:
                return False
            seen.add(json.dumps(call, sort_keys=True))
        return len(seen) == len(value["tool_calls"])
    except (ValueError, RecursionError):
        return False


def _tagged_arguments(text: str, start: int, scanner: _Scanner) -> tuple[dict[str, Any], int]:
    try:
        args, end = _DIRECT_DECODER.raw_decode(text, start)
    except json.JSONDecodeError as exc:
        # Only a literal drive path whose EVERY slash is an invalid JSON escape. Never reinterpret e.g. \t.
        key = text.rfind('"path"', start, exc.pos)
        path = _RAW_PATH.match(text, key) if key >= 0 else None
        stop = scanner.object_end(start)
        if not path or path.start(1) + 2 != exc.pos or not stop or stop[1]:
            raise
        end = stop[0]
        raw = path.group(1)
        args = _DIRECT_DECODER.decode(text[start:path.start(1)] + raw.replace("\\", "\\\\") + text[path.end(1):end])
        if args.get("path") != raw or any(_holds_object(v) for v in args.values()):
            raise
    path_value = args.get("path")
    if isinstance(path_value, str) and re.search(r"[\x00-\x1f]", path_value):
        raise ValueError("control character in path")
    return args, _SPACE.match(text, end).end()


def _tagged_action(prefix: str) -> bool:
    """One plain paragraph whose last intent is an action, with no quotation, instruction or demonstration in it."""
    if len(prefix) > PROSE_LIMIT:
        return False
    line = prefix.lower().replace("’", "'")
    if "tool_call" in line or "function_call" in line:
        return False
    line = re.sub(r" *[—–] *", ", ", _TAG_NAME.sub("x", line))
    if not re.fullmatch(r"[a-z](?:[a-z0-9 ,.\-_/\\()]|(?<=[a-z])'(?=[a-z]))*[.:]", line) or _TAG_EXAMPLE.search(line):
        return False
    intents = list(_TAG_INTENT.finditer(line))
    if any(_TAG_MADE.match(line, m.end()) for m in intents):
        return False
    last = line[line.rfind(". ") + 1:].lstrip()
    if _TAG_STATUS.fullmatch(last):
        return "n't" not in last and not _TAG_MADE.match(last)
    if not intents:
        return False
    # Earlier sentences may be a thought or describe something that isn't working. Don't take them for the intent.
    sentence = line.rfind(". ", 0, intents[-1].end()) + 1
    intents = [m for m in intents if m.end() > sentence]
    return "n't" not in line[intents[0].start():] and all(_TAG_VERB.match(line, m.end()) for m in intents)


def _tagged_batch(text: str, tools: list[OpenAITool], head: re.Match[str]) -> tuple[list[ToolCall], str]:
    """A final `] </tool>` batch. Only UseTool may lack its own brace, never its inner call's arguments."""
    site = re.fullmatch(r"(?:(?!<tool>)(\S[^\r\n]*)\r?\n)?(?:[ \t]*\r?\n)*(?:<tool>[ \t]*(?:\r?\n)?)?",
                        text[:head.start()])
    if not site or "," in head.group():
        return [], text
    prefix = (site[1] or "").rstrip()
    if prefix and not _tagged_action(prefix):
        return [], text
    i = _SPACE.match(text, head.end()).end()
    if not text.startswith("[", i):
        return [], text
    i = _SPACE.match(text, i + 1).end()
    schemas = _schemas(tools, unique=True)
    scanner = _Scanner(text)
    calls = []
    seen = set()
    while item := _MISSING_ITEM.match(text, i):
        wrapped = item[1] == "UseTool"
        if wrapped:
            item = _MISSING_ITEM.match(text, item.end())
            if not item:
                return [], text
        if not text.startswith("{", item.end()):
            return [], text
        args, end = _tagged_arguments(text, item.end(), scanner)
        if not text.startswith("}", end):
            return [], text
        end = _SPACE.match(text, end + 1).end()
        name = item[1]
        inner = {"name": name, "arguments": args}
        if wrapped:
            if text.startswith("}", end):
                end = _SPACE.match(text, end + 1).end()
            elif any(_holds_object(v) for v in args.values()):
                return [], text  # The missing brace could belong to a nested argument.
        if name in schemas and not _checked_call(inner, schemas):
            return [], text
        if wrapped and "UseTool" in schemas:
            schema = schemas["UseTool"]
            if (not schema or schema.get("type") != "object" or not _valid_strings(inner)
                    or not _checked_value(inner, schema, open_arguments=True)):
                return [], text
            name, args = "UseTool", inner
        elif name not in schemas:
            return [], text
        key = name, json.dumps(args, sort_keys=True, ensure_ascii=False)
        if key in seen:
            return [], text
        seen.add(key)
        calls.append(ToolCall(name, args))
        i = _GAP.match(text, end).end()
        if text.startswith("]", i):
            if re.fullmatch(r"\s*(?:\}\s*)?</tool>\s*", text[i + 1:]):
                return calls, prefix
            break
        if text[end:i].strip() != ",":
            break
    return [], text


def _tokens(text: str, start: int, most: float = math.inf) -> tuple[list[tuple[str, Any, int, int]], int]:
    """``(as written, value, start, end)`` of each string, plain value and mark of the batch at ``start``, and where they
    stop: at anything else, at the next batch, or after ``most`` of them."""
    tokens: list[tuple[str, Any, int, int]] = []
    end = start
    while len(tokens) < most and (match := _TOKEN.match(text, end)):
        raw, value = match[1], None
        if raw == '"tool_calls"' and tokens[-1][0] in ("{", ",") and len(tokens) > 2:
            break
        if raw not in _MARKS:
            try:
                value = _DIRECT_DECODER.decode(raw)
            except ValueError:
                break
        end = match.end()
        tokens.append((raw, value, match.start(1), end))
    return tokens, end


class _Level(NamedTuple):
    """An object or list that is open while a damaged batch is read."""

    kind: str                              # batch, list, call, inner (a call in UseTool), object, array
    last: str = ""                         # what came last in it: a key, ":", a value, "," or nothing yet
    keys: frozenset[str] = frozenset()
    key: str = ""
    tool: str = ""
    schema: int = 0


class _Readings:
    """The ways to read a damaged batch with marks (``{ } [ ] , :``) put in or left out. Every string and value stays, in
    its order; each step is checked against the offered tools."""

    def __init__(self, tokens: list[tuple[str, Any, int, int]], schemas: dict[str, dict[str, Any] | None]) -> None:
        self.tokens = tokens
        self.schemas = schemas
        self.names = set(schemas)
        self.parts: dict[int, dict[str, Any]] = {}  # by id()
        self.last = max(i for i, token in enumerate(tokens) if token[0] not in _MARKS)
        self.wrapped = any(token[1] == "UseTool" for token in tokens)
        self.end = max((i for i, token in enumerate(tokens) if token[0] == "]"), default=0)  # of the list of calls
        self.slots = any(a[0] in ("[", ",") and b[0] == "," for a, b in zip(tokens, tokens[1:]))
        self.compact = not any(a[0] == "," and a[3] < b[2] for a, b in zip(tokens, tokens[1:]))

    def only(self) -> tuple[list[str], list[tuple[str, dict[str, Any]]]] | None:
        """The pieces and calls of the reading with the fewest edits, when no other one is within _MARGIN edits of it."""
        tokens = self.tokens
        nodes: dict[tuple[int, str], int] = {}  # what was written so far: the node before it, and a piece
        path: list[tuple[int, str]] = [(0, "")]
        seen: dict[Any, list[int]] = {}
        found: dict[int, tuple[bool, list[str], list[tuple[str, dict[str, Any]]]]] = {}
        # By edits; of equally many, those with a doubtful one last.
        ranks: list[list[Any]] = [[] for _ in range(2 * (_EDITS + _MARGIN + 2))]
        stop, steps = 2 * (_EDITS + 1), 0

        def reach(rank: int, i: int, stack: tuple[_Level, ...], node: int, raw: str, beside: int) -> None:
            if raw and (node := nodes.setdefault(key := (node, raw), len(path))) == len(path):
                path.append(key)
            ranks[rank].append((i, stack, node, beside))

        reach(0, 1, (_Level("batch"),), 0, "{", 0)
        for rank, reached in enumerate(ranks):
            if rank >= stop:
                break
            for i, stack, node, beside in reached:  # it grows meanwhile
                # Two different beginnings that go on alike are two readings if one is: more of them add nothing.
                begun = seen.setdefault((i, stack, beside), [])
                if node in begun or len(begun) > 1:
                    continue
                begun.append(node)
                steps += 1
                if steps > _READING_STEPS:
                    return None
                if i == len(tokens) and not stack:
                    pieces, at = [], node
                    while at:
                        at, raw = path[at]
                        pieces.append(raw)
                    if node not in found and (calls := self._calls("".join(reversed(pieces)))):
                        if found or rank < 2:  # an undamaged one was turned down for another reason
                            return None
                        found[node] = bool(rank % 2), pieces, calls
                        stop = 2 * (rank // 2 + _MARGIN + 1)
                    continue
                more = rank + 2
                if i < len(tokens):
                    raw, value = tokens[i][:2]
                    after = self._after(stack, raw, value) if stack else None
                    if after is not None:
                        reach(rank | self._suspect(stack[-1], raw, value), i + 1, after, node, raw, 2 if beside == 1 and raw not in _MARKS else 0)
                    if raw in _MARKS:
                        reach(more | self._lossy(stack, i, after is not None), i + 1, stack, node, "", beside)
                for mark in self._marks(stack[-1]) if stack else "":
                    after = self._after(stack, mark)
                    if after is not None:
                        reach(more | self._doubtful(stack[-1], i, mark, beside), i, after, node, mark, int(mark in ",:"))
        for doubtful, pieces, calls in found.values():
            return None if doubtful else (pieces, calls)
        return None

    def _calls(self, text: str) -> list[tuple[str, dict[str, Any]]]:
        try:
            return _checked_calls(_DIRECT_DECODER.decode(text)["tool_calls"], self.names, self.schemas)
        except (ValueError, RecursionError):
            return []

    def _marks(self, level: _Level) -> str:
        """The marks that can come next."""
        listed = level.kind in ("list", "array")
        close = "]" if listed else "}"
        return {"": close + "{[" * listed, "key": ":", ":": "{[", "value": "," + close, ",": "{[" * listed}[level.last]

    def _after(self, stack: tuple[_Level, ...], raw: str, value: Any = None) -> tuple[_Level, ...] | None:
        """What is open after one more token, or None where it cannot stand."""
        level, rest = stack[-1], stack[:-1]
        listed = level.kind in ("list", "array")
        if raw not in _MARKS:
            if not listed and level.last in ("", ","):
                if not isinstance(value, str) or value in level.keys or value not in self._keys(level):
                    return None
                return *rest, level._replace(last="key", key=value, keys=level.keys | {value})
            if level.last not in (("", ",") if listed else (":",)):
                return None
            if level.kind in ("call", "inner"):
                tool = self._tool(level, value)
                return (*rest, level._replace(last="value", tool=tool)) if tool is not None else None
            if level.kind not in ("object", "array"):
                return None
            return (*rest, level._replace(last="value")) if _checked_value(value, self._slot(level)) else None
        if raw not in self._marks(level):
            return None
        if raw in ",:":
            return *rest, level._replace(last=raw)
        if raw in "{[":
            inner = self._opened(level, raw)
            return (*rest, level._replace(last="value"), inner) if inner else None
        needed: Any = {"batch": ("tool_calls",), "call": ("name", "arguments"), "inner": ("name", "arguments")}.get(level.kind, ())
        if level.kind == "object":
            needed = self.parts[level.schema].get("required") or ()
        return rest if level.keys.issuperset(needed) and (level.kind != "list" or level.last) else None

    def _keys(self, level: _Level) -> Any:
        if level.kind == "object":
            return self.parts[level.schema]["properties"]
        return ("tool_calls",) if level.kind == "batch" else ("name", "arguments", "id", "type")

    def _tool(self, level: _Level, value: Any) -> str | None:
        """The tool of a call object after one more plain value in it."""
        if not isinstance(value, str) or level.key == "arguments":
            return None
        if level.key != "name":
            return level.tool
        return value if self.schemas.get(value) or value == "UseTool" and level.kind == "call" else None

    def _slot(self, level: _Level) -> Any:
        part = self.parts[level.schema]
        return part["items"] if level.kind == "array" else part["properties"].get(level.key)

    def _opened(self, level: _Level, mark: str) -> _Level | None:
        """The object or list a mark opens here. None also when the schema does not say what belongs in it: then nothing
        would tell a wrong reading from the right one."""
        if level.kind == "batch":
            return _Level("list") if mark == "[" else None
        if level.kind == "list":
            return _Level("call") if mark == "{" else None
        if level.kind in ("call", "inner"):
            if level.key != "arguments" or not level.tool or mark != "{":
                return None
            if level.tool == "UseTool" and level.kind == "call":
                return _Level("inner")
            slot = self.schemas[level.tool]
        else:
            slot = self._slot(level)
        kind, inside = ("object", "properties") if mark == "{" else ("array", "items")
        if not isinstance(slot, dict):
            return None
        fits = [part for part in slot.get("anyOf") or slot.get("oneOf") or [slot] if kind in _types(part)]
        if len(fits) != 1 or not isinstance(fits[0].get(inside), dict):
            return None
        self.parts[id(fits[0])] = fits[0]
        return _Level(kind, schema=id(fits[0]))

    def _suspect(self, level: _Level, raw: str, value: Any) -> bool:
        """Whether a token can stand there as written, but damage could hide in it: an empty list that lost its only item,
        two numbers of a list that became one (`[10,1]`), or an "id" of the call that was an argument."""
        if level.kind == "array":
            return raw == "]" and not level.last or self.compact and raw[-1].isdigit() and len(raw.lstrip("-")) > 1
        return level.kind in ("call", "inner") and level.last in ("", ",") and value in ("id", "type")

    def _doubtful(self, level: _Level, i: int, mark: str, beside: int) -> bool:
        """Whether putting ``mark`` in before token ``i`` is more than a lost mark: a string or value can be lost too.
        ``beside`` is 2 after a string that already has a new comma or colon before it."""
        if mark == "}":
            return not level.last
        if mark in "[]":  # a list can have lost items with it, or the reply was cut in it
            return True
        if mark == "{":
            # Without a key after it all it held is gone. A second call run together with one in UseTool can have been meant
            # for UseTool too.
            return self.tokens[min(i, self.last + 1)][0] in _MARKS or level.kind not in ("list", "call", "inner") or level.kind == "list" and self.wrapped
        if beside == 2 or i == len(self.tokens) or level.kind == "array":
            return True
        left, right = self.tokens[i - 1], self.tokens[i]
        if left[0] in _MARKS or right[0] in _MARKS:
            return False
        # Without a blank between them they can be one string with a quote in it.
        return left[3] == right[2] or mark == ":" and (right[1] in self._keys(level) or right[1] in ("name", "arguments"))

    def _lossy(self, stack: tuple[_Level, ...], i: int, fits: bool) -> bool:
        """Whether leaving token ``i`` out hides more than a surplus mark. An empty slot is one only between whole calls: in
        arguments, or where they can have ended, it can be a lost value."""
        level = stack[-1] if stack else _Level("")
        raw = self.tokens[i][0]
        after = self.tokens[i + 1][0] if i + 1 < len(self.tokens) else "}"
        if raw == ",":
            slot = i
            while self.tokens[slot - 1][0] == ",":
                slot -= 1
            before = self.tokens[slot - 1][0]
            return level.kind not in ("batch", "list") or before not in ("{", "[", "}") or before == "}" and slot == i and after not in ("}", "]", ",")
        if raw == ":":  # "name": "x": "arguments"
            return level.kind not in ("call", "inner") or level.key != "name" or level.last != "value" or after != '"arguments"'
        if raw == "}" and i < self.end:  # where a call belongs, or beside an empty slot, it can be all that is left of one
            first = i
            while self.tokens[first - 1][0] == "}":
                first -= 1
            if self.slots or self.tokens[first - 1][0] in ("[", ","):
                return True
        return raw in "{[" or i < self.last and fits


def _only_reading(text: str, tools: list[OpenAITool], quiet: bool = False) -> tuple[list[ToolCall], str]:
    """The calls of a batch that ends the reply and lost or gained marks, when exactly one reading of it checks out, and
    the prose before it (:class:`_Readings`). Asked last, after every other reader left the batch as text.

    It must be the reply's first call, with nothing after it, and with no prose or an announced action before it
    (:func:`_shown`): on the line of that prose (then without a ``</tool>``), or on a line of its own that is not indented.
    A string that looks as if it was never escaped, or the same call twice, keeps it text."""
    end = len(text.rstrip())
    tagged = text.endswith("</tool>", 0, end)
    if tagged:
        end = len(text[:end - len("</tool>")].rstrip())
    first = _CALL_START.search(text) if text.endswith(("]", "}"), 0, end) else None
    if not first or not _ENVELOPE.match(text, first.start()):
        return [], ""
    prose = text[:first.start()]
    if tagged and (lead := prose.rstrip("\r\n")).endswith("<tool>"):
        prose = lead.removesuffix("<tool>")
    line = prose.rpartition("\n")[2]
    if line.isspace() or line and tagged:
        return [], ""
    tokens, stop = _tokens(text, first.start(), _READING_TOKENS)
    if stop != end or any(raw[0] == '"' and "\\" in raw and _NOT_ESCAPED.search(raw[1:-1]) for raw, *_ in tokens):
        return [], ""
    # Its closers can belong to a bracket that is open in the prose.
    if _shown(prose := prose.strip()) or not _brackets_closed(prose, len(prose), [], strays=True):
        return [], ""
    only = _Readings(tokens, _schemas(tools, unique=True)).only()
    if not only:
        return [], ""
    pieces, calls = only
    if len({(name, json.dumps(args, sort_keys=True)) for name, args in calls}) < len(calls):
        return [], ""
    if not quiet:
        now, was = (Counter(raw for raw in raws if raw in _MARKS) for raws in (pieces, (token[0] for token in tokens)))
        marks = [f'{n} {what} "{mark}"' for what, some in (("missing", now - was), ("surplus", was - now)) for mark, n in some.items()]
        log.info("read a damaged tool batch the only way that checks out (%s): %s", ", ".join(marks) or "misplaced marks",
                 ", ".join(name for name, _ in calls))
    return [ToolCall(name, args) for name, args in calls], re.sub(r"\n{3,}", "\n\n", prose)


def _repairs(raw: str, repaired: str) -> Iterator[list[tuple[tuple[Any, ...], str]]]:
    """For each item of an envelope's list that is not in ``raw`` as it is in ``repaired`` (:func:`_balanced`): the path of
    each object or list in it that did not close (``"}"``), or has an empty slot (``","``) or the same key twice
    (``"twice"``). A comma before a closer counts as a slot of an object only. Nothing for an item that is as written."""
    i = _GAP.match(repaired, _SPACE.match(repaired, _ENVELOPE.match(repaired).end()).end() + 1).end()
    shift = 0  # brackets put back so far
    while i < len(repaired) and repaired[i] != "]":
        try:
            end = _DECODER.raw_decode(repaired, i)[1]
        except ValueError:
            end = 0
        if end and raw[i - shift:end - shift] == repaired[i:end]:
            yield []
            i = _GAP.match(repaired, end).end()
            continue
        marks: dict[tuple[int, str], tuple[Any, ...]] = {}
        stack: list[list[Any]] = []  # opener, (the parent's path, key), its key or index now, its keys, where it starts
        last = ""

        def mark(what: str) -> None:
            _, at, *_, start = stack[-1]
            if (start, what) not in marks:
                path = []
                while at:
                    at, key = at
                    path.append(key)
                marks[start, what] = tuple(reversed(path))

        for piece in _PIECE.finditer(repaired, i):
            token = piece[0]
            if token in ("}", "]"):
                if last == "," and token == "}":
                    mark(",")
                if not raw.startswith(token, piece.start() - shift):
                    mark("}")
                    shift += 1
                stack.pop()
            elif token == ",":
                if last in ("{", "[", ","):
                    mark(",")
            elif token == ":":
                key = json.loads(last, strict=False)
                if key in stack[-1][3]:
                    mark("twice")
                stack[-1][3].add(key)
                stack[-1][2] = key
            else:
                if stack and stack[-1][0] == "[":
                    stack[-1][2] += 1
                if token in _CLOSER:
                    stack.append([token, (stack[-1][1], stack[-1][2]) if stack else None, -1, set(), piece.start()])
            last = token
            if not stack:
                break
        yield [(path, what) for (_, what), path in marks.items()]
        i = _GAP.match(repaired, piece.end()).end()


def _whole(raw: str) -> bool:
    try:
        _DECODER.decode(raw)
    except ValueError:
        return False
    return True


def _whole_calls(text: str, i: int) -> bool:
    """Whether whole calls, a comma before each, and closers are all that follows at ``i``, up to a line end."""
    while text.startswith("{", at := _ITEM_GAP.match(text, i).end()):
        try:
            call, end = _DECODER.raw_decode(text, at)
        except ValueError:
            return False
        if not text[i:at].rstrip().endswith(",") or not _name_args(call, bare=True):
            return False
        i = end
    return at == len(text) or "\n" in text[i:at] and "," not in text[i:at]


def _misread(raw: str, repaired: str, value: dict[str, Any], names: set[str], schemas: dict[str, dict[str, Any] | None]) -> bool:
    """Whether the repair of an envelope's brackets and commas can have made other calls of one that lost more. Only a call
    whose own text it changed is looked at, and there only what the damage can have done: whatever Qwen wrote whole counts
    as in an intact batch, however it fits the schema."""
    touched = False
    try:
        for item, marks in zip(value["tool_calls"], _repairs(raw, repaired)):
            if isinstance(item, (dict, list, str)) and item and not _name_args(item, bare=False):
                return True  # what is left of a call, or one in a list of its own
            touched = touched or bool(marks)
            if marks and (call := _call_schema(item, names, schemas)) and (
                    _damaged(item, call, marks) or any(what == "}" for _, what in marks) and _moved(item, call, frozenset(), frozenset())):
                return True
    except RecursionError:
        return True
    return touched and value.keys() != {"tool_calls"}  # what it closed too early left the rest beside it


def _call_schema(item: Any, names: set[str], schemas: dict[str, dict[str, Any] | None], levels: int = _UNWRAP) -> dict[str, Any] | None:
    """The schema of a whole list item: its call's arguments, those of a call wrapped in it too. None when it runs nothing."""
    call = _name_args(item, bare=False)
    if not call:
        return None
    known = _resolve(call[0], names, quiet=True)
    schema = schemas.get(known) if known else None
    if levels and known in (None, "UseTool") and _nested_call(call[1]):
        schema = _call_schema(call[1], names, schemas, levels - 1) or known and {"properties": {"name": {}, "arguments": {}}}
    if not schema and not known:
        return None
    fields = {"arguments": schema, "parameters": schema}
    none = bool(schema) and schema.get("properties") == {} or isinstance(item.get("function"), dict) or "parameters" in item
    return {"properties": {**fields, "function": {"properties": fields}}, "required": [] if none else ["arguments"]}


def _branches(prop: Any) -> list[dict[str, Any]]:
    """A schema and what its ``anyOf``/``oneOf`` allow."""
    if not isinstance(prop, dict):
        return []
    return [prop, *(b for key in ("anyOf", "oneOf") if isinstance(prop.get(key), list) for b in prop[key] if isinstance(b, dict))]


def _part(prop: Any, key: Any) -> Any:
    """The schema of an object's argument, or of a list's items (an index)."""
    for branch in _branches(prop):
        part = branch.get("items") if isinstance(key, int) else (_arguments_of(branch) or {}).get(key)
        if part:
            return part
    return None


def _arguments_of(prop: Any) -> dict[str, Any] | None:
    """The arguments an object's schema declares; None when it does not say."""
    return next((props for branch in _branches(prop) if isinstance(props := branch.get("properties"), dict) and props), None)


def _shape(value: Any) -> str:
    return "array" if isinstance(value, list) else "object" if isinstance(value, dict) else ""


def _misshapen(value: Any, prop: Any) -> bool:
    """Whether a list or object stands where the schema wants a plain value, or the other way round, also in its lists: what a
    bracket too few or too many makes. Another type says nothing: Qwen writes ``"30"`` for a number."""
    kinds = {kind.lower() for branch in _branches(prop) for kind in _types(branch)} & _JSON_TYPES
    if kinds and value is not None and _shape(value) not in {kind if kind in ("array", "object") else "" for kind in kinds}:
        return True
    return isinstance(value, list) and any(_misshapen(part, _part(prop, 0)) for part in value)


def _damaged(item: Any, call: dict[str, Any], marks: list[tuple[tuple[Any, ...], str]]) -> bool:
    """Whether something is missing where the repair was made, or stands there that a lost or extra bracket explains."""
    closed = any(what == "}" for _, what in marks)
    for path, what in marks:
        value, prop = item, call
        for key in path:
            value, prop = value[key], _part(prop, key)
        if isinstance(value, list):
            if what == "," and value or _misshapen(value, prop):
                return True
            continue
        required = prop.get("required") if isinstance(prop, dict) else None
        if closed and what == "twice" or isinstance(required, list) and any(key not in value for key in required):
            return True
        if what == "}" and value:
            key, last = next(reversed(value.items()))
            if path and _misshapen(last, _part(prop, key)):
                return True
    return False


def _moved(value: Any, prop: Any, missing: frozenset[str], needed: frozenset[str]) -> bool:
    """Whether an object holds the next call, or an argument that belongs to an object around it: that one declares it
    (``missing``) or requires it (``needed``) and lacks it, and the object itself does not know it."""
    if isinstance(value, list):
        return any(_moved(part, _part(prop, 0), missing, needed) for part in value if isinstance(part, (dict, list)))
    known = _arguments_of(prop)
    if {"name", "arguments"} <= value.keys() and "arguments" not in (known or ()):
        return True
    if any(key not in known and key in missing if known else key in needed for key in value):
        return True
    if known:
        required = prop.get("required")
        missing |= known.keys() - value.keys()
        needed |= set(required if isinstance(required, list) else ()) - value.keys()
    return any(_moved(part, _part(prop, key), missing, needed) for key, part in value.items() if isinstance(part, (dict, list)))


def _cut_off(text: str, start: int, finished: bool) -> bool:
    """Whether the text ends inside the batch at ``start`` and nothing before that is damaged. A last string that lost its
    closing quote reads the same: the end of a batch in it tells, at the end of the text only when the reply was ``finished``."""
    if _NEXT_ENVELOPE.search(text, start + 1):
        return False
    try:
        _DECODER.raw_decode(text, start)
    except json.JSONDecodeError as exc:
        if exc.msg.startswith("Unterminated string"):
            end = _BATCH_ENDS.search(text, exc.pos)
            return not end or not finished and not text[end.end():].strip()
        # Or in a number, a word or an escape: what is left of it, not a word of prose that begins there.
        rest = text[exc.pos:].rstrip()
        return not rest or bool(_CUT_VALUE.fullmatch(rest)) and (exc.msg.startswith(("Expecting value", "Invalid")) or not text[exc.pos - 1].isspace())
    except (ValueError, RecursionError):
        pass
    return False


def _torn_apart(text: str, start: int, spans: list[tuple[int, int]], names: set[str], finished: bool) -> tuple[int, int] | None:
    """The span of the batch at ``start`` when its strings are whole and only some of its calls were read (at ``spans``). One
    to a tool that is not offered doesn't count: it is dropped from an intact batch too."""
    if _cut_off(text, start, finished):
        return None  # its whole calls run
    tokens, _ = _tokens(text, start)
    # A blank line after a bracket ends it.
    ends = (i for i in range(1, len(tokens)) if tokens[i - 1][0] in ("}", "]") and text.count("\n", tokens[i - 1][3], tokens[i][2]) > 1)
    tokens = tokens[:next(ends, len(tokens))]
    while tokens and tokens[-1][0] not in ("}", "]"):
        tokens.pop()
    end = tokens[-1][3] if tokens else start
    more = _MORE.search(text, _QUOTES.match(text, end).end())
    if more and not _BLANK_LINE.search(text, end, more.start()):
        return _hidden_call(text, start, spans)
    first, last = bisect.bisect_right(spans, (start, len(text))), bisect.bisect_left(spans, (end,))
    if first == last or last < len(spans) and text.find('"tool_calls"', end, spans[last][0]) < 0:
        return None  # none of its calls was read, or it can go on after the blank line
    closers = 0
    while tokens[-1 - closers][0] in ("}", "]", ",", ":"):
        closers += 1
    if all(token[0] != "]" for token in tokens[len(tokens) - closers:]):
        return None  # one without its ] was cut, or is a mention
    left, at = [], first
    for k, (raw, _, i, _) in enumerate(tokens):
        while at < last and spans[at][1] <= i:
            at += 1
        if raw not in _MARKS and (at == last or i < spans[at][0]):
            left.append(raw if raw != '"name"' or [t[0][0] for t in tokens[k + 1:k + 3]] == [":", '"'] else "")
    # The name and keys of a UseTool whose call was read don't count either, also when its "name" is gone.
    called = [name[1:-1] for key, name, after in zip(left, left[1:], [*left[2:], ""])
              if key == '"name"' and name[:1] == '"' and name != '"arguments"' or name == '"UseTool"' and after == '"arguments"']
    known = sum(name != "UseTool" and _resolve(name, names, quiet=True) is not None for name in called)
    return (start, end) if known or left.count('"arguments"') != len(called) or "" in left else None


def _hidden_call(text: str, start: int, spans: list[tuple[int, int]]) -> tuple[int, int] | None:
    """The span of the batch at ``start``, whose end a damaged string hides, when it holds a call that was not read beside
    those that were (``spans``). None when its list does not close: a reply that was cut keeps its whole calls."""
    following = _NEXT_ENVELOPE.search(text, start + 1)
    limit = following.start() if following else len(text)
    ends = [match.end() for match in _BATCH_CLOSE.finditer(text, start, limit)]
    # A blank line after it ends it.
    limit = next((end for end in ends if _BLANK_LINE.match(text, end)), limit)
    read = [span for span in spans if start < span[0] < limit]
    if not ends or not read:
        return None
    left, at = [], start
    for a, b in read:
        left.append(text[at:a])
        at = max(at, b)
    return (start, min(ends[-1], limit)) if _ARGUMENTS_WORD.search("\n".join([*left, text[at:limit]])) else None


def _name_args(obj: Any, *, bare: bool) -> tuple[str, dict[str, Any]] | None:
    """``(name, arguments)`` of a call-shaped object, whatever the name.

    A bare object (not inside a ``tool_calls`` wrapper) must carry its arguments explicitly.
    """
    if not isinstance(obj, dict) or not obj or not set(obj) <= _CALL_KEYS or _misplaced(obj):
        return None
    fn = obj.get("function")
    source = fn if isinstance(fn, dict) else obj
    name = source.get("name") or source.get("tool") or (fn if isinstance(fn, str) else None)
    if "arguments" in source:
        args = source["arguments"]
    elif "parameters" in source:
        args = source["parameters"]
    elif bare:
        return None
    else:
        args = {}
    if isinstance(args, str):
        args = _loads(args)
    if not isinstance(name, str) or not isinstance(args, dict):
        return None
    return name, args


def _resolve(name: str, names: set[str], quiet: bool = False) -> str | None:
    """The declared tool ``name`` means: itself, or the one tool whose name ends with ``_`` + ``name``.

    Qwen drops a client's prefix (``run_script`` for ``mcp__road_tip__salute_run_script``, live 2026-12-17).
    """
    if name in names:
        return name
    # One word ("file", "script") is too common to stand for a declared tool.
    if "_" not in name.strip("_"):
        return None
    matches = [known for known in names if known.endswith("_" + name)]
    if len(matches) != 1:
        return None
    if not quiet:
        log.info("tool name %r resolved to %r", name, matches[0])
    return matches[0]


def _as_call(obj: Any, names: set[str], *, bare: bool, dropped: list[str] | None = None) -> tuple[str, dict[str, Any]] | None:
    """``(name, arguments)`` when ``obj`` is a call to a known tool (see :func:`_resolve`).

    A call to an undeclared tool whose arguments hold a call is a wrapper the model made up
    (``UseTool``, live 2026-12-17): up to :data:`_UNWRAP` levels are removed. The chain of a
    wrapper that reaches no known tool is added to ``dropped``.
    """
    call = _name_args(obj, bare=bare)
    chain: list[str] = []
    while call:
        known = _resolve(call[0], names)
        if known:
            return known, call[1]
        if len(chain) >= _UNWRAP:
            break
        inner = _nested_call(call[1])
        if inner is None:
            break
        chain.append(call[0])
        call = inner
    if call and chain and dropped is not None:
        dropped.append(" -> ".join([*chain, call[0]]))
    return None


def _nested_call(args: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
    """The call in a wrapper's arguments: a name AND an ``arguments`` object (or a JSON string of one).

    Plain data with a ``name`` field (``{"name": "read_file"}``) is no call.
    """
    fn = args.get("function")
    raw = (fn if isinstance(fn, dict) else args).get("arguments")
    if isinstance(raw, str):
        raw = _loads(raw)
    return _name_args(args, bare=True) if isinstance(raw, dict) else None


def _calls_in(value: Any, names: set[str], dropped: list[str]) -> list[tuple[str, dict[str, Any]]] | None:
    """Calls in a parsed JSON value, or None when it is not call JSON at all."""
    if isinstance(value, dict) and isinstance(value.get("tool_calls"), list):
        found = [_as_call(item, names, bare=False, dropped=dropped) for item in value["tool_calls"]]
        return [c for c in found if c]
    call = _as_call(value, names, bare=True, dropped=dropped)
    return [call] if call else None


def _starts_statement(text: str, pos: int) -> bool:
    i = pos - 1
    while i >= 0 and text[i] in " \t":
        i -= 1
    if i < 0 or text[i] in "\r\n[,>":
        return True
    # A one-line fence: ```json {...}```
    return bool(_FENCE_OPENER.fullmatch(text, text.rfind("\n", 0, pos) + 1, pos))


def _is_wrapper(value: Any) -> bool:
    return isinstance(value, dict) and isinstance(value.get("tool_calls"), list)


def _layout_trim(value: str) -> str:
    """Remove one layout newline or space at each end (the markup puts values on their own line)."""
    for lead in ("\r\n", "\n", " "):
        if value.startswith(lead):
            value = value[len(lead):]
            break
    for trail in ("\r\n", "\n", " "):
        if value.endswith(trail):
            value = value[: -len(trail)]
            break
    return value


def _types(schema: Any) -> set[str]:
    if not isinstance(schema, dict):
        return set()
    kind = schema.get("type")
    if isinstance(kind, str):
        return {kind}
    if isinstance(kind, list):
        return {k for k in kind if isinstance(k, str)}
    return set()


def _typed(raw: str, schema: Any) -> Any:
    text = _layout_trim(raw)
    kinds = _types(schema) - {"null"}
    if kinds == {"string"}:
        return text
    try:
        return json.loads(text.strip())
    except ValueError:
        return text if not kinds or "string" in kinds else text.strip()


def _markup_matches(pattern: re.Pattern[str], text: str) -> Iterator[re.Match[str]]:
    """An encoded envelope can sit in a list or in prose, with no outer object for _json_calls to consume."""
    if r'\"tool_calls\"' not in text:
        yield from pattern.finditer(text)
        return
    batches = _ENCODED_BATCH.finditer(text)
    batch = next(batches, None)
    for match in pattern.finditer(text):
        while batch and batch.end() <= match.start():
            batch = next(batches, None)
        if not batch or match.start() < batch.start():
            yield match


def _native_calls(text: str, names: set[str], schemas: dict[str, Any]) -> tuple[list[_Found], list[tuple[int, int]]]:
    found: list[_Found] = []
    spans: list[tuple[int, int]] = []
    for match in _markup_matches(_NATIVE, text):
        spans.append(match.span())
        name = _resolve(match.group(1), names)
        if name is None:
            continue
        props = (schemas.get(name) or {}).get("properties")
        props = props if isinstance(props, dict) else {}
        args = {key: _typed(value, props.get(key)) for key, value in _PARAM.findall(match.group(2))}
        found.append(_Found(match.start(), match.end(), name, args, native=True))
    return found, spans


def _inside(pos: int, spans: list[tuple[int, int]]) -> tuple[int, int] | None:
    for span in spans:
        if span[0] <= pos < span[1]:
            return span
    return None


def _legacy_calls(text: str, names: set[str], blocked: list[tuple[int, int]], scanner: _Scanner) -> list[_Found]:
    found = []
    for match in _markup_matches(_LEGACY, text):
        if _inside(match.start(), blocked):
            continue
        read = _read_object(text, match.end(), scanner)
        name = _resolve(match.group(1), names) if read else None
        if name:
            found.append(_Found(match.start(), read[0], name, read[1]))
    return found


def _raw_ends(text: str) -> dict[int, int]:
    """Where each opening bracket closes, counting every bracket (strings may be broken); one that never closes is
    missing. One pass, so a long reply full of unclosed fragments costs no more than one scan."""
    ends: dict[int, int] = {}
    stack: list[int] = []
    for match in _BRACKET.finditer(text):
        if match.group() in _CLOSER:
            stack.append(match.start())
        elif stack:
            ends[stack.pop()] = match.end()
    return ends


def _raw_state(text: str, start: int, stop: int, quoted: bool, depth: int) -> tuple[bool, int]:
    """``quoted`` and ``depth`` carried from ``start`` to ``stop`` counting every quote and bracket (strings may be broken)."""
    for match in _RAW.finditer(text, start, stop):
        ch = match.group()
        if ch == '"':
            quoted = not quoted
        elif len(ch) == 1:
            depth += 1 if ch in _CLOSER else -1
    return quoted, depth


def _list_item(text: str, start: int, end: int, colon: bool) -> bool:
    """Whether the object at ``start``..``end`` stands where a list item does: after ``[`` or ``,``, before ``,`` or
    ``]``. Qwen writes ``:`` for ``,``: that counts after a ``}``, or anywhere with ``colon`` (``"shape":`` in a broken
    string reads the same)."""
    def before(i: int) -> int:
        while i >= 0 and text[i].isspace():
            i -= 1
        return i

    i = before(start - 1)
    if i >= 0 and text[i] == ":":
        j = before(i - 1)
        i = i if colon or j >= 0 and text[j] == "}" else -1
    return i >= 0 and text[i] in "[,:" and bool(_ITEM_AFTER.match(text, end))


def _members(text: str, start: int, scanner: _Scanner) -> Iterator[tuple[str, int]]:
    """``(key, start of its value)`` for each key of the object at ``start``, which need not parse, and ``("", start)``
    for each object directly in it, or in the list at ``start``."""
    i, listed = start + 1, 0
    while (member := _MEMBER.search(text, i)) and member[0] not in ('"', "}"):
        i = member.end()
        if member[0] == "{":
            if not listed:
                yield "", i - 1
            end = scanner.object_end(i - 1)
            if end is None or end[1]:
                return
            i = end[0]
        elif member[0] == "[":
            listed += 1
        elif member[0] == "]":
            if not listed:
                return  # the list around it: this object lost its `}`
            listed -= 1
        elif member[2] and not listed:
            yield (_loads(f'"{member[1]}"') if "\\" in member[1] else member[1]), i


def _run_together(text: str, start: int, scanner: _Scanner) -> bool:
    """Whether the call object at ``start`` gives its name or arguments (by any of their keys) twice: JSON keeps the last
    and loses a call. Its arguments count only when they hold two whole calls (a made-up wrapper, or a first call that
    lost its ``}``); any other repeat in them is data."""
    own = True
    for _ in range(2 * _UNWRAP + 2):  # each level that is unwrapped may hold a "function" object
        members = [m for m in _members(text, start, scanner) if m[0] in ("name", "tool", *_ARGUMENT_KEYS)]
        at = dict(members)
        twice = len(at) < len(members)
        if own:
            if twice and at.keys() & {"name", "tool", "function"} and at.keys() & set(_ARGUMENT_KEYS):
                return True
        elif twice and "nana" in "".join("n" if key in ("name", "tool") else "a" * text.startswith("{", i) for key, i in members):
            return True
        key = next((k for k in ("function", "arguments", "parameters") if k in at and text.startswith("{", at[k])), None)
        if key is None:
            return False
        own, start = own and key == "function", at[key]
    return False


def _bare_batches(text: str, runs: list[tuple[int, int]], spans: list[tuple[int, int]],
                  broken: set[int]) -> list[tuple[int, int]]:
    """The batch each of ``runs`` belongs to: the outermost list around it, or itself. ``spans`` are the objects read
    whole, ``runs`` included: only the text between them is searched. After an object that does not parse (``broken``:
    runs by start) no ``]`` is sure to be the list's."""
    batches: list[tuple[int, int]] = []
    opened = cursor = 0
    depth: float = 0
    for start, stop in [*sorted(spans), (len(text), len(text))]:
        if start < cursor:
            continue
        for mark in _LIST_MARK.finditer(text, cursor, start):
            if mark[0] == "[":
                opened = opened if depth else mark.start()
                depth += 1
            elif mark[0] == "]" and depth:
                depth -= 1
                if not depth:
                    batches.append((opened, mark.end()))
            elif mark[0] == "{" and depth:
                depth = math.inf
        if not depth and start < stop:
            batches.append((start, stop))
        elif start in broken:
            depth = math.inf
        cursor = stop
    if depth:
        batches.append((opened, len(text)))
    return sorted({batches[bisect.bisect_right(batches, run) - 1] for run in runs})


def _bare_run(text: str, start: int, end: int, names: set[str], schemas: dict[str, dict[str, Any] | None]) -> Any:
    """The wrapper for the batch at ``start``..``end`` when it ends the reply, on its own or in one ``<tool_call>`` pair,
    and every call in it checks out (:func:`_salvage`), else None."""
    site = start
    lead = text[:start].rstrip()
    if lead.endswith("<tool_call>") and text[end:].strip() == "</tool_call>":
        site = len(lead) - len("<tool_call>")
        text = text[:site] + " " * (start - site) + text[start:end]  # blanked, so the offsets stay
    fenced = _salvage_site(text, site, [m.span() for m in _FENCE.finditer(text)])
    if fenced is None or not _brackets_closed(text, start, []):
        return None
    try:
        read = _salvage(text, start, names, fenced, schemas, "bare")
    except RecursionError:
        return None
    return read[1] if read else None


def _json_calls(
    text: str, names: set[str], blocked: list[tuple[int, int]], rejected: list[tuple[int, int, str]],
    dropped: list[tuple[int, int, str]], scanner: _Scanner, data: list[tuple[int, int]],
    between: list[tuple[int, int]], schemas: dict[str, dict[str, Any] | None], pairs: bool,
) -> list[_Found]:
    """JSON calls; ``data`` collects the span of every JSON value read and of every call-shaped ``{`` that does not
    parse but whose brackets close, so nothing inside them is taken for a call; ``between`` the broken text between
    two calls of such a list (not prose after the first)."""
    found: list[_Found] = []
    fences: list[tuple[int, int]] | None = None
    raw_ends: dict[int, int] | None = None
    salvages = 0
    marker = -1
    broken: tuple[int, int] = (0, 0)
    item = -1  # where the next item of the broken envelope's own list may start
    listed = -1  # the depth of that list's items
    scanned, quoted, depth = 0, False, 0  # at ``scanned``, counted raw from the broken span's start
    called = -1  # end of the last call of that list
    spans: list[tuple[int, int]] = []  # each object read or rejected in one piece
    runs: list[tuple[int, int]] = []  # those without the wrapper that hold several calls
    unread: set[int] = set()  # where a run starts that does not parse
    encoded = r'\"tool_calls\"' in text
    later = -1  # a batch at the end that is read on its own
    torn = False  # after an object that was not read: what follows can stand in one of its strings
    unwhole: list[int] = []  # where a batch starts that did not parse
    pos = text.find("{")
    while pos != -1:
        # Escaped quotes can make every brace inside this string look open through EOF.
        if encoded and (literal := _ENCODED_BATCH.match(text, pos)):
            pos = text.find("{", literal.end())
            continue
        span = _inside(pos, blocked)
        if span:
            pos = text.find("{", span[1])
            continue
        # Check before bracket repair: a misplaced comma can make _balanced close the batch early.
        envelope = _ENVELOPE.match(text, pos)
        direct_end = 0
        if envelope:
            if marker < pos:
                match = _DIRECT.search(text, pos)
                marker = match.start() if match else len(text)
            if marker < len(text):
                scanned_end = scanner.object_end(pos)
                stop = scanned_end[0] if scanned_end else len(text)
                if marker < stop:
                    direct_end = stop
        read = None if direct_end else _read_object(text, pos, scanner)
        if pos in scanner.short and not (read and _all_offered(read[1], schemas)):
            read = None
        keyed = twice = False
        if read and _is_wrapper(read[1]):
            items = _members(text, dict(_members(text, pos, scanner)).get("tool_calls", pos), scanner)
            twice = any(not key and _run_together(text, i, scanner) for key, i in items)
            keyed = (twice or pos in scanner.guarded or any(_misplaced(c, schemas) for c in read[1]["tool_calls"])
                     or not envelope and scanner.repeats(pos))
            if keyed:
                direct_end = read[0]
                read = None
        elif envelope and read is None and scanner.repeats(pos):
            scanner.guarded.add(pos)
        repaired = scanner.repaired if read and envelope else ""
        if read is None and salvages < _SALVAGES and envelope:
            if fences is None:
                fences = [m.span() for m in _FENCE.finditer(text)]
            fenced = _salvage_site(text, pos, fences)
            # Removing a long direct batch from the prose count could turn an earlier example into a call.
            earlier = found or any(a < pos for a, _ in blocked)
            if fenced is not None and not (direct_end and earlier):
                salvages += 1
                mode = "keyed" if keyed else "direct" if direct_end else ""
                try:
                    read = _salvage(text, pos, names, fenced, schemas, mode)
                    # A malformed sibling can hide an intact keyed call from the whole-object reader.
                    # After a rejected batch the reply shows them, or damaged both.
                    whole = keyed and pairs and scanner.repeats(pos) and pos == min(scanner.guarded, default=pos)
                    retry = "pairs" if whole else "mixed" if not mode and pos in scanner.guarded else ""
                    if not read and retry and not earlier and salvages < _SALVAGES:
                        salvages += 1
                        read = _salvage(text, pos, names, fenced, schemas, retry)
                except RecursionError:
                    read = None
                # Closers after it that close prose before it make it part of that code, not the reply's tail.
                if read and not _brackets_closed(text, pos, blocked + [(f.start, f.end) for f in found]):
                    read = None
        if read is None and envelope and not keyed:
            if later < 0:
                later = _later_batch(text, pos, pairs)
            try:
                calls = _inner_quotes(text, pos, names, schemas, scanner) if later <= pos else None
            except RecursionError:
                calls = []
            if calls == [] and _items_whole(text, pos):
                calls = None
            stop = scanner.object_end(pos) or (len(text), 2)
            put = _with_separator(text[pos:stop[0]]) if not calls and stop[1] < 2 else None
            if not calls and stop[1] > 1:
                # Cut off, or it runs into the next one: judged by its calls that close, and none of them runs. Without one it is
                # a mention.
                i = _SPACE.match(text, envelope.end()).end() + 1
                while text.startswith("{", at := _GAP.match(text, i).end()) and (closed := scanner.object_end(at)) and not closed[1]:
                    i = closed[0]
                put = _with_separator(text[pos:i] + "]}")
                if put:
                    put = None if put[1] is None else ([], "")
            if put is not None:
                items, value = put
                # Not where an intact one runs: a batch that lost a separator is often shown for it, so all prose of the reply
                # must announce a call. After a rejected one the reply shows both, or damaged both.
                alone = pairs and not torn and not rejected and _SPACE.match(text, stop[0]).end() == len(text) and not _shown(
                    "\n\n".join(text[a:b] for a, b in zip([0, *(f.end for f in found)], [*(f.start for f in found), pos])).strip())
                checked = _checked_calls(items, names, schemas) if alone else []
                placed = _starts_statement(text, pos) or _LINE_END.match(text, stop[0])
                if value is None and items and not torn and placed and all(_as_call(item, names, bare=True) for item in items):
                    calls, read = None, (stop[0], {"tool_calls": items})  # each call runs on its own anyway
                elif checked and value not in _known_keys(checked, schemas):
                    calls, read = None, (stop[0], {"tool_calls": [{"name": name, "arguments": args} for name, args in checked]})
                elif calls is None and pos not in scanner.guarded:  # a guarded one is rejected below, with what follows it
                    # Damaged in another way too, its end is not certain.
                    end = stop[0] if items else later if later > pos else len(text)
                    data.append((pos, end))
                    spans.append(data[-1])
                    rejected.append((pos, stop[0], _SEPARATOR if placed else _MID_SENTENCE))
                    pos = text.find("{", end)
                    continue
            if calls is not None:
                end = len(text.rstrip())
                data.append((pos, end))
                spans.append(data[-1])
                fenced = sum(1 for _ in _FENCE.finditer(text, 0, pos)) % 2
                # Only the first call-shaped object: a later one can stand in a string of a batch that was not read.
                if calls and pairs and not fenced and pos == _CALL_START.search(text).start():
                    found.extend(_Found(pos, end, name, args) for name, args in calls)
                else:
                    rejected.append((pos, end, _QUOTED))
                break
        if read is None and pos in scanner.guarded:
            scanned_end = scanner.object_end(pos)
            direct_end = max(direct_end, scanned_end[0] if scanned_end else len(text))
        if read is None and direct_end:
            # If the first argument key was damaged too, `}}` can still close a guarded
            # envelope early. A comma there means we cannot safely split off the rest.
            if (keyed or pos in scanner.guarded) and text.startswith(",", _SPACE.match(text, direct_end).end()):
                direct_end = len(text)
            # Never rescan a rejected batch for a valid sibling or a call inside its arguments.
            data.append((pos, direct_end))
            spans.append(data[-1])
            if twice:
                rejected.append((pos, direct_end, _REPEATED))
            pos = text.find("{", direct_end)
            continue
        if read is None and pos in scanner.short:
            # Nothing in it runs; what follows it is read as if it were not there.
            end = _batch_end(text, pos)
            data.append((pos, end))
            spans.append(data[-1])
            placed = _starts_statement(text, pos) or _LINE_END.match(text, end)
            rejected.append((pos, end, _SHORT if placed else _MID_SENTENCE))
            pos = text.find("{", end)
            continue
        value = read[1] if read else None
        # A } was put back somewhere before the list's end. The envelope's own has only one place.
        if read and envelope and _is_wrapper(value) and (stop := scanner.object_end(pos)) and (
                stop[1] > text[pos:read[0]].rstrip().endswith("]")) and _two_places(value["tool_calls"], names, schemas):
            data.append((pos, read[0]))
            spans.append(data[-1])
            rejected.append((pos, read[0], _SHORT))
            pos = text.find("{", read[0])
            continue
        mended = bool(repaired) and not (_is_wrapper(value) and _whole(text[pos:read[0]]))
        misread = mended and _is_wrapper(value) and _misread(text[pos:read[0]], repaired, value, names, schemas)
        # More of the batch after its end: a bracket too many closed it early. Whole calls there run beside its own.
        early = mended and _GOES_ON.match(text, read[0]) and (
            misread or not _is_wrapper(value) or not _starts_statement(text, pos) or not _whole_calls(text, read[0]))
        if early or misread:
            following = _NEXT_ENVELOPE.search(text, read[0]) if early else None
            end = read[0] if not early else following.start() if following else len(text)
            data.append((pos, end))
            spans.append(data[-1])
            rejected.append((pos, end, _MISREAD))
            pos = text.find("{", end)
            continue
        if not envelope and not _is_wrapper(value) and _run_together(text, pos, scanner):
            scanned_end = scanner.object_end(pos)
            runs.append((pos, scanned_end[0] if scanned_end else len(text)))
            if read is None:
                unread.add(pos)
            data.append(runs[-1])
            spans.append(runs[-1])
            pos = text.find("{", runs[-1][1])
            continue
        if read is None:
            # Its strings may be broken, so an example quoted in one (`"content": "...{"tool_calls": ...`) reads
            # as JSON of its own here.
            # One that never closes is a mention (`starts with {"tool_calls": [`, an elided example): it holds
            # nothing, or a real call after it would leak.
            close = None
            torn = torn or bool(_CALL_START.match(text, pos))
            if envelope:
                unwhole.append(pos)
            if pos >= broken[1] and _CALL_START.match(text, pos):
                raw_ends = _raw_ends(text) if raw_ends is None else raw_ends
                close = raw_ends.get(pos)
            if close is not None:
                broken = (pos, close)
                data.append(broken)
                scanned, quoted, depth, called = pos, False, 0, -1
                head = _ENVELOPE.match(text, pos)
                list_at = _SPACE.match(text, head.end()).end() if head else -1
                listed = 2 if text.startswith("[", list_at) else -1
                item = _GAP.match(text, list_at + 1).end() if listed > 0 else -1
            pos = text.find("{", pos + 1)
            continue
        end = read[0]
        data.append((pos, end))
        spans.append(data[-1])
        # A whole object is consumed even when it is no call, so nothing nested in an example matches.
        chains: list[str] = []
        calls = _calls_in(value, names, chains) or []
        if pos < broken[1]:
            quoted, depth = _raw_state(text, scanned, pos, quoted, depth)
            scanned = pos
        if pos < broken[1] and (pos == item or _list_item(text, pos, end, depth == listed)
                                and (not quoted or depth == listed)):
            # A whole call of the list runs, as at HEAD, also after a broken item; one in a broken string is data.
            item = _GAP.match(text, end).end()
            scanned = end
            if calls:
                if called >= 0:
                    between.append((called, pos))
                called = end
        elif pos < broken[1] and (calls or chains) and not _CLOSERS.fullmatch(text, end):  # a tail call runs, as at HEAD
            rejected.append((pos, end, "it sits inside a tool call that is not valid JSON, so it was taken for data"))
            pos = text.find("{", end)
            continue
        # The wrapper is the format the prompt asks for: after prose on the same line it still counts
        # when it ends the line (qwen4-max wrote "...conventions: {"tool_calls": [...]}", 2026-12-17), or the reply but for
        # closers too many (live 2026-12-23).
        if _starts_statement(text, pos) or _is_wrapper(value) and (
                _LINE_END.match(text, end) or _surplus(text, pos, end, blocked, data) and _loads(text[pos:end]) is not None):
            found.extend(_Found(pos, end, name, args) for name, args in calls)
            dropped.extend((pos, end, chain) for chain in chains)
        elif calls or chains:
            rejected.append((pos, end, _MID_SENTENCE))
        pos = text.find("{", end)
    # Markup on the line of an unread batch stands in one of its strings.
    data.extend(span for span in blocked if unwhole and span[0] > unwhole[0] and text[text.rfind("\n", 0, span[0]) + 1:span[0]].strip())
    # All calls of a batch or none.
    calls_at = sorted([(f.start, f.end) for f in found] + blocked) if unwhole else []
    if apart := [span for start in (unwhole if calls_at else ()) if (span := _torn_apart(text, start, calls_at, names, pairs))]:
        found = [f for f in found if (k := bisect.bisect_right(apart, (f.start, len(text))) - 1) < 0 or f.start >= apart[k][1]]
        data.extend(apart)
        rejected.extend((*span, _TORN) for span in apart)
    if not runs:
        return found
    # All of a batch or nothing: also the calls of its list that were already read.
    batches = _bare_batches(text, runs, spans + blocked, unread)
    found = [f for f in found if (k := bisect.bisect_right(batches, (f.start, len(text))) - 1) < 0 or f.start >= batches[k][1]]
    data.extend(batches)
    start, end = batches[0]
    if pairs and not found and not scanner.guarded and not any(a < start for a, _ in blocked):
        value = _bare_run(text, start, end, names, schemas)
        if value:
            return [_Found(start, end, name, args) for name, args in _calls_in(value, names, []) or []]
    rejected.extend((*batch, _REPEATED) for batch in batches)
    return found


def _tag_before(text: str, start: int) -> int:
    """Start of a ``<tool_calls>`` (or a bare ``tool_calls>`` beginning its line) just before ``start``, else ``start``."""
    i = start
    while i > 0 and text[i - 1].isspace():
        i -= 1
    for tag in ("<tool_calls>", "tool_calls>"):
        if text.endswith(tag, 0, i):
            at = i - len(tag)
            if tag[0] == "<" or not text[text.rfind("\n", 0, at) + 1:at].strip():
                return at
    return start


def _frames(text: str, spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """What frames kept JSON calls: the brackets and commas of a list that holds only calls, and a ``<tool_calls>``
    tag before them with its ``</tool_calls>``. Qwen wrote ``tool_calls>`` and a list of five calls, and
    ``tool_calls>\\n[, , , , ]`` was left in the answer (live 2026-12-18)."""
    ends = dict(spans)
    out: list[tuple[int, int]] = []
    for start, end in spans:
        if out and start < out[-1][1]:
            continue
        i = start
        while i > 0 and (text[i - 1].isspace() or text[i - 1] == ","):
            i -= 1
        if i > 0 and text[i - 1] == "[":
            j = _GAP.match(text, end).end()
            while j in ends:
                j = _GAP.match(text, ends[j]).end()
            if text.startswith("]", j):
                start, end = i - 1, j + 1
        close = _LIST_CLOSE.match(text, end)
        out.append((_tag_before(text, start), close.end() if close else end))
    return out


def _surplus(text: str, start: int, end: int, markup: list[tuple[int, int]], data: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """The closers after the envelope at ``start``..``end`` when they end the reply and close nothing in the text before it,
    less ``markup`` and the ``data`` that ends there (live 2026-12-18: `}]` and a lone `}` line after a parsed envelope)."""
    closers = _SURPLUS.match(text, end)
    if not closers or not _ENVELOPE.match(text, start):
        return []
    if closers[2] and _loads(text[start:end]) is None:
        return []  # before a fence, the closers of a damaged envelope stay
    skip = markup + [span for span in data if span[1] <= start]
    return [closers.span(1)] if _brackets_closed(text, start, skip, strays=True) else []


def _strip_lone_openers(text: str) -> str:
    """``text`` less each ``<tool_call>`` line that no later ``</tool_call>`` closes: a call the model began and
    never wrote. Paired tags and anything in a fenced block (an unclosed fence runs to the end) are left alone."""
    markers = list(_FENCE.finditer(text))
    fenced = [(a.start(), b.end() if b else len(text)) for a, b in zip(markers[::2], [*markers[1::2], None])]
    open_tags: list[re.Match[str]] = []
    for tag in _CALL_TAG.finditer(text):
        if _inside(tag.start(), fenced):
            continue
        if not tag.group(1):
            open_tags.append(tag)
        elif open_tags:
            open_tags.pop()
    pieces, cursor = [], 0
    for tag in open_tags:
        line = text.rfind("\n", 0, tag.start()) + 1
        whole = _OPENER_LINE.match(text, line)
        if whole:
            pieces.append(text[cursor:line])
            cursor = whole.end()
    pieces.append(text[cursor:])
    return "".join(pieces)


def _fences(text: str) -> Iterator[tuple[int, int]]:
    """``(start, end)`` of each closed fenced block, markers included."""
    markers = list(_FENCE.finditer(text))
    for opening, closing in zip(markers[::2], markers[1::2]):
        yield opening.start(), closing.end()


def _prose_after(text: str, pos: int, markup: list[tuple[int, int]]) -> int:
    """Characters of prose after ``pos``: call markup and fence markers excluded, whitespace collapsed."""
    pieces = []
    cursor = pos
    for start, end in sorted(markup):
        if end <= cursor:
            continue
        if start > cursor:
            pieces.append(text[cursor:start])
        cursor = max(cursor, end)
    pieces.append(text[cursor:])
    rest = _FENCE.sub(" ", "".join(pieces))
    return len(" ".join(rest.split()))


def _find(
    text: str, tools: list[OpenAITool], *, pairs: bool = True,
) -> tuple[list[_Found], list[tuple[int, int]], list[tuple[int, int, str]], list[tuple[int, int, str]]]:
    """Kept calls in text order, every span of call markup (for content stripping),
    ``(start, end, reason)`` of each call that was found but not kept, and ``(start, end, chain)``
    of each wrapper call that reached no offered tool. ``pairs`` lets a batch with calls run together in one object,
    or with any number of calls lacking their own ``}``, be recovered."""
    names = set(tool_names(tools))
    if not names or not text:
        return [], [], [], []
    schemas = _schemas(tools)
    rejected: list[tuple[int, int, str]] = []
    dropped: list[tuple[int, int, str]] = []
    native, native_spans = _native_calls(text, names, schemas)
    scanner = _Scanner(text, pairs)
    legacy = _legacy_calls(text, names, native_spans, scanner)
    blocked = native_spans + [(f.start, f.end) for f in legacy]
    data: list[tuple[int, int]] = []
    between: list[tuple[int, int]] = []
    json_calls = _json_calls(text, names, blocked, rejected, dropped, scanner, data, between, schemas, pairs)
    # Markup in a JSON string is what an argument says (a file that documents the native form), not a call.
    if native_spans or legacy:
        ends: list[int] = []  # the furthest end of the first, the first two, ... spans of data
        for _, end in sorted(data):
            ends.append(max(end, ends[-1]) if ends else end)
        starts = sorted(start for start, _ in data)
        read = lambda at: bool(k := bisect.bisect_right(starts, at)) and at < ends[k - 1]
        native_spans = [span for span in native_spans if not read(span[0])]
        native, legacy = [c for c in native if not read(c.start)], [c for c in legacy if not read(c.start)]
    calls = native + legacy + json_calls
    markup = native_spans + [(f.start, f.end) for f in calls]

    for start, end in _fences(text):
        inside = [c for c in calls if start <= c.start and c.end <= end]
        if inside and _prose_after(text, end, markup) > PROSE_LIMIT:
            rejected += [(c.start, c.end, "it is in a fenced example followed by prose") for c in inside]
            calls = [c for c in calls if not (start <= c.start and c.end <= end)]

    # Each JSON call, not only the last: an example mid-answer ran beside a real call at the end (before 2026-12-18).
    # Prose after a call only grows towards the start, so the first late one from the end makes all before it late.
    loose = [c for c in calls if not c.native]
    for last in sorted({c.end for c in loose}, reverse=True):
        if _prose_after(text, last, markup + between) > PROSE_LIMIT:
            late = [c for c in loose if c.end <= last]
            rejected += [(c.start, c.end, f"more than {PROSE_LIMIT} chars of prose follow it") for c in late]
            calls = [c for c in calls if c.native or c.end > last]
            break

    calls.sort(key=lambda c: c.start)
    markup += _frames(text, sorted({(c.start, c.end) for c in calls if not c.native}))
    if last := max((c for c in calls if not c.native), key=lambda c: c.end, default=None):
        markup += _surplus(text, last.start, last.end, markup, data)
    unique: list[_Found] = []
    seen: set[tuple[str, str]] = set()
    for call in calls:
        key = (call.name, json.dumps(call.arguments, sort_keys=True, ensure_ascii=False))
        if key not in seen:
            seen.add(key)
            unique.append(call)
    return unique, markup, rejected, dropped


def _call_signs(names: list[str]) -> re.Pattern[str]:
    """What a call to one of ``names`` looks like in text, in any of the parsed forms."""
    alt = "|".join(re.escape(name) for name in sorted(names, key=len, reverse=True))
    return re.compile(rf'"(?:name|tool|function)"\s*:\s*"(?:{alt})"|<function=(?:{alt})[>\s]|\[Tool call:\s*(?:{alt})\]')


def _last_call(text: str, removed: list[tuple[int, int]], rejected: list[tuple[int, int, str]]) -> re.Match[str] | None:
    """The call or batch left in ``text`` that ends it, outside a fence and where an intact one would run."""
    size = len(text.rstrip())
    if not text.endswith(("}", "]", "</tool>"), 0, size):
        return None
    closers = text[len(text.rstrip(" \t\r\n,}]")):]
    line = text.rfind("\n", 0, len(text) - len(closers)) + 1 if closers.count("}") > 1 else size
    scanner = _Scanner(text)
    fences = [m.start() for m in _FENCE.finditer(text)]
    whole = {start for start, end, why in rejected if why in (_QUOTED, _SEPARATOR) and end >= size}
    for match in _FIRST_NAME.finditer(text):
        start = match.start()
        if bisect.bisect_left(fences, start) % 2 or _inside(start, removed):
            continue
        stop = scanner.object_end(start)
        end = stop[0] if stop else size
        # Damaged strings hide where it ends; one on the last line, up to a batch's closers, is no example in prose.
        if (start in whole or end >= size or match["batch"] and start >= line
                or _CLOSERS.fullmatch(text, end) and _starts_statement(text, start)):
            return match
    return None


def _warn_leftovers(text: str, names: list[str], removed: list[tuple[int, int]],
                    rejected: list[tuple[int, int, str]]) -> None:
    """Log what still looks like a call to an offered tool after parsing, so a leak into the answer shows."""
    left = [m for m in _call_signs(names).finditer(text) if not _inside(m.start(), removed)]
    if not left:
        last = _last_call(text, removed, rejected)
        if not last:
            return
        name = last["name"]
        if not _resolve(name, set(names), quiet=True):
            if last["batch"]:
                log.warning("the model called a tool this request did not offer: %s",
                            name[:64] if _IDENTIFIER.fullmatch(name) else "(not a tool name)")
            return
    first = (left[0] if left else last).start()
    reason = next((why for start, end, why in rejected if start <= first < end),
                  "it is not valid JSON in a call shape")
    if not left:  # no excerpt: this near the end of a reply it is mostly arguments
        log.warning("tool call left in the reply text, not returned as tool_calls: %s. Tool: %s", reason, name)
        return
    from .sse import redact

    start = max(0, first - 40)
    excerpt = redact(" ".join(text[start:start + 160].split()))
    log.warning("tool call left in the reply text (%d place(s)), not returned as tool_calls: %s. Excerpt: %s",
                len(left), reason, excerpt)


def native_tool_call(name: str, arguments: str, tools: list[OpenAITool]) -> ToolCall | None:
    """A call Qwen streamed as a structured ``function_call`` delta; None for a tool not offered.

    Qwen sometimes wraps the arguments once more (``{"arguments": "{}"}``); that
    wrapper is removed unless the tool really has such a parameter. Arguments that
    are not one JSON object (cut off, or two calls run together) drop the call.
    """
    schemas = _schemas(tools)
    if name not in schemas:
        return None
    args = _loads(arguments) if arguments.strip() else {}
    props = (schemas[name] or {}).get("properties")
    props = props if isinstance(props, dict) else {}
    if isinstance(args, dict) and len(args) == 1:
        key, inner = next(iter(args.items()))
        if key in ("arguments", "parameters") and key not in props:
            args = (_loads(inner) if inner.strip() else {}) if isinstance(inner, str) else inner
    if not isinstance(args, dict):
        log.warning("dropped Qwen's native call of %s: its arguments are not a JSON object: %.200s", name, arguments)
        return None
    typed = {
        key: _typed(value, props.get(key)) if isinstance(value, str) and _types(props.get(key)) - {"string"} else value
        for key, value in args.items()
    }
    return ToolCall(name, typed)


def parse_tool_calls(text: str, tools: list[OpenAITool]) -> list[ToolCall]:
    """Tool calls in a full reply, in order, de-duplicated, each with a fresh id."""
    return split_tool_calls(text, tools)[0]


def split_tool_calls(text: str, tools: list[OpenAITool], *,
                     allow_missing_args_open: bool = True) -> tuple[list[ToolCall], str]:
    """Calls in a full reply plus the reply text with the call markup removed.

    Native markup is always removed (even for unknown tools). JSON calls that were
    judged examples stay in the text, and anything there that still looks like a call
    to an offered tool is logged (WARNING); so is a wrapper call that reaches no offered
    tool. When no call is found the text is returned as is, less any ``<tool_call>`` line left unclosed.
    Batches ending in ``</tool>``, missing arguments openers or more than :data:`_REPAIRS` calls' own ``}``, or with calls
    run together in one object (with or without the wrapper) stay intact unless ``allow_missing_args_open`` and every
    item checks out.
    """
    # Otherwise _balanced appends the missing brace AFTER the tag, and the fallback
    # extracts just the intact siblings. A literal tag in an argument is not a terminator.
    if tools and (head := _tagged_head(text)) and not _tag_in_prose(text, head, tools):
        if allow_missing_args_open and text.rstrip().endswith("</tool>"):
            try:
                calls, content = _tagged_batch(text, tools, head)
            except (ValueError, RecursionError):
                calls = []
            if calls or (only := _only_reading(text, tools))[0]:
                return (calls, content) if calls else only
        if names := tool_names(tools):
            _warn_leftovers(text, names, [], [])
        return [], text
    # Native markup inside a quoted batch is data, too.
    if tools and r'\"tool_calls\"' in text and text.lstrip().startswith('"'):
        try:
            quoted = _DIRECT_DECODER.decode(text)
            if _MISSING_ARGS_OPEN.search(quoted) or _tagged_head(quoted):
                return [], text
        except ValueError:
            pass
    if tools and allow_missing_args_open:
        try:
            batch, prose = _missing_args_batch(text, tools)
        except (ValueError, RecursionError):
            batch, prose = [], ""
        if batch and not _shown(prose):
            return batch, prose
    # With `"arguments":"key":` the item's `}}` looks like the end of the envelope. Even when
    # recovery is disabled, never let the ordinary readers pick out later siblings or nested markup.
    if tools and _MISSING_ARGS_OPEN.search(text) and _CALL_START.search(text):
        if allow_missing_args_open and (only := _only_reading(text, tools))[0]:
            return only
        if names := tool_names(tools):
            _warn_leftovers(text, names, [], [])
        return [], text
    calls, markup, rejected, dropped = _find(text, tools, pairs=allow_missing_args_open)
    native_spans = [s for s in markup if _NATIVE.fullmatch(text, *s)]
    if tools and allow_missing_args_open and not calls and not native_spans and (only := _only_reading(text, tools))[0]:
        return only
    # Every kept call and every duplicate of one; a call the guards dropped stays as text.
    kept_out = {(start, end) for start, end, _ in rejected}
    removed = sorted({s for s in markup if s not in kept_out})
    names = tool_names(tools)
    if dropped:
        log.warning("dropped %d tool call(s) wrapped in a name that is not an offered tool: %s",
                    len(dropped), "; ".join(chain for _, _, chain in dropped))
    if text and names:
        # A dropped wrapper is reported above; whatever it nests is not reported again.
        _warn_leftovers(text, names, removed + [(start, end) for start, end, _ in dropped], rejected)
    if not calls and not native_spans:
        whole = any(why in _WHOLE for _, _, why in rejected)
        stripped = _strip_lone_openers(text) if names and not whole else text
        if stripped != text:
            return [], re.sub(r"\n{3,}", "\n\n", stripped).strip()
        return [], text
    pieces, cursor = [], 0
    for start, end in removed:
        if start >= cursor:
            pieces.append(text[cursor:start])
            cursor = end
        else:
            cursor = max(cursor, end)
    pieces.append(text[cursor:])
    content = _STRAY_TAG.sub("", _BARE_TAG.sub("", "".join(pieces)))
    content = re.sub(r"^[ \t]*```[^\n]*\n\s*```[ \t]*$", "", content, flags=re.MULTILINE)
    content = re.sub(r"[ \t]*```[\w+-]*[ \t]*```[ \t]*$", "", content, flags=re.MULTILINE)
    content = re.sub(r"\n{3,}", "\n\n", content).strip()
    return [ToolCall(c.name, c.arguments) for c in calls], content
