"""The HTTP owner: one request, a mandatory timeout, no retry."""

from __future__ import annotations

import io
import urllib.error
import urllib.request
from email.message import Message
from typing import Any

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


class _FakeOpener:
    def __init__(self, result: _FakeResponse | Exception) -> None:
        self._result = result
        self.calls: list[tuple[urllib.request.Request, float]] = []

    def open(self, request: urllib.request.Request, timeout: float) -> _FakeResponse:
        self.calls.append((request, timeout))
        if isinstance(self._result, Exception):
            raise self._result
        return self._result


class _RawResponse:
    def __init__(self, status: int, body: bytes, headers: Message) -> None:
        self.status = status
        self.code = status
        self.msg = "response"
        self._body = body
        self._headers = headers

    def getcode(self) -> int:
        return self.status

    def info(self) -> Message:
        return self._headers

    def read(self, _amount: int | None = None) -> bytes:
        return self._body

    def close(self) -> None:
        return None


class _RedirectingServer(urllib.request.BaseHandler):
    handler_order = 100

    def __init__(self, location: str) -> None:
        self.location = location
        self.calls: list[tuple[str, dict[str, str]]] = []

    def https_open(self, request: urllib.request.Request) -> _RawResponse:
        self.calls.append(
            (
                request.full_url,
                {key.lower(): value for key, value in request.header_items()},
            )
        )
        headers = Message()
        headers["Content-Type"] = "application/json"
        headers["Location"] = self.location
        return _RawResponse(302, b"", headers)


def test_request_passes_timeout_headers_and_body(monkeypatch: pytest.MonkeyPatch) -> None:
    opener = _FakeOpener(_FakeResponse(201, b'{"ok":true}', {"Content-Type": "application/json"}))
    monkeypatch.setattr(http, "_opener", lambda: opener)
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
    assert len(opener.calls) == 1
    request, timeout = opener.calls[0]
    assert request.get_method() == "POST"
    assert request.full_url == "https://example.test/resource"
    assert request.header_items() == [("Accept", "application/json")]
    assert request.data == b"{}"
    assert timeout == 12.5


def test_request_without_headers_or_body(monkeypatch: pytest.MonkeyPatch) -> None:
    opener = _FakeOpener(_FakeResponse(200, b"", {}))
    monkeypatch.setattr(http, "_opener", lambda: opener)
    response = http.request("GET", "https://example.test/", timeout=1.0)
    assert response.status == 200
    assert response.body == b""
    assert response.headers == {}
    assert opener.calls[0][0].data is None
    assert opener.calls[0][1] == 1.0


def test_http_error_is_returned_as_a_response(monkeypatch: pytest.MonkeyPatch) -> None:
    headers = Message()
    headers["Content-Type"] = "application/json"
    error = urllib.error.HTTPError(
        "https://example.test/missing",
        404,
        "not found",
        headers,
        io.BytesIO(b'{"message":"missing"}'),
    )
    monkeypatch.setattr(http, "_opener", lambda: _FakeOpener(error))
    response = http.request("GET", "https://example.test/missing", timeout=2.0)
    assert response.status == 404
    assert response.body == b'{"message":"missing"}'
    assert response.headers["content-type"] == "application/json"


def test_request_refuses_a_cross_origin_redirect_without_forwarding_authorization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _RedirectingServer("https://evil.example/steal")
    real_build_opener = urllib.request.build_opener

    def build_opener(*handlers: Any) -> urllib.request.OpenerDirector:
        return real_build_opener(*handlers, server)

    monkeypatch.setattr(urllib.request, "build_opener", build_opener)
    response = http.request(
        "GET",
        "https://api.github.com/repos/owner/repo/issues",
        timeout=3.0,
        headers={"Authorization": "Bearer installation-token"},
    )
    assert response.status == 302
    assert response.headers["location"] == "https://evil.example/steal"
    assert [url for url, _ in server.calls] == ["https://api.github.com/repos/owner/repo/issues"]
    assert server.calls[0][1]["authorization"] == "Bearer installation-token"
    assert all("evil.example" not in url for url, _ in server.calls)


@pytest.mark.parametrize("timeout", [0.0, -1.0, float("nan"), float("inf")])
def test_request_rejects_an_invalid_timeout(timeout: float) -> None:
    with pytest.raises(ValueError, match="timeout"):
        http.request("GET", "https://example.test/", timeout=timeout)
