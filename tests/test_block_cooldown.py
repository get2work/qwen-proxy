"""Local web verification cooldowns on both sides of the SSE response boundary."""

from __future__ import annotations

import json
from datetime import datetime

import httpx
import pytest

from fakes import FakeBackend
from qwen_proxy import captcha
from qwen_proxy.contracts import ContentEvent, ErrorEvent
from qwen_proxy.errors import CaptchaRequired, QwenBlocked
from qwen_proxy.server.app import create_app
from qwen_proxy.server.errors import error_response, sse_error_frame
from test_b_captcha import Clock


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    clock.now = 1_800_000_000.25
    monkeypatch.setattr(captcha, "CAPTCHA", captcha.CaptchaState(clock))
    return clock


def check_block(body, seconds, until):
    error = body["error"]
    when = datetime.fromisoformat(error["retry_at"])
    assert when.tzinfo is not None and when.timestamp() == until
    assert error == {"message": "The proxy web session is in a local cooldown after a verification block; retry later",
                     "type": "server_error", "code": "qwen_blocked", "scope": "proxy_web_session",
                     "retry_after": seconds, "retry_at": error["retry_at"]}


@pytest.mark.parametrize("stream", [False, True])
async def test_local_deadline_survives_delivery_delay_and_expires(clock, stream):
    backend = FakeBackend()
    app = create_app(backend_factory=lambda: backend)
    body = {"model": "qwen4-max", "stream": stream, "messages": [{"role": "user", "content": "SECRET prompt"}]}
    until = clock.now + 30
    captcha.CAPTCHA.block(30, "300", "SECRET detail")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
        for delay, seconds in [(4.25, 26), (25.5, 1)]:
            error = captcha.block_error()
            assert error is not None
            backend.replies.append([ContentEvent("partial"), ErrorEvent(error)] if stream else error)
            clock.now += delay  # time between noticing the block and returning the error
            response = await client.post("/v1/chat/completions", json=body)
            assert "SECRET" not in response.text
            if stream:
                assert response.status_code == 200 and "partial" in response.text
                frames = response.text.strip().split("\n\n")
                assert frames[-1] == "data: [DONE]"
                check_block(json.loads(frames[-2].removeprefix("data: ")), seconds, until)
            else:
                assert response.status_code == 503 and response.headers["Retry-After"] == str(seconds)
                check_block(response.json(), seconds, until)

        clock.now = until
        assert captcha.block_error() is None
        response = await client.post("/v1/chat/completions", json=body)
        assert response.status_code == 200 and "Retry-After" not in response.headers
        assert '"ok"' in response.text and "qwen_blocked" not in response.text


def test_zero_is_not_an_active_cooldown(clock):
    captcha.CAPTCHA.block(0, "300")
    assert captcha.block_error() is None
    response = error_response(CaptchaRequired("pending"))
    assert "Retry-After" not in response.headers
    assert json.loads(response.body) == {"error": {"message": "pending", "type": "server_error",
                                                   "code": "captcha_required"}}


def test_zero_remaining_on_an_existing_error_is_positive_and_does_not_expose_details():
    error = QwenBlocked("retry later", retry_after=0, details={"token": "SECRET"})
    response = error_response(error)
    assert response.status_code == 503 and response.headers["Retry-After"] == "1"
    for body in (json.loads(response.body), json.loads(sse_error_frame(error).removeprefix("data: "))):
        assert body["error"]["retry_after"] == 1 and "SECRET" not in str(body)
        assert datetime.fromisoformat(body["error"]["retry_at"]).tzinfo is not None
