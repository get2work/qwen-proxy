"""Live test 3: batch_delete is not atomic, and the one-by-one fallback sent 11 DELETEs back to back.

``FakeQwen`` behaves as chat.qwen.ai did live: batch_delete deletes the ids in order until the first one
that is already gone, then answers Not_Found; GET and DELETE of a gone chat answer Not_Found too.
"""

from __future__ import annotations

import pytest

from fakes import FakeTransport
from qwen_proxy import chats

OK = {"success": True, "data": {"status": True}}  # rename and delete success, as captured
GONE = {"success": False, "data": {"code": "Not_Found",
                                   "details": "This conversation has been deleted. Redirecting to the home page in 3 seconds."}}
IDS = [f"chat-{n:04d}-live3" for n in range(11)]


class FakeQwen(FakeTransport):
    def __init__(self, existing, *, retry_fails: bool = False) -> None:
        super().__init__()
        self.existing = set(existing)
        self.retry_fails = retry_fails
        self.batches = 0

    async def fetch_json(self, path, payload=None, *, method="POST", token=None):
        await super().fetch_json(path, payload, method=method, token=token)  # records the call, runs the guard
        if path == chats.BATCH_DELETE_PATH:
            self.batches += 1
            if self.retry_fails and self.batches > 1:
                return {"success": False, "status": 500, "raw": "server error"}
            for chat_id in payload["ids"]:
                if chat_id not in self.existing:
                    return GONE
                self.existing.discard(chat_id)
            return OK
        chat_id = path.rsplit("/", 1)[1]
        if chat_id not in self.existing:
            return GONE
        if method == "DELETE":
            self.existing.discard(chat_id)
            return OK
        return {"success": True, "data": {"id": chat_id, "title": "t"}}

    def sent(self) -> list[tuple[str, str]]:
        return [(c["method"], c["path"].rsplit("/", 1)[1]) for c in self.called("fetch_json")]


async def test_a_gone_chat_in_the_batch_costs_a_few_gets_and_one_more_batch():
    qwen = FakeQwen(IDS[:3] + IDS[4:])  # IDS[3] was deleted on chat.qwen.ai already
    report = await chats.delete_chats(qwen, IDS, token="t")
    assert sorted(report.removed) == sorted(IDS) and not report.failed and report.stopped is None
    assert qwen.existing == set()
    assert not [s for s in qwen.sent() if s[0] == "DELETE"]
    # batch (fails at IDS[3]) -> GET IDS[0..4] (0-3 gone, 4 still there) -> batch IDS[4:]
    assert qwen.sent() == [("POST", "batch_delete"), *(("GET", i) for i in IDS[:5]), ("POST", "batch_delete")]
    assert report.deleted == IDS[4:] and report.gone == IDS[:4]


async def test_all_gone_needs_no_second_batch():
    qwen = FakeQwen([])
    report = await chats.delete_chats(qwen, IDS[:3], token="t")
    assert report.gone == IDS[:3] and qwen.batches == 1 and not report.failed


async def test_a_failed_retry_falls_back_to_paced_single_deletes(monkeypatch):
    slept: list[float] = []

    async def sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr(chats, "PAUSE", 1.0)
    monkeypatch.setattr(chats.asyncio, "sleep", sleep)
    qwen = FakeQwen(IDS[:3] + IDS[4:], retry_fails=True)
    report = await chats.delete_chats(qwen, IDS, token="t")
    deletes = [i for m, i in qwen.sent() if m == "DELETE"]
    assert deletes == IDS[4:] and qwen.batches == 2
    assert sorted(report.removed) == sorted(IDS) and qwen.existing == set()
    # one pause between consecutive single requests: 4 between the 5 GETs, 6 between the 7 DELETEs
    assert slept == [1.0] * (4 + 6)


async def test_single_deletes_after_a_non_not_found_failure_are_paced(monkeypatch):
    slept: list[float] = []

    async def sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr(chats, "PAUSE", 1.0)
    monkeypatch.setattr(chats.asyncio, "sleep", sleep)
    qwen = FakeTransport(json_routes={
        ("POST", chats.BATCH_DELETE_PATH): {"success": False, "status": 500, "raw": "server error"},
        **{("DELETE", f"/api/v2/chats/{i}"): OK for i in IDS},
    })
    report = await chats.delete_chats(qwen, IDS, token="t")
    assert report.deleted == IDS and slept == [1.0] * (len(IDS) - 1)
    assert not [c for c in qwen.called("fetch_json") if c["method"] == "GET"]  # not Not_Found: no GET check


@pytest.mark.parametrize("pause", [0.0, -1.0])
async def test_pause_zero_does_not_sleep(monkeypatch, pause):
    async def sleep(seconds):
        raise AssertionError("slept")

    monkeypatch.setattr(chats, "PAUSE", pause)
    monkeypatch.setattr(chats.asyncio, "sleep", sleep)
    await chats.delete_chats(FakeQwen(IDS[:3] + IDS[4:], retry_fails=True), IDS, token="t")
