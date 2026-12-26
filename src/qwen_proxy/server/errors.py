"""Exception handlers and SSE error frames on errors.classify (spec §3.4).

Public API: install_handlers, error_response, sse_error_frame.

Every error leaves the server as ``{"error": {"message", "type", "code"}}``,
either as a JSON response (before a stream commits) or as one SSE ``data:``
frame (after it has).
"""

from __future__ import annotations

import json
import logging
import math
import time

import aiohttp
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..errors import (ErrorInfo, ModelQuotaExhausted, QuotaExhausted, QwenBlocked, QwenError, UploadQuotaExhausted,
                      classify)

__all__ = ["install_handlers", "error_response", "sse_error_frame", "retry_after"]

log = logging.getLogger("qwen_proxy.server")

# When Qwen does not say when its chat limit is back.
UNKNOWN_RECOVERY_SECONDS = 3600


def _report(exc: BaseException) -> ErrorInfo:
    from .eventlog import note_error

    note_error(exc)
    info = classify(exc)
    if info.is_bug:
        log.error("internal error: %s: %s", type(exc).__name__, exc)
        log.debug("traceback", exc_info=exc)
    else:
        log.info("request failed: %s %s: %s", info.http_status, info.code, getattr(exc, "logged", info.message))
    return info


def error_response(exc: BaseException) -> JSONResponse:
    """The OpenAI-style JSON error response for ``exc`` (status from :func:`classify`)."""
    info = _report(exc)
    # Use the same clock sample for the body and header even at a second boundary.
    seconds = info.extra["retry_after"] if isinstance(exc, QwenBlocked) and info.extra else retry_after(exc)
    headers = {"Retry-After": str(seconds)} if seconds is not None else None
    return JSONResponse(info.body(), status_code=info.http_status, headers=headers)


def retry_after(exc: BaseException) -> int | None:
    """Seconds for ``Retry-After``: until Qwen's chat limit, a model's limit or the upload limit is back
    (:class:`QuotaExhausted`, :class:`ModelQuotaExhausted`, :class:`UploadQuotaExhausted`) or the local verification cooldown ends (:class:`QwenBlocked`), else None."""
    if isinstance(exc, QwenBlocked):
        return exc.retry_seconds()
    if isinstance(exc, ModelQuotaExhausted):
        from ..usage import MODEL_PROBE_SECONDS

        # The proxy sends that model a turn again (a probe) at least this often.
        back = exc.usable_at or exc.recovers_at
        if back is None:
            return math.ceil(MODEL_PROBE_SECONDS)
        return max(1, math.ceil(min(back - time.time(), MODEL_PROBE_SECONDS)))
    if not isinstance(exc, (QuotaExhausted, UploadQuotaExhausted)):
        back = getattr(exc, "usable_at", None)
        return None if back is None else max(1, math.ceil(back - time.time()))
    back = exc.usable_at or exc.recovers_at
    if back is None:
        if isinstance(exc, UploadQuotaExhausted):
            from ..usage import MODEL_PROBE_SECONDS

            return math.ceil(MODEL_PROBE_SECONDS)  # the next upload the proxy tries
        return UNKNOWN_RECOVERY_SECONDS
    return max(1, math.ceil(back - time.time()))


def sse_error_frame(exc: BaseException) -> str:
    """One SSE frame carrying the error body; the caller sends ``data: [DONE]`` after it."""
    info = _report(exc)
    return f"data: {json.dumps(info.body(), ensure_ascii=False)}\n\n"


def _http_error(status: int, message: str, code: str) -> JSONResponse:
    error_type = "invalid_request_error" if status < 500 else "server_error"
    return JSONResponse({"error": {"message": message, "type": error_type, "code": code}}, status_code=status)


def install_handlers(app: FastAPI) -> None:
    """Route every exception through :func:`error_response`, so no error has a non-OpenAI body."""

    from ..chat_log import HistoryError

    async def on_history(_request: Request, _exc: Exception) -> JSONResponse:
        return _http_error(503, "The chat list is unavailable. Check it again before retrying.", "chats_unavailable")

    async def on_exception(_request: Request, exc: Exception) -> JSONResponse:
        return error_response(exc)

    async def on_validation(_request: Request, exc: RequestValidationError) -> JSONResponse:
        first = exc.errors()[0] if exc.errors() else {}
        where = ".".join(str(p) for p in first.get("loc", ()))
        return _http_error(400, f"{where}: {first.get('msg', 'invalid request')}".strip(": "), "invalid_request")

    async def on_http(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = "not_found" if exc.status_code == 404 else "http_error"
        response = _http_error(exc.status_code, str(exc.detail), code)
        if exc.headers:
            response.headers.update(exc.headers)
        return response

    # Expected errors are listed by class so Starlette answers them without the
    # 500 path, which re-raises and logs a traceback even after responding.
    for expected in (QwenError, TimeoutError, ConnectionError, aiohttp.ClientError):
        app.add_exception_handler(expected, on_exception)
    app.add_exception_handler(HistoryError, on_history)
    app.add_exception_handler(Exception, on_exception)
    app.add_exception_handler(RequestValidationError, on_validation)  # type: ignore[arg-type]
    app.add_exception_handler(StarletteHTTPException, on_http)  # type: ignore[arg-type]
