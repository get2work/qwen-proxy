"""A request that has only the person, at a captcha nobody solved in its 3 minutes: it is only kept any more
(``CaptchaState.keep``), and the person is led there again, once for all that wait together. test_captcha_chain.py's three
accounts: the real captcha, focus and alert code over fake Chromes, on a Mac whose tools are fakes."""

from __future__ import annotations

import asyncio
import time

import pytest

from account_fakes import ID_A, ID_B, browser_account, configure
from code_fakes import json_of
from qwen_proxy import captcha, notify, phone_alert
from qwen_proxy.account_runtime import RUNTIMES
from qwen_proxy.accounts import DEFAULT, Group
from qwen_proxy.breaker import BREAKER
from qwen_proxy.errors import CaptchaRequired, ModelQuotaExhausted, QuotaExhausted
from qwen_proxy.front_window import FRONT
from test_accounts_server import ask, refused
from test_b_browser import CHALLENGE, Resp, quiet_captcha  # noqa: F401  (autouse fixture)
from test_b_captcha import FakePage
from test_captcha_accounts import FOCUS, click, fronts
from test_captcha_chain import COMPLETIONS, WORK, three, use, waiting  # noqa: F401  (fixture: three)
from test_code_wiring import QUOTA, code, fake  # noqa: F401  (fixtures)
from test_integration_chat import fresh_state  # noqa: F401  (autouse fixture)
from test_moving import talk
from test_moving_start import until

MODES = pytest.mark.parametrize("mode", ["wait", "now"])


def minutes(monkeypatch, seconds: float) -> None:
    """How long the three minutes are."""
    monkeypatch.setitem(captcha.wait_for_human.__kwdefaults__, "timeout", seconds)


def stays(chrome) -> None:
    """Every message there meets the captcha, until the person solves it."""
    real = chrome.routes[COMPLETIONS]
    chrome.tab().captcha = "puzzle"

    def answer(args):
        return real(args) if chrome.tab().captcha is None else Resp(ct="text/html", chunks=[CHALLENGE])

    chrome.routes[COMPLETIONS] = answer


def links(three) -> list[str]:  # noqa: F811
    return [alert["headers"]["Click"].split("#")[1] for _, alert in three.posts]


def led(three) -> tuple[list[str], int, list[str]]:  # noqa: F811
    """The windows that came forward, how often "work"'s tab did, and the pages the alerts lead to."""
    return list(three.raised), fronts(three.a), links(three)


ONCE = (["a"], 1, [f"verify/{ID_A}"])
TWICE = (["a", "a"], 2, [f"verify/{ID_A}"] * 2)


@pytest.fixture
async def left(three, monkeypatch):  # noqa: F811
    """"work" has a captcha that nobody solved in its time, and "home" took the turn over. ``sounds``: when the alert sounded."""
    monkeypatch.setattr(captcha, "_KEEP_POLL", 0.05)
    monkeypatch.setattr(captcha, "_BEEP_EVERY", 0.05)
    three.sounds = []
    monkeypatch.setattr(notify, "beep", lambda: three.sounds.append(time.monotonic()))
    notify.set_sound(True)
    use(rotate=True, rotate_captcha="now")
    minutes(monkeypatch, 0.6)
    stays(three.a)
    reply = await ask(three.http, headers=WORK)
    assert reply.status_code == 200 and reply.headers["X-Qwen-Account"] == ID_B, reply.text
    three.state = RUNTIMES._web[ID_A].captcha
    await until(lambda: three.sounds and three.state.left_over)
    minutes(monkeypatch, 60.0)
    await silent(three)
    assert led(three) == ONCE
    yield three
    three.a.tab().captcha = three.b.tab().captcha = None


async def silent(three) -> None:  # noqa: F811
    await until(lambda: three.state.left_over or not three.state.pending)
    await asyncio.sleep(0.15)                                                         # the keeper looks every 0.05 s
    count = len(three.sounds)
    await asyncio.sleep(0.3)
    assert len(three.sounds) == count


async def sounding(three) -> None:  # noqa: F811
    count = len(three.sounds)
    await until(lambda: len(three.sounds) >= count + 3)


def turn(three, text: str, headers=WORK, **more) -> asyncio.Future:  # noqa: F811
    return asyncio.ensure_future(ask(three.http, messages=talk(text), headers=headers, **more))


def nobody_else(three, how: str) -> None:  # noqa: F811
    """Why "home" cannot take the next turn."""
    usage = {name: RUNTIMES._web[i].usage for name, i in (("a", ID_A), ("b", ID_B))}
    if how == "stopped":                                                              # two accounts met one within 10 minutes
        BREAKER.note(ID_A, "captcha"), BREAKER.note(ID_B, "captcha")
        assert BREAKER.open
    elif how != "named":
        usage["b"].note_chat_limit(QuotaExhausted("limit", recovers_at=time.time() + 3600))
    if how == "backup":
        usage["a"].note_model_limit(ModelQuotaExhausted("limit", model="qwen4-max", recovers_at=time.time() + 3600))


@MODES
@pytest.mark.parametrize("how", ["limited", "stopped", "named", "backup", "code"])
async def test_a_request_that_has_only_the_person_leads_them_there_again(left, fake, code, how, mode):  # noqa: F811
    use(rotate=True, rotate_captcha=mode, fallback_models="qwen3.8-max" if how == "backup" else "",
        code_mode="prefer" if how == "code" else "off")
    if how == "code":                                                                 # Qwen Code is out, so the web chat gets it
        configure(browser_account(ID_A, "work", left.a.port), browser_account(ID_B, "home", left.b.port),
                  groups=(Group("office", (ID_A, ID_B), (DEFAULT,), projects=("acme",)),))
        fake.chat = [json_of(QUOTA, 402)] * 2
    nobody_else(left, how)
    headers = {"X-Qwen-Account": "work"} if how == "named" else WORK
    first = turn(left, "one", headers)
    await until(lambda: len(left.posts) == 2 and len(left.raised) == 2)
    assert (await waiting(left))[1] == [ID_A] and led(left) == TWICE
    await sounding(left)
    second = turn(left, "two", headers)                                               # it waits with the first
    await until(lambda: left.state._attending == 2)
    await sounding(left)
    assert not first.done() and not second.done() and led(left) == TWICE

    left.a.tab().captcha = None
    replies = [await first, await second]
    assert [r.status_code for r in replies] == [200, 200], replies[0].text
    assert {p["model"] for p in left.a.sent} == {"qwen3.8-max" if how == "backup" else "qwen4-max"} and len(left.a.sent) == 2
    await until(lambda: not left.state.pending)
    await silent(left)
    assert led(left) == TWICE and left.state._attending == 0 and "main" not in left.raised
    assert len(fake.chat_bodies) == int(how == "code")


@MODES
async def test_nobody_is_led_there_for_a_turn_that_does_not_wait(left, mode):
    use(rotate=True, rotate_captcha=mode)
    for text in ("one", "two"):
        assert (await turn(left, text)).headers["X-Qwen-Account"] == ID_B
    await silent(left)
    assert led(left) == ONCE and left.state.left_over


@MODES
@pytest.mark.parametrize("ends", ["time over", "clients gone", "blocked"])
async def test_after_the_wait_the_captcha_is_only_kept_again_and_gives_the_window_free(left, ends, mode, monkeypatch):
    use(rotate=True, rotate_captcha=mode)
    nobody_else(left, "stopped")
    minutes(monkeypatch, 1.5 if ends == "time over" else 60.0)
    turns = [turn(left, "one"), turn(left, "two")]
    await until(lambda: left.state._attending == 2 and led(left) == TWICE)
    if ends == "time over":
        for reply in [await t for t in turns]:
            assert "in the Chrome of account work" in refused(reply, 503, "captcha_required")
    elif ends == "clients gone":
        for n, one in enumerate(turns):
            one.cancel()
            await asyncio.gather(one, return_exceptions=True)
            if n == 0:
                await sounding(left)                                                  # the other one still waits
    else:
        left.state.block(60, "300")
        for reply in [await t for t in turns]:
            refused(reply, 503, "qwen_blocked")
    await silent(left)
    assert led(left) == TWICE and left.state._attending == 0
    if ends == "blocked":
        await until(lambda: left.state._keeper is None)
        left.state.unblock()
        return
    assert left.state.left_over and left.state._keeper is not None and (await waiting(left))[1] == [ID_A]
    minutes(monkeypatch, 60.0)
    back = turn(left, "back")                                                         # so soon it only sounds
    await sounding(left)
    assert led(left) == TWICE
    back.cancel()
    await asyncio.gather(back, return_exceptions=True)
    monkeypatch.setattr(left.state, "_clock", lambda: time.time() + captcha._TELL_EVERY)
    stays(left.b)                                                                     # another captcha gets the front at once
    other = turn(left, "for home", {"X-Qwen-Account": "home"})
    await until(lambda: left.raised[-1] == "b")
    assert links(left)[2:] == [f"verify/{ID_B}"]
    left.b.tab().captcha = None
    assert (await other).status_code == 200
    again = turn(left, "three")                                                       # a new wait is told anew
    await until(lambda: links(left)[3:] == [f"verify/{ID_A}"] and left.raised[-1] == "a")
    left.a.tab().captcha = None
    assert (await again).status_code == 200


@pytest.mark.parametrize("shown", [False, True])
async def test_it_does_not_cover_a_captcha_that_somebody_is_solving_unless_it_is_asked_for(left, shown, monkeypatch):
    use(rotate=True, rotate_captcha="wait")
    nobody_else(left, "stopped")
    stays(left.b)
    other = turn(left, "for home", {"X-Qwen-Account": "home"})
    await until(lambda: left.raised[-1] == "b")
    waits = turn(left, "one")
    await until(lambda: links(left)[1:] == [f"verify/{ID_B}", f"verify/{ID_A}"])
    await asyncio.sleep(0.6)                                                          # front_window looks every 0.25 s
    assert left.raised == ["a", "b"]
    if shown:
        assert await click(left.http, FOCUS, {"account": ID_A}) == {"ok": True} and left.raised == ["a", "b", "a"]
    left.b.tab().captcha = None
    assert (await other).status_code == 200
    await until(lambda: left.raised == ["a", "b", "a"])
    left.a.tab().captcha = None
    assert (await waits).status_code == 200


@pytest.fixture
def told(monkeypatch):
    """The pages that were brought forward, and the phone alerts."""
    raised, alerts = [], []

    async def focus(page, **how) -> None:
        raised.append(page)
        FRONT.came(page)

    notify.set_focus(True)
    monkeypatch.setattr(notify, "focus_chrome", focus)
    monkeypatch.setattr(phone_alert, "schedule", lambda *about: alerts.append(1))
    use(rotate=True, rotate_captcha="wait")
    yield raised, alerts
    captcha.CAPTCHA.forget()


async def wait(page, seconds: float, how: str | None = None) -> None:
    captcha.LEAVES.set(lambda posting: how)
    with pytest.raises(CaptchaRequired):
        await captcha.wait_for_human(page, timeout=seconds)


@pytest.mark.parametrize("how", ["now", "wait"])
async def test_a_turn_that_meets_a_kept_captcha_and_goes_on_elsewhere_tells_nobody(told, how, monkeypatch):
    """It was under way already, so it did not know of the captcha."""
    monkeypatch.setattr(captcha, "_KEEP_POLL", 0.01)
    page, state = FakePage(["puzzle"]), captcha.CAPTCHA
    await asyncio.create_task(wait(page, 0.3))
    await until(lambda: state.left_over)
    began = time.monotonic()
    await asyncio.create_task(wait(page, 60.0, how))
    await asyncio.sleep(0.1)
    assert told == ([page], [1]) and time.monotonic() - began < 30 and state.left_over


async def test_a_captcha_whose_tab_went_is_kept_in_the_new_one(told, monkeypatch):
    """The keeper of the old tab sleeps for up to 2 s, and would end without anybody at the new one."""
    monkeypatch.setattr(captcha, "_KEEP_POLL", 60.0)
    pages, state, raised = [FakePage(["puzzle"]), FakePage(["puzzle"])], captcha.CAPTCHA, told[0]

    await asyncio.create_task(wait(pages[0], 0.3))
    await until(lambda: state.left_over)
    await asyncio.sleep(0.05)
    pages[0].closed = True
    second = asyncio.create_task(wait(pages[1], 0.6))
    await until(lambda: pages[1] in raised)
    assert state._kept_on is pages[1] and state.pending
    await wait(pages[1], 0.3)                                                         # one more there
    await second
    assert told == (pages, [1, 1]) and state.pending and state._waiters == 1
