"""Where one chat request's time goes: queue, failed attempts, first byte, thinking, answer, captcha.

Public API: Timing, clock, CURRENT, current, note_captcha.

``server.eventlog.RequestRecorder`` gives every ``/v1/*`` request a :class:`Timing` (through :data:`CURRENT`, so
it reaches the tasks the request starts); ``client.QwenClient.create_chat`` fills it in at the decoder, where the
upstream timing is real (not after the server's holds), and ``captcha.wait_for_human`` adds its wait. Only times
and character counts are kept, never text.
"""

from __future__ import annotations

import contextvars
import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from .contracts import ContentEvent, MediaEvent, ReasoningEvent, StreamEvent, ToolCallsEvent

__all__ = ["Timing", "clock", "CURRENT", "current", "note_captcha"]

clock = time.monotonic  # tests replace it with a fake clock


@dataclass
class Timing:
    """Seconds on :data:`clock`. ``queued``, ``retry`` and ``captcha`` add up over the request; the stamps are those
    of the latest attempt (the one that answered, when one did)."""

    queued: float = 0.0           # waiting for a concurrency slot and send pacing, every attempt
    retry: float = 0.0            # attempts that did not answer, and the waits between them
    captcha: float = 0.0          # waiting for a person to solve a captcha (inside the phase it interrupted)
    rollover: float = 0.0         # asking the old chat for a summary before a new chat (chat_cache, QWEN_PROXY_ROLLOVER)
    attempts: int = 0
    began: float | None = None    # the open attempt, after its pacing
    sent: float | None = None     # its completion request
    first_byte: float | None = None
    thought: float | None = None  # first reasoning
    answered: float | None = None  # first content, tool call or media (generation for image/video)
    ended: float | None = None
    reasoning_chars: int = 0
    answer_chars: int = 0
    tool_calls: int = 0
    finish_reason: str | None = None  # the upstream's own, where it gives one (the Qwen Code route)
    thinking: str | None = None   # the thinking mode sent: Auto, Thinking, Fast or off (payload.thinking_mode_of)

    def failed(self) -> None:
        """The open attempt, if any, did not answer: its time so far is retry time."""
        if self.began is not None:
            self.retry += clock() - self.began
            self.began = None

    def attempt(self) -> None:
        self.attempts += 1
        self.began = clock()
        self.sent = self.first_byte = self.thought = self.answered = self.ended = self.thinking = None
        self.reasoning_chars = self.answer_chars = self.tool_calls = 0
        self.finish_reason = None

    def send(self, thinking: str | None = None) -> None:
        self.sent = clock()
        self.thinking = thinking

    def chunk(self, events: Iterable[StreamEvent], answering: Any = False) -> None:
        """One upstream SSE chunk and the events decoded from it; ``answering``: the chunk is part of the answer
        even without an event (a native tool call, image or video generation)."""
        now = clock()
        if self.first_byte is None:
            self.first_byte = now
        for event in events:
            if isinstance(event, ReasoningEvent):
                self.reasoning_chars += len(event.text)
                if self.thought is None:
                    self.thought = now
            elif isinstance(event, (ContentEvent, MediaEvent, ToolCallsEvent)):
                answering = True
                if isinstance(event, ContentEvent):
                    self.answer_chars += len(event.text)
        if answering and self.answered is None:
            self.answered = now

    def end(self) -> None:
        self.ended = clock()

    def as_dict(self, total_ms: int) -> dict[str, Any]:
        end = self.ended
        return {
            "total_ms": total_ms,
            "queued_ms": _ms(self.queued),
            "retry_ms": _ms(self.retry),
            "first_byte_ms": _span(self.sent, self.first_byte if self.first_byte is not None else end),
            "thinking_ms": _span(self.thought, self.answered if self.answered is not None else end),
            "answer_ms": _span(self.answered, end),
            "captcha_ms": _ms(self.captcha),
            "rollover_ms": _ms(self.rollover),
            "attempts": self.attempts,
            "reasoning_chars": self.reasoning_chars,
            "answer_chars": self.answer_chars,
            "tool_calls": self.tool_calls,
            "finish_reason": self.finish_reason,
            "thinking_mode": self.thinking,
        }


def _ms(seconds: float) -> int:
    return max(0, round(seconds * 1000))


def _span(start: float | None, stop: float | None) -> int:
    return _ms(stop - start) if start is not None and stop is not None else 0


CURRENT: contextvars.ContextVar[Timing | None] = contextvars.ContextVar("qwen_proxy_timing", default=None)


def current() -> Timing:
    """The timing of the request being served; outside one (the CLI, a test), a new one nobody reads."""
    return CURRENT.get() or Timing()


def note_captcha(started: float) -> None:
    """Add the captcha wait since ``started`` (on :data:`clock`) to the request being served, if any."""
    found = CURRENT.get()
    if found is not None:
        found.captcha += clock() - started
