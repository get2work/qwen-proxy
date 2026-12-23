"""The stall guard of a web completion stream (QWEN_PROXY_STALL_TIMEOUT).

Public API: TICK, WARN_AFTER, StallWatch, guarded.

From Qwen's first byte, :class:`StallWatch` measures how long the reply in use has sent nothing usable: no decoded
reasoning, answer or tool-call delta and no media generation (before the first of them, since the first byte). Bytes
that decode to nothing and the chunks of an A/B alternative response do not count. It measures in seconds on
``timing.clock``; :data:`TICK` is only how often a silent stream is looked at. Nothing is watched before the first
byte, so queueing, pacing, uploads, chat creation and a captcha before the send never count, and a captcha wait during
the stream restarts the count. One WARNING after :data:`WARN_AFTER` s (only with a limit past it); past the limit :func:`guarded` raises
:class:`errors.UpstreamStalled`, and the transport's stream is closed (the browser aborts its in-page fetch). The
client decides what follows (``client.QwenClient.create_chat``).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator

from . import timing as timings
from .account_runtime import DEFAULT_WEB, DefaultWeb, WebAccount
from .errors import UpstreamStalled, UpstreamTimeout
from .sse import ChunkDecoder

__all__ = ["TICK", "WARN_AFTER", "StallWatch", "guarded"]

log = logging.getLogger(__name__)

TICK = 1.0         # read at use, so tests can shorten it
WARN_AFTER = 30.0


class StallWatch:
    """One web attempt's silence. ``limit`` 0 (the setting at 0, or a chat type not watched) never ends the stream
    and logs nothing; only the counts stay. ``account``: whose tab may show a captcha."""

    def __init__(self, limit: float, decoder: ChunkDecoder, timing: timings.Timing, chat_id: str,
                 account: DefaultWeb | WebAccount = DEFAULT_WEB) -> None:
        self.account = account
        self.limit = limit
        self.decoder = decoder
        self.timing = timing
        self.chat_id = chat_id
        self.bytes = 0
        self.last: float | None = None  # Qwen's first byte, then each usable chunk
        self.warned = False

    def received(self, chunk: str) -> None:
        self.bytes += len(chunk.encode("utf-8"))
        if self.last is None:
            self.last = timings.clock()

    def fed(self) -> None:
        """After the decoder took a chunk."""
        if self.decoder.useful:
            self.last = timings.clock()

    def counts(self) -> str:
        return (f"{self.bytes} bytes, {self.decoder.empty_chunks} empty chunks, "
                f"{self.decoder.alternative_chunks} alternative-response chunks")

    def check(self) -> None:
        if self.last is None:
            return
        now = timings.clock()
        captcha = self.account.captcha
        if captcha.pending or captcha.solving:
            self.last = now
            return
        quiet = now - self.last
        if not self.warned and quiet >= WARN_AFTER and self.limit > WARN_AFTER:
            self.warned = True
            log.warning("Qwen has sent nothing usable for %g s: %s (chat %s)", WARN_AFTER, self.counts(), self.chat_id)
        if self.limit and quiet >= self.limit:
            raise self.stalled(quiet)

    def stalled(self, seconds: float, why: str = "") -> UpstreamStalled:
        self.timing.stalls += 1
        return UpstreamStalled(f"Qwen stalled: nothing usable for {seconds:.0f} s after its first byte{why} "
                               f"({self.counts()})", seconds=seconds, response_id=self.decoder.response_id)

    def close(self) -> None:
        """The attempt is over: its counts go to the request's timing."""
        self.timing.bytes += self.bytes
        self.timing.empty_chunks += self.decoder.empty_chunks
        self.timing.alternative_chunks += self.decoder.alternative_chunks


async def guarded(chunks: AsyncIterator[str], watch: StallWatch) -> AsyncIterator[str]:
    """``chunks`` as they come, until ``watch`` says the reply stalled. The transport's own idle limit (no bytes at
    all) after the first byte counts as a stall too, when the guard is on."""
    source = aiter(chunks)
    pending: asyncio.Future[str] | None = None
    try:
        while True:
            watch.check()
            if pending is None:
                pending = asyncio.ensure_future(_next(source))
            done, _ = await asyncio.wait({pending}, timeout=TICK)
            if not done:
                continue
            finished, pending = pending, None
            try:
                chunk = finished.result()
            except StopAsyncIteration:
                return
            except UpstreamTimeout as exc:
                if watch.limit and watch.last is not None and not isinstance(exc, UpstreamStalled):
                    raise watch.stalled(timings.clock() - watch.last, f", {exc.message}") from exc
                raise
            watch.received(chunk)
            yield chunk
    finally:
        if pending is not None:
            # Cancelling the read closes the transport's stream: the browser aborts its in-page fetch.
            pending.cancel()
            await asyncio.wait({pending})
            if not pending.cancelled():
                pending.exception()  # retrieved: it ended on its own as it was cancelled


async def _next(source: AsyncIterator[str]) -> str:
    return await anext(source)
