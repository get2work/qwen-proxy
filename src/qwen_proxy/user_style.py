"""``QWEN_PROXY_PROMPT_STYLE=user``: the turn written the way a person would type it (spec §2.4).

Public API: FRAMING, BACKGROUND, BACKGROUND_UPDATE, ASKED, ANSWERED, RESULTS, result_heading, render_user.

``labeled`` (``tools.render_history``) writes ``[System]`` / ``[User]`` / ``[Assistant]`` blocks. ``user`` writes the
first message of a new chat as a framing line; "Background for this conversation:" with the tool interface, the
system prompt and every harness block (``context_blocks.split_text``: header lines out, their content kept); the
earlier turns as a transcript ("Earlier, I asked: ..." / "You answered: ..." / "Result of NAME (id=...): ...");
and the request itself last. A follow-up in a reused chat is its new messages alone, with their harness blocks
under "Background for this message:". Calls in the transcript keep the ``{"tool_calls": [...]}`` form the tool
prompt asks for, so the parser's side is the same in both styles.
"""

from __future__ import annotations

import json
import re

from .context_blocks import split_text
from .contracts import Message, OpenAITool
from .tools import _assistant_calls, content_text, tool_names, tool_prompt

__all__ = ["FRAMING", "BACKGROUND", "BACKGROUND_UPDATE", "ASKED", "ANSWERED", "RESULTS", "result_heading", "render_user"]

FRAMING = "I'd like your help with something. Some background first, then my request."
BACKGROUND = "Background for this conversation:"
BACKGROUND_UPDATE = "Background for this message:"
ASKED = "Earlier, I asked:"
ANSWERED = "You answered:"
RESULTS = 'starting with "Result of NAME (id=...):"'  # how tool_prompt describes a result in this style


def result_heading(name: str, call_id: str) -> str:
    return f"Result of {name} (id={call_id}):" if call_id else f"Result of {name}:"


def _joined(head: str, text: str) -> str:
    return f"{head}\n{text}" if "\n" in text else f"{head} {text}"


def render_user(
    messages: list[Message], tools: list[OpenAITool] | None, *, followup: bool,
    skip: tuple[re.Pattern[str], ...] = (),
) -> str:
    """The prompt of one turn in the ``user`` style. ``tools`` (a new chat only) puts the tool interface first in
    the background; the format reminder is appended by the caller, as in the ``labeled`` style."""
    background: list[str] = []
    turns: list[tuple[str, str]] = []  # (asked | answered | result, text)
    call_names: dict[str, str] = {}
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        text = content_text(msg.get("content"))
        if role in ("system", "developer"):
            found = split_text(text, skip)
            background.extend(t for t in (found.request, *(b.text for b in found.background)) if t.strip())
        elif role == "assistant":
            calls = _assistant_calls(msg)
            for call_id, name, _ in calls:
                if call_id:
                    call_names[call_id] = name
            if calls:
                rendered = json.dumps({"tool_calls": [{"name": n, "arguments": a} for _, n, a in calls]},
                                      ensure_ascii=False)
                text = f"{text}\n{rendered}" if text.strip() else rendered
            if text.strip():
                turns.append(("answered", text.strip()))
        elif role in ("tool", "function"):
            call_id = str(msg.get("tool_call_id") or "")
            name = msg.get("name") or call_names.get(call_id) or "tool"
            turns.append(("result", _joined(result_heading(str(name), call_id), text)))
        else:
            found = split_text(text, skip)
            background.extend(b.text for b in found.background)
            if found.request:
                turns.append(("asked", found.request))
    last_answer = max((i for i, (kind, _) in enumerate(turns) if kind == "answered"), default=-1)
    earlier, request = turns[: last_answer + 1], turns[last_answer + 1:]
    parts: list[str] = []
    if followup:
        if background:
            parts.append(BACKGROUND_UPDATE + "\n\n" + "\n\n".join(background))
        parts += [_joined(ANSWERED, t) if kind == "answered" else t for kind, t in turns]
        return "\n\n".join(parts)
    if tools and tool_names(tools):
        background.insert(0, tool_prompt(tools, results=RESULTS))
    if background or earlier:
        parts.append(FRAMING)
    if background:
        parts.append(BACKGROUND + "\n\n" + "\n\n".join(background))
    for kind, text in earlier:
        parts.append(_joined(ASKED, text) if kind == "asked" else _joined(ANSWERED, text) if kind == "answered" else text)
    parts += [text for _, text in request]
    return "\n\n".join(parts)
