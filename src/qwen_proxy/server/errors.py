"""Exception handlers and SSE error frames on errors.classify (spec §3.4).

Public API: install_handlers, error_response, sse_error_frame.

Every error leaves the server as ``{"error": {"message", "type", "code"}}``,
either as a JSON response (before a stream commits) or as one SSE ``data:``
frame (after it has).
"""

from __future__ import annotations

import json
import logging

import aiohttp
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..errors import ErrorInfo, QwenError, classify

__all__ = ["install_handlers", "error_response", "sse_error_frame"]

log = logging.getLogger("qwen_proxy.server")


def _report(exc: BaseException) -> ErrorInfo:
    from .eventlog import note_error

    note_error(exc)
    info = classify(exc)
    if info.is_bug:
        log.error("internal error: %s: %s", type(exc).__name__, exc)
        log.debug("traceback", exc_info=exc)
    else:
        log.info("request failed: %s %s: %s", info.http_status, info.code, info.message)
    return info


def error_response(exc: BaseException) -> JSONResponse:
    """The OpenAI-style JSON error response for ``exc`` (status from :func:`classify`)."""
    info = _report(exc)
    return JSONResponse(info.body(), status_code=info.http_status)


def sse_error_frame(exc: BaseException) -> str:
    """One SSE frame carrying the error body; the caller sends ``data: [DONE]`` after it."""
    info = _report(exc)
    return f"data: {json.dumps(info.body(), ensure_ascii=False)}\n\n"


def _http_error(status: int, message: str, code: str) -> JSONResponse:
    error_type = "invalid_request_error" if status < 500 else "server_error"
    return JSONResponse({"error": {"message": message, "type": error_type, "code": code}}, status_code=status)


def install_handlers(app: FastAPI) -> None:
    """Route every exception through :func:`error_response`, so no error has a non-OpenAI body."""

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
    app.add_exception_handler(Exception, on_exception)
    app.add_exception_handler(RequestValidationError, on_validation)  # type: ignore[arg-type]
    app.add_exception_handler(StarletteHTTPException, on_http)  # type: ignore[arg-type]
