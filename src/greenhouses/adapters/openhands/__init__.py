"""The OpenHands executor: one conversation per run over its HTTP API.

It implements the executor port with four operations: ``start`` creates a
conversation and returns its id, ``poll`` maps the conversation status onto the
executor contract, ``result`` returns the agent's final message unchanged, and
``stop`` interrupts the conversation. Every call goes through
``greenhouses.adapters.http`` with a bounded timeout.

The adapter declares the ``network`` capability. Its API key is a supervisor
credential sent only in the ``X-Session-API-Key`` header; the conversation message
carries the work-item snapshot and the role's instructions and nothing else.
Model credentials are configured inside OpenHands: ``start`` launches the
server's active agent profile rather than sending model settings from Greenhouses.
"""

from __future__ import annotations

import json
import math
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import PurePosixPath
from typing import Final, Protocol
from urllib.parse import quote, urlsplit, urlunsplit

from greenhouses.adapters import http
from greenhouses.core import ExecutionError, ExecutionRequest, ExecutorStatus, SecretValue

# The OpenHands agent-server version this adapter targets; its pinned OpenAPI
# document lives in tests/fixtures/openhands/openapi.json.
OPENHANDS_API_VERSION: Final = "1.73.1"
OPENHANDS_API_PATH: Final = "/api"
OPENHANDS_SESSION_HEADER: Final = "X-Session-API-Key"
NETWORK_CAPABILITY: Final = "network"
DEFAULT_POLL_INTERVAL: Final = 1.0
DEFAULT_WORKSPACE_DIR: Final = "/workspace"

# ConversationExecutionStatus from the 1.73.1 OpenAPI document. The mapping is
# explicit so a new or unknown server status fails closed instead of looking like
# a terminal outcome.
_STATUSES: Final[dict[str, ExecutorStatus]] = {
    "idle": ExecutorStatus.RUNNING,
    "running": ExecutorStatus.RUNNING,
    "paused": ExecutorStatus.STOPPED,
    "waiting_for_confirmation": ExecutorStatus.RUNNING,
    "finished": ExecutorStatus.SUCCEEDED,
    "error": ExecutorStatus.FAILED,
    "stuck": ExecutorStatus.FAILED,
    "deleting": ExecutorStatus.STOPPED,
}


class HttpResponse(Protocol):
    """The response shape the adapter consumes from the HTTP owner."""

    @property
    def status(self) -> int: ...

    @property
    def body(self) -> bytes: ...

    @property
    def headers(self) -> Mapping[str, str]: ...


class HttpRequest(Protocol):
    """One HTTP request callable, with a mandatory timeout."""

    def __call__(
        self,
        method: str,
        url: str,
        *,
        timeout: float,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
    ) -> HttpResponse: ...


def _api_root(url: str) -> str:
    """Return the base URL with the API path applied once."""
    if "?" in url or "#" in url:
        raise ValueError("the OpenHands URL must not have a query or fragment")
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise ValueError("the OpenHands URL must be an http or https URL")
    path = parts.path.rstrip("/")
    versioned = f"{OPENHANDS_API_PATH}/v1"
    if path.endswith(versioned):
        path = path[: -len("/v1")]
    if not path.endswith(OPENHANDS_API_PATH):
        path = f"{path}{OPENHANDS_API_PATH}"
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def _initial_message(request: ExecutionRequest) -> dict[str, object]:
    """Compose the one message the conversation receives: instructions and snapshot."""
    snapshot = json.dumps(dict(request.snapshot), sort_keys=True, ensure_ascii=False, indent=2)
    text = f"{request.instructions}\n\nWork item snapshot (JSON):\n{snapshot}"
    return {"role": "user", "content": [{"type": "text", "text": text}]}


def _workspace_dir(value: str) -> str:
    if not isinstance(value, str) or not value or not PurePosixPath(value).is_absolute():
        raise ValueError("the OpenHands workspace directory must be an absolute path")
    return value


def _payload(
    message: Mapping[str, object],
    profile_id: str,
    workspace_dir: str = DEFAULT_WORKSPACE_DIR,
) -> dict[str, object]:
    return {
        "workspace": {"working_dir": _workspace_dir(workspace_dir)},
        "agent_profile_id": profile_id,
        "initial_message": dict(message),
    }


def _request_texts(request: ExecutionRequest, payload: str) -> tuple[str, ...]:
    return (
        payload,
        *request.snapshot.keys(),
        *request.snapshot.values(),
        request.instructions,
    )


def _contains_material(text: str, forbidden: Sequence[str]) -> bool:
    return any(value and value in text for value in forbidden)


def _check_request(request: ExecutionRequest, payload: str, forbidden: Sequence[str]) -> None:
    if any(_contains_material(text, forbidden) for text in _request_texts(request, payload)):
        raise ExecutionError("the OpenHands conversation payload contains credential material")


def _object(document: object) -> Mapping[str, object]:
    if not isinstance(document, Mapping):
        raise ExecutionError("OpenHands returned a non-object response")
    return document


def _conversation_id(document: object) -> str:
    obj = _object(document)
    value = obj.get("id")
    if not isinstance(value, str) or not value:
        raise ExecutionError("OpenHands response misses the conversation id")
    return value


def _status_text(document: object) -> str:
    obj = _object(document)
    value = obj.get("execution_status")
    if not isinstance(value, str):
        raise ExecutionError("OpenHands response misses the conversation status (execution_status)")
    return value.strip().casefold()


def _map_status(text: str) -> ExecutorStatus:
    mapped = _STATUSES.get(text)
    if mapped is None:
        raise ExecutionError(f"OpenHands returned the unknown conversation status {text!r}")
    return mapped


def _result_text(document: object) -> str:
    obj = _object(document)
    value = obj.get("response")
    if not isinstance(value, str):
        raise ExecutionError("OpenHands returned no agent final message")
    return value


class OpenHandsExecutor:
    """Runs one OpenHands conversation per execution through the HTTP owner."""

    poll_interval: float = DEFAULT_POLL_INTERVAL

    def __init__(  # noqa: PLR0913 - the keyword arguments are independent executor options
        self,
        url: str,
        api_key: SecretValue,
        *,
        timeout: float = http.DEFAULT_TIMEOUT,
        request: HttpRequest | None = None,
        forbidden_values: Sequence[str] = (),
        sleep: Callable[[float], None] | None = None,
        workspace_dir: str = DEFAULT_WORKSPACE_DIR,
    ) -> None:
        if not url:
            raise ValueError("the OpenHands URL must not be empty")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("the OpenHands timeout must be finite and positive")
        if not math.isfinite(self.poll_interval) or self.poll_interval < 0:
            raise ValueError("the OpenHands poll interval must be finite and non-negative")
        self._api_root = _api_root(url)
        self._api_key = api_key
        self._timeout = timeout
        self._workspace_dir = _workspace_dir(workspace_dir)
        self._request = request
        self._forbidden_values = tuple(forbidden_values)
        self._sleep = time.sleep if sleep is None else sleep

    def capabilities(self) -> frozenset[str]:
        return frozenset({NETWORK_CAPABILITY})

    def _caller(self) -> HttpRequest:
        return http.request if self._request is None else self._request

    def _headers(self, *, body: bool) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            OPENHANDS_SESSION_HEADER: self._api_key.reveal(),
            "User-Agent": "greenhouses",
        }
        if body:
            headers["Content-Type"] = "application/json"
        return headers

    def _send(
        self, method: str, url: str, *, body: Mapping[str, object] | None = None
    ) -> HttpResponse:
        encoded = (
            None
            if body is None
            else json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
        )
        response = self._caller()(
            method,
            url,
            timeout=self._timeout,
            headers=self._headers(body=body is not None),
            body=encoded,
        )
        if not 200 <= response.status < 300:
            raise ExecutionError(f"OpenHands returned status {response.status} for {method} {url}")
        return response

    def _json(self, response: HttpResponse) -> object:
        try:
            return json.loads(response.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ExecutionError("OpenHands returned a response that is not JSON") from error

    def _conversation_url(self, handle: str, suffix: str = "") -> str:
        return f"{self._api_root}/conversations/{quote(handle, safe='')}{suffix}"

    def _active_profile_id(self) -> str:
        response = self._send("GET", f"{self._api_root}/agent-profiles")
        document = _object(self._json(response))
        active = document.get("active_agent_profile_id")
        if not isinstance(active, str) or not active:
            raise ExecutionError("OpenHands has no active agent profile")
        return active

    def start(self, request: ExecutionRequest) -> str:
        message = _initial_message(request)
        serialized = json.dumps(message, sort_keys=True, separators=(",", ":"))
        _check_request(request, serialized, self._forbidden_values)
        payload = _payload(message, self._active_profile_id(), self._workspace_dir)
        response = self._send("POST", f"{self._api_root}/conversations", body=payload)
        return _conversation_id(self._json(response))

    def poll(self, handle: str) -> ExecutorStatus:
        response = self._send("GET", self._conversation_url(handle))
        status = _map_status(_status_text(self._json(response)))
        if status is ExecutorStatus.RUNNING and self.poll_interval > 0:
            self._sleep(self.poll_interval)
        return status

    def result(self, handle: str) -> str:
        response = self._send("GET", self._conversation_url(handle, "/agent_final_response"))
        return _result_text(self._json(response))

    def stop(self, handle: str) -> None:
        try:
            self._send("POST", self._conversation_url(handle, "/interrupt"))
        except Exception as error:
            raise ExecutionError("the OpenHands conversation could not be stopped") from error
