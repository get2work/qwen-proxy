"""How much of a web chat model's limit is used: an estimate from the send log, as Qwen has no meter for it. Pure.

Public API: MIN_PERIODS, MAX_SPREAD, LONGEST, KEPT, QUIET, Sent, Limit, Hole, estimate.

Between two limits lies a period, and what was sent in it is what the limit allowed. That holds only under conditions, so most
of this module decides which periods say something:

* **Nobody knows how long Qwen counts.** The longest wait Qwen ever announced is the least it can be, a day (or that wait, if
  longer) is taken as the most. A period that fits into the least was counted as a whole; of a longer one only a range is known,
  as the count may have started again in it without anybody seeing that.
* **Qwen is also used outside the proxy.** A limit met without a send in the hour before it was reached by something else, or
  began before it was met: left out, as is one met after fewer than :data:`FEWEST` sends. Use elsewhere at the same time only
  makes the periods differ.
* **What counts is a guess.** A text turn Qwen answered surely does, a refused one surely does not. A send whose fate is unknown,
  and images, videos and research, which may have limits of their own, widen the range.
* **The record can have holes.** That it was off, or that qwen-proxy did not run, is written nowhere: all that shows is that
  nothing at all was recorded for :data:`QUIET` or longer; a night looks the same. Until the shortest time
  Qwen can count has passed since the last limit, no count can have begun and ended unseen: what is recorded since then counts,
  and only more can (``at_least``). Later a message on the web page can have begun a count in the hole, and nobody knows when it
  ends: no share. A shorter hole is not seen. When the clock was set back, nobody knows which side of a limit a send was on: no
  share.
* **Qwen can change the limit**, and somebody who took a part of it can stop. That shows only once more was sent than the limit
  learned before without a refusal: from then on the earlier periods say nothing (:func:`_outdated`). Until then the share is too
  high by as much as the limit grew.
* **Tokens can be missing.** Each missing one counts as nothing at the least and as the largest known one at the most; with more
  than a fifth missing the tokens say nothing.

A percentage needs :data:`MIN_PERIODS` periods whose limits are within a factor of :data:`MAX_SPREAD` of each other: beyond
that "half used" could as well be a quarter or all of it, which helps nobody to decide. Three that agree can still be chance
(about 1 in 5 for counts anywhere within a factor of ten), and more that agree closely do not make it surer: steady use on the
web page itself, or a count that starts at fixed hours, looks exactly like that. So the confidence is never above ``low``.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

__all__ = ["MIN_PERIODS", "MAX_SPREAD", "LONGEST", "KEPT", "QUIET", "Sent", "Limit", "Hole", "estimate"]

MIN_PERIODS = 3
MAX_SPREAD = 2.0
KEPT = 6  # the latest usable periods: limits change
SHORTEST, LONGEST = 3600.0, 86400.0  # how long Qwen counts, at the least and at the most, before a limit said more
LATE = 3600.0  # a limit met this long after the last send
QUIET = 3600.0  # without a send of any account: Qwen's limit can be used up in it
FEWEST = 10  # known limits are above 100 turns; two or three sends agree by chance
_DAY = 86400.0
_TEXT = (None, "t2t", "search")
_MEASURES = ("sends", "prompt_tokens")

Range = tuple[float, float]


@dataclass(frozen=True)
class Sent:
    """One send of the model. ``accepted`` None: nobody knows whether Qwen took it. ``prompt``: its tokens, if reported."""

    t: float
    accepted: bool | None = True
    prompt: int | None = None
    chat_type: str | None = "t2t"

    @property
    def sure(self) -> bool:
        return self.accepted is True and self.chat_type in _TEXT


@dataclass(frozen=True)
class Limit:
    """One limit (``send_log``'s row): met at ``t``, last at ``seen``, ``ended`` by the first answer after it."""

    t: float
    seen: float
    recovers_at: float | None = None
    ended: float | None = None

    @property
    def over(self) -> float:
        return self.ended or self.recovers_at or self.seen + _DAY

    @property
    def free(self) -> float:
        """The earliest a new count can have begun, whoever sent the first message."""
        return min(self.recovers_at or self.seen, self.ended or math.inf)


@dataclass(frozen=True)
class Hole:
    """A time of which the record says nothing sure: no send of any account is in it, or the ``clock`` was set back over it."""

    start: float
    end: float
    clock: bool = False


def estimate(sends: Iterable[Sent], limits: Sequence[Limit], now: float, others: Sequence[Limit] = (),
             holes: Sequence[Hole] = (), recording: bool = True) -> dict[str, Any]:
    """``sends`` and ``limits`` of one model on one account, ``others``: the account's own chat limits, after which nobody
    knows what the model's count is. ``recording``: whether sends are recorded now. ``limit`` and ``used_pct`` are ranges, or
    None with the ``reason``. ``at_least``: only the low end of ``used_pct`` says something, the high one is 100."""
    taken = sorted((s for s in sends if s.accepted is not False), key=lambda s: s.t)
    waits = [limit.recovers_at - limit.t for limit in limits if limit.recovers_at is not None]
    shortest = max([SHORTEST, *waits])
    longest = max(LONGEST, shortest)
    usable, skipped, stale = [], 0, False
    for before, limit in zip(limits, limits[1:]):
        found = _period(taken, before, limit, others, holes, shortest, longest)
        if not _unclear(before, limit.t, others, holes):
            together = _first(taken, before, shortest, limit.t)
            if found is not None:
                together = {name: max(amount, (found[name] or (0.0,))[0]) for name, amount in together.items()}
            if _outdated(usable, together):
                usable, skipped, stale = [], 0, True
        if found is None:
            skipped += 1
        else:
            usable = [*usable, found][-KEPT:]

    last = limits[-1] if limits else None
    holds = last is not None and last.ended is None and last.over > now
    began = now if holds else max(now - longest, last.over if last is not None else 0.0)
    began = min(began, now)  # a limit that ended before the clock was set back ended in the future
    # What was sent right after the refusal belongs to the new period, though its first answer ended the limit later.
    current = [] if holds else [s for s in taken if s.t >= (began if last is None or began > last.over else last.seen)]
    row: dict[str, Any] = {
        "period_start": None if holds else began, "sends": len(current), "prompt_tokens": _known(current),
        "tokens_complete": all(s.prompt is not None for s in current), "periods": len(usable),
        "limit": None, "used_pct": None, "at_least": False, "confidence": "none",
    }
    if len(usable) < MIN_PERIODS:
        row["reason"] = _too_few(len(usable), skipped, stale) if limits else (
            "qwen-proxy has no record of this limit being reached, so the share is not known.")
        return row
    ranges = _agreeing(usable)
    if not ranges:
        row["reason"] = "Very different amounts were sent before this limit was reached each time, so the share is not known."
        return row
    assert last is not None
    if not holds and not _unclear(last, now, others, holes):
        together = _first(taken, last, shortest, now)
        if _outdated(usable, together):
            row["reason"] = (f"More went through qwen-proxy since {_clock(last.over, now)} than Qwen allowed before, so what it learned "
                             "about this limit is out of date. It can show a share again after the limit was reached a few more times.")
            return row
        ranges = {name: bounds for name, bounds in ranges.items() if together[name] <= bounds[1]}
    row["limit"] = {name: [math.floor(ranges[name][0]), math.ceil(ranges[name][1])] if name in ranges else None
                    for name in _MEASURES}
    if holds:
        row["confidence"], row["reason"] = "low", "The limit is reached now."
        return row

    between = any(last.over < o.t for o in others)
    pauses = _pauses(holes, max(last.free, now - shortest), now)
    missing = ("Messages are not recorded now (QWEN_PROXY_SEND_LOG=0)" if not recording
               else f"qwen-proxy recorded nothing {' and '.join(_span(hole, now) for hole in pauses)}")
    used, note = None, "For too many messages Qwen did not report the size, so the share is not known."
    if _set_back(holes, last.seen, now):
        note = "The computer's clock was set back, so nobody can tell which messages belong to this period: the share is not known."
    elif recording and not pauses:
        reset = now - last.free > shortest or between
        used = _used(current, ranges, reset)
        if used:
            note = "A new period can have begun since then, so the real share can be lower." if reset else ""
    elif between:
        note = f"{missing}, and the chat limit of the whole account was reached in this period: the share is not known."
    elif now - last.free > shortest:
        note = f"{missing}. A new period can have begun unseen since the last limit, so the share is not known."
    else:
        least = _at_least([s for s in current if s.sure], ranges)
        if least:
            used, row["at_least"], note = [least, 100], True, f"{missing}, so more can be used."
        elif least == 0:
            note = f"{missing}, and what it did record is less than 1 % of the limit, so the share is not known."
    row["used_pct"] = used
    if used is None:
        row["reason"] = note
        return row
    row["confidence"] = "low"
    row["reason"] = (f"Counted from what went through qwen-proxy since {_clock(began, now)}, compared with {len(usable)} earlier times "
                     "this limit was reached. Use on Qwen's website is not included, and the figure assumes that Qwen has not changed "
                     f"the limit. {note}").rstrip()
    return row


def _set_back(holes: Sequence[Hole], since: float, end: float) -> bool:
    return any(hole.clock and hole.end > since and hole.start <= end for hole in holes)


def _pauses(holes: Sequence[Hole], start: float, end: float) -> list[Hole]:
    """The times without any record that take :data:`QUIET` or more of the time from ``start`` to ``end``, whole."""
    return [hole for hole in holes if not hole.clock and min(hole.end, end) - max(hole.start, start) >= QUIET]


def _unclear(before: Limit, end: float, others: Sequence[Limit], holes: Sequence[Hole]) -> bool:
    """Whether nobody can tell which sends between a limit and ``end`` were counted together."""
    return _set_back(holes, before.seen, end) or any(before.over < o.t < end for o in others)


def _outdated(usable: list[dict[str, Range | None]], together: dict[str, float]) -> bool:
    """Whether more was sent ``together`` without a refusal than the limit these periods teach, by every measure they agree in:
    one that is passed alone is not what Qwen counts."""
    learned = _agreeing(usable) if len(usable) >= MIN_PERIODS else {}
    return bool(learned) and all(together[name] > high for name, (_, high) in learned.items())


def _at_least(sure: list[Sent], ranges: dict[str, Range]) -> int | None:
    """The least part of the limit that ``sure`` is, by whichever measure says less."""
    amounts = {"sends": (len(sure), len(sure)), "prompt_tokens": _tokens(sure, sure)}
    shares = [amount[0] / ranges[name][1] for name in ranges if (amount := amounts[name]) is not None]
    return min(99, math.floor(100 * min(shares))) if shares else None


def _period(taken: list[Sent], before: Limit, limit: Limit, others: Sequence[Limit], holes: Sequence[Hole],
            shortest: float, longest: float) -> dict[str, Range | None] | None:
    """Between which bounds the limit was, by each measure; None when the period says nothing."""
    start, end = before.over, limit.t
    inside = [s for s in taken if before.seen <= s.t <= end]
    if end <= start or not inside or end - inside[-1].t > LATE or any(start < o.t < end for o in others):
        return None
    # The count that was reached began when Qwen's word for its end says, or with the period.
    counted = max(before.free, (limit.recovers_at or -math.inf) - shortest)
    if _set_back(holes, before.seen, end) or _pauses(holes, counted, end):
        return None
    if end - start <= shortest:
        least = inside
    else:
        # At the least what was sent since the count began that ends when Qwen said.
        least = [s for s in inside if limit.recovers_at is not None and s.t >= limit.recovers_at - shortest]
    most = [s for s in inside if s.t >= end - longest]
    least = [s for s in least if s.sure]
    if len(least) < FEWEST:
        return None
    first = _first(taken, before, shortest, end)
    count: Range = len(least), max(len(most), first["sends"]) + 1  # the refused one would have been one too many
    if count[1] > count[0] * MAX_SPREAD:
        return None
    tokens = _tokens(least, most)
    if tokens is not None:
        largest = max(s.prompt or 0 for s in most)
        # The last one taken may have gone over, and the refused one may have been the largest.
        low = tokens[0] - (least[-1].prompt or 0)
        tokens = (low, max(tokens[1], first["prompt_tokens"]) + largest) if low > 0 else None
    return {"sends": count, "prompt_tokens": tokens}


def _first(taken: list[Sent], before: Limit, shortest: float, end: float) -> dict[str, float]:
    """What surely was counted together right after a limit without meeting the next: the limit is not below that."""
    began = [s for s in taken if before.seen <= s.t <= min(end, before.free + shortest) and s.sure]
    return {"sends": len(began), "prompt_tokens": sum(s.prompt or 0 for s in began)}


def _agreeing(usable: list[dict[str, Range | None]]) -> dict[str, Range]:
    """The measures by which the periods agree, with the limit's range by each."""
    found = {}
    for name in _MEASURES:
        bounds = [period[name] for period in usable]
        if None in bounds:
            continue
        low, high = min(b[0] for b in bounds if b is not None), max(b[1] for b in bounds if b is not None)
        if high / low <= MAX_SPREAD:
            found[name] = low, high
    return found


def _known(sends: list[Sent]) -> int | None:
    known = [s.prompt for s in sends if s.prompt is not None]
    return sum(known) if known or not sends else None


def _tokens(least: list[Sent], most: list[Sent]) -> Range | None:
    known = [s.prompt for s in most if s.prompt is not None]
    missing = len(most) - len(known)
    if missing > len(most) / 5:
        return None
    return sum(s.prompt or 0 for s in least), sum(known) + missing * max(known, default=0)


def _used(current: list[Sent], ranges: dict[str, Range], reset: bool) -> list[int] | None:
    """The part of the limit that is used, over every measure that says something. ``reset``: the count may have started again
    at any time, so nothing is sure to count."""
    sure = [] if reset else [s for s in current if s.sure]
    bounds = []
    for name, (low, high) in ranges.items():
        amount: Range | None = (len(sure), len(current)) if name == "sends" else _tokens(sure, current)
        if amount is not None:
            bounds.append((amount[0] / high, amount[1] / low))
    if not bounds:
        return None
    low, high = min(100, math.floor(100 * min(b[0] for b in bounds))), min(100, math.ceil(100 * max(b[1] for b in bounds)))
    return [low, high] if low < high else [max(0, high - 1), max(1, high)]  # never one number


def _clock(t: float, now: float) -> str:
    """A time for a person at this computer; with the day when it is not today."""
    moment = datetime.fromtimestamp(t)
    return moment.strftime("%H:%M" if moment.date() == datetime.fromtimestamp(now).date() else "%d %b %H:%M")


def _span(hole: Hole, now: float) -> str:
    return f"since {_clock(hole.start, now)}" if hole.end >= now else f"from {_clock(hole.start, now)} to {_clock(hole.end, now)}"


def _too_few(usable: int, skipped: int, stale: bool) -> str:
    text = ("qwen-proxy learns this limit from how much was sent from one time it was reached to the next. It could count that "
            f"{usable} time{'' if usable == 1 else 's'} so far and needs {MIN_PERIODS}.")
    if skipped:
        text += f" {skipped} more {'was' if skipped == 1 else 'were'} left out, as it is not sure what counted."
    if stale:
        text += " Older ones no longer fit: more was sent later than they allowed."
    return text
