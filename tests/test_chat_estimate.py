"""chat_estimate.py: which part of a web chat model's limit is used. Pure, over made-up histories; several are ones where
"sends between two limits, averaged" is badly wrong. The last test plays a meter like the one Qwen may have and checks that what
it really counted is always in the range. Not shown: what the live Qwen counts, and for how long."""

from __future__ import annotations

import random
from dataclasses import replace
from datetime import datetime

import pytest

from qwen_proxy.chat_estimate import FEWEST, MIN_PERIODS, Hole, Limit, Sent, estimate

HOUR = 3600.0
DAY = 24 * HOUR
LEARNS = ("qwen-proxy learns this limit from how much was sent from one time it was reached to the next. It could count that {} so "
          "far and needs 3.")


def at(t: float, now: float) -> str:
    """As the sentences say it (test_the_sentence_next_to_a_share has it in full): with the day when it is another one."""
    today = datetime.fromtimestamp(t).date() == datetime.fromtimestamp(now).date()
    return datetime.fromtimestamp(t).strftime("%H:%M" if today else "%d %b %H:%M")


class Past:
    """A history, made in order. Every limit is over when Qwen said, and the next answer ends it."""

    def __init__(self) -> None:
        self.now = 1_000_000.0
        self.sends: list[Sent] = []
        self.limits: list[Limit] = []
        self.chat_limits: list[Limit] = []
        self.holes: list[Hole] = []
        self.recording = True

    def limit(self, wait: float | None = 4.5, *, idle: float = 0.02) -> Past:
        self.now += idle * HOUR
        self.limits.append(Limit(self.now, self.now, None if wait is None else self.now + wait * HOUR))
        self.now += (wait or 0.0) * HOUR + 60
        return self

    def send(self, count: int, hours: float = 4.0, tokens: int | None = 200_000, accepted: bool | None = True,
             chat_type: str = "t2t") -> Past:
        if accepted and self.limits and self.limits[-1].ended is None:
            self.limits[-1] = replace(self.limits[-1], ended=self.now)
        for _ in range(count):
            self.now += hours * HOUR / count
            self.sends.append(Sent(self.now, accepted, tokens, chat_type))
        return self

    def periods(self, *counts: int, **how) -> Past:
        self.limit()
        for count in counts:
            self.send(count, **how).limit()
        return self

    @property
    def result(self) -> dict:
        return estimate(self.sends, self.limits, self.now, self.chat_limits, self.holes, self.recording)


def no_share(past: Past) -> str:
    """The limit met before is still told, and what was sent; the share is not."""
    row = past.result
    assert row["used_pct"] is None and row["confidence"] == "none" and row["limit"] and row["sends"] and row["at_least"] is False
    assert row["reason"].endswith("the share is not known.")
    return row["reason"]


def nothing(row: dict) -> str:
    assert (row["limit"], row["used_pct"], row["confidence"]) == (None, None, "none")
    return row["reason"]


def test_three_periods_that_agree_give_a_range():
    row = Past().periods(115, 150, 189).send(84).result
    assert row["limit"] == {"sends": [115, 190], "prompt_tokens": [114 * 200_000, 190 * 200_000]}
    assert row["at_least"] is False
    assert row["used_pct"] == [44, 74] and row["confidence"] == "low"                  # 84 of 190, 84 of 115
    assert (row["periods"], row["sends"], row["prompt_tokens"], row["tokens_complete"]) == (3, 84, 84 * 200_000, True)


def test_the_sentence_next_to_a_share():
    past = Past()
    past.now = datetime(2026, 3, 4, 8).timestamp()
    past.periods(115, 150, 189, hours=0.2).send(20, 0.2)
    said = ("Counted from what went through qwen-proxy since {}, compared with 3 earlier times this limit was reached. Use on Qwen's "
            "website is not included, and the figure assumes that Qwen has not changed the limit.")
    assert past.result["reason"] == said.format("02:44")
    past.send(20, 6.0)
    assert past.result["reason"] == said.format("02:44") + " A new period can have begun since then, so the real share can be lower."
    past.send(20, 17.0)
    assert "qwen-proxy since 05 Mar 02:44, compared" in past.result["reason"]


@pytest.mark.parametrize("counts", [(), (117,), (117, 190)])
def test_no_percentage_before_three_full_periods(counts):
    """Two are what the old logs hold for qwen4-max: 117 turns to the limit, and 190."""
    row = Past().periods(*counts).send(50).result
    if counts:
        assert nothing(row) == LEARNS.format("1 time" if len(counts) == 1 else "2 times")
    assert nothing(row).startswith("qwen-proxy learns this limit") and row["sends"] == 50 and row["periods"] < MIN_PERIODS


def test_a_limit_that_was_never_met_is_unknown():
    past = Past().send(300, 90.0)
    assert "no record of this limit being reached" in nothing(past.result)
    assert past.result["period_start"] == past.now - DAY and past.result["sends"] == 81  # only a day of it can count


def test_periods_that_differ_too_much_say_nothing():
    assert "Very different amounts were sent" in nothing(Past().periods(117, 190, 60).send(20).result)
    assert Past().periods(100, 120, 198).send(20).result["used_pct"]                   # just within a factor of two
    nothing(Past().periods(100, 120, 200).send(20).result)


def test_many_close_periods_do_not_make_it_surer():
    """Somebody who does half of his work on the web page gets six periods that agree, and all of them are half of the limit."""
    row = Past().periods(*[150, 155, 160, 150, 158, 151]).send(9).result
    assert row["periods"] == 6 and row["confidence"] == "low"


def test_only_the_latest_periods_count_since_limits_change():
    row = Past().periods(150, 150, 100, 100, 100, 100, 100, 100).send(50).result
    assert row["periods"] == 6 and row["limit"]["sends"] == [100, 101]


# -- where counting between two limits goes wrong ------------------------------------------------------


def test_days_without_a_limit_are_not_added_up():
    """Ten quiet days and a busy evening before each limit: 315 sends lie between two limits, about 120 reached it."""
    past = Past().limit(4.5)
    for _ in range(3):
        past.send(200, 10 * 24.0).send(115, 3.0).limit(1.0)
    row = past.send(30, 0.5).result
    low, high = row["limit"]["sends"]
    assert 115 <= low < high <= 145 and row["used_pct"][1] <= 27


def test_a_long_period_whose_count_cannot_be_told_is_left_out():
    past = Past().limit(4.5)
    for _ in range(4):
        past.send(200, 48.0).limit(4.5)                                                # when did the last count begin?
    assert "4 more were left out" in nothing(past.send(5, 1.0).result)


def test_a_limit_somebody_else_reached_is_left_out():
    """After two quiet hours the first send is refused: the web page was used, or the limit is an old one."""
    past = Past().periods(150, 160, 155)
    clean = past.send(12, 1.0).result
    past.send(50, 1.0).limit(idle=2.0).limit(idle=0.5)                                 # the second with no send before it
    row = past.send(12, 1.0).result
    assert (row["limit"], row["periods"]) == (clean["limit"], 3)


def test_use_elsewhere_at_the_same_time_makes_them_differ():
    assert "Very different amounts" in nothing(Past().periods(150, 20, 148).send(20).result)


def test_a_few_sends_before_each_limit_did_not_reach_it():
    assert "3 more were left out, as it is not sure what counted" in nothing(Past().periods(FEWEST - 1, FEWEST - 1, FEWEST - 1, hours=1.0).send(3).result)


def test_refused_sends_do_not_count():
    past = Past().limit()
    for count in (115, 150, 189):
        past.send(40, 0.5, accepted=False).send(count, 3.5).send(40, 0.2, accepted=False).limit()
    row = past.send(84).send(40, 0.2, accepted=False).result
    assert (row["limit"]["sends"], row["used_pct"], row["sends"]) == ([115, 190], [44, 74], 84)


def test_sends_nobody_is_sure_of_widen_the_range():
    past = Past().limit()
    for _ in range(3):
        past.send(100, 3.0).send(10, 0.5, accepted=None).send(10, 0.4, chat_type="t2i").limit()
    row = past.send(50, 2.0).send(10, 0.5, chat_type="t2v").result
    assert row["limit"]["sends"] == [100, 121] and row["used_pct"] == [41, 61] and row["sends"] == 60


def test_missing_tokens_widen_the_range_and_many_make_it_useless():
    past = Past().limit()
    for _ in range(3):
        past.send(90, 3.0).send(10, 0.5, tokens=None).limit()
    row = past.send(45, 1.0).send(5, 0.1, tokens=None).result
    assert row["limit"]["prompt_tokens"] == [90 * 200_000, 101 * 200_000]              # never taken for nothing
    assert row["prompt_tokens"] == 45 * 200_000 and row["tokens_complete"] is False
    past = Past().limit()
    for _ in range(3):
        past.send(60, 3.0).send(40, 0.5, tokens=None).limit()
    row = past.send(50, 1.0, tokens=None).result
    assert row["limit"] == {"sends": [100, 101], "prompt_tokens": None} and row["used_pct"] == [49, 50]
    assert row["prompt_tokens"] is None and row["sends"] == 50


def test_long_conversations_are_measured_by_their_tokens():
    """25M tokens reach the limit, in 50 turns or in 250: the turns say nothing, and few large ones are most of it."""
    past = Past().limit()
    for count in (50, 100, 250):
        past.send(count, tokens=25_000_000 // count).limit()
    row = past.send(20, 1.0, tokens=1_000_000).result
    assert row["limit"]["sends"] is None and row["limit"]["prompt_tokens"][0] > 24_000_000
    assert 75 <= row["used_pct"][0] <= 80 and row["used_pct"][1] <= 85
    assert "Qwen did not report the size" in no_share(past.send(20, 1.0, tokens=None))


def test_the_accounts_own_limit_in_between_spoils_a_period():
    past = Past().periods(150, 160)
    past.send(80, 2.0)
    past.chat_limits.append(Limit(past.now, past.now, past.now + 60, past.now + 120))
    past.send(20, 1.0).limit()
    assert "could count that 2 times so far" in nothing(past.send(20).result)


# -- the running period ----------------------------------------------------------------------------------


def test_while_the_limit_holds_there_is_nothing_to_show():
    past = Past().periods(115, 150, 189)
    past.now -= 2 * HOUR
    row = past.result
    assert (row["used_pct"], row["period_start"], row["sends"]) == (None, None, 0)
    assert row["limit"] and row["reason"] == "The limit is reached now."
    past.now += 2 * HOUR                                                               # over, and nothing sent since
    assert past.result["used_pct"] == [0, 1] and past.result["period_start"] == past.limits[-1].recovers_at


def test_a_running_period_that_may_have_been_reset_unseen_can_be_empty_again():
    row = Past().periods(115, 150, 189).send(84, 8.0).result
    assert row["used_pct"] == [0, 74] and "can be lower" in row["reason"]


def test_a_first_message_long_after_the_limit_ended_need_not_begin_the_period():
    """Another model was used all the time, so there is no pause in the record. Qwen's website can have begun this one's period."""
    past = Past().periods(115, 150, 189)
    past.now += 3 * HOUR
    assert past.send(60, 1.0).result["used_pct"] == [31, 53]                           # 4 h after the limit ended
    assert past.send(20, 1.0).result["used_pct"] == [0, 71]                            # and 5 h


def test_more_than_any_earlier_limit_allowed_ends_the_estimate():
    """Qwen raised the limit, or somebody who took a part of it stopped: which share that is, nobody knows before the next ones."""
    past = Past().periods(110, 115, 112).send(116, 4.0)
    assert past.result["used_pct"] == [99, 100]
    since = past.limits[-1].ended
    row = past.send(1, 0.1).result
    assert nothing(row) == (f"More went through qwen-proxy since {at(since, past.now)} than Qwen allowed before, so what it "
                            "learned about this limit is out of date. It can show a share again after the limit was reached a few more "
                            "times.")
    nothing(past.send(5, 9.0).result)                                                  # and it stays so
    nothing(quiet(past, 9.0).send(5, 0.5).result)
    past = Past().periods(110, 115, 112, 160).send(20)
    assert nothing(past.result) == LEARNS.format("1 time") + " Older ones no longer fit: more was sent later than they allowed."
    row = Past().periods(110, 115, 112, 160, 160, 165).send(80).result
    assert row["limit"]["sends"] == [160, 166] and row["used_pct"] == [48, 51] and row["periods"] == 3


def test_messages_of_two_periods_do_not_make_the_limit_look_outdated():
    """The first message came three hours after the limit ended: one on Qwen's website can have begun the period before it."""
    past = quiet(Past().periods(110, 115, 112), 3.0).send(60, 1.2).send(80, 2.0)
    assert past.result["limit"]["sends"] == [110, 116]


def test_an_outdated_limit_stays_outdated_when_the_period_that_showed_it_is_left_out():
    past = Past().periods(110, 115, 112).send(160, 4.0).limit(idle=3.0).send(20)
    assert past.result["periods"] == 0 and "Older ones no longer fit" in nothing(past.result)


def test_a_measure_that_is_passed_alone_is_not_what_qwen_counts():
    row = Past().periods(100, 110, 120).send(130, tokens=20_000).result                 # more messages than ever, but small ones
    assert row["limit"] == {"sends": None, "prompt_tokens": [99 * 200_000, 121 * 200_000]} and row["used_pct"] == [10, 14]


def least(past: Past) -> int:
    """The share when more can be used. An older page shows ``used_pct`` as the range it still is."""
    row = past.result
    assert row["at_least"] is True and row["used_pct"][1] == 100 and row["confidence"] == "low", row["reason"]
    assert row["reason"].startswith("Counted from what went through qwen-proxy since ") and row["reason"].endswith(", so more can be used.")
    return row["used_pct"][0]


def quiet(past: Past, hours: float) -> Past:
    past.holes.append(Hole(past.now, past.now + hours * HOUR))
    past.now += hours * HOUR
    return past


def test_a_pause_soon_after_the_last_limit_leaves_a_least_share():
    past = Past().periods(115, 150, 189)
    end = past.limits[-1].recovers_at
    past.holes.append(Hole(past.limits[-1].t, end + 2 * HOUR))                         # nothing since the refusal
    past.now = end + 2 * HOUR
    assert least(past.send(2, 0.1)) == 1
    assert f"recorded nothing from {at(past.limits[-1].t, past.now)} to {at(end + 2 * HOUR, past.now)}, so" in past.result["reason"]
    assert least(past.send(60, 2.0)) == 32                                             # 62 of 190
    row = past.send(20, 3.0).result                                                    # a count that began in it has run out
    assert row["used_pct"] == [0, 72] and row["at_least"] is False


def test_no_share_once_a_period_can_have_begun_unseen_in_a_pause():
    """A message on Qwen's website in the pause would have begun one, and nobody knows when that ends."""
    past = quiet(Past().periods(115, 150, 189).send(20, 1.0), 1.5).send(60, 1.9)
    assert least(past) == 42                                                           # 4.4 h after the limit ended: 80 of 190
    assert "A new period can have begun unseen since the last limit" in no_share(past.send(5, 0.2))  # and 4.6 h
    past = quiet(Past().periods(115, 150, 189).send(84, 2.0), 9.0)
    night = past.holes[-1]
    assert "A new period can have begun unseen" in no_share(past)
    past.send(20, 1.0)
    assert no_share(past).startswith(
        f"qwen-proxy recorded nothing from {at(night.start, past.now)} to {at(night.end, past.now)}. ")
    quiet(past, 1.2)                                                                   # the last pause is short, the night was not
    assert f" and since {at(past.now - 1.2 * HOUR, past.now)}" in no_share(past.send(0)) and past.result["at_least"] is False


def test_no_least_share_when_the_whole_account_was_limited_or_hardly_anything_was_sent():
    past = Past().periods(115, 150, 189).send(40, 1.0)
    past.chat_limits.append(Limit(past.now, past.now, past.now + 60, past.now + 120))
    quiet(past, 1.5).send(20, 0.5)
    assert "the chat limit of the whole account was reached in this period" in no_share(past)
    assert "less than 1 % of the limit" in no_share(quiet(Past().periods(115, 150, 189).send(1, 0.1), 1.5))


def test_the_least_share_goes_by_the_measure_that_says_less():
    past = quiet(Past().periods(115, 150, 189), 2.0)
    assert least(past.send(57, 1.0, tokens=20_000)) == 3                               # 30 % of the messages, 3 % of the tokens
    past = quiet(Past().periods(115, 150, 189), 2.0).send(57, 1.0, tokens=None)
    assert least(past) == 30                                                           # the tokens are not known


def test_as_much_as_any_limit_met_before_is_not_all_of_it():
    past = quiet(Past().periods(115, 116, 117), 1.5).send(116, 2.0)
    assert least(past) == 98
    assert least(past.send(2, 0.1)) == 99
    assert "out of date" in nothing(past.send(1, 0.1).result)


def test_a_short_silence_and_the_wait_for_the_end_of_a_limit_are_no_hole():
    past = Past().periods(115, 150, 189)
    past.holes = [Hole(limit.t, limit.recovers_at + 0.9 * HOUR) for limit in past.limits]
    past.now = past.limits[-1].recovers_at + 0.9 * HOUR
    assert past.send(84, 2.0).result["used_pct"] == [44, 74]


def test_a_period_with_hours_not_recorded_is_left_out():
    past = Past().periods(115, 150, 189, 120)
    second = past.limits[2] = replace(past.limits[2], recovers_at=past.limits[2].t + 2.5 * HOUR)
    past.holes.append(Hole(second.t - 2 * HOUR, second.t - 0.5 * HOUR))                # some of the 150 are missing
    row = past.send(10).result
    assert row["periods"] == 3 and row["limit"]["sends"][0] == 115
    past.holes[0] = Hole(second.t - 3.6 * HOUR, second.t - 2.1 * HOUR)                 # before the count of 4.5 h began
    assert past.result["periods"] == 4


def test_a_clock_that_was_set_back_gives_no_share_and_no_start_in_the_future():
    past = Past().periods(115, 150, 189).send(40, 1.0)
    late = past.now
    past.now -= 3 * HOUR                                                               # to before the end of the last limit
    past.holes.append(Hole(past.now, late, clock=True))
    past.sends.append(Sent(past.now, True, 200_000))
    assert "clock was set back" in no_share(past) and past.result["period_start"] == past.now
    assert past.result["sends"] >= 40                                                  # those from the future are not dropped


def test_while_the_record_is_off_the_share_is_the_least_it_can_be():
    past = Past().periods(115, 150, 189).send(84)
    past.recording = False
    assert least(past) == 44 and "Messages are not recorded now (QWEN_PROXY_SEND_LOG=0), so" in past.result["reason"]
    past.send(20, 2.0)
    assert "not recorded now (QWEN_PROXY_SEND_LOG=0). A new period can have begun" in no_share(past)


def test_what_qwen_really_counted_is_always_in_the_range():
    """A meter of 5 h that starts with the first send after it ran out, 60 to 200 sends, over random days of work."""
    shown = 0
    for seed in range(300):
        rng = random.Random(seed)
        past, most = Past(), rng.randint(60, 200)
        began, count = -DAY, 0
        for _ in range(rng.randint(400, 2500)):
            past.now += rng.expovariate(1 / 60) if rng.random() < 0.985 else rng.uniform(1, 30) * HOUR
            if past.now >= began + 5 * HOUR:
                began, count = past.now, 0
            if count < most:
                count += 1
                past.sends.append(Sent(past.now, prompt=rng.choice([None, 5_000, 5_000, 6_000])))
                if past.limits and past.limits[-1].ended is None:
                    past.limits[-1] = replace(past.limits[-1], ended=past.now)
            elif past.limits and past.limits[-1].ended is None:
                past.limits[-1] = replace(past.limits[-1], seen=past.now)
            else:
                past.limits.append(Limit(past.now, past.now, began + 5 * HOUR))
        row = past.result
        if row["periods"] < MIN_PERIODS:
            nothing(row)
        if row["used_pct"] is None:
            continue
        shown += 1
        low, high = row["used_pct"]
        assert 0 <= low < high <= 100
        assert row["limit"]["sends"] is None or row["limit"]["sends"][0] <= most <= row["limit"]["sends"][1], seed
        assert low <= 100 * count / most + 1 and high >= 100 * count / most - 1, (seed, row, count, most)
    assert shown > 20                                                                  # it does show something


@pytest.mark.parametrize("raster", [False, True], ids=["from the first message", "at hours of the clock"])
def test_what_qwen_really_counted_is_never_below_the_least_share(raster):
    """The same meter, and one that starts again every 5 h of the clock. In half of the hours without a message, which are holes of the
    record, Qwen's website is used."""
    shown = 0
    for seed in range(80):
        rng = random.Random(seed)
        past, most = Past(), rng.randint(60, 200)
        began, count = -DAY, 0
        for step in range(rng.randint(400, 2500)):
            pause = rng.expovariate(1 / 60) if rng.random() < 0.985 else rng.uniform(0.2, 12) * HOUR
            if pause >= HOUR:
                past.holes.append(Hole(past.now, past.now + pause))
                if rng.random() < 0.5:                                                 # unseen: it begins a count, or adds to one
                    web = past.now + rng.uniform(0.1, 0.9) * pause
                    if web >= began + 5 * HOUR:
                        began, count = web // (5 * HOUR) * 5 * HOUR if raster else web, 0
                    count = min(most, count + rng.randint(1, 30))
            past.now += pause
            if past.now >= began + 5 * HOUR:
                began, count = past.now // (5 * HOUR) * 5 * HOUR if raster else past.now, 0
            if count < most:
                count += 1
                past.sends.append(Sent(past.now, prompt=5_000))
                if past.limits and past.limits[-1].ended is None:
                    past.limits[-1] = replace(past.limits[-1], ended=past.now)
            elif past.limits and past.limits[-1].ended is None:
                past.limits[-1] = replace(past.limits[-1], seen=past.now)
            else:
                past.limits.append(Limit(past.now, past.now, began + 5 * HOUR))
            if step % 10 == 0 and past.result["at_least"]:
                shown += 1
                assert least(past) <= 100 * count / most + 1, (seed, past.result, count, most)
    assert shown > 30
