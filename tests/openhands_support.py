"""Offline OpenHands HTTP fixture replay and a deterministic fake server."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, Final
from urllib.parse import urlsplit

from triage_support import make_config

from greenhouses.adapters.openhands import DEFAULT_WORKSPACE_DIR
from greenhouses.cli import TriageConfig
from greenhouses.fakes import FakeGitHub, FakeHttpResponse, triage_artifact_text

FIXTURES: Final = Path(__file__).parent / "fixtures" / "openhands"
OPENAPI: Final = FIXTURES / "openapi.json"
OPENHANDS_URL: Final = "https://openhands.test"
OPENHANDS_KEY: Final = "openhands-api-key-material-123"
PROFILE_ID: Final = "c5dbb982-9880-49f5-bf7c-be0b68571435"
CONVERSATION_ID: Final = "915e6fc9-b732-4d99-9da8-fb806410230e"
_API_PREFIX: Final = "/api/conversations"
_PROFILES_PATH: Final = "/api/agent-profiles"


def fixture(name: str) -> dict[str, Any]:
    document: dict[str, Any] = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    return document


def all_fixtures() -> list[Path]:
    return [path for path in sorted(FIXTURES.glob("*.json")) if path.name != OPENAPI.name]


def _lower_headers(headers: Mapping[str, str] | None) -> dict[str, str]:
    return {key.lower(): value for key, value in (headers or {}).items()}


def _normalized_headers(headers: Mapping[str, str] | None) -> dict[str, str]:
    normalized = _lower_headers(headers)
    for credential in ("authorization", "x-session-api-key"):
        if credential in normalized:
            normalized[credential] = "***"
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
        statuses: Sequence[str] = ("running", "finished"),
        result_message: str | None = None,
        result_events: Sequence[Mapping[str, object]] | None = None,
        stop_status: int = 200,
        timeout_on: str | None = None,
        workspace_dir: str = DEFAULT_WORKSPACE_DIR,
    ) -> None:
        self._statuses = list(statuses)
        self._polls = 0
        self._result_message = result_message
        if result_message is None and result_events is not None:
            for event in reversed(result_events):
                message = event.get("message")
                if event.get("source") in {"agent", "assistant"} and isinstance(message, str):
                    self._result_message = message
                    break
        self._stop_status = stop_status
        self._timeout_on = timeout_on
        self._workspace_dir = workspace_dir
        self.calls: list[dict[str, Any]] = []
        self.stops = 0
        self._snapshot: dict[str, str] = {}
        self._start_id = CONVERSATION_ID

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

    def _message_text(self, document: Mapping[str, object]) -> str:
        initial = document["initial_message"]
        assert isinstance(initial, Mapping)
        content = initial["content"]
        assert isinstance(content, list)
        block = content[0]
        assert isinstance(block, Mapping)
        text = block["text"]
        assert isinstance(text, str)
        return text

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
        if method == "GET" and path == _PROFILES_PATH:
            self._fail_if_timeout("profile")
            return self._json(
                200,
                {
                    "profiles": [
                        {
                            "id": PROFILE_ID,
                            "name": "default",
                            "agent_kind": "openhands",
                            "revision": 0,
                        }
                    ],
                    "active_agent_profile_id": PROFILE_ID,
                },
            )
        if method == "POST" and path == _API_PREFIX:
            self._fail_if_timeout("start")
            document = json.loads((body or b"{}").decode("utf-8"))
            assert isinstance(document, Mapping)
            assert document["agent_profile_id"] == PROFILE_ID
            assert document["workspace"] == {"working_dir": self._workspace_dir}
            message = self._message_text(document)
            snapshot_text = message.split("Work item snapshot (JSON):\n", 1)[1]
            self._snapshot = json.loads(snapshot_text)
            return self._json(201, {"id": self._start_id, "execution_status": "idle"})
        if path == f"{_API_PREFIX}/{self._start_id}":
            self._fail_if_timeout("poll")
            status = self._statuses[min(self._polls, len(self._statuses) - 1)]
            self._polls += 1
            return self._json(200, {"id": self._start_id, "execution_status": status})
        if path == f"{_API_PREFIX}/{self._start_id}/agent_final_response":
            self._fail_if_timeout("result")
            message = (
                self._default_result() if self._result_message is None else self._result_message
            )
            return self._json(200, {"response": message})
        if path == f"{_API_PREFIX}/{self._start_id}/interrupt":
            self.stops += 1
            self._fail_if_timeout("stop")
            if self._stop_status == 200:
                return self._json(200, {"success": True})
            return self._json(self._stop_status, {"detail": "stop failed"})
        return self._json(404, {"detail": "Not Found"})

    def _json(self, status: int, document: object) -> FakeHttpResponse:
        return FakeHttpResponse(status, json.dumps(document).encode("utf-8"), {})

    def sent(self, operation: str) -> dict[str, Any]:
        """Return the last recorded call for ``operation``."""
        paths = {
            "profile": _PROFILES_PATH,
            "start": _API_PREFIX,
            "poll": f"{_API_PREFIX}/{self._start_id}",
            "result": f"{_API_PREFIX}/{self._start_id}/agent_final_response",
            "stop": f"{_API_PREFIX}/{self._start_id}/interrupt",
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
    workspace_dir: str | None = None,
) -> TriageConfig:
    key_path = tmp_path / "openhands.key"
    key_path.write_text(api_key + "\n", encoding="utf-8")
    base = make_config(tmp_path, fake, timeout=timeout)
    return replace(
        base,
        executor="openhands",
        openhands_url=OPENHANDS_URL,
        openhands_api_key_path=str(key_path),
        openhands_workspace_dir=workspace_dir,
    )
