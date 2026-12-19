"""Offline OpenHands HTTP fixture replay and a deterministic fake server."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, Final
from urllib.parse import urlsplit

from triage_support import make_config

from greenhouses.cli import TriageConfig
from greenhouses.fakes import FakeGitHub, FakeHttpResponse, triage_artifact_text

FIXTURES: Final = Path(__file__).parent / "fixtures" / "openhands"
OPENHANDS_URL: Final = "https://openhands.test"
OPENHANDS_KEY: Final = "openhands-api-key-material-123"
_API_PREFIX: Final = "/api/v1/conversations"


def fixture(name: str) -> dict[str, Any]:
    document: dict[str, Any] = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    return document


def all_fixtures() -> list[Path]:
    return sorted(FIXTURES.glob("*.json"))


def _lower_headers(headers: Mapping[str, str] | None) -> dict[str, str]:
    return {key.lower(): value for key, value in (headers or {}).items()}


def _normalized_headers(headers: Mapping[str, str] | None) -> dict[str, str]:
    normalized = _lower_headers(headers)
    if "authorization" in normalized:
        normalized["authorization"] = "***"
    return normalized


def _decode_body(body: bytes | None) -> object:
    return None if body is None else json.loads(body.decode("utf-8"))


class ReplayTransport:
    """Serves recorded responses and checks each request against its fixture."""

    def __init__(self, names: Sequence[str]) -> None:
        self._entries = [fixture(name) for name in names]
        self._used: set[int] = set()
        self.calls: list[tuple[str, str, dict[str, str], object, float]] = []

    def __call__(
        self,
        method: str,
        url: str,
        *,
        timeout: float,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
    ) -> FakeHttpResponse:
        path = urlsplit(url).path
        normalized = _normalized_headers(headers)
        decoded = _decode_body(body)
        self.calls.append((method, path, normalized, decoded, timeout))
        for index, entry in enumerate(self._entries):
            request = entry["request"]
            if index in self._used:
                continue
            if request["method"] != method or request["path"] != path:
                continue
            self._used.add(index)
            assert normalized == request["headers"]
            assert decoded == request["body"]
            response = entry["response"]
            payload = json.dumps(response["body"], sort_keys=True).encode("utf-8")
            return FakeHttpResponse(response["status"], payload, response["headers"])
        raise AssertionError(f"unexpected request {method} {path}")


class FakeOpenHands:
    """A deterministic in-memory OpenHands API for one conversation per start."""

    def __init__(
        self,
        *,
        statuses: Sequence[str] = ("running", "succeeded"),
        result_message: str | None = None,
        result_events: Sequence[Mapping[str, object]] | None = None,
        stop_status: int = 200,
        timeout_on: str | None = None,
    ) -> None:
        self._statuses = list(statuses)
        self._polls = 0
        self._result_message = result_message
        self._result_events = None if result_events is None else list(result_events)
        self._stop_status = stop_status
        self._timeout_on = timeout_on
        self.calls: list[dict[str, Any]] = []
        self.stops = 0
        self._snapshot: dict[str, str] = {}
        self._start_id = "conv-1"

    def _record(
        self,
        method: str,
        url: str,
        timeout: float,
        headers: Mapping[str, str] | None,
        body: bytes | None,
    ) -> None:
        self.calls.append(
            {
                "method": method,
                "url": url,
                "path": urlsplit(url).path,
                "timeout": timeout,
                "headers": _lower_headers(headers),
                "body": _decode_body(body),
            }
        )

    def _fail_if_timeout(self, operation: str) -> None:
        if self._timeout_on == operation:
            raise TimeoutError(f"{operation} timed out")

    def _default_result(self) -> str:
        ref = self._snapshot.get("ref", "")
        revision = self._snapshot.get("revision", "")
        return triage_artifact_text(ref, revision, f"Triage comment for issue {ref}.")

    def __call__(
        self,
        method: str,
        url: str,
        *,
        timeout: float,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
    ) -> FakeHttpResponse:
        self._record(method, url, timeout, headers, body)
        path = urlsplit(url).path
        if method == "POST" and path == _API_PREFIX:
            self._fail_if_timeout("start")
            document = json.loads((body or b"{}").decode("utf-8"))
            message = str(document["initial_user_msg"])
            snapshot_text = message.split("Work item snapshot (JSON):\n", 1)[1]
            self._snapshot = json.loads(snapshot_text)
            return self._json(201, {"id": self._start_id, "status": "running"})
        if path == f"{_API_PREFIX}/{self._start_id}":
            self._fail_if_timeout("poll")
            status = self._statuses[min(self._polls, len(self._statuses) - 1)]
            self._polls += 1
            return self._json(200, {"id": self._start_id, "status": status})
        if path == f"{_API_PREFIX}/{self._start_id}/events":
            self._fail_if_timeout("result")
            events = self._result_events
            if events is None:
                message = (
                    self._default_result() if self._result_message is None else self._result_message
                )
                events = [{"source": "agent", "message": message}]
            return self._json(200, {"events": events})
        if path == f"{_API_PREFIX}/{self._start_id}/stop":
            self.stops += 1
            self._fail_if_timeout("stop")
            return self._json(self._stop_status, {"id": self._start_id, "status": "stopped"})
        return self._json(404, {"message": "not found"})

    def _json(self, status: int, document: object) -> FakeHttpResponse:
        return FakeHttpResponse(status, json.dumps(document).encode("utf-8"), {})

    def sent(self, operation: str) -> dict[str, Any]:
        """Return the last recorded call for ``operation``."""
        paths = {
            "start": _API_PREFIX,
            "poll": f"{_API_PREFIX}/{self._start_id}",
            "result": f"{_API_PREFIX}/{self._start_id}/events",
            "stop": f"{_API_PREFIX}/{self._start_id}/stop",
        }
        matches = [call for call in self.calls if call["path"] == paths[operation]]
        assert matches, f"no {operation} call recorded"
        return matches[-1]


def combined_request(
    github: FakeGitHub, openhands: FakeOpenHands
) -> Callable[..., FakeHttpResponse]:
    """Route GitHub API calls to ``github`` and OpenHands calls to ``openhands``."""

    def request(
        method: str,
        url: str,
        *,
        timeout: float,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
    ) -> FakeHttpResponse:
        if urlsplit(url).hostname == "openhands.test":
            return openhands(method, url, timeout=timeout, headers=headers, body=body)
        return github.request(method, url, timeout=timeout, headers=headers, body=body)

    return request


def make_openhands_config(
    tmp_path: Path,
    fake: FakeGitHub,
    *,
    timeout: float = 5.0,
    api_key: str = OPENHANDS_KEY,
) -> TriageConfig:
    key_path = tmp_path / "openhands.key"
    key_path.write_text(api_key + "\n", encoding="utf-8")
    base = make_config(tmp_path, fake, timeout=timeout)
    return replace(
        base,
        executor="openhands",
        openhands_url=OPENHANDS_URL,
        openhands_api_key_path=str(key_path),
    )
