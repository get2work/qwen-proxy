"""QwenClient: contracts.ChatBackend over a Transport (spec §2.4-2.6, §5).

Public API: QwenClient, make_transport, get_backend, close_backend.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import time
from collections.abc import AsyncIterator
from typing import Any

from .contracts import (
    ChatMode,
    ChatRequest,
    ContentEvent,
    DoneEvent,
    ErrorEvent,
    JsonDict,
    MediaDoneEvent,
    MediaEvent,
    Message,
    SpeechRequest,
    SpeechResult,
    StreamEvent,
    ToolCall,
    ToolCallsEvent,
    Transport,
    UploadedFile,
    UploadSource,
    UsageEvent,
    completion_path,
)
from .errors import AuthError, EmptyReply, InvalidRequest, ModelUnavailable, QwenError, RateLimited, UpstreamTimeout
from .payload import build_prompt, completion_payload
from .settings import Settings, get_settings
from .sse import ChunkDecoder, SseDump, iter_sse_json, raise_for_answer

logger = logging.getLogger(__name__)

MODELS_PATH = "/api/v2/models/"
AUTHS_PATH = "/api/v1/auths/"
TASK_STATUS_PATH = "/api/v1/tasks/status/"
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
    video_timeout: float = 600.0
    video_poll_interval: float = 10.0  # what chat.qwen.ai itself uses

    def __init__(self, transport: Transport, *, settings: Settings | None = None) -> None:
        self._transport = transport
        self._settings = settings
        self._background: set[asyncio.Future[None]] = set()

    @property
    def transport(self) -> Transport:
        return self._transport

    @property
    def settings(self) -> Settings:
        return self._settings or get_settings()

    async def close(self) -> None:
        for task in list(self._background):
            task.cancel()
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
        request = await self._attach_images(request)
        prompt = build_prompt(request)
        for attempt in range(1, RATE_LIMIT_SENDS + 1):
            yielded = sent = False
            new_chat = not request.conversation_id
            try:
                chat_id = request.conversation_id or await self._transport.create_chat(
                    model=request.model,
                    chat_type=request.chat_type,
                    chat_mode=chat_mode,
                    token=request.token,
                    project_id=request.project_id,
                )
                sent = True
                if new_chat:
                    self._record_chat(request, chat_id)
                turn = self._turn(request, chat_id=chat_id, prompt=prompt, chat_mode=chat_mode)
                try:
                    async for event in turn:
                        yielded = True
                        if isinstance(event, DoneEvent):
                            # Before the yield: a consumer may close this generator as soon as it has the DoneEvent.
                            self._turn_done(request, event, new_chat=new_chat)
                        yield event
                finally:
                    # Closing this generator early must abort the upstream request now, not at GC.
                    await turn.aclose()
                return
            except RateLimited:
                # A sent video request may already be charged, so it is never sent again.
                if yielded or attempt == RATE_LIMIT_SENDS or (sent and request.chat_type == "t2v"):
                    raise
                logger.warning("Qwen rate limit; sending again in %g s (%d/%d).", self.retry_delay, attempt + 1,
                               RATE_LIMIT_SENDS)
                await asyncio.sleep(self.retry_delay)
            except ModelUnavailable as exc:
                if yielded:
                    raise
                raise ModelUnavailable(await self._model_message(request, exc), details=exc.details) from None

    # -- the chat record and titles -------------------------------------------

    def _record_chat(self, request: ChatRequest, chat_id: str) -> None:
        from .chat_log import CHATS, ChatRecord
        from .projects import PROJECTS

        now = time.time()
        try:
            CHATS.add(ChatRecord(chat_id, request.account, request.project_id, PROJECTS.name_of(request.project_id),
                                 None, request.model, now, now))
        except Exception as exc:  # the record is bookkeeping; the turn goes on
            logger.warning("Could not record chat %s: %s", chat_id, exc)

    def _turn_done(self, request: ChatRequest, done: DoneEvent, *, new_chat: bool) -> None:
        from .chat_log import CHATS

        try:
            CHATS.touch(done.conversation_id)
            title = self._title(request) if new_chat else None
        except Exception as exc:
            logger.warning("Could not update the record of chat %s: %s", done.conversation_id, exc)
            return
        if title:
            task = asyncio.ensure_future(self._set_title(done.conversation_id, title, request.token))
            self._background.add(task)
            task.add_done_callback(self._background.discard)

    def _title(self, request: ChatRequest) -> str | None:
        from .chat_log import build_title, first_line, title_source
        from .projects import PROJECTS

        first = first_line(request.title_text) if request.title_text else title_source(request.messages)
        if not first:
            return None
        return build_title(getattr(self.settings, "chat_title", None), first=first,
                           project=PROJECTS.name_of(request.project_id), model=request.model)

    async def _set_title(self, chat_id: str, title: str, token: str | None) -> None:
        """Rename a new chat after its first turn; runs in the background and never fails the request."""
        from .chat_log import CHATS
        from .chats import rename_chat

        try:
            await rename_chat(self._transport, chat_id, title, token=token)
        except Exception as exc:
            logger.warning("Could not set the title of chat %s: %s", chat_id, getattr(exc, "message", None) or exc)
            return
        CHATS.set_title(chat_id, title)
        logger.debug("Titled chat %s: %s", chat_id, title)

    async def _turn(
        self, request: ChatRequest, *, chat_id: str, prompt: str, chat_mode: ChatMode,
    ) -> AsyncIterator[StreamEvent]:
        from .tools import split_tool_calls, tool_names

        payload = completion_payload(request, chat_id=chat_id, prompt=prompt, chat_mode=chat_mode)
        decoder = ChunkDecoder(media_kind=_media_kind(request.chat_type))
        hold_content = bool(request.tools) and request.emit_tool_calls
        offered = set(tool_names(request.tools or [])) if hold_content else set()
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
                if offered.intersection(decoder.function_results):
                    # Qwen tried to run our tool itself and failed; the rest is a retry or an apology.
                    break
        except (QwenError, asyncio.TimeoutError, TimeoutError) as exc:
            error = exc if isinstance(exc, QwenError) else UpstreamTimeout(str(exc) or "Qwen went silent")
            if decoder.video_task:
                # The task exists and is paid for: a raise would make a caller resend it; poll it instead.
                logger.warning("The stream of video task %s (chat %s) failed after the task started (%s); polling it.",
                               decoder.video_task, chat_id, error.message)
            elif not yielded:
                if error is exc:
                    raise
                raise error from exc
            else:
                yield ErrorEvent(error)
                return
        finally:
            await _aclose(raw)
            if dump is not None:
                dump.close()
        native = _native_calls(decoder.function_calls, request.tools or []) if hold_content else []
        if not decoder.events and not native and not decoder.video_task:
            raise EmptyReply("Qwen sent an empty reply; check the browser window for a captcha")
        if decoder.video_task:
            try:
                async for event in self._video_result(decoder.video_task, chat_id, request.token):
                    yield event
            except (QwenError, asyncio.TimeoutError, TimeoutError) as exc:
                # Never raised: a raise before output would make the caller resend, and pay again.
                error = exc if isinstance(exc, QwenError) else UpstreamTimeout(str(exc) or "task poll timed out")
                yield ErrorEvent(error)
                return
        if decoder.usage:
            yield UsageEvent(**decoder.usage)
        if hold_content:
            calls, content = split_tool_calls("".join(held), request.tools or [])
            if content:
                yield ContentEvent(content)
            if native or calls:
                yield ToolCallsEvent(tuple(native + calls))
        # A chat that holds Qwen's own failed tool run is a poor base for the follow-up.
        yield DoneEvent(chat_id, decoder.response_id, decoder.reusable and not native)

    async def _video_result(self, task_id: str, chat_id: str, token: str | None) -> AsyncIterator[StreamEvent]:
        """Poll a video task until it has a URL. Errors name the task: Qwen charged for it already."""
        timeout = float(getattr(self.settings, "video_timeout", None) or self.video_timeout)
        deadline = time.monotonic() + timeout
        where = f"video task {task_id} (chat {chat_id})"
        failures = 0
        logger.info("Waiting for %s, up to %g s.", where, timeout)
        while True:
            try:
                answer = await self._transport.fetch_json(TASK_STATUS_PATH + task_id, method="GET", token=token)
            except AuthError:
                raise
            except QwenError as exc:  # one lost poll is no reason to give up a paid video
                answer = {"error": exc.message}
            data = answer.get("data") if isinstance(answer.get("data"), dict) else {}
            status = str(data.get("task_status") or "").lower()
            if status in ("success", "succeeded", "finished", "finish", "completed"):
                url = _video_url(data)
                if not url:
                    raise QwenError(f"{where} finished without a video URL: {str(data)[:300]}")
                yield MediaEvent(url, "video")
                yield MediaDoneEvent("video")
                return
            if status in ("failed", "failure", "error", "cancelled", "canceled"):
                why = data.get("message") or data.get("error_code") or data.get("detail") or status
                raise QwenError(f"{where} failed: {why}")
            if not status:
                if answer.get("status") == 401:
                    raise AuthError(f"{where}: Qwen answered 401 while polling; the video may still finish", status=401)
                failures += 1
                logger.warning("Polling %s gave no status (%d): %.200s", where, failures, answer)
                if failures >= 3:
                    raise QwenError(f"{where}: Qwen's task status is unreadable: {str(answer)[:300]}")
            else:
                failures = 0
            if time.monotonic() >= deadline:
                raise UpstreamTimeout(
                    f"{where} still {status or 'pending'} after {timeout:g} s; it was paid for, so do not "
                    f"resend: poll GET {TASK_STATUS_PATH}{task_id} or open the chat on chat.qwen.ai"
                )
            await asyncio.sleep(self.video_poll_interval)

    async def _attach_images(self, request: ChatRequest) -> ChatRequest:
        """Upload ``image_url`` message parts (data: or http(s) URLs only) and attach them as Qwen files."""
        urls: list[str] = []
        for message in request.messages:
            content = message.get("content") if isinstance(message, dict) else None
            for part in content if isinstance(content, list) else []:
                url = _image_part_url(part)
                if url is not None and url not in urls:
                    urls.append(url)
        if not urls:
            return request
        files = list(request.files)
        for url in urls:
            if not url.startswith(("data:", "https://", "http://")):
                raise InvalidRequest("image_url must be a data: URL or an http(s) URL")
            files.append(await self.upload(UploadSource(url=url), token=request.token))
        return dataclasses.replace(request, files=files)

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


def _native_calls(raw: list[list[str]], tools: list[Any]) -> list[ToolCall]:
    from .tools import native_tool_call

    calls, seen = [], set()
    for name, arguments in raw:
        call = native_tool_call(name, arguments, tools)
        if call is None:
            continue
        key = (name, json.dumps(call.arguments, sort_keys=True, ensure_ascii=False))
        if key not in seen:
            seen.add(key)
            calls.append(call)
    return calls


def _video_url(data: JsonDict) -> str | None:
    # chat.qwen.ai reads data.content on success; other shapes are searched as a fallback.
    content = data.get("content")
    if isinstance(content, str) and content.strip().startswith(("https://", "http://")):
        return content.strip()
    stack: list[Any] = [data]
    while stack:
        value = stack.pop()
        if isinstance(value, dict):
            stack.extend(value.values())
        elif isinstance(value, list):
            stack.extend(value)
        elif isinstance(value, str) and value.startswith("http") and ".mp4" in value.lower():
            return value
    return None


def _image_part_url(part: Any) -> str | None:
    """The URL of an OpenAI ``image_url`` (or Responses ``input_image``) content part."""
    if not isinstance(part, dict) or part.get("type") not in ("image_url", "input_image"):
        return None
    value = part.get("image_url")
    if isinstance(value, dict):
        value = value.get("url")
    return value.strip() if isinstance(value, str) and value.strip() else None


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
