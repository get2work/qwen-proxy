"""Qwen request bodies and prompt construction (spec §2.4).

Public API: feature_config, thinking_mode_of, build_prompt, prompt_style, completion_payload, tts_payload,
new_chat_body.
"""

from __future__ import annotations

import re
import time
import uuid
from typing import Any

from .contracts import ChatMode, ChatRequest, JsonDict, OpenAITool
from .errors import InvalidRequest

MEDIA_CHAT_TYPES = ("t2i", "image_edit", "t2v")
# reasoning_effort -> the site's thinking mode; "none" sends no mode at all.
_MODES = {"minimal": "Fast", "low": "Fast", "medium": "Auto", "high": "Thinking"}


def feature_config(reasoning_effort: str | None, thinking_mode: str | None) -> dict:
    """The ``feature_config`` of a user message. ``None`` effort counts as ``medium``.

    A mode gets the shape chat.qwen.ai's page builds for it (FE 0.3.65): thinking is on only for Thinking and
    Auto, so Fast is thinking off too, and ``thinking_format`` goes only with thinking on (the page adds it only
    for ``thinking_enabled || auto_thinking``), so never with ``none``. ``thinking_budget`` is never sent.
    """
    effort = (reasoning_effort or "medium").lower()
    if effort != "none" and effort not in _MODES:
        raise InvalidRequest("reasoning_effort must be one of none, minimal, low, medium, high")
    if effort == "none":
        return {"thinking_enabled": False, "output_schema": "phase"}
    mode = thinking_mode or _MODES[effort]
    thinking = mode in ("Thinking", "Auto")
    config: dict[str, Any] = {
        "thinking_enabled": thinking,
        "output_schema": "phase",
        "research_mode": "normal",
        "auto_thinking": mode == "Auto",
        "thinking_mode": mode,
    }
    if thinking:
        config["thinking_format"] = "summary"
    config["auto_search"] = True
    return config


def thinking_mode_of(config: dict) -> str:
    """The thinking mode a ``feature_config`` asks for: ``Auto``, ``Thinking``, ``Fast`` or ``off``."""
    return config.get("thinking_mode") or "off"


# Pre-4 web families, including the two unnumbered series in FALLBACK_MODELS.
_EARLIER_QWEN = re.compile(r"qwen(?:[1-3](?:\.[0-9]+)?|-plus|-latest-series-invite-beta)(?:-[a-z0-9.-]+)?")


def _tool_clarification(model: str, tools: list[OpenAITool]) -> str:
    from .tools import _schemas

    if not _EARLIER_QWEN.fullmatch(model.strip().lower()):
        return ""
    schemas = _schemas(tools)
    if not schemas:
        return ""
    text = (
        ' The JSON starts on a new line and ends the reply. Each call has two fields, "name" and "arguments"; '
        'even a single argument is named inside the "arguments" object.'
    )
    if "spawn_agent" in schemas:
        props = (schemas["spawn_agent"] or {}).get("properties")
        fields = " and ".join(f'"{key}"' for key in ("agent", "task") if isinstance(props, dict) and key in props)
        named = f" (including {fields})" if fields else ""
        text += (
            f' For spawn_agent, the "arguments" object uses declared fields{named} and any listed enum values. '
            'Parallel calls are separate objects in the same tool_calls array, each with its own "arguments". '
            'The application supplies results later; the reply contains no simulated tool responses.'
        )
    return text


def build_prompt(request: ChatRequest) -> str:
    """The single user text Qwen receives for ``request``.

    A new chat gets the tool prompt injected and its whole history merged; a
    follow-up merges only its new messages, in the :func:`prompt_style` (``user``:
    ``user_style.render_user``). With tools, the format reminder is appended either way. A lone user message in image/video mode is sent as is:
    Qwen hands the text to the image model verbatim.
    """
    from . import tools as tool_text

    messages = list(request.messages)
    if request.chat_type in MEDIA_CHAT_TYPES and not request.tools and len(messages) == 1:
        [only] = messages
        if isinstance(only, dict) and only.get("role") == "user":
            return tool_text.content_text(only.get("content"))
    if request.preface and not request.followup:
        messages.insert(0, {"role": "system", "content": request.preface})
    if prompt_style(request) == "user":
        from .context_blocks import skip_patterns
        from .settings import get_settings
        from .user_style import render_user

        prompt = render_user(messages, None if request.followup else request.tools, followup=request.followup,
                             skip=skip_patterns(get_settings().title_skip))
    else:
        if request.tools and not request.followup:
            messages = tool_text.inject_tools(messages, request.tools)
        prompt = tool_text.render_history(tool_text.preprocess(messages))
    if request.tools:
        reminder = tool_text.tool_reminder(request.tools) + _tool_clarification(request.model, request.tools)
        prompt = f"{prompt}\n\n{reminder}"
    return prompt


def prompt_style(request: ChatRequest) -> str:
    """``labeled`` or ``user``: the request's own (the chat cache pins it), else QWEN_PROXY_PROMPT_STYLE now."""
    from .context_blocks import parse_style
    from .settings import get_settings

    try:
        return parse_style(request.prompt_style or get_settings().prompt_style)
    except ValueError:  # refused when the server starts; labeled is today's behaviour
        return "labeled"


def new_chat_body(*, model: str, chat_type: str, chat_mode: ChatMode, project_id: str | None) -> JsonDict:
    """Body of ``POST /api/v2/chats/new``."""
    return {
        "chatId": "",
        "models": [model],
        "project_id": project_id or "",
        "timestamp": int(time.time() * 1000),
        "chat_type": chat_type,
        "chat_mode": chat_mode,
    }


def completion_payload(request: ChatRequest, *, chat_id: str, prompt: str, chat_mode: ChatMode) -> dict:
    """Body of ``POST /api/v2/chat/completions``; always a stream (``stream:false`` is refused upstream).

    One NEW user message (``id`` null, a fresh ``fid``) under ``request.parent_id``. With
    ``user_action="edit"`` and the parent of an earlier turn, it is an edit-style branch: the
    earlier turn stays behind as an unused sibling (chat.qwen.ai FE 0.3.65; not live-verified).
    """
    parent = request.parent_id
    now = int(time.time())
    chat_type = request.chat_type
    config = feature_config(request.reasoning_effort, request.thinking_mode)
    if chat_type == "search":
        config["auto_search"] = True  # also without thinking, where feature_config leaves it out
    elif request.tools:
        # Web search pulls tens of thousands of tokens in and makes the model answer instead of calling.
        config["auto_search"] = False
    message: dict[str, Any] = {
        "id": None,
        "fid": str(uuid.uuid4()),
        "parentId": parent,
        "childrenIds": [str(uuid.uuid4())],
        "role": "user",
        "content": prompt,
        "user_action": request.user_action,
        "files": list(request.files),
        "timestamp": now,
        "models": [request.model],
        "model": "",
        "chat_type": chat_type,
        "feature_config": config,
        "extra": {"meta": {"subChatType": chat_type}},
        "sub_chat_type": chat_type,
        "parent_id": parent,
    }
    body: dict[str, Any] = {
        "stream": True,
        "version": "2.1",
        "incremental_output": True,
        "chatId": chat_id,
        "parentId": parent or "",
        "chat_id": chat_id,
        "chat_mode": chat_mode,
        "model": request.model,
        "parent_id": parent,
        "messages": [message],
        "timestamp": now,
    }
    if request.aspect_ratio:
        body["size"] = request.aspect_ratio
    return body


def tts_payload(chat_id: str, response_id: str, *, voice: str | None = None) -> dict:
    """Body of ``POST /api/v2/tts/completions``: voice the assistant reply ``response_id``."""
    body: dict[str, Any] = {
        "chat_id": chat_id,
        "timestamp": int(time.time() * 1000),
        "messages": [{"id": response_id, "role": "assistant", "sub_chat_type": "tts"}],
    }
    if voice:
        # Not confirmed against live Qwen; the web UI's speaker choice may travel elsewhere.
        body["voice"] = voice
    return body
