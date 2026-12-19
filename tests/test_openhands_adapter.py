"""The OpenHands executor adapter: fixtures, parsing, errors and credentials."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

import pytest
from openhands_support import (
    OPENHANDS_KEY,
    OPENHANDS_URL,
    FakeOpenHands,
    ReplayTransport,
)

from greenhouses.adapters import http
from greenhouses.adapters.openhands import (
    API_VERSION,
    NETWORK_CAPABILITY,
    OPENHANDS_API_VERSION,
    OpenHandsExecutor,
    _api_root,
    _conversation_document,
    _conversation_id,
    _event_list,
    _event_message,
    _map_status,
    _result_text,
    _status_text,
    _text_of,
)
from greenhouses.core import (
    ExecutionError,
    ExecutionRequest,
    ExecutorStatus,
    checked_secret,
)
from greenhouses.fakes import FakeHttpResponse, triage_artifact_text
from greenhouses.roles.triage import instructions

_SNAPSHOT = {
    "title": "Triage me",
    "state": "open",
    "labels": "agent-ready",
    "body": "The issue body.",
    "ref": "7",
    "revision": "rev-7",
}


def _request(snapshot: Mapping[str, str] | None = None) -> ExecutionRequest:
    return ExecutionRequest(
        snapshot=_SNAPSHOT if snapshot is None else snapshot,
        instructions=instructions(),
        environment={"SHOULD_NOT_BE_SENT": "value"},
        arguments=("--not-sent",),
    )


def _executor(
    transport: Any = None,
    *,
    url: str = OPENHANDS_URL,
    timeout: float = 12.5,
    forbidden: Sequence[str] = (),
) -> OpenHandsExecutor:
    return OpenHandsExecutor(
        url,
        checked_secret(OPENHANDS_KEY),
        timeout=timeout,
        request=transport,
        forbidden_values=forbidden,
    )


class _SequenceTransport:
    """Returns fixed responses in order and records each call."""

    def __init__(self, responses: Sequence[FakeHttpResponse]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def __call__(
        self,
        method: str,
        url: str,
        *,
        timeout: float,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
    ) -> FakeHttpResponse:
        self.calls.append({"method": method, "url": url, "timeout": timeout, "body": body})
        return self._responses.pop(0)


def _json_response(document: object, status: int = 200) -> FakeHttpResponse:
    return FakeHttpResponse(status, json.dumps(document).encode("utf-8"), {})


def test_recorded_fixtures_replay_start_poll_result_and_stop() -> None:
    transport = ReplayTransport(
        [
            "start.json",
            "poll_running.json",
            "poll_succeeded.json",
            "poll_failed.json",
            "poll_stopped.json",
            "result.json",
            "stop.json",
        ]
    )
    executor = _executor(transport)
    assert executor.capabilities() == frozenset({NETWORK_CAPABILITY})
    assert OPENHANDS_API_VERSION == API_VERSION == "v1"

    handle = executor.start(_request())
    assert handle == "conv-7"
    assert executor.poll(handle) is ExecutorStatus.RUNNING
    assert executor.poll(handle) is ExecutorStatus.SUCCEEDED
    assert executor.poll(handle) is ExecutorStatus.FAILED
    assert executor.poll(handle) is ExecutorStatus.STOPPED
    text = executor.result(handle)
    assert text == triage_artifact_text("7", "rev-7", "Triage comment for issue 7.")
    executor.stop(handle)

    assert len(transport.calls) == 7
    assert all(timeout == 12.5 for *_, timeout in transport.calls)


def test_start_sends_only_snapshot_and_instructions_with_api_key_in_header() -> None:
    fake = FakeOpenHands()
    executor = _executor(fake)
    handle = executor.start(_request())
    assert handle == "conv-1"
    call = fake.sent("start")
    assert call["headers"]["authorization"] == f"Bearer {OPENHANDS_KEY}"
    assert call["timeout"] == 12.5
    body = call["body"]
    assert isinstance(body, Mapping)
    assert set(body) == {"initial_user_msg"}
    message = body["initial_user_msg"]
    assert instructions() in message
    assert '"ref": "7"' in message
    assert "SHOULD_NOT_BE_SENT" not in message
    assert "--not-sent" not in message
    assert OPENHANDS_KEY not in message


@pytest.mark.parametrize(
    "url",
    [
        "https://openhands.test",
        "https://openhands.test/",
        "https://openhands.test/prefix",
        "https://openhands.test/prefix/",
        "https://openhands.test/api",
        "https://openhands.test/api/v1",
    ],
)
def test_api_root_normalizes_the_versioned_path_once(url: str) -> None:
    expected = (
        "https://openhands.test/prefix/api/v1"
        if "/prefix" in url
        else "https://openhands.test/api/v1"
    )
    assert _api_root(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "https://openhands.test?tenant=acme",
        "https://openhands.test?",
        "https://openhands.test#section",
        "https://openhands.test/api/v1?x=1#y",
    ],
)
def test_api_root_rejects_a_url_with_a_query_or_fragment(url: str) -> None:
    with pytest.raises(ValueError, match="query or fragment"):
        _api_root(url)
    with pytest.raises(ValueError, match="query or fragment"):
        _executor(FakeOpenHands(), url=url)


@pytest.mark.parametrize(
    "url",
    [
        "",
    ],
)
def test_executor_rejects_an_empty_url(url: str) -> None:
    with pytest.raises(ValueError, match="URL"):
        _executor(FakeOpenHands(), url=url)


@pytest.mark.parametrize("timeout", [0.0, -1.0, float("nan"), float("inf")])
def test_executor_rejects_an_invalid_timeout(timeout: float) -> None:
    with pytest.raises(ValueError, match="timeout"):
        _executor(FakeOpenHands(), timeout=timeout)


@pytest.mark.parametrize("forbidden", [(), ("",), ("absent-material",)])
def test_start_accepts_a_payload_without_forbidden_material(
    forbidden: Sequence[str],
) -> None:
    fake = FakeOpenHands()
    assert _executor(fake, forbidden=forbidden).start(_request()) == "conv-1"


def test_start_rejects_forbidden_material_before_any_conversation_is_created() -> None:
    fake = FakeOpenHands()
    executor = _executor(fake, forbidden=("credential-material",))
    request = _request({**_SNAPSHOT, "body": "contains credential-material"})
    with pytest.raises(ExecutionError, match="credential"):
        executor.start(request)
    assert fake.calls == []


def test_start_accepts_conversation_id_field_and_nested_conversation() -> None:
    responses = [
        _json_response({"conversation_id": 42}, 201),
        _json_response({"conversation": {"id": 43}}, 201),
    ]
    executor = _executor(_SequenceTransport(responses))
    assert executor.start(_request()) == "42"
    assert executor.start(_request()) == "43"


@pytest.mark.parametrize(
    "document",
    [
        {},
        {"id": ["not", "a", "scalar"]},
    ],
)
def test_start_rejects_a_response_without_a_valid_id(document: object) -> None:
    executor = _executor(_SequenceTransport([_json_response(document, 201)]))
    with pytest.raises(ExecutionError, match="conversation id"):
        executor.start(_request())


def test_conversation_id_rejects_a_nested_non_object() -> None:
    with pytest.raises(ExecutionError, match="conversation id"):
        _conversation_id({"conversation": "nope"})


def test_response_errors_are_failed_closed() -> None:
    transport = _SequenceTransport(
        [
            FakeHttpResponse(500, b"{}", {}),
            FakeHttpResponse(200, b"not json", {}),
            FakeHttpResponse(200, b"\xff", {}),
            _json_response([]),
        ]
    )
    executor = _executor(transport)
    with pytest.raises(ExecutionError, match="status 500"):
        executor.start(_request())
    with pytest.raises(ExecutionError, match="not JSON"):
        executor.start(_request())
    with pytest.raises(ExecutionError, match="not JSON"):
        executor.start(_request())
    with pytest.raises(ExecutionError, match="non-object"):
        executor.start(_request())


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("running", ExecutorStatus.RUNNING),
        (" Pending ", ExecutorStatus.RUNNING),
        ("starting", ExecutorStatus.RUNNING),
        ("in progress", ExecutorStatus.RUNNING),
        ("in_progress", ExecutorStatus.RUNNING),
        ("succeeded", ExecutorStatus.SUCCEEDED),
        ("success", ExecutorStatus.SUCCEEDED),
        ("completed", ExecutorStatus.SUCCEEDED),
        ("complete", ExecutorStatus.SUCCEEDED),
        ("finished", ExecutorStatus.SUCCEEDED),
        ("failed", ExecutorStatus.FAILED),
        ("error", ExecutorStatus.FAILED),
        ("errored", ExecutorStatus.FAILED),
        ("stopped", ExecutorStatus.STOPPED),
        ("stopping", ExecutorStatus.STOPPED),
        ("cancelled", ExecutorStatus.STOPPED),
        ("canceled", ExecutorStatus.STOPPED),
    ],
)
def test_poll_maps_every_status(text: str, expected: ExecutorStatus) -> None:
    assert _map_status(_status_text({"status": text})) is expected


def test_poll_handles_a_nested_conversation_status_and_unknown_status() -> None:
    transport = _SequenceTransport(
        [
            _json_response({"conversation": {"status": "SUCCEEDED"}}),
            _json_response({"status": "surprising"}),
            _json_response({"id": "conv-1"}),
        ]
    )
    executor = _executor(transport)
    assert executor.poll("conv-1") is ExecutorStatus.SUCCEEDED
    with pytest.raises(ExecutionError, match="unknown conversation status"):
        executor.poll("conv-1")
    with pytest.raises(ExecutionError, match="conversation status"):
        executor.poll("conv-1")


def test_conversation_document_flattens_a_nested_object() -> None:
    assert _conversation_document({"conversation": {"id": "x"}}) == {"id": "x"}
    with pytest.raises(ExecutionError, match="non-object"):
        _conversation_document("bad")


@pytest.mark.parametrize(
    ("document", "expected"),
    [
        ("plain", "plain"),
        ({"content": "from content"}, "from content"),
        ({"message": "from message"}, "from message"),
        ({"content": None, "message": "fallback"}, "fallback"),
        ([{"text": "first"}, {"text": "second"}], "first\nsecond"),
        (["plain", 42, {"text": "third"}], "plain\nthird"),
        ([{"text": 5}], None),
        ([], None),
        ({"content": []}, None),
        ({"content": 42}, None),
        (42, None),
    ],
)
def test_text_of_extracts_message_blocks(document: object, expected: str | None) -> None:
    assert _text_of(document) == expected


@pytest.mark.parametrize(
    ("event", "expected"),
    [
        ({"source": "agent", "message": "final"}, "final"),
        ({"source": "ASSISTANT", "message": "assistant final"}, "assistant final"),
        ({"role": "agent", "message": "role final"}, "role final"),
        ({"source": "agent", "llm_message": {"content": [{"text": "llm"}]}}, "llm"),
        ({"source": "agent", "content": [{"text": "one"}, {"text": "two"}]}, "one\ntwo"),
        ({"source": "agent", "args": {"content": "args"}}, "args"),
        ({"source": "agent", "message": "", "content": "next"}, "next"),
        ({"source": "agent", "message": ""}, None),
        ({"source": "user", "message": "not agent"}, None),
        ({"source": None, "message": "no source"}, None),
        ({"source": 7, "message": "bad source"}, None),
        ({"message": "missing source"}, None),
        ("not an object", None),
    ],
)
def test_event_message_recognizes_agent_messages_only(event: object, expected: str | None) -> None:
    assert _event_message(event) == expected


@pytest.mark.parametrize("key", ["events", "items", "data"])
def test_result_reads_every_event_list_shape(key: str) -> None:
    message = triage_artifact_text("7", "rev-7", "comment")
    assert _result_text({key: [{"source": "agent", "message": message}]}) == message


def test_result_accepts_a_list_and_rejects_missing_content() -> None:
    message = triage_artifact_text("7", "rev-7", "comment")
    assert _result_text([{"source": "agent", "message": message}]) == message
    assert _result_text({"final_message": message}) == message
    assert _result_text({"result": message}) == message
    with pytest.raises(ExecutionError, match="no conversation events"):
        _event_list({})
    with pytest.raises(ExecutionError, match="non-object"):
        _event_list("not an object")
    with pytest.raises(ExecutionError, match="no agent final message"):
        _result_text({"events": [{"source": "user", "message": "nope"}]})


def test_result_operation_returns_the_agent_final_message_unchanged() -> None:
    message = "  exact final message  "
    fake = FakeOpenHands(result_events=[{"source": "agent", "message": message}])
    assert _executor(fake).result("conv-1") == message


def test_stop_failure_reports_that_the_conversation_could_not_be_stopped() -> None:
    fake = FakeOpenHands(stop_status=500)
    with pytest.raises(ExecutionError, match="could not be stopped"):
        _executor(fake).stop("conv-1")
    assert fake.stops == 1


def test_stop_wraps_a_transport_timeout() -> None:
    fake = FakeOpenHands(timeout_on="stop")
    with pytest.raises(ExecutionError, match="could not be stopped"):
        _executor(fake).stop("conv-1")


def test_default_request_callable_is_resolved_through_the_http_owner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[str, str, float]] = []

    def fake_request(
        method: str,
        url: str,
        *,
        timeout: float,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
    ) -> FakeHttpResponse:
        seen.append((method, url, timeout))
        return _json_response({"id": "conv-1", "status": "stopped"})

    monkeypatch.setattr(http, "request", fake_request)
    executor = OpenHandsExecutor(OPENHANDS_URL, checked_secret(OPENHANDS_KEY), timeout=7.0)
    executor.stop("conv-1")
    assert seen == [("POST", "https://openhands.test/api/v1/conversations/conv-1/stop", 7.0)]
