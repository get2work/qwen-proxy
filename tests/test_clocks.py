"""Ages go on while the computer sleeps (clocks.py), and a clock set back does not make anything young again."""

from __future__ import annotations

import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from qwen_proxy import clocks


@pytest.mark.parametrize(("platform", "clock"), [("darwin", 4), ("linux", 7), ("win32", None)])
def test_the_clock_that_goes_on_during_sleep(monkeypatch, platform, clock):
    fake = SimpleNamespace(monotonic=lambda: -1.0, clock_gettime=float, CLOCK_MONOTONIC_RAW=4, CLOCK_BOOTTIME=7)
    monkeypatch.setattr(clocks, "time", fake)
    assert clocks._pick(platform)() == (-1.0 if clock is None else clock)


def test_without_such_a_clock_it_is_the_usual_one(monkeypatch):
    def refuse(number):
        raise OSError("not in this kernel")

    monkeypatch.setattr(clocks, "time", SimpleNamespace(monotonic=time.monotonic, clock_gettime=refuse, CLOCK_BOOTTIME=7))
    assert clocks._pick("linux") is time.monotonic
    monkeypatch.setattr(clocks, "time", SimpleNamespace(monotonic=time.monotonic))
    assert clocks._pick("darwin") is time.monotonic


# A process of its own: the clock is chosen at the import, and the state objects take it as they are made.
_NIGHT = """
import asyncio, sys, time
seconds = [1000.0]
real, sys.platform, time.CLOCK_MONOTONIC_RAW = sys.platform, "darwin", 4
time.clock_gettime = lambda clock: seconds[0]
import qwen_proxy.clocks
sys.platform = real
from qwen_proxy import account, relogin, updates, usage
from qwen_proxy.account_runtime import NoWeb
from qwen_proxy.code.router import fresh_pct

for state in (usage.USAGE, NoWeb().usage):
    state.parts["agent"], state.read_at, state.parts_at["agent"] = {"remaining_percent": 80.0}, state._clock(), state._clock()
relogin.RELOGIN._ended = relogin.RELOGIN._clock()
updates.UPDATES.checked_mono = updates.UPDATES._clock()

class Transport:
    reads = 0
    async def fetch_json(self, *args, **options):
        Transport.reads += 1
        return {}

def seen():
    asyncio.run(account.ACCOUNT.check(Transport()))
    print(fresh_pct(usage.USAGE), fresh_pct(state), usage.USAGE.fresh, relogin.RELOGIN.cooldown() > 0,
          updates.UPDATES.stale_for(3600), Transport.reads)

seen()
time.time = lambda wall=time.time: wall() - 86400   # set back a day, and the lid closed for a night
seconds[0] += 8 * 3600
seen()
"""


def test_what_was_read_last_night_is_old_in_the_morning():
    done = subprocess.run([sys.executable, "-B", "-c", _NIGHT], capture_output=True, text=True, timeout=60)
    assert done.stdout.splitlines() == ["80.0 80.0 True True False 1", "None None False False True 2"], done.stderr
