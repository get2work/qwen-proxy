import json
import logging

from qwen_proxy.errors import CaptchaRequired, ProjectRoutingDisabled
from qwen_proxy.server.errors import error_response, sse_error_frame


def test_error_response_uses_classify():
    response = error_response(ProjectRoutingDisabled("routing is off"))
    assert response.status_code == 400
    assert json.loads(response.body) == {
        "error": {"message": "routing is off", "type": "invalid_request_error", "code": "project_routing_disabled"},
    }


def test_sse_error_frame_is_one_data_frame():
    frame = sse_error_frame(CaptchaRequired("solve it"))
    assert frame.startswith("data: ") and frame.endswith("\n\n") and frame.count("\n\n") == 1
    assert json.loads(frame[len("data: "):]) == {
        "error": {"message": "solve it", "type": "server_error", "code": "captcha_required"},
    }


def test_bugs_are_logged_as_one_error_line(caplog):
    with caplog.at_level(logging.ERROR, logger="qwen_proxy.server"):
        response = error_response(KeyError("x"))
    assert response.status_code == 500
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1 and errors[0].exc_info is None
