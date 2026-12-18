"""The HTTP owner: one request, a mandatory timeout, no retry."""

from __future__ import annotations

import io
import urllib.error
import urllib.request
from email.message import Message

import pytest

from greenhouses.adapters import http


class _FakeResponse:
    def __init__(self, status: int, body: bytes, headers: dict[str, str]) -> None:
        self.status = status
        self._body = body
        self.headers = headers

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def read(self) -> bytes:
        return self._body


def test_request_passes_timeout_headers_and_body(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, str, dict[str, str], object, float]] = []

    def fake_urlopen(request: urllib.request.Request, timeout: float) -> _FakeResponse:
        seen.append(
            (
                request.get_method(),
                request.full_url,
                dict(request.header_items()),
                request.data,
                timeout,
            )
        )
        return _FakeResponse(201, b'{"ok":true}', {"Content-Type": "application/json"})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    response = http.request(
        "POST",
        "https://example.test/resource",
        timeout=12.5,
        headers={"Accept": "application/json"},
        body=b"{}",
    )
    assert response.status == 201
    assert response.body == b'{"ok":true}'
    assert response.headers == {"content-type": "application/json"}
    assert len(seen) == 1
    method, url, headers, body, timeout = seen[0]
    assert method == "POST"
    assert url == "https://example.test/resource"
    assert headers["Accept"] == "application/json"
    assert body == b"{}"
    assert timeout == 12.5


def test_request_without_headers_or_body(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_urlopen(request: urllib.request.Request, timeout: float) -> _FakeResponse:
        assert request.data is None
        assert timeout == 1.0
        return _FakeResponse(200, b"", {})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    response = http.request("GET", "https://example.test/", timeout=1.0)
    assert response.status == 200
    assert response.body == b""
    assert response.headers == {}


def test_http_error_is_returned_as_a_response(monkeypatch: pytest.MonkeyPatch) -> None:
    headers = Message()
    headers["Content-Type"] = "application/json"

    def fake_urlopen(request: urllib.request.Request, timeout: float) -> _FakeResponse:
        raise urllib.error.HTTPError(
            "https://example.test/missing",
            404,
            "not found",
            headers,
            io.BytesIO(b'{"message":"missing"}'),
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    response = http.request("GET", "https://example.test/missing", timeout=2.0)
    assert response.status == 404
    assert response.body == b'{"message":"missing"}'
    assert response.headers["content-type"] == "application/json"


@pytest.mark.parametrize("timeout", [0.0, -1.0, float("nan"), float("inf")])
def test_request_rejects_an_invalid_timeout(timeout: float) -> None:
    with pytest.raises(ValueError, match="timeout"):
        http.request("GET", "https://example.test/", timeout=timeout)
