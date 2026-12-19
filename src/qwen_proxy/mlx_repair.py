"""Optional second opinion on missing punctuation in one otherwise complete tool call."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

from .contracts import OpenAITool, ToolCall

_SPACE = re.compile(r"[ \t\r\n]*")
_IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,64}")
_DECODER = json.JSONDecoder()
_PROMPT = """Repair masked JSON. Insert only missing commas or colons. Keep all quoted tokens, brackets and
existing separators in order, unchanged. Never guess a key or value. If uncertain or incomplete, return ABSTAIN.
Return compact JSON only, no explanation or fences.
Input: {"X":"Y" "Z":"W"}
Output: {"X":"Y","Z":"W"}
Input: {"X":"Y","Z"}
Output: ABSTAIN
Input: """


class _Skeleton:
    """Read the source once, building both the masked input and the only acceptable token sequence."""

    def __init__(self, text: str):
        self.text = text
        self.pos = 0
        self.masked: list[str] = []
        self.expected: list[str] = []
        self.last_gap = -1
        self.literals = 0

    def fixed(self, *tokens: str) -> None:
        for token in tokens:
            start = _SPACE.match(self.text, self.pos).end()
            if not self.text.startswith(token, start):
                raise ValueError
            self.pos = start + len(token)
            self.masked.append(token)
            self.expected.append(token)

    def separator(self, token: str) -> None:
        start = _SPACE.match(self.text, self.pos).end()
        if self.text.startswith(token, start):
            self.fixed(token)
            return
        # Require whitespace at a gap; never fill both sides of the same literal.
        index = len(self.expected)
        if start == self.pos or index - self.last_gap <= 2 or index - len(self.masked) >= 2:
            raise ValueError
        self.last_gap = index
        self.expected.append(token)

    def literal(self) -> Any:
        start = _SPACE.match(self.text, self.pos).end()
        if start == len(self.text) or self.text[start] not in '"-0123456789tf':
            raise ValueError
        value, self.pos = _DECODER.raw_decode(self.text, start)
        if isinstance(value, str):
            value.encode("utf-8")  # reject unpaired surrogates
        elif type(value) is int:
            if abs(value) >= 2**53 or self.text[start:self.pos] == "-0":
                raise ValueError
        elif type(value) is not bool:
            raise ValueError
        token = '"' + chr(ord("A") + self.literals) + '"'
        self.literals += 1
        self.masked.append(token)
        self.expected.append(token)
        return value

    def read(self) -> tuple[str, dict[str, Any]]:
        self.fixed("{", '"tool_calls"', ":", "[", "{", '"name"')
        self.separator(":")
        name = self.literal()
        self.separator(",")
        self.fixed('"arguments"')
        self.separator(":")
        self.fixed("{")
        args = {}
        while True:
            key = self.literal()
            if not isinstance(key, str) or not _IDENTIFIER.fullmatch(key) or key in args or len(args) >= 8:
                raise ValueError
            self.separator(":")
            args[key] = self.literal()
            if self.text.startswith("}", _SPACE.match(self.text, self.pos).end()):
                break
            self.separator(",")
        self.fixed("}", "}", "]", "}")
        if self.last_gap < 0 or _SPACE.match(self.text, self.pos).end() != len(self.text):
            raise ValueError
        return name, args

    def matches(self, answer: str) -> bool:
        # Whitespace between tokens only. Never substitute into, parse or execute the model's text.
        if type(answer) is not str or len(answer) > 1024:
            return False
        pos = 0
        for token in self.expected:
            pos = _SPACE.match(answer, pos).end()
            if not answer.startswith(token, pos):
                return False
            pos += len(token)
        return _SPACE.match(answer, pos).end() == len(answer)


def _offered(name: str, args: dict[str, Any], tools: list[OpenAITool]) -> bool:
    """An exact, unique function and a flat, fully understood parameter schema. No coercion."""
    if not isinstance(name, str) or not _IDENTIFIER.fullmatch(name) or "__" in name or len(tools) > 128:
        return False  # exclude the proxy's server__tool MCP agent names
    functions = {}
    for tool in tools:
        fn = tool.get("function")
        if (tool.keys() != {"type", "function"} or tool.get("type") != "function" or not isinstance(fn, dict)
                or not isinstance(fn.get("name"), str) or fn["name"] in functions):
            return False
        functions[fn["name"]] = fn
    fn = functions.get(name)
    if not fn or fn.keys() - {"name", "parameters", "description", "strict"} or type(fn.get("strict", False)) is not bool:
        return False
    schema = fn.get("parameters")
    if (not isinstance(schema, dict) or schema.get("type") != "object"
            or schema.keys() - {"type", "properties", "required", "additionalProperties", "title", "description"}
            or type(schema.get("additionalProperties", False)) is not bool):
        return False
    props, required = schema.get("properties"), schema.get("required", [])
    if (not isinstance(props, dict) or len(props) > 64 or not isinstance(required, list)
            or len(required) > len(props) or len(set(required)) != len(required)
            or not set(required) <= args.keys() <= props.keys()):
        return False
    types = {"string": str, "boolean": bool, "integer": int, "number": int}
    for key, prop in props.items():
        if (not isinstance(key, str) or not isinstance(prop, dict) or prop.keys() - {"type", "enum", "title", "description"}
                or prop.get("type") not in types):
            return False
        kind = types[prop["type"]]
        if key in args and type(args[key]) is not kind:
            return False
        if "enum" in prop:
            options = prop["enum"]
            if (not isinstance(options, list) or not 1 <= len(options) <= 64
                    or not all(type(v) is kind for v in options) or len(set(options)) != len(options)
                    or (key in args and args[key] not in options)):
                return False
    return True


async def repair(text: str, tools: list[OpenAITool], *, timeout: float = 4.0) -> ToolCall | None:
    """MLX can veto the unique repair, never supply the call or any of its data."""
    if not tools or len(text) > 4096 or not text.lstrip(" \r\n\t").startswith("{"):
        return None
    try:
        source = _Skeleton(text)
        name, args = source.read()
        if not _offered(name, args, tools):
            return None
        prompt = _PROMPT + " ".join(source.masked) + "\nOutput:"
        # Every expected token is ASCII: even one model token per byte fits.
        if len(prompt) > 4096 or len(" ".join(source.expected)) > 256:
            return None
        from .mlx_support import MLX

        answer = await asyncio.wait_for(MLX.suggest(prompt), timeout)
        if answer is None:
            return None
        accepted = source.matches(answer)
        MLX.record(accepted)
        return ToolCall(name, args) if accepted else None
    except Exception:  # invalid source, unavailable runtime or timeout: keep the original answer
        return None
