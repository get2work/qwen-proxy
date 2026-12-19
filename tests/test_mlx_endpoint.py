"""External assistant endpoints are matched as written, without DNS or HTTP."""

import pytest

from qwen_proxy.mlx_endpoint import completion_url


@pytest.mark.parametrize("origin", [
    "http://localhost", "https://localhost:443", "http://127.0.0.1:8080", "https://127.0.0.1:1",
    "http://[::1]:65535", "https://[::1]", "HTTP://LocalHost:80",
])
@pytest.mark.parametrize("path", ["", "/", "/v1", "/v1/", "/v1/chat/completions", "/v1/chat/completions/"])
def test_completion_url(origin, path):
    assert completion_url(origin + path) == origin.lower() + "/v1/chat/completions"


@pytest.mark.parametrize("bad", [
    None, b"http://localhost", "", "localhost:8080", "//localhost", "http:/localhost", "ftp://localhost",
    "http://example.org", "http://localhost.example.org", "http://localhost.", "http://localhoſt",
    "http://0.0.0.0", "http://127.0.0.2", "http://127.1", "http://2130706433", "http://::1",
    "http://[::]", "http://[::ffff:127.0.0.1]", "http://[::1%25zone]", "http://[::1", "http://[::1]extra",
    "http://@localhost", "http://localhost@example.org", "http://user:SECRET@127.0.0.1",
    "http://localhost:", "http://localhost:0", "http://localhost:65536", "http://localhost:+1",
    "http://localhost:８０", "http://localhost:80:80", "http://localhost:abc", "http://localhost?",
    "http://localhost/v1#", "http://localhost/?token=SECRET", "http://localhost/v1/chat/completions#SECRET",
    "http://localhost//", "http://localhost/v1//", "http://localhost/V1", "http://localhost/v1/chat",
    "http://localhost/chat/completions", "http://localhost/%2fv1", "http://localhost/../v1",
    "http://localhost/v1/./chat/completions", "http://localhost\\@example.org", " http://localhost",
    "http://localhost ", "http://local\thost", "http://localhost\n", "\x00http://localhost", "http://localhost/\x7f",
])
def test_bad_url_is_refused_without_echoing_it(bad):
    with pytest.raises(ValueError) as error:
        completion_url(bad)
    assert "SECRET" not in str(error.value)
