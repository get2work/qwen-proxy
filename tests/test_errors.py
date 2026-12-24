import asyncio

import pytest

from qwen_proxy import errors as e


@pytest.mark.parametrize(
    ("exc", "status", "etype", "code"),
    [
        (e.InvalidRequest("n must be 1"), 400, "invalid_request_error", "invalid_request"),
        (e.ProjectError("x"), 400, "invalid_request_error", "project_error"),
        (e.ProjectNotFound("x"), 400, "invalid_request_error", "project_not_found"),
        (e.ProjectLimitReached("x"), 400, "invalid_request_error", "project_limit_reached"),
        (e.ProjectRoutingDisabled("x"), 400, "invalid_request_error", "project_routing_disabled"),
        (e.AuthError("x"), 401, "authentication_error", "invalid_api_key"),
        (e.KeyExpired("x"), 401, "authentication_error", "invalid_api_key"),
        (e.ModelUnavailable("x"), 404, "invalid_request_error", "model_not_found"),
        (e.RateLimited("x"), 429, "rate_limit_error", "rate_limit_exceeded"),
        (e.CaptchaRequired("x"), 503, "server_error", "captcha_required"),
        (e.UpstreamTimeout("x"), 504, "server_error", "upstream_timeout"),
        (e.QwenError("x"), 502, "server_error", "upstream_error"),
        (e.UpstreamRejected("x", status=400), 502, "server_error", "upstream_error"),
        (e.WafBlocked("x"), 502, "server_error", "upstream_error"),
        (e.EmptyReply("x"), 502, "server_error", "upstream_error"),
        (e.ConnectionLost("x"), 502, "server_error", "upstream_error"),
        (TimeoutError(), 504, "server_error", "upstream_timeout"),
        (asyncio.TimeoutError(), 504, "server_error", "upstream_timeout"),
        (ConnectionResetError("reset"), 502, "server_error", "upstream_error"),
        (ValueError("oops"), 500, "server_error", "internal_error"),
    ],
)
def test_classify_table(exc, status, etype, code):
    info = e.classify(exc)
    assert (info.http_status, info.error_type, info.code) == (status, etype, code)
    assert info.is_bug == (status == 500)


def test_body_shape_and_message():
    info = e.classify(e.RateLimited("slow down", status=429))
    assert info.body() == {"error": {"message": "slow down", "type": "rate_limit_error", "code": "rate_limit_exceeded"}}


@pytest.mark.parametrize(("at", "said"), [(1_800_000_000.0, e.iso_time(1_800_000_000.0)), (None, None)])
def test_a_limit_says_when_it_is_over_or_null(at, said):
    for exc in (e.QuotaExhausted("x", recovers_at=at), e.UploadQuotaExhausted("x", recovers_at=at),
                e.ModelQuotaExhausted("x", model="m", recovers_at=at)):
        assert e.classify(exc).body()["error"]["recovers_at"] == said


def test_empty_message_falls_back_to_class_name():
    assert e.classify(e.CaptchaRequired()).message == "CaptchaRequired"


def test_aiohttp_errors_are_upstream():
    aiohttp = pytest.importorskip("aiohttp")
    assert e.classify(aiohttp.ClientPayloadError("cut")).code == "upstream_error"


def test_upstream_status_and_details_kept():
    exc = e.UpstreamRejected("Bad_Request", status=400, details={"code": "Bad_Request"})
    assert exc.status == 400 and exc.details == {"code": "Bad_Request"}


def test_config_error_is_not_an_http_error():
    assert not issubclass(e.ConfigError, e.QwenError)
    assert e.classify(e.ConfigError("bad")).http_status == 500
