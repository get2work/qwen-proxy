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
import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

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
_FENCE_OPENER = re.compile(r"[ \t]*```[\w+-]*[ \t]*")
_LINE_END = re.compile(r"[ \t]*(?:```[ \t]*)?(?:\r?\n|\Z)")
_SPACE = re.compile(r"\s*")
_GAP = re.compile(r"[\s,]*")
_ITEM_GAP = re.compile(r"[\s,\]}]*")
# Closers that end the reply after an envelope: Qwen wrote `]}}`, `}]` and a lone `}` line (live 2026-12-18).
_SURPLUS = re.compile(r"\s*[}\]][\s}\]]*\Z")
_FENCE_END = re.compile(r"```[ \t]*\s*\Z")
_JSON_FENCE = re.compile(r"```(?:json\w*)?[ \t]*", re.IGNORECASE)
_BRACKET = re.compile(r"[{}\[\]]")
_LIST_CLOSE = re.compile(r"\s*</tool_calls>")
_CALL_START = re.compile(r'\{[\s,]*"(?:tool_calls|name|tool|function)"\s*:')
_CLOSERS = re.compile(r"[\s}\]]*")
_RAW = re.compile(r'\\.|["{}\[\]]', re.DOTALL)
_ITEM_AFTER = re.compile(r"\s*[,\]]")
_SALVAGES = 4
"""Broken envelopes per reply read call by call: each read may run to the end of the text."""

_CALL_KEYS = frozenset({"name", "tool", "arguments", "parameters", "id", "type", "function"})
_UNWRAP = 2
"""Wrapper levels around a call that are removed ({"name": "UseTool", "arguments": {CALL}})."""
_REPAIRS = 3
"""Missing brackets added to a ``{"tool_calls": ...}`` envelope; more and it is not taken for a call."""
_CLOSER = {"{": "}", "[": "]"}
_ARGUMENT_KEYS = ("arguments", "parameters", "function")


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


def _schemas(tools: list[OpenAITool]) -> dict[str, dict[str, Any] | None]:
    out: dict[str, dict[str, Any] | None] = {}
    for tool in tools or []:
        if not isinstance(tool, dict):
            continue
        fn = _function(tool)
        name = fn.get("name")
        if isinstance(name, str) and name and name not in out:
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

    :meth:`object_end` answers from a table built in one backward pass; :meth:`envelope` remembers the envelope
    starts that a failed scan proved fail too."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.failed: set[int] = set()
        self._pos: list[int] | None = None

    def envelope(self, start: int) -> tuple[int, str] | None:
        if start in self.failed:
            return None
        return _balanced(self.text, start, self.failed)

    def object_end(self, start: int) -> tuple[int, int] | None:
        """End (exclusive) of the ``{...}`` at ``start`` and how many ``}`` are missing at the end of text.

        None when the text ends inside a string."""
        if self._pos is None:
            self._build()
        assert self._pos is not None
        succ = self._succ[3 * bisect.bisect_left(self._pos, start) + _OUT]
        if succ < 0:
            return len(self.text), 1
        close = self._close[succ]
        if close >= 0:
            return self._pos[close // 3] + 1, 0
        return None if self._in_string[succ] else (len(self.text), 1 + self._sum[succ])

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
            rest = raw[i + 1:].lstrip()
            if slots:
                rest = rest.lstrip(" \t\r\n,")
            if rest[:1] in ("}", "]") or (slots and last in ("[", "{", ",")):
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


def _balanced(text: str, start: int, failed: set[int] | None = None) -> tuple[int, str] | None:
    """End of the ``{"tool_calls": ...}`` envelope at ``start`` and its text with up to :data:`_REPAIRS` missing
    ``}``/``]`` added: before a ``]`` or ``}`` that closes an outer bracket, before the ``,`` of a ``{`` that follows
    a comma inside an object (the next call), and at the end. None when that is not enough or the text ends in a
    string. Qwen closed only two of a wrapper call's three objects (``"}}, , ]}``, live 2026-12-17).

    A reply cut inside the list is closed only when its last call has a complete ``arguments`` value: it would
    otherwise become a call with no or half its arguments, so a last call without that key keeps it all text. A
    closed list missing only the envelope's ``}`` is closed whatever its calls hold (tools with no arguments).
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

    added = 0
    in_string = escaped = False
    last = ""  # the last character outside strings and whitespace (a string counts as its closing ")
    comma = 0  # where in ``out`` the last run of commas starts
    opened = 0  # where the last string starts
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
        elif ch == ":" and stack and stack[-1].opener == "{":
            stack[-1].key = said
            if said in ("arguments", "parameters"):
                stack[-1].args = True
        elif ch == "," and last != ",":
            comma = len(out) - 1
            if stack and stack[-1].key in _ARGUMENT_KEYS:
                stack[-1].done = True
        elif ch == "{" and last == "," and stack[-1].opener == "{":
            # A "{" can follow a comma in an object only as the next call: the one before was left open.
            out.insert(comma, "}")
            pop()
            added += 1
        elif ch in "}]":
            opener = "{" if ch == "}" else "["
            if not any(frame.opener == opener for frame in stack):
                return None
            while stack[-1].opener != opener:
                out.insert(len(out) - 1, _CLOSER[pop().opener])
                added += 1
            pop()
        if ch in "{[":
            parent = stack[-1] if stack else None
            inside = parent is not None and (parent.inside or parent.key in ("arguments", "parameters"))
            call = ch == "{" and len(stack) == 2 and stack[1].opener == "["  # an item of the tool_calls list
            stack.append(_Frame(ch, i, added, inside, call))
        if added > _REPAIRS:
            return None
        if not ch.isspace():
            last = ch
        if not stack:
            return i + 1, "".join(out)
    if in_string or len(stack) + added > _REPAIRS:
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


def _read_object(text: str, start: int, scanner: _Scanner | None = None) -> tuple[int, Any] | None:
    """Parse the JSON object at ``start``; returns (end, value). One missing final ``}`` is allowed, and in a
    ``{"tool_calls": ...}`` envelope a few missing brackets anywhere (:func:`_balanced`)."""
    scanner = scanner or _Scanner(text)
    if _ENVELOPE.match(text, start):
        balanced = scanner.envelope(start)
        if balanced is None:
            return None
        end, raw = balanced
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


_DECODER = json.JSONDecoder(strict=False, parse_constant=_no_constant)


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


def _flat_call(text: str, i: int, schemas: dict[str, dict[str, Any] | None]) -> tuple[dict[str, Any], int] | None:
    """The call at ``i`` written without its ``arguments`` object, and where it ends:
    ``{"name": "fetch_url": "https://...", "max_chars": 10000}`` (live 2026-12-18, qwen3.8-max). The arguments are
    rebuilt only when the offered tool's schema leaves one reading (:func:`_flat_arguments`), else None.

    ``name`` comes first, a ``:`` may stand for the ``,`` only after it, and the ``}`` must be there. A member is
    ``"key": value``, or a bare value (one no ``:`` follows)."""
    members: list[tuple[str | None, Any]] = []
    fused = False
    try:
        key, i = _DECODER.raw_decode(text, _SPACE.match(text, i + 1).end())
        i = _SPACE.match(text, i).end()
        if key != "name" or not text.startswith(":", i):
            return None
        name, i = _DECODER.raw_decode(text, _SPACE.match(text, i + 1).end())
        while True:
            i = _SPACE.match(text, i).end()
            sep = text[i:i + 1]
            if sep == "}":
                break
            if sep != "," and not (sep == ":" and not members):
                return None
            fused = fused or sep == ":"
            value, i = _DECODER.raw_decode(text, _SPACE.match(text, i + 1).end())
            i = _SPACE.match(text, i).end()
            if isinstance(value, str) and text.startswith(":", i):
                key = value
                value, i = _DECODER.raw_decode(text, _SPACE.match(text, i + 1).end())
                members.append((key, value))
            else:
                members.append((None, value))
    except ValueError:
        return None
    if not isinstance(name, str) or name not in schemas or not members:
        return None
    args = _flat_arguments(members, schemas[name], fused)
    return ({"name": name, "arguments": args}, i + 1) if args is not None else None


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
             schemas: dict[str, dict[str, Any] | None]) -> tuple[int, Any] | None:
    """A ``{"tool_calls": [...]}`` envelope that does not parse, read call by call (:func:`_salvage_call`), when it
    is the tail of the reply (see :func:`_salvage_site` for where it may start).

    qwen3.8-max dropped every call's ``}``, wrote ``:`` for a ``,``, empty items and too many or too few closers
    (``]}}``, ``]}}]``, ``]``; live 2026-12-18), always as the last thing in the reply. Only commas may lie between
    the calls; after them the list's ``]`` must come, then only whitespace and closers to the end of the reply (or
    of a ``fenced`` block that ends it). Every call must name an offered tool and have an ``arguments`` object, or
    be a flattened call the tool's schema reads one way only (:func:`_flat_call`); otherwise None."""
    head = _ENVELOPE.match(text, start)
    i = _SPACE.match(text, head.end()).end() if head else -1
    if not text.startswith("[", i):
        return None
    calls = []
    end = i + 1
    while True:
        i = _GAP.match(text, end).end()
        if not text.startswith("{", i):
            break
        read = _salvage_call(text, i) or _flat_call(text, i, schemas)
        if read is None:
            return None
        call, end = read
        name = call.get("name")
        if not isinstance(name, str) or not isinstance(call.get("arguments"), dict) or _resolve(name, names) is None:
            return None
        calls.append(call)
    i = _ITEM_GAP.match(text, end).end()
    gap = text[end:i]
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


def _brackets_closed(text: str, end: int, skip: list[tuple[int, int]]) -> bool:
    """Whether ``text[:end]``, less the ``skip`` spans (parsed calls), closes every ``{`` and ``[`` it opens, in order."""
    stack: list[str] = []
    cursor = 0
    for start, stop in [*sorted(span for span in skip if span[0] < end), (end, end)]:
        for match in _BRACKET.finditer(text, cursor, max(cursor, start)):
            ch = match.group()
            if ch in _CLOSER:
                stack.append(_CLOSER[ch])
            elif not stack or stack.pop() != ch:
                return False
        cursor = max(cursor, stop)
    return not stack


def _name_args(obj: Any, *, bare: bool) -> tuple[str, dict[str, Any]] | None:
    """``(name, arguments)`` of a call-shaped object, whatever the name.

    A bare object (not inside a ``tool_calls`` wrapper) must carry its arguments explicitly.
    """
    if not isinstance(obj, dict) or not obj or not set(obj) <= _CALL_KEYS:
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
        args = _loads(args) if args.strip() else {}
    if args is None:
        args = {}
    if not isinstance(name, str) or not isinstance(args, dict):
        return None
    return name, args


def _resolve(name: str, names: set[str]) -> str | None:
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


def _native_calls(text: str, names: set[str], schemas: dict[str, Any]) -> tuple[list[_Found], list[tuple[int, int]]]:
    found: list[_Found] = []
    spans: list[tuple[int, int]] = []
    for match in _NATIVE.finditer(text):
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
    for match in _LEGACY.finditer(text):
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


def _json_calls(
    text: str, names: set[str], blocked: list[tuple[int, int]], rejected: list[tuple[int, int, str]],
    dropped: list[tuple[int, int, str]], scanner: _Scanner, data: list[tuple[int, int]],
    between: list[tuple[int, int]], schemas: dict[str, dict[str, Any] | None],
) -> list[_Found]:
    """JSON calls; ``data`` collects the span of every JSON value read and of every call-shaped ``{`` that does not
    parse but whose brackets close, so nothing inside them is taken for a call; ``between`` the broken text between
    two calls of such a list (not prose after the first)."""
    found: list[_Found] = []
    fences: list[tuple[int, int]] | None = None
    raw_ends: dict[int, int] | None = None
    salvages = 0
    broken: tuple[int, int] = (0, 0)
    item = -1  # where the next item of the broken envelope's own list may start
    listed = -1  # the depth of that list's items
    scanned, quoted, depth = 0, False, 0  # at ``scanned``, counted raw from the broken span's start
    called = -1  # end of the last call of that list
    pos = text.find("{")
    while pos != -1:
        span = _inside(pos, blocked)
        if span:
            pos = text.find("{", span[1])
            continue
        read = _read_object(text, pos, scanner)
        if read is None and salvages < _SALVAGES and _ENVELOPE.match(text, pos):
            if fences is None:
                fences = [m.span() for m in _FENCE.finditer(text)]
            fenced = _salvage_site(text, pos, fences)
            if fenced is not None:
                salvages += 1
                read = _salvage(text, pos, names, fenced, schemas)
                # Closers after it that close prose before it make it part of that code, not the reply's tail.
                if read and not _brackets_closed(text, pos, blocked + [(f.start, f.end) for f in found]):
                    read = None
        if read is None:
            # Its strings may be broken, so an example quoted in one (`"content": "...{"tool_calls": ...`) reads
            # as JSON of its own here.
            # One that never closes is a mention (`starts with {"tool_calls": [`, an elided example): it holds
            # nothing, or a real call after it would leak.
            close = None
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
        end, value = read
        data.append((pos, end))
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
        # when it ends the line (qwen4-max wrote "...conventions: {"tool_calls": [...]}", 2026-12-17).
        if _starts_statement(text, pos) or (_is_wrapper(value) and _LINE_END.match(text, end)):
            found.extend(_Found(pos, end, name, args) for name, args in calls)
            dropped.extend((pos, end, chain) for chain in chains)
        elif calls or chains:
            rejected.append((pos, end, "it sits mid-sentence, so it was taken for an example"))
        pos = text.find("{", end)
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


def _surplus(text: str, loose: list[_Found], markup: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """The closers after the last kept envelope when they end the reply and close nothing in the text before it
    (live 2026-12-18: `}]` and a lone `}` line after a parsed envelope)."""
    last = max(loose, key=lambda c: c.end, default=None)
    if last is None or not _ENVELOPE.match(text, last.start) or not _SURPLUS.match(text, last.end):
        return []
    return [(last.end, len(text))] if _brackets_closed(text, last.start, markup) else []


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
    text: str, tools: list[OpenAITool],
) -> tuple[list[_Found], list[tuple[int, int]], list[tuple[int, int, str]], list[tuple[int, int, str]]]:
    """Kept calls in text order, every span of call markup (for content stripping),
    ``(start, end, reason)`` of each call that was found but not kept, and ``(start, end, chain)``
    of each wrapper call that reached no offered tool."""
    names = set(tool_names(tools))
    if not names or not text:
        return [], [], [], []
    schemas = _schemas(tools)
    rejected: list[tuple[int, int, str]] = []
    dropped: list[tuple[int, int, str]] = []
    native, native_spans = _native_calls(text, names, schemas)
    scanner = _Scanner(text)
    legacy = _legacy_calls(text, names, native_spans, scanner)
    blocked = native_spans + [(f.start, f.end) for f in legacy]
    data: list[tuple[int, int]] = []
    between: list[tuple[int, int]] = []
    json_calls = _json_calls(text, names, blocked, rejected, dropped, scanner, data, between, schemas)
    # Markup in a JSON string is what an argument says (a file that documents the native form), not a call.
    native_spans = [span for span in native_spans if not _inside(span[0], data)]
    calls = [c for c in native + legacy if not _inside(c.start, data)] + json_calls
    markup = native_spans + [(f.start, f.end) for f in calls]

    for start, end in _fences(text):
        inside = [c for c in calls if start <= c.start and c.end <= end]
        if inside and _prose_after(text, end, markup) > PROSE_LIMIT:
            rejected += [(c.start, c.end, "it is in a fenced example followed by prose") for c in inside]
            calls = [c for c in calls if c not in inside]

    # Each JSON call, not only the last: an example mid-answer ran beside a real call at the end (before 2026-12-18).
    # Prose after a call only grows towards the start, so the first late one from the end makes all before it late.
    loose = [c for c in calls if not c.native]
    for last in sorted({c.end for c in loose}, reverse=True):
        if _prose_after(text, last, markup + between) > PROSE_LIMIT:
            late = [c for c in loose if c.end <= last]
            rejected += [(c.start, c.end, f"more than {PROSE_LIMIT} chars of prose follow it") for c in late]
            calls = [c for c in calls if c not in late]
            break

    calls.sort(key=lambda c: c.start)
    markup += _frames(text, sorted({(c.start, c.end) for c in calls if not c.native}))
    markup += _surplus(text, [c for c in calls if not c.native], markup)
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


def _warn_leftovers(text: str, names: list[str], removed: list[tuple[int, int]],
                    rejected: list[tuple[int, int, str]]) -> None:
    """Log what still looks like a call to an offered tool after parsing, so a leak into the answer shows."""
    left = [m for m in _call_signs(names).finditer(text) if not _inside(m.start(), removed)]
    if not left:
        return
    first = left[0].start()
    reason = next((why for start, end, why in rejected if start <= first < end),
                  "it is not valid JSON in a call shape")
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


def split_tool_calls(text: str, tools: list[OpenAITool]) -> tuple[list[ToolCall], str]:
    """Calls in a full reply plus the reply text with the call markup removed.

    Native markup is always removed (even for unknown tools). JSON calls that were
    judged examples stay in the text, and anything there that still looks like a call
    to an offered tool is logged (WARNING); so is a wrapper call that reaches no offered
    tool. When no call is found the text is returned as is, less any ``<tool_call>`` line left unclosed.
    """
    calls, markup, rejected, dropped = _find(text, tools)
    native_spans = [s for s in markup if _NATIVE.fullmatch(text, *s)]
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
        stripped = _strip_lone_openers(text) if names else text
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
