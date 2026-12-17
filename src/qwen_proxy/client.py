"""QwenClient: contracts.ChatBackend over a Transport (spec §2.4-2.6, §5).

Public API: QwenClient, make_transport, get_backend, close_backend.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from collections.abc import AsyncIterator
from typing import Any

from .contracts import (
    ChatMode,
    ChatRequest,
    ContentEvent,
    DoneEvent,
    ErrorEvent,
    JsonDict,
    Message,
    SpeechRequest,
    SpeechResult,
    StreamEvent,
    ToolCallsEvent,
    Transport,
    UploadedFile,
    UploadSource,
    UsageEvent,
    completion_path,
)
from .errors import AuthError, EmptyReply, ModelUnavailable, QwenError, RateLimited, UpstreamTimeout
from .payload import build_prompt, completion_payload
from .settings import Settings, get_settings
from .sse import ChunkDecoder, SseDump, iter_sse_json, raise_for_answer

logger = logging.getLogger(__name__)

MODELS_PATH = "/api/v2/models/"
AUTHS_PATH = "/api/v1/auths/"
RATE_LIMIT_SENDS = 3
LARGE_RESULT_CHARS = 30_000
LARGE_RESULT_PREVIEW = 2_000


def _media_kind(chat_type: str) -> Any:
    return "video" if chat_type == "t2v" else "image"


async def _aclose(stream: object) -> None:
    close = getattr(stream, "aclose", None)
    if close is not None:
        await close()


async def _teed(chunks: AsyncIterator[str], dump: SseDump | None) -> AsyncIterator[str]:
    async for chunk in chunks:
        if dump is not None:
            dump.write(chunk)
        yield chunk


class QwenClient:
    """The ChatBackend: one Qwen chat turn per :meth:`create_chat`, over any Transport."""

    retry_delay: float = 2.0

    def __init__(self, transport: Transport, *, settings: Settings | None = None) -> None:
        self._transport = transport
        self._settings = settings

    @property
    def transport(self) -> Transport:
        return self._transport

    @property
    def settings(self) -> Settings:
        return self._settings or get_settings()

    async def close(self) -> None:
        await self._transport.close()

    # -- chat --------------------------------------------------------------

    async def _chat_mode(self, token: str | None) -> ChatMode:
        if token:
            return "normal"
        return "normal" if await self._transport.logged_in() else "guest"

    async def create_chat(self, request: ChatRequest) -> AsyncIterator[StreamEvent]:
        """Run one turn. Errors before the first event are raised; 429s are retried (spec §2.6)."""
        chat_mode = await self._chat_mode(request.token)
        if request.chat_type == "t2v" and chat_mode == "guest":
            raise AuthError("t2v disabled for guests: video generation needs a logged-in Qwen account")
        request = await self._offload_large_results(request)
        prompt = build_prompt(request)
        for attempt in range(1, RATE_LIMIT_SENDS + 1):
            yielded = False
            try:
                chat_id = request.conversation_id or await self._transport.create_chat(
                    model=request.model,
                    chat_type=request.chat_type,
                    chat_mode=chat_mode,
                    token=request.token,
                    project_id=request.project_id,
                )
                turn = self._turn(request, chat_id=chat_id, prompt=prompt, chat_mode=chat_mode)
                try:
                    async for event in turn:
                        yielded = True
                        yield event
                finally:
                    # Closing this generator early must abort the upstream request now, not at GC.
                    await turn.aclose()
                return
            except RateLimited:
                if yielded or attempt == RATE_LIMIT_SENDS:
                    raise
                logger.warning("Qwen rate limit; sending again in %g s (%d/%d).", self.retry_delay, attempt + 1,
                               RATE_LIMIT_SENDS)
                await asyncio.sleep(self.retry_delay)
            except ModelUnavailable as exc:
                if yielded:
                    raise
                raise ModelUnavailable(await self._model_message(request, exc), details=exc.details) from None

    async def _turn(
        self, request: ChatRequest, *, chat_id: str, prompt: str, chat_mode: ChatMode,
    ) -> AsyncIterator[StreamEvent]:
        payload = completion_payload(request, chat_id=chat_id, prompt=prompt, chat_mode=chat_mode)
        decoder = ChunkDecoder(media_kind=_media_kind(request.chat_type))
        hold_content = bool(request.tools) and request.emit_tool_calls
        held: list[str] = []
        yielded = False
        folder = self.settings.dump_sse
        dump = SseDump(folder) if folder else None
        raw = self._transport.stream(completion_path(chat_id), payload, token=request.token)
        try:
            async for chunk in iter_sse_json(_teed(raw, dump)):
                for event in decoder.feed(chunk):
                    if hold_content and isinstance(event, ContentEvent):
                        held.append(event.text)
                        continue
                    yielded = True
                    yield event
        except (QwenError, asyncio.TimeoutError, TimeoutError) as exc:
            error = exc if isinstance(exc, QwenError) else UpstreamTimeout(str(exc) or "Qwen went silent")
            if not yielded:
                if error is exc:
                    raise
                raise error from exc
            yield ErrorEvent(error)
            return
        finally:
            await _aclose(raw)
            if dump is not None:
                dump.close()
        if not decoder.events:
            raise EmptyReply("Qwen sent an empty reply; check the browser window for a captcha")
        if decoder.usage:
            yield UsageEvent(**decoder.usage)
        if hold_content:
            from .tools import split_tool_calls

            calls, content = split_tool_calls("".join(held), request.tools or [])
            if content:
                yield ContentEvent(content)
            if calls:
                yield ToolCallsEvent(tuple(calls))
        yield DoneEvent(chat_id, decoder.response_id, decoder.reusable)

    async def _model_message(self, request: ChatRequest, exc: ModelUnavailable) -> str:
        try:
            logged_in = await self.logged_in(request.token)
        except Exception:  # the hint is best-effort; the original error stands
            return exc.message
        if logged_in:
            return f"model {request.model!r} is not available to this Qwen account ({exc.message})"
        return (
            f"model {request.model!r} is not available to guests; log in to chat.qwen.ai "
            f"or pass a Qwen API key ({exc.message})"
        )

    async def _offload_large_results(self, request: ChatRequest) -> ChatRequest:
        """Upload tool results over 30 000 chars as text files and keep a preview inline (spec §5)."""
        if not any(_is_large_result(m) for m in request.messages):
            return request
        messages: list[Message] = []
        files: list[UploadedFile] = list(request.files)
        for n, message in enumerate(request.messages):
            if not _is_large_result(message):
                messages.append(message)
                continue
            content: str = message["content"]
            name = f"tool-result-{message.get('tool_call_id') or n}.txt"
            uploaded = await self.upload(
                UploadSource(data=content.encode("utf-8"), filename=name, content_type="text/plain"),
                token=request.token,
            )
            files.append(uploaded)
            preview = content[:LARGE_RESULT_PREVIEW]
            messages.append({
                **message,
                "content": f"{preview}\n…[{len(content)} chars; the full result is in the attached file {name}]",
            })
        return dataclasses.replace(request, messages=messages, files=files)

    # -- other endpoints ---------------------------------------------------

    async def fetch_models(self, token: str | None = None) -> list[str]:
        answer = await self._transport.fetch_json(MODELS_PATH, method="GET", token=token)
        raise_for_answer(answer, "listing models")
        data = answer.get("data")
        items = data.get("data") if isinstance(data, dict) else data
        if not isinstance(items, list):
            raise QwenError(f"unexpected model list: {str(answer)[:300]}")
        return [str(item["id"]) for item in items if isinstance(item, dict) and item.get("id")]

    async def logged_in(self, token: str | None = None) -> bool:
        if not token:
            return await self._transport.logged_in()
        answer = await self._transport.fetch_json(AUTHS_PATH, method="GET", token=token)
        if answer.get("status") == 401 or answer.get("success") is False:
            return False
        data = answer.get("data") if isinstance(answer.get("data"), dict) else answer
        return any(data.get(key) for key in ("id", "email", "token"))

    async def upload(self, source: UploadSource, *, token: str | None = None) -> UploadedFile:
        from .upload import upload

        return await upload(self._transport, source, token=token)

    async def speech(self, request: SpeechRequest) -> SpeechResult:
        from .tts import speech

        return await speech(self, request)

    async def tts_config(self, token: str | None = None) -> JsonDict:
        from .tts import tts_config

        return await tts_config(self._transport, token)


def _is_large_result(message: Message) -> bool:
    return (
        isinstance(message, dict)
        and message.get("role") in ("tool", "function")
        and isinstance(message.get("content"), str)
        and len(message["content"]) > LARGE_RESULT_CHARS
    )


# ---------------------------------------------------------------------------
# Process-wide backend


def make_transport(settings: Settings) -> Transport:
    """The browser transport by default; plain HTTP with ``QWEN_BROWSER=0``."""
    if settings.browser:
        from .browser import BrowserTransport

        return BrowserTransport(settings)
    from .http_transport import HttpTransport

    return HttpTransport(settings)


_backend: QwenClient | None = None


async def get_backend() -> QwenClient:
    """The process-wide client, created on first use from the current settings."""
    global _backend
    if _backend is None:
        _backend = QwenClient(make_transport(get_settings()))
    return _backend


async def close_backend() -> None:
    """Close and forget the process-wide client. Idempotent."""
    global _backend
    backend, _backend = _backend, None
    if backend is not None:
        await backend.close()
