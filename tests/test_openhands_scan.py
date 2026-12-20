"""End-to-end triage scans over the OpenHands executor and the credential boundary."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from openhands_support import (
    OPENHANDS_KEY,
    FakeOpenHands,
    all_fixtures,
    combined_request,
    make_openhands_config,
)
from runtime_support import run
from triage_support import issue_content, issue_revision, private_key_text

from greenhouses.adapters.openhands import DEFAULT_WORKSPACE_DIR, OpenHandsExecutor
from greenhouses.cli import ScanLine, TriageConfig, scan_triage
from greenhouses.core import (
    Outcome,
    Ports,
    RunConfig,
    SecretValue,
    WorkItem,
    WorkItemRef,
    revision_of,
    scan_trigger,
)
from greenhouses.fakes import (
    FakeClock,
    FakeExecutor,
    FakeGitHub,
    InMemoryArtifactStore,
    InMemoryLeaseStore,
    InMemoryLog,
    InMemoryPublisher,
    InMemoryRunStateStore,
    InMemoryWorkItemSource,
    triage_artifact_text,
)
from greenhouses.roles.triage import TriageRole


def _scan(
    config: TriageConfig,
    fake: FakeGitHub,
    openhands: FakeOpenHands,
    *,
    clock: FakeClock | None = None,
) -> list[ScanLine]:
    return scan_triage(
        config,
        http_request=combined_request(fake, openhands),
        clock=FakeClock(step=0.01) if clock is None else clock,
    )


def _item() -> WorkItem:
    content = issue_content(title="Issue 1")
    return WorkItem(
        reference=WorkItemRef("1"),
        revision=revision_of(content),
        content=content,
    )


def _openhands_executor(openhands: FakeOpenHands) -> OpenHandsExecutor:
    return OpenHandsExecutor(
        "https://openhands.test",
        SecretValue(OPENHANDS_KEY),
        timeout=5.0,
        request=openhands,
        sleep=lambda _: None,
    )


def test_openhands_scan_publishes_one_comment_and_sends_no_credentials(tmp_path: Path) -> None:
    fake = FakeGitHub()
    fake.add_issue(1, title="Issue 1", body="Body 1")
    fake.add_issue(2, title="Issue 2")
    openhands = FakeOpenHands(statuses=["running", "finished"])
    config = make_openhands_config(tmp_path, fake)
    lines = _scan(config, fake, openhands)
    assert [(line.reference, line.outcome, line.action) for line in lines] == [
        ("1", "published", "created"),
        ("2", "published", "created"),
    ]
    for number in (1, 2):
        comments = [
            c for c in fake.issue_comments(number) if c["user"] == {"login": fake.bot_login}
        ]
        assert len(comments) == 1
    assert openhands.stops == 0
    profile_calls = [call for call in openhands.calls if call["path"] == "/api/agent-profiles"]
    assert len(profile_calls) >= 1
    for call in profile_calls:
        assert call["headers"]["x-session-api-key"] == OPENHANDS_KEY
        assert "authorization" not in call["headers"]
    start_calls = [call for call in openhands.calls if call["path"] == "/api/conversations"]
    assert len(start_calls) >= 1
    for call in start_calls:
        assert call["headers"]["x-session-api-key"] == OPENHANDS_KEY
        assert "authorization" not in call["headers"]
        payload = call["body"]
        assert isinstance(payload, dict)
        rendered = str(payload)
        assert private_key_text() not in rendered
        assert fake.token not in rendered
        assert OPENHANDS_KEY not in rendered
        assert config.private_key_path not in rendered
        assert config.openhands_api_key_path is not None
        assert config.openhands_api_key_path not in rendered
        assert "Work item snapshot (JSON):" in rendered
        assert payload["workspace"] == {"working_dir": DEFAULT_WORKSPACE_DIR}


def test_configured_workspace_directory_reaches_the_conversation_payload(tmp_path: Path) -> None:
    fake = FakeGitHub()
    fake.add_issue(1, title="Issue 1")
    workspace = "/srv/greenhouses/workspace"
    openhands = FakeOpenHands(workspace_dir=workspace)
    config = make_openhands_config(tmp_path, fake, workspace_dir=workspace)
    assert [(line.reference, line.outcome) for line in _scan(config, fake, openhands)] == [
        ("1", "published")
    ]
    assert openhands.sent("start")["body"]["workspace"] == {"working_dir": workspace}


@pytest.mark.parametrize(
    "message",
    [
        "not json",
        triage_artifact_text("999", "rev", "wrong ref"),
        triage_artifact_text("1", "wrong revision", "wrong revision"),
        triage_artifact_text("1", issue_revision(title="issue"), "   "),
    ],
    ids=["malformed", "wrong-ref", "wrong-revision", "empty-comment"],
)
def test_openhands_invalid_final_message_fails_without_publication(
    tmp_path: Path, message: str
) -> None:
    fake = FakeGitHub()
    fake.add_issue(1, title="issue")
    openhands = FakeOpenHands(result_message=message)
    config = make_openhands_config(tmp_path, fake)
    lines = _scan(config, fake, openhands)
    assert [(line.reference, line.outcome, line.action) for line in lines] == [
        ("1", "failed", None)
    ]
    assert fake.issue_comments(1) == []


def test_openhands_oversized_final_message_fails_without_publication(tmp_path: Path) -> None:
    fake = FakeGitHub()
    fake.add_issue(1, title="issue")
    revision = issue_revision(title="issue")
    giant = triage_artifact_text("1", revision, "x" * 1_048_576)
    openhands = FakeOpenHands(result_message=giant)
    config = make_openhands_config(tmp_path, fake)
    lines = _scan(config, fake, openhands)
    assert [(line.reference, line.outcome, line.action) for line in lines] == [
        ("1", "failed", None)
    ]
    assert fake.issue_comments(1) == []


def test_spent_budget_stops_the_openhands_conversation_once_and_fails(tmp_path: Path) -> None:
    fake = FakeGitHub()
    fake.add_issue(1, title="Issue 1")
    openhands = FakeOpenHands(statuses=["running"])
    config = make_openhands_config(tmp_path, fake, timeout=2.0)
    lines = _scan(config, fake, openhands, clock=FakeClock(step=1.0))
    assert [(line.reference, line.outcome, line.action) for line in lines] == [
        ("1", "failed", None)
    ]
    assert openhands.stops == 1
    assert fake.issue_comments(1) == []


def test_stop_failure_is_reported_in_run_output_and_never_publishes() -> None:
    item = _item()
    openhands = FakeOpenHands(statuses=["running"], stop_status=500)
    publisher = InMemoryPublisher()
    log = InMemoryLog()
    ports = Ports(
        source=InMemoryWorkItemSource(item),
        role=TriageRole(),
        executor=_openhands_executor(openhands),
        artifacts=InMemoryArtifactStore(),
        runs=InMemoryRunStateStore(),
        publisher=publisher,
        clock=FakeClock(step=1.0),
        leases=InMemoryLeaseStore(),
        log=log,
    )
    result = run(
        scan_trigger(item),
        ports,
        budget=3.0,
        config=RunConfig(lease_duration=4.0),
    )
    assert result.outcome is Outcome.FAILED
    assert "could not be stopped" in "\n".join(log.lines)
    assert publisher.published == []
    assert openhands.stops == 1


def test_openhands_capability_outside_network_is_denied_before_creation() -> None:
    item = _item()
    openhands = FakeOpenHands()
    ports = Ports(
        source=InMemoryWorkItemSource(item),
        role=TriageRole(),
        executor=_openhands_executor(openhands),
        artifacts=InMemoryArtifactStore(),
        runs=InMemoryRunStateStore(),
        publisher=InMemoryPublisher(),
        clock=FakeClock(),
        leases=InMemoryLeaseStore(),
    )
    result = run(scan_trigger(item), ports, config=RunConfig(capabilities=frozenset({"gpu"})))
    assert result.outcome is Outcome.DENIED
    assert result.detail == "DeniedError"
    assert openhands.calls == []


def test_capability_network_is_accepted_by_the_runtime() -> None:
    item = _item()
    openhands = FakeOpenHands()
    executor = _openhands_executor(openhands)
    assert "network" in executor.capabilities()
    ports = Ports(
        source=InMemoryWorkItemSource(item),
        role=TriageRole(),
        executor=executor,
        artifacts=InMemoryArtifactStore(),
        runs=InMemoryRunStateStore(),
        publisher=InMemoryPublisher(),
        clock=FakeClock(step=0.01),
        leases=InMemoryLeaseStore(),
    )
    result = run(
        scan_trigger(item),
        ports,
        config=RunConfig(capabilities=frozenset({"network"})),
    )
    assert result.outcome is Outcome.PUBLISHED
    assert len(openhands.calls) >= 3


@pytest.mark.parametrize("operation", ["profile", "start", "poll", "result"])
def test_client_timeout_on_an_adapter_call_ends_the_run_failed(
    tmp_path: Path, operation: str
) -> None:
    fake = FakeGitHub()
    fake.add_issue(1, title="Issue 1")
    openhands = FakeOpenHands(timeout_on=operation)
    config = make_openhands_config(tmp_path, fake, timeout=1.5)
    lines = _scan(config, fake, openhands)
    assert [(line.reference, line.outcome, line.action) for line in lines] == [
        ("1", "failed", None)
    ]
    assert fake.issue_comments(1) == []
    assert openhands.calls[0]["timeout"] == 1.5


@pytest.mark.parametrize(
    ("configured", "expected"),
    [(None, 30.0), (7.5, 7.5)],
)
def test_openhands_request_timeout_is_separate_from_the_execution_budget(
    tmp_path: Path, configured: float | None, expected: float
) -> None:
    fake = FakeGitHub()
    fake.add_issue(1, title="Issue 1")
    openhands = FakeOpenHands(statuses=["finished"])
    config = make_openhands_config(tmp_path, fake, timeout=600.0)
    if configured is not None:
        config = replace(config, openhands_request_timeout_seconds=configured)
    lines = _scan(config, fake, openhands)
    assert [(line.reference, line.outcome) for line in lines] == [("1", "published")]
    assert {call["timeout"] for call in openhands.calls} == {expected}


def test_client_timeout_on_stop_fails_without_publication(tmp_path: Path) -> None:
    fake = FakeGitHub()
    fake.add_issue(1, title="Issue 1")
    openhands = FakeOpenHands(statuses=["running"], timeout_on="stop")
    config = make_openhands_config(tmp_path, fake, timeout=2.0)
    lines = _scan(config, fake, openhands, clock=FakeClock(step=1.0))
    assert [(line.reference, line.outcome) for line in lines] == [("1", "failed")]
    assert openhands.stops == 1
    assert fake.issue_comments(1) == []


@pytest.mark.parametrize(
    ("target", "outcome"),
    [
        ("api-key", "failed"),
        ("token", "failed"),
        ("key", "denied"),
        ("key-path", "denied"),
        ("key-value-path", "failed"),
    ],
)
def test_issue_content_carrying_credentials_never_creates_a_conversation(
    tmp_path: Path, target: str, outcome: str
) -> None:
    token = "installation-token-material-xyz"  # noqa: S105 - synthetic test credential
    fake = FakeGitHub(token=token)
    fake.add_issue(1, title="Issue 1")
    config = make_openhands_config(tmp_path, fake)
    needles = {
        "api-key": OPENHANDS_KEY,
        "token": token,
        "key": private_key_text(),
        "key-path": config.private_key_path,
        "key-value-path": config.openhands_api_key_path,
    }
    fake.edit_issue(1, body=f"Issue body with {needles[target]}")
    openhands = FakeOpenHands()
    lines = _scan(config, fake, openhands)
    assert [(line.reference, line.outcome) for line in lines] == [("1", outcome)]
    assert openhands.calls == []
    assert fake.issue_comments(1) == []


def test_recorded_fixtures_contain_no_keys_or_tokens() -> None:
    paths = all_fixtures()
    text = "\n".join(path.read_text(encoding="utf-8") for path in paths)
    fake = FakeGitHub()
    assert paths
    assert private_key_text() not in text
    assert fake.token not in text
    assert OPENHANDS_KEY not in text
    assert "BEGIN PRIVATE KEY" not in text
    assert "Bearer" not in text
    assert "ghp_" not in text
    assert "***" in text


def test_scan_with_directly_wired_custom_executor_ignores_openhands_config(
    tmp_path: Path,
) -> None:
    fake = FakeGitHub()
    fake.add_issue(1, title="Issue 1")
    config = make_openhands_config(tmp_path, fake)
    openhands = FakeOpenHands()
    lines = scan_triage(
        config,
        http_request=combined_request(fake, openhands),
        executor=FakeExecutor(),
        clock=FakeClock(step=0.01),
    )
    assert [(line.reference, line.outcome) for line in lines] == [("1", "published")]
    assert openhands.calls == []


def test_scan_rejects_openhands_config_without_required_fields(tmp_path: Path) -> None:
    fake = FakeGitHub()
    fake.add_issue(1, title="Issue 1")
    config = replace(make_openhands_config(tmp_path, fake), openhands_url=None)
    with pytest.raises(ValueError, match="openhands_url"):
        scan_triage(
            config,
            http_request=combined_request(fake, FakeOpenHands()),
            clock=FakeClock(step=0.01),
        )


def test_scan_rejects_an_unknown_executor(tmp_path: Path) -> None:
    fake = FakeGitHub()
    fake.add_issue(1, title="Issue 1")
    config = replace(make_openhands_config(tmp_path, fake), executor="shell")
    with pytest.raises(ValueError, match="unknown executor"):
        scan_triage(
            config,
            http_request=combined_request(fake, FakeOpenHands()),
            clock=FakeClock(step=0.01),
        )
