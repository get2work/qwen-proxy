"""For the merged tree: a turn that comes from Qwen Code and first waits at the captcha of its web account
(QWEN_PROXY_ROTATE_CAPTCHA=wait) is measured there too, once the person solved it."""

from __future__ import annotations

import asyncio

from account_fakes import CODE_A, CODE_B, ID_A, ID_B
from qwen_proxy.account_runtime import RUNTIMES
from qwen_proxy.accounts import Group
from test_code_moving import codes, group, out, said  # noqa: F401 (fixture: codes)
from test_file_parts import fresh  # noqa: F401 (autouse)
from test_integration_chat import qwen_sse
from test_moving import BOTH, ask, small, talk, use, world  # noqa: F401 (fixture: world)


async def waiting(world, codes, monkeypatch, stream, *messages):  # noqa: F811
    """The reply to a turn that found both Qwen Code accounts out and waited for the captcha of "two"."""
    use(code_mode="prefer", rotate_captcha="wait")
    small(world, monkeypatch, 4000)                                                 # account two
    group(Group("office", (ID_B, ID_A), (CODE_A, CODE_B), other_projects=True))
    codes.one.chat, codes.two.chat = [out(400)], [out(7000)]
    captcha = RUNTIMES._web[ID_B].captcha
    captcha.begin(180.0)
    turn = asyncio.ensure_future(ask(world, *messages, stream=stream))
    await asyncio.sleep(0.5)
    assert not turn.done() and world.b.sent == []
    captcha.end("solved")
    return await asyncio.wait_for(turn, 20)


@BOTH
async def test_a_conversation_too_long_for_the_account_is_not_sent_after_the_wait(world, codes, stream, monkeypatch):  # noqa: F811
    world.b.replies = [qwen_sse("sent all the same")]
    reply = await waiting(world, codes, monkeypatch, stream, *talk("word " * 1000, "a1", "q2"))
    assert world.b.sent == world.a.sent == [], reply.text
    assert reply.status_code == 429 and 380 <= int(reply.headers["Retry-After"]) <= 401, reply.text
    assert "two cannot take a conversation this long" in reply.text


@BOTH
async def test_a_short_one_goes_on_there(world, codes, stream, monkeypatch):  # noqa: F811
    world.b.replies = [qwen_sse("short")]
    assert said(await waiting(world, codes, monkeypatch, stream, *talk("q1"))) == "short"
