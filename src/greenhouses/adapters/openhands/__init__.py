"""The OpenHands executor: one conversation per run over its HTTP API.

It implements the executor port with four operations: ``start`` creates a
conversation and returns its id, ``poll`` maps the conversation status onto the
executor contract, ``result`` returns the agent's final message unchanged, and
``stop`` stops the conversation. Every call goes through
``greenhouses.adapters.http`` with a bounded timeout.

The adapter declares the ``network`` capability. Its API key is a supervisor
credential used only in the HTTP Authorization header; the conversation message
carries the work-item snapshot and the role's instructions and nothing else.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from typing import Final, Protocol
from urllib.parse import quote, urlsplit, urlunsplit

from greenhouses.adapters import http
from greenhouses.core import ExecutionError, ExecutionRequest, ExecutorStatus, SecretValue

OPENHANDS_API_VERSION: Final = "v1"
API_VERSION: Final = OPENHANDS_API_VERSION
NETWORK_CAPABILITY: Final = "network"

_STATUSES: Final[dict[str, ExecutorStatus]] = {
    "running": ExecutorStatus.RUNNING,
    "pending": ExecutorStatus.RUNNING,
    "starting": ExecutorStatus.RUNNING,
    "in progress": ExecutorStatus.RUNNING,
    "in_progress": ExecutorStatus.RUNNING,
    "succeeded": ExecutorStatus.SUCCEEDED,
    "success": ExecutorStatus.SUCCEEDED,
    "completed": ExecutorStatus.SUCCEEDED,
    "complete": ExecutorStatus.SUCCEEDED,
    "finished": ExecutorStatus.SUCCEEDED,
    "failed": ExecutorStatus.FAILED,
    "error": ExecutorStatus.FAILED,
    "errored": ExecutorStatus.FAILED,
    "stopped": ExecutorStatus.STOPPED,
    "stopping": ExecutorStatus.STOPPED,
    "cancelled": ExecutorStatus.STOPPED,
    "canceled": ExecutorStatus.STOPPED,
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
    """Return the base URL with the versioned API path applied once."""
    if "?" in url or "#" in url:
        raise ValueError("the OpenHands URL must not have a query or fragment")
    parts = urlsplit(url)
    path = parts.path.rstrip("/")
    suffix = f"/api/{OPENHANDS_API_VERSION}"
    if path.endswith(suffix):
        root = path
    elif path.endswith("/api"):
        root = f"{path}/{OPENHANDS_API_VERSION}"
    else:
        root = f"{path}{suffix}"
    return urlunsplit((parts.scheme, parts.netloc, root, "", ""))


def _initial_message(request: ExecutionRequest) -> str:
    """Compose the one message the conversation receives: instructions and snapshot."""
    snapshot = json.dumps(dict(request.snapshot), sort_keys=True, ensure_ascii=False, indent=2)
    return f"{request.instructions}\n\nWork item snapshot (JSON):\n{snapshot}"


def _payload(request: ExecutionRequest) -> dict[str, str]:
    return {"initial_user_msg": _initial_message(request)}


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


def _conversation_document(document: object) -> Mapping[str, object]:
    obj = _object(document)
    nested = obj.get("conversation")
    return _object(nested) if isinstance(nested, Mapping) else obj


def _conversation_id(document: object) -> str:
    obj = _conversation_document(document)
    value = obj.get("id")
    if value is None:
        value = obj.get("conversation_id")
    if value is None or isinstance(value, (dict, list)):
        raise ExecutionError("OpenHands response misses the conversation id")
    return str(value)


def _status_text(document: object) -> str:
    obj = _conversation_document(document)
    value = obj.get("status")
    if not isinstance(value, str):
        raise ExecutionError("OpenHands response misses the conversation status")
    return value.strip().casefold()


def _map_status(text: str) -> ExecutorStatus:
    mapped = _STATUSES.get(text)
    if mapped is None:
        raise ExecutionError(f"OpenHands returned the unknown conversation status {text!r}")
    return mapped


def _text_block(item: object) -> str | None:
    if isinstance(item, str):
        return item
    if isinstance(item, Mapping):
        text = item.get("text")
        if isinstance(text, str):
            return text
    return None


def _text_of(value: object) -> str | None:
    if isinstance(value, str):
        return value
    if isinstance(value, Mapping):
        forwarded = value.get("content")
        if forwarded is None:
            forwarded = value.get("message")
        return _text_of(forwarded)
    if isinstance(value, list):
        parts = [part for item in value if (part := _text_block(item)) is not None]
        return "\n".join(parts) if parts else None
    return None


def _event_message(event: object) -> str | None:
    if not isinstance(event, Mapping):
        return None
    source = event.get("source")
    if source is None:
        source = event.get("role")
    if not isinstance(source, str) or source.casefold() not in {"agent", "assistant"}:
        return None
    for key in ("message", "llm_message", "content", "args"):
        text = _text_of(event.get(key))
        if text:
            return text
    return None


def _event_list(document: object) -> list[object]:
    if isinstance(document, list):
        return document
    obj = _object(document)
    for key in ("events", "items", "data"):
        events = obj.get(key)
        if isinstance(events, list):
            return events
    raise ExecutionError("OpenHands returned no conversation events")


def _result_text(document: object) -> str:
    if isinstance(document, Mapping):
        for key in ("final_message", "result"):
            value = document.get(key)
            if isinstance(value, str):
                return value
    for event in reversed(_event_list(document)):
        text = _event_message(event)
        if text is not None:
            return text
    raise ExecutionError("OpenHands returned no agent final message")


class OpenHandsExecutor:
    """Runs one OpenHands conversation per execution through the HTTP owner."""

    def __init__(
        self,
        url: str,
        api_key: SecretValue,
        *,
        timeout: float = http.DEFAULT_TIMEOUT,
        request: HttpRequest | None = None,
        forbidden_values: Sequence[str] = (),
    ) -> None:
        if not url:
            raise ValueError("the OpenHands URL must not be empty")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("the OpenHands timeout must be finite and positive")
        self._api_root = _api_root(url)
        self._api_key = api_key
        self._timeout = timeout
        self._request = request
        self._forbidden_values = tuple(forbidden_values)

    def capabilities(self) -> frozenset[str]:
        return frozenset({NETWORK_CAPABILITY})

    def _caller(self) -> HttpRequest:
        return http.request if self._request is None else self._request

    def _headers(self, *, body: bool) -> dict[str, str]:
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {self._api_key.reveal()}",
            "User-Agent": "greenhouses",
            "X-OpenHands-API-Version": OPENHANDS_API_VERSION,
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

    def start(self, request: ExecutionRequest) -> str:
        payload = _payload(request)
        serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        _check_request(request, serialized, self._forbidden_values)
        response = self._send("POST", f"{self._api_root}/conversations", body=payload)
        return _conversation_id(self._json(response))

    def poll(self, handle: str) -> ExecutorStatus:
        response = self._send("GET", self._conversation_url(handle))
        return _map_status(_status_text(self._json(response)))

    def result(self, handle: str) -> str:
        response = self._send("GET", self._conversation_url(handle, "/events"))
        return _result_text(self._json(response))

    def stop(self, handle: str) -> None:
        try:
            self._send("POST", self._conversation_url(handle, "/stop"))
        except Exception as error:
            raise ExecutionError("the OpenHands conversation could not be stopped") from error
