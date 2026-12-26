"""Live checks through the dashboard, over real loopback to test_live_check's proxy with two fake Qwens.
WireGuard is an ASGI peer; no interface, Chrome, phone or window is used."""

import asyncio
import json
import re
import time

import httpx
import pytest

from account_fakes import ID_A, ID_B, browser_account, configure
from qwen_proxy import accounts, live_check, notify, phone_alert
from qwen_proxy.account_runtime import RUNTIMES
from qwen_proxy.chat_log import CHATS
from qwen_proxy.client import QwenClient
from qwen_proxy.send_log import SENDS
from qwen_proxy.settings import get_settings
from test_file_parts import fresh  # noqa: F401 (autouse)
from test_live_check import LABEL, Clever, Person, chat, free_port, local_connections_only, parsed, sent, used_more, values, world  # noqa: F401

PATH = "/ui/api/live-check"
SECRET = "SECRET-DO-NOT-SHOW"


class Page:
    def __init__(self, http):
        self.http = http

    async def session(self):
        token = (await self.http.get("/ui/api/session")).json()["token"]
        self.http.headers.update({"Sec-Fetch-Site": "same-origin", "X-QP-Token": token})

    async def read(self):
        response = await self.http.get(PATH)
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        assert SECRET not in response.text and self.http.headers["X-QP-Token"] not in response.text
        return response.json()

    async def wait(self):
        end = time.monotonic() + 60
        while True:
            row = await self.read()
            if row["state"] not in ("running", "stopping"):
                assert (row["state"] == "asking") == bool(row["question"])
                if row["report"]:
                    parsed(row["report"])
                return row
            assert time.monotonic() < end, row
            await asyncio.sleep(0.03)

    async def post(self, route, body, status=200):
        reply = await self.http.post(PATH + "/" + route, json=body)
        assert reply.status_code == status and SECRET not in reply.text, reply.text
        return reply.json()

    async def start(self, check, **options):
        before = await self.read()
        row = await self.post("start", {"id": before["id"], "check": check, "confirm": True, **options})
        assert row["id"] != before["id"] and row["check"] == check
        return await self.wait()

    async def answer(self, row, answer):
        assert answer in [c["value"] for c in row["question"]["choices"]], row
        await self.post("answer", {"id": row["id"], "question": row["question"]["id"], "answer": answer})
        return await self.wait()


@pytest.fixture
async def page(world):
    async with httpx.AsyncClient(base_url=world.url, timeout=30, trust_env=False) as http:
        client = Page(http)
        await client.session()
        yield client


async def test_confirm_only_offered_checks_and_answers(world, page, caplog):
    idle = await page.read()
    assert idle["state"] == "idle" and idle["lines"] == [] and not live_check.folder().exists()
    assert {item["name"] for item in idle["checks"]} == {*live_check.CHECKS, "all", "after-restart"}
    assert idle["terms"] == live_check.TERMS
    start = {"id": idle["id"], "check": "followup", "confirm": True}
    for extra in ({"confirm": 1}, {"confirm": False}, {"check": SECRET}, {"check": []}, {"second": "default"},
                  {"second": "--out"}, {"out": SECRET}, {"url": SECRET}, {"first": SECRET}, {"model": SECRET}, {"answer": "yes"}):
        await page.post("start", {**start, **extra}, 400)
    assert not live_check.folder().exists()
    asking = await page.start("followup", second=ID_B)
    assert asking["state"] == "asking" and not asking["report"] and sent(world) == (0, 0)
    assert "Cost: 2 messages" in "\n".join(asking["lines"])
    await page.post("start", {**start, "id": asking["id"]}, 409)
    yes = {"id": asking["id"], "question": asking["question"]["id"], "answer": "yes"}
    await page.post("answer", {**yes, "answer": SECRET}, 400)
    await page.post("answer", {**yes, "question": "stale"}, 409)
    await page.post("answer", {**yes, "id": idle["id"]}, 409)
    done = await page.answer(asking, "no")
    assert parsed(done["report"])["followup"].result == "NOT RUN" and done["state"] == "done"
    await page.post("start", start, 409)
    await page.post("answer", yes, 409)
    assert sent(world) == (0, 0) and SECRET not in caplog.text


async def test_loopback_and_tunnel_only(world, page):
    row = await page.read()
    start = {"id": row["id"], "check": "accounts", "confirm": True}
    token = {"X-QP-Token": page.http.headers["X-QP-Token"]}
    local = {"Sec-Fetch-Site": "same-origin"}
    world.use(wireguard="10.77.0.5/24")
    tunnel = f"http://10.77.0.5:{get_settings().port}"
    origin = {"Origin": tunnel}
    for base, host, allowed in [(world.url, "127.0.0.1", local), (tunnel, "10.77.0.7", origin)]:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=world.app, client=(host, 1234)), base_url=base) as http:
            assert (await http.get(PATH)).json() == row
            right = {**token, **allowed}
            forwarded = {**right, "X-Forwarded-For": "203.0.113.5"}
            for headers in (forwarded, {"Sec-Fetch-Site": "cross-site"}):
                assert (await http.get(PATH, headers=headers)).status_code == 403
            for suffix in ("/start", "/answer", "/cancel"):
                for headers in [allowed, token, forwarded, {**right, "Sec-Fetch-Site": "cross-site"}, {**right, "Origin": "https://other.test"}]:
                    assert (await http.post(PATH + suffix, json=start, headers=headers)).status_code == 403
        assert sent(world) == (0, 0)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=world.app, client=("10.77.0.7", 1234)), base_url=tunnel,
                                headers={**token, **origin}) as peer:
        assert (await peer.post(PATH + "/start", json=start)).status_code == 200
        asking = await page.wait()
        assert asking["state"] == "asking" and (await peer.get(PATH)).json() == asking
        assert (await peer.post(PATH + "/cancel", json={"id": asking["id"]})).status_code == 200
    assert (await page.wait())["state"] == "cancelled" and sent(world) == (0, 0)


async def test_private_directions_and_safe_report(world, page, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("asked the terminal"))
    world.use(login_password=SECRET)
    row = await page.start("all")
    for answer in ["yes", "yes", "no"] * 3:
        assert row["state"] == "asking" and row["report"] is None, row
        previous = row
        row = await page.answer(row, answer)
        await page.post("answer", {"id": previous["id"], "question": previous["question"]["id"], "answer": answer}, 409)
    assert row["state"] == "done" and sent(world) == (2, 4)
    assert all(c.result == "PASSED" for c in parsed(row["report"]).values()), row
    assert "https://chat.qwen.ai/c/" in "\n".join(row["lines"])
    assert not any(part in row["report"] for part in ("https:", LABEL, ID_B, *world.two.told.values()))
    home = live_check.folder()
    assert not list(home.glob("only-for-you-*.txt"))
    assert row["report"] in [p.read_text(encoding="utf-8").strip() for p in home.glob("send-this-*.txt")]
    undo = await page.start("undo")
    assert "Did you delete" in undo["question"]["text"] and "https://chat.qwen.ai/c/" in "\n".join(undo["lines"])
    assert "still at Qwen" in (await page.answer(undo, "unknown"))["report"]


async def test_only_one_start_and_answer_at_a_time(world, page):
    with accounts._locked(live_check.folder() / ".lock", 0, "busy"):
        assert (await page.start("look"))["state"] == "failed"
    start = {"id": (await page.read())["id"], "check": "accounts", "confirm": True}
    replies = await asyncio.gather(*(page.http.post(PATH + "/start", json=start) for _ in range(5)))
    assert sorted(r.status_code for r in replies) == [200, 409, 409, 409, 409]
    row = await page.wait()
    answer = {"id": row["id"], "question": row["question"]["id"], "answer": "yes"}
    replies = await asyncio.gather(*(page.http.post(PATH + "/answer", json=answer) for _ in range(5)))
    assert sorted(r.status_code for r in replies) == [200, 409, 409, 409, 409]
    assert (await page.wait())["state"] == "asking" and sent(world) == (1, 1)
    await page.post("cancel", {"id": row["id"]})
    assert (await page.wait())["state"] == "cancelled"


async def test_abandoned_and_restarted_sessions(world, page, monkeypatch):
    from qwen_proxy.server import live_api

    with monkeypatch.context() as m:
        m.setattr(live_api, "QUESTION_SECONDS", 0.1)
        await page.start("accounts")
        await asyncio.sleep(0.2)
        assert (await page.wait())["state"] == "cancelled"
    asking = await page.start("accounts")
    old = world.app.state.ui.live
    await world.restart()
    await page.session()
    assert old.snapshot()["state"] == "cancelled" and (await page.read())["state"] == "idle"
    another = await page.start("accounts")
    await page.post("answer", {"id": asking["id"], "answer": "yes", "question": asking["question"]["id"]}, 409)
    await page.post("cancel", {"id": asking["id"]}, 409)
    await page.post("cancel", {"id": another["id"]})
    assert (await page.wait())["state"] == "cancelled" and sent(world) == (0, 0)


async def test_stop_while_waiting_for_the_first_reply(world, page):
    began, gone = asyncio.Event(), asyncio.Event()

    async def slow():
        try:
            began.set()
            await asyncio.sleep(60)
            yield ""
        finally:
            gone.set()

    world.one.script = slow
    row = await page.start("accounts")
    await page.post("answer", {"id": row["id"], "question": row["question"]["id"], "answer": "yes"})
    await asyncio.wait_for(began.wait(), 30)
    await page.post("cancel", {"id": row["id"]})
    done = await page.wait()
    await asyncio.wait_for(gone.wait(), 30)
    assert done["state"] == "cancelled" and parsed(done["report"])["accounts"].result == "STOPPED" and not world.two.sent


async def test_undo_does_not_claim_an_ordinary_chat_or_legacy_guess(world, page):
    world.use(chat_title="{project}{first}")
    for message in ("explain qwen-proxy live check", "qwen-proxy live check: an ordinary chat"):
        assert (await chat(world, message)).status_code == 200
    CHATS.flush_quietly()
    assert len(CHATS.records()) == 2 and all(live_check.MARK in (r.title_source or "") for r in CHATS.records())
    folder = live_check.folder()
    folder.mkdir()
    legacy = {"chats": [{"id": "old-guess", "account": "default"}], "whose": {"default": "account 1"},
              "replies": {"unknown-account": "not-an-account", "bad/id": "default"}}
    (folder / "only-for-you-state.json").write_text(json.dumps(legacy), encoding="utf-8")
    row = await page.start("undo")
    assert row["state"] == "done" and row["question"] is None and "/c/" not in "\n".join(row["lines"]), row
    assert "Older checks" in "\n".join(row["lines"])


async def test_undo_includes_replies_rotated_outside_the_pair(world, page):
    world.use(send_log=True, rotate_order="least_used", chat_title="{first}")
    group = accounts.Group("office", ("default", ID_A, ID_B), other_projects=True)
    extra = browser_account(ID_A, "Other", free_port())
    configure(world.account.config, extra, groups=(group,))
    other = Clever("a")

    def connect():
        runtime = RUNTIMES.web(extra)
        runtime._client = QwenClient(other, account=runtime)

    connect()
    ordinary = set()
    for text in ("explain qwen-proxy live check", "qwen-proxy live check: brainstorming"):
        reply = await page.http.post(live_check.CHAT, headers={"X-Qwen-Account": "default"},
                                     json={"model": live_check.MODEL, "messages": [{"role": "user", "content": text}]})
        ordinary.add(reply.json()["conversation_id"])
    SENDS.flush(60)
    assert len(ordinary) == len(world.one.sent) == 2
    first = await page.answer(await page.start("restart", second=ID_B), "yes")
    assert first["restart_ready"] and len(other.sent) == 1 and not world.two.sent
    await world.restart()
    connect()
    await page.session()
    row = await page.start("after-restart", second=ID_B)
    while row["question"]:
        row = await page.answer(row, "yes")
    assert row["state"] == "done" and world.two.sent
    actual = {p["chat_id"] for q in (world.one, other, world.two) for p in q.sent} - ordinary
    undo = await page.start("undo")
    lines = "\n".join(undo["lines"])
    assert set(re.findall(r"/c/(\S+)", lines)) == actual
    assert ID_A in lines and ID_A not in (await page.answer(undo, "yes"))["report"]
    assert not (await page.start("undo"))["question"]


async def test_declining_another_restart_keeps_the_previous_continuation(world, page):
    first = await page.answer(await page.start("restart"), "yes")
    assert "first part done" in first["report"]
    declined = await page.answer(await page.start("restart"), "no")
    assert parsed(declined["report"])["restart"].result == "NOT RUN" and sent(world) == (1, 0)
    await world.restart()
    await page.session()
    row = await page.start("after-restart")
    assert row["state"] == "asking" and "2 short messages" in "\n".join(row["lines"]), row
    await page.answer(row, "no")
    assert sent(world) == (1, 0)


async def test_restart_ready_is_for_this_run_only(world, page):
    assert (await page.read())["restart_ready"] is False
    row = await page.start("restart")
    assert row["restart_ready"] is False
    assert (await page.answer(row, "yes"))["restart_ready"] is True
    row = await page.start("restart")
    assert row["restart_ready"] is False
    done = await page.answer(row, "no")
    assert done["restart_ready"] is False and parsed(done["report"])["restart"].result == "NOT RUN"
    assert (await page.start("look"))["restart_ready"] is False


async def test_restart_needs_a_new_server_and_a_fresh_confirmation(world, page):
    assert "first" in (await page.start("after-restart"))["report"] and sent(world) == (0, 0)
    row = await page.start("restart")
    done = await page.answer(row, "yes")
    assert "after-restart" in done["report"] and sent(world) == (1, 0)
    assert "not restarted" in (await page.start("after-restart"))["report"]
    await world.restart()
    await page.session()
    row = await page.start("after-restart")
    assert sent(world) == (1, 0) and "2 short messages" in "\n".join(row["lines"])
    assert "Nothing was sent" in (await page.answer(row, "no"))["report"]
    row = await page.start("after-restart", second=ID_B)
    for _ in range(3):
        row = await page.answer(row, "yes")
    assert "went on in a new chat" in row["report"] and "Chrome opened by itself" in row["report"]
    assert "first" in (await page.start("after-restart"))["report"] and sent(world) == (2, 1)


async def test_settings_by_hand_and_undo_after_cancel(world, page):
    world.use(send_log=True)
    await used_more(world)
    before, person = values(), Person(world)
    row = await page.answer(await page.start("move"), "yes")
    assert "make a project" in row["lines"][-1] and sent(world) == (1, 0)
    row = await page.answer(row, "done")
    assert before == values() and "close your coding tools" in "\n".join(row["lines"])
    order = r'\(QWEN_PROXY_ROTATE_ORDER\): (.+)'
    await person.set("QWEN_PROXY_ROTATE_ORDER", re.search(order, "\n".join(row["lines"]))[1])
    assert values() != before
    await page.post("cancel", {"id": row["id"]})
    assert "may still be different" in (await page.wait())["report"] and sent(world) == (1, 0)
    undo = await page.start("undo")
    await person.set("QWEN_PROXY_ROTATE_ORDER", re.search(order, "\n".join(undo["lines"]))[1])
    done = await page.answer(undo, "done")
    assert values() == before and "every setting" in done["report"] and sent(world) == (1, 0)


async def test_test_alert_is_opt_in(world, page, monkeypatch, caplog):
    calls = []

    async def fake(settings, *, test):
        calls.append(test)
        return True

    world.use(ntfy_url="https://ntfy.sh/" + SECRET)
    monkeypatch.setattr(phone_alert, "send", fake)
    monkeypatch.setattr(notify, "beep", lambda: calls.append("beep"))
    row = await page.start("alerts")
    assert calls == []
    row = await page.answer(row, "skip")
    assert "CAPTCHA test" in row["question"]["text"] and calls == []
    assert (await page.answer(row, "skip"))["state"] == "done" and calls == []
    row = await page.start("alerts")
    for answer in ("done", "yes", "send", "yes"):
        row = await page.answer(row, answer)
    assert calls == ["beep", True] and SECRET not in caplog.text and "alert reached the phone" in row["report"]


async def test_private_details_and_failures_never_shown(world, page, monkeypatch, caplog):
    def failure(self, check):
        check.mine(SECRET)
        raise RuntimeError(SECRET)

    monkeypatch.setitem(live_check.CHECKS, "look", ("look", False, failure))
    assert parsed((await page.start("look"))["report"])["look"].result == "FAILED"
    state = live_check.folder() / "only-for-you-state.json"
    state.write_text(json.dumps({"settings": {"QWEN_TOKEN": SECRET}}), encoding="utf-8")
    assert (await page.start("undo"))["state"] == "failed"
    state.write_text(SECRET, encoding="utf-8")
    assert (await page.start("undo"))["state"] == "failed"
    assert SECRET not in caplog.text and sent(world) == (0, 0)
