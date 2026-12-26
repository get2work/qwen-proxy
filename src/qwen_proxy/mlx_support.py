"""Optional local second opinion. Public API: MLX.

The parser supplies a placeholder-only prompt, validates the answer and calls
record(). Only the separately opted-in reviewer may send bounded assistant text.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import logging
import re
from time import monotonic
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from .mlx_managed import ManagedMLX
    from .settings import Settings

__all__ = ["MLX", "MLX_HEADER"]

logger = logging.getLogger("qwen_proxy.mlx")

MLX_HEADER = "X-Qwen-Proxy-MLX"  # a second guard if ASGI is actually served on a different port
_SMALL = "mlx-community/Qwen3.5-4B-4bit"
_LARGE = "mlx-community/Qwen3.5-9B-4bit"
_COOLDOWN = 30.0
_START_TIMEOUT = 30 * 60
_MAX_PROMPT = 4096
_QUESTION = 'Reply with just the JSON object {"ok": true}.'
_VERDICTS = ("clean", "tool_leak", "simulated_result", "incomplete")
_MAX_TEXT = 4096
_MAX_BODY = 32 * 1024


async def _external(url: str, model: str, prompt: str, *, standard: bool) -> str:
    import aiohttp

    body = {
        "model": model, "messages": [{"role": "user", "content": prompt}],
        "stream": False, "temperature": 0, "max_tokens": 256,
    }
    if not standard:
        body["enable_thinking"] = False
    headers = {MLX_HEADER: "1", "Accept-Encoding": "identity"}
    endpoint = urlsplit(url)
    if endpoint.hostname == "localhost":
        # Preserve Host and TLS verification, but never resolve a name outside loopback.
        headers["Host"] = endpoint.netloc
        url = url.replace("localhost", "127.0.0.1", 1)
    async with aiohttp.ClientSession(trust_env=False, auto_decompress=False, cookie_jar=aiohttp.DummyCookieJar()) as http:
        async with http.post(url, json=body, headers=headers, allow_redirects=False,
                             server_hostname=endpoint.hostname) as response:
            if response.status != 200 or response.content_type != "application/json":
                raise ValueError
            data = bytearray()
            async for chunk in response.content.iter_chunked(8192):
                data.extend(chunk)
                if len(data) > _MAX_BODY:
                    raise ValueError
    reply = json.loads(data)
    choices = reply["choices"]
    if reply.get("error") or not isinstance(choices, list) or len(choices) != 1:
        raise ValueError
    choice = choices[0]
    message = choice["message"]
    if (choice.get("finish_reason", "stop") != "stop" or message.get("role", "assistant") != "assistant"
            or message.get("tool_calls") or message.get("function_call")):
        raise ValueError
    return message["content"]


def weights(preset: str) -> str:
    """The model a value of QWEN_PROXY_MLX_MODEL stands for."""
    return _LARGE if preset == "9b" else _SMALL


class _Runtime:
    def __init__(self) -> None:
        self._serving: asyncio.Lock | None = None  # held by who changes the settings of a running server
        self._reset()

    def _reset(self) -> None:
        self._mode = self._state = self._review = "off"
        self._model = _SMALL
        self._url = ""
        self._standard = False
        self._auto_update = False
        self._version: str | None = None
        self._error: str | None = None
        self._attempts = self._repaired = self._rejected = 0
        self._reviews = self._flagged = 0
        self._last_verdict: str | None = None
        self._last_ms: int | None = None
        self._retry_at = 0.0
        self._worker: ManagedMLX | None = None
        self._starting: asyncio.Task[None] | None = None
        self._pending: asyncio.Task[str] | None = None

    def snapshot(self) -> dict[str, Any]:
        return {
            "mode": self._mode, "state": self._state, "model": self._model, "version": self._version,
            "attempts": self._attempts, "repaired": self._repaired, "rejected": self._rejected,
            "last_ms": self._last_ms, "error": self._error, "auto_update": self._auto_update,
            "review": self._review, "reviews": self._reviews, "flagged": self._flagged,
            "last_verdict": self._last_verdict,
        }

    @property
    def step(self) -> tuple[str, float] | None:
        """What the managed setup does, or failed at, and since when (epoch)."""
        return self._worker.step if self._worker is not None else None

    async def follow(self, settings: Settings, *, start_managed: bool = False, timeout_only: bool = False) -> None:
        """Apply live changes without treating a settings edit as consent to install or retry."""
        lock = self._serving
        if lock is None:
            return
        async with lock:
            if timeout_only:
                self._timeout = settings.mlx_timeout
                return
            if settings.mlx_mode == "managed" and not start_managed:
                self._review, self._timeout = settings.mlx_review, settings.mlx_timeout
                self._auto_update = settings.mlx_auto_update
                if self._worker is not None:
                    self._worker.auto_update = self._auto_update
                return
            await self._end()
            if self._serving is lock and (settings.mlx_mode != "managed" or start_managed):
                self.start(settings)

    def start(self, settings: Settings) -> None:
        """Called once per lifespan; neither a probe nor a model load delays serving."""
        if self._serving is None:
            self._serving = asyncio.Lock()
        if self._mode != "off":
            return
        self._review = settings.mlx_review if settings.mlx_review in ("suspicious", "all") else "off"
        if settings.mlx_mode not in ("external", "managed"):
            return
        self._mode = settings.mlx_mode
        self._model = weights(settings.mlx_model)
        self._timeout = settings.mlx_timeout
        self._state = "unavailable"
        if not 0 < self._timeout <= 30:
            self._error = "Invalid MLX timeout"
        elif self._mode == "managed":
            self._auto_update = settings.mlx_auto_update
            self._warm_up()
        else:
            self._configure_external(settings)
        if self._error:
            logger.error("Local assistant unavailable: %s", self._error)

    def _configure_external(self, settings: Settings) -> None:
        port = settings.mlx_port
        if settings.mlx_url:
            from .mlx_endpoint import completion_url

            try:
                self._url = completion_url(settings.mlx_url)
                endpoint = urlsplit(self._url)
                port = endpoint.port or (443 if endpoint.scheme == "https" else 80)
            except ValueError:
                self._error = "Invalid local assistant URL"
                return
            self._standard = True
        elif type(port) is int and 0 < port <= 65535:
            self._url = f"http://127.0.0.1:{port}/v1/chat/completions"
        else:
            self._error = "Invalid MLX port"
            return
        if port == settings.port:
            self._error = "MLX cannot use the proxy port"
            return
        if settings.mlx_model_id:
            from .errors import ConfigError
            from .settings import SPECS_BY_KEY, check_value

            try:
                check_value(SPECS_BY_KEY["QWEN_PROXY_MLX_MODEL_ID"], settings.mlx_model_id)
            except ConfigError:
                self._error = "Invalid local assistant model ID"
                return
            self._model = settings.mlx_model_id
        self._state = "ready"

    def _warm_up(self) -> None:
        self._state, self._error, self._retry_at = "starting", None, 0.0
        self._starting = contextvars.Context().run(asyncio.create_task, self._prepare())

    async def _prepare(self) -> None:
        initial = self._worker is None
        try:
            if self._worker is None:
                from .mlx_managed import ManagedMLX

                self._worker = ManagedMLX(model=self._model, auto_update=self._auto_update)
            # Reserve the last quarter for reaping a stalled upgrade and warming the previous slot.
            upgrade_deadline = asyncio.get_running_loop().time() + _START_TIMEOUT * 0.75
            await asyncio.wait_for(self._worker.start(upgrade_deadline=upgrade_deadline), _START_TIMEOUT)
            version = self._worker.version
            if version and re.fullmatch(r"[0-9][0-9a-z.+-]{0,39}", version):
                self._version = version
            self._state = "ready"
        except Exception as exc:
            self._state = "unavailable"
            self._error = "MLX setup or model warmup failed"
            if exc.args == ("Managed MLX requires Apple Silicon macOS",):
                self._error = "Managed MLX requires Apple Silicon macOS"
            logger.warning("Local assistant unavailable: %s", self._error)
        else:
            if initial:
                logger.info("Local assistant ready: %s", self._model)

    async def close(self) -> None:
        self._serving = None
        await self._end()

    async def _end(self) -> None:
        was_busy = self._state == "busy"
        self._state = "off"
        for task in (self._starting, self._pending):
            if task is not None:
                if task is self._starting or was_busy:  # don't re-cancel a worker already reaping its child
                    task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
        if self._worker is not None:
            with contextlib.suppress(Exception):
                await self._worker.close()
        self._reset()

    def _drained(self, task: asyncio.Task[str]) -> None:
        if not task.cancelled():
            task.exception()  # a cancelled worker may raise instead, after the request has gone away
        if self._pending is task:
            self._pending = None

    async def answers(self) -> bool:
        """Whether the model answers one short question now, also in the pause after a failure. It counts as no repair."""
        return await self.suggest(_QUESTION, asked=True) is not None

    async def suggest(self, prompt: str, *, review: bool = False, asked: bool = False) -> str | None:
        if self._state not in ("ready", "unavailable") or (review and self._review == "off"):
            return None
        if not isinstance(prompt, str) or len(prompt) > _MAX_PROMPT or not prompt.strip():
            return None
        if self._state == "unavailable":
            if not self._retry_at or (monotonic() < self._retry_at and not asked):
                return None
            if self._pending is not None and not self._pending.done():
                return None
            if self._worker is not None:
                # A failed or cancelled generation can tear down the worker's pipe.
                self._warm_up()
                return None

        started = monotonic()
        self._state, self._error = "busy", None
        if review:
            self._reviews += 1
        elif not asked:
            self._attempts += 1
        work = (self._worker.complete(prompt) if self._worker is not None
                else _external(self._url, self._model, prompt, standard=self._standard))
        task = self._pending = contextvars.Context().run(asyncio.create_task, work)
        try:
            # wait_for can wait arbitrarily long for a worker to finish cancelling.
            done, _ = await asyncio.wait({task}, timeout=self._timeout)
            if self._pending is not task or self._state == "off":
                return None
            if not done:
                raise asyncio.TimeoutError
            if task.cancelled():
                raise ValueError
            text = task.result()
            if not isinstance(text, str) or len(text) > _MAX_TEXT or not text.strip():
                raise ValueError
            return text
        except asyncio.CancelledError:
            if self._pending is task and self._state != "off":
                self._error = "MLX request cancelled"
            raise
        except asyncio.TimeoutError:
            self._error = "MLX request timed out"
        except Exception:
            self._error = "MLX request failed or returned an invalid response"
        finally:
            if self._pending is task and self._state != "off":
                self._last_ms = round((monotonic() - started) * 1000)
                self._state = "unavailable" if self._error else "ready"
                self._retry_at = monotonic() + _COOLDOWN if self._error else 0.0
                if self._error and self._worker is not None:
                    self._version = None
                if task.done():
                    self._drained(task)
                else:
                    task.cancel()
                    task.add_done_callback(self._drained, context=contextvars.Context())
        return None

    def record(self, accepted: bool) -> None:
        if accepted:
            self._repaired += 1
        else:
            self._rejected += 1

    def reviewed(self, verdict: str) -> None:
        if self._review != "off" and type(verdict) is str and verdict in _VERDICTS:
            self._last_verdict = verdict
            if verdict != "clean":
                self._flagged += 1


MLX = _Runtime()
