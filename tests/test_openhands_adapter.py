"""The OpenHands executor adapter: fixtures, parsing, errors and credentials."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

import pytest
from openhands_support import (
    CONVERSATION_ID,
    OPENHANDS_KEY,
    OPENHANDS_URL,
    PROFILE_ID,
    FakeOpenHands,
    ReplayTransport,
)

from greenhouses.adapters import http
from greenhouses.adapters.openhands import (
    API_VERSION,
    DEFAULT_POLL_INTERVAL,
    DEFAULT_WORKSPACE_DIR,
    NETWORK_CAPABILITY,
    OPENHANDS_API_VERSION,
    OpenHandsExecutor,
    _api_root,
    _conversation_document,
    _conversation_id,
    _event_list,
    _event_message,
    _map_status,
    _payload,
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
    sleep: Any = None,
    workspace_dir: str = DEFAULT_WORKSPACE_DIR,
) -> OpenHandsExecutor:
    return OpenHandsExecutor(
        url,
        checked_secret(OPENHANDS_KEY),
        timeout=timeout,
        request=transport,
        forbidden_values=forbidden,
        sleep=(lambda _: None) if sleep is None else sleep,
        workspace_dir=workspace_dir,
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


def _profiles(
    active: object = PROFILE_ID,
    profiles: object = None,
) -> FakeHttpResponse:
    if profiles is None:
        profiles = [{"id": PROFILE_ID, "name": "default"}]
    return _json_response({"active_agent_profile_id": active, "profiles": profiles})


def test_recorded_fixtures_replay_start_poll_result_and_stop() -> None:
    transport = ReplayTransport(
        [
            "agent_profiles.json",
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
    assert OPENHANDS_API_VERSION == API_VERSION == "1.73.1"

    handle = executor.start(_request())
    assert handle == CONVERSATION_ID
    assert executor.poll(handle) is ExecutorStatus.RUNNING
    assert executor.poll(handle) is ExecutorStatus.SUCCEEDED
    assert executor.poll(handle) is ExecutorStatus.FAILED
    assert executor.poll(handle) is ExecutorStatus.STOPPED
    text = executor.result(handle)
    assert text == triage_artifact_text("7", "rev-7", "Triage comment for issue 7.")
    executor.stop(handle)

    assert len(transport.calls) == 8
    assert all(timeout == 12.5 for *_, timeout in transport.calls)


def test_start_uses_the_configured_absolute_workspace() -> None:
    workspace = "/srv/greenhouses/workspace"
    fake = FakeOpenHands(workspace_dir=workspace)
    executor = _executor(fake, workspace_dir=workspace)
    assert executor.start(_request()) == CONVERSATION_ID
    body = fake.sent("start")["body"]
    assert isinstance(body, Mapping)
    assert body["workspace"] == {"working_dir": workspace}


@pytest.mark.parametrize("workspace", ["", ".", "./workspace", "relative/path", "../up"])
def test_relative_workspace_directory_is_rejected(workspace: str) -> None:
    with pytest.raises(ValueError, match="absolute path"):
        _executor(FakeOpenHands(), workspace_dir=workspace)


@pytest.mark.parametrize("workspace", ["", ".", "relative/path"])
def test_payload_rejects_a_relative_workspace_directory(workspace: str) -> None:
    with pytest.raises(ValueError, match="absolute path"):
        _payload({"role": "user"}, PROFILE_ID, workspace)


def test_start_sends_only_snapshot_and_instructions_with_api_key_in_header() -> None:
    fake = FakeOpenHands()
    executor = _executor(fake)
    handle = executor.start(_request())
    assert handle == CONVERSATION_ID
    profile_call = fake.sent("profile")
    assert profile_call["headers"]["x-session-api-key"] == OPENHANDS_KEY
    assert "authorization" not in profile_call["headers"]
    call = fake.sent("start")
    assert call["headers"]["x-session-api-key"] == OPENHANDS_KEY
    assert "authorization" not in call["headers"]
    assert call["timeout"] == 12.5
    body = call["body"]
    assert isinstance(body, Mapping)
    assert set(body) == {"workspace", "agent_profile_id", "initial_message"}
    assert body["workspace"] == {"working_dir": DEFAULT_WORKSPACE_DIR}
    assert DEFAULT_WORKSPACE_DIR.startswith("/")
    assert body["agent_profile_id"] == PROFILE_ID
    initial = body["initial_message"]
    assert isinstance(initial, Mapping)
    assert initial["role"] == "user"
    content = initial["content"]
    assert isinstance(content, list)
    assert content[0]["type"] == "text"
    message = content[0]["text"]
    assert instructions() in message
    assert '"ref": "7"' in message
    assert "SHOULD_NOT_BE_SENT" not in message
    assert "--not-sent" not in message
    assert OPENHANDS_KEY not in message
    assert OPENHANDS_KEY not in json.dumps(body)


@pytest.mark.parametrize(
    "url",
    [
        "https://openhands.test",
        "https://openhands.test/",
        "https://openhands.test/prefix",
        "https://openhands.test/prefix/",
        "https://openhands.test/api",
        "https://openhands.test/api/v1",
        "https://openhands.test/api/v1/",
    ],
)
def test_api_root_normalizes_the_api_path_once(url: str) -> None:
    expected = (
        "https://openhands.test/prefix/api" if "/prefix" in url else "https://openhands.test/api"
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


@pytest.mark.parametrize("url", ["ftp://openhands.test", "openhands.test"])
def test_api_root_rejects_a_non_http_url(url: str) -> None:
    with pytest.raises(ValueError, match="http or https URL"):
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


@pytest.mark.parametrize("interval", [-1.0, float("nan"), float("inf")])
def test_executor_rejects_an_invalid_poll_interval(
    monkeypatch: pytest.MonkeyPatch, interval: float
) -> None:
    monkeypatch.setattr(OpenHandsExecutor, "poll_interval", interval)
    with pytest.raises(ValueError, match="poll interval"):
        _executor(FakeOpenHands())


@pytest.mark.parametrize("forbidden", [(), ("",), ("absent-material",)])
def test_start_accepts_a_payload_without_forbidden_material(
    forbidden: Sequence[str],
) -> None:
    fake = FakeOpenHands()
    assert _executor(fake, forbidden=forbidden).start(_request()) == CONVERSATION_ID


def test_start_rejects_forbidden_material_before_any_conversation_is_created() -> None:
    fake = FakeOpenHands()
    executor = _executor(fake, forbidden=("credential-material",))
    request = _request({**_SNAPSHOT, "body": "contains credential-material"})
    with pytest.raises(ExecutionError, match="credential"):
        executor.start(request)
    assert fake.calls == []


def test_start_accepts_conversation_id_field_and_nested_conversation() -> None:
    responses = [
        _profiles(),
        _json_response({"conversation_id": 42}, 201),
        _profiles(),
        _json_response({"conversation": {"id": 43}}, 201),
    ]
    executor = _executor(_SequenceTransport(responses))
    assert executor.start(_request()) == "42"
    assert executor.start(_request()) == "43"


def test_start_falls_back_to_the_first_profile_when_none_is_active() -> None:
    transport = _SequenceTransport(
        [
            _profiles(active=None, profiles=[{"name": "first"}, {"id": "profile-7"}]),
            _json_response({"id": "conv-1"}, 201),
        ]
    )
    assert _executor(transport).start(_request()) == "conv-1"
    body = json.loads(transport.calls[-1]["body"].decode("utf-8"))
    assert body["agent_profile_id"] == "profile-7"


@pytest.mark.parametrize(
    "document",
    [
        {"active_agent_profile_id": None, "profiles": []},
        {"active_agent_profile_id": None, "profiles": "not-a-list"},
        {
            "active_agent_profile_id": None,
            "profiles": [{"name": "missing"}, "not-a-map", {"id": ""}],
        },
        {"active_agent_profile_id": "", "profiles": None},
    ],
)
def test_start_rejects_a_server_without_an_agent_profile(document: object) -> None:
    transport = _SequenceTransport([_json_response(document)])
    with pytest.raises(ExecutionError, match="no active agent profile"):
        _executor(transport).start(_request())
    assert len(transport.calls) == 1


@pytest.mark.parametrize(
    "document",
    [
        {},
        {"id": ["not", "a", "scalar"]},
    ],
)
def test_start_rejects_a_response_without_a_valid_id(document: object) -> None:
    transport = _SequenceTransport([_profiles(), _json_response(document, 201)])
    with pytest.raises(ExecutionError, match="conversation id"):
        _executor(transport).start(_request())


def test_conversation_id_rejects_a_nested_non_object() -> None:
    with pytest.raises(ExecutionError, match="conversation id"):
        _conversation_id({"conversation": "nope"})


def test_response_errors_are_failed_closed() -> None:
    transport = _SequenceTransport(
        [
            _profiles(),
            FakeHttpResponse(500, b"{}", {}),
            _profiles(),
            FakeHttpResponse(200, b"not json", {}),
            _profiles(),
            FakeHttpResponse(200, b"\xff", {}),
            _profiles(),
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
        ("idle", ExecutorStatus.RUNNING),
        ("running", ExecutorStatus.RUNNING),
        ("paused", ExecutorStatus.STOPPED),
        ("waiting_for_confirmation", ExecutorStatus.RUNNING),
        ("finished", ExecutorStatus.SUCCEEDED),
        ("error", ExecutorStatus.FAILED),
        ("stuck", ExecutorStatus.FAILED),
        ("deleting", ExecutorStatus.STOPPED),
    ],
)
def test_poll_maps_every_status(text: str, expected: ExecutorStatus) -> None:
    assert _map_status(_status_text({"execution_status": text})) is expected


def test_poll_handles_a_nested_conversation_status_and_unknown_status() -> None:
    transport = _SequenceTransport(
        [
            _json_response({"conversation": {"execution_status": "FINISHED"}}),
            _json_response({"execution_status": "surprising"}),
            _json_response({"id": "conv-1"}),
        ]
    )
    executor = _executor(transport)
    assert executor.poll("conv-1") is ExecutorStatus.SUCCEEDED
    with pytest.raises(ExecutionError, match="unknown conversation status"):
        executor.poll("conv-1")
    with pytest.raises(ExecutionError, match="conversation status"):
        executor.poll("conv-1")


def test_poll_sleeps_a_bounded_interval_only_while_running() -> None:
    sleeps: list[float] = []
    fake = FakeOpenHands(statuses=["running", "finished"])
    executor = _executor(fake, sleep=sleeps.append)
    assert executor.poll(CONVERSATION_ID) is ExecutorStatus.RUNNING
    assert sleeps == [DEFAULT_POLL_INTERVAL]
    assert executor.poll(CONVERSATION_ID) is ExecutorStatus.SUCCEEDED
    assert sleeps == [DEFAULT_POLL_INTERVAL]


def test_poll_interval_can_be_disabled() -> None:
    sleeps: list[float] = []
    fake = FakeOpenHands(statuses=["running"])
    executor = _executor(fake, sleep=sleeps.append)
    executor.poll_interval = 0.0
    assert executor.poll(CONVERSATION_ID) is ExecutorStatus.RUNNING
    assert sleeps == []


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
    assert _result_text({"response": message}) == message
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
    fake = FakeOpenHands(result_message=message)
    assert _executor(fake).result(CONVERSATION_ID) == message


def test_stop_failure_reports_that_the_conversation_could_not_be_stopped() -> None:
    fake = FakeOpenHands(stop_status=500)
    with pytest.raises(ExecutionError, match="could not be stopped"):
        _executor(fake).stop(CONVERSATION_ID)
    assert fake.stops == 1


def test_stop_wraps_a_transport_timeout() -> None:
    fake = FakeOpenHands(timeout_on="stop")
    with pytest.raises(ExecutionError, match="could not be stopped"):
        _executor(fake).stop(CONVERSATION_ID)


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
        return _json_response({"success": True})

    monkeypatch.setattr(http, "request", fake_request)
    executor = OpenHandsExecutor(OPENHANDS_URL, checked_secret(OPENHANDS_KEY), timeout=7.0)
    executor.stop("conv-1")
    assert seen == [("POST", "https://openhands.test/api/conversations/conv-1/interrupt", 7.0)]
