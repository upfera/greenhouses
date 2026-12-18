"""Exercise the in-memory GitHub transport and scripted executor edge cases."""

from __future__ import annotations

import json

import pytest

from greenhouses.core import ExecutionError, ExecutionRequest, ExecutorStatus
from greenhouses.fakes import FakeExecutor, FakeGitHub, triage_artifact_text


def test_fake_github_issue_editing_listing_and_missing_resources() -> None:
    fake = FakeGitHub(page_size=1)
    fake.add_issue(1, title="One", body="Body", labels=("x",))
    fake.add_issue(2, title="Two", state="closed")
    fake.edit_issue(1, state="closed")
    assert fake.issues[1]["state"] == "closed"
    response = fake.request(
        "GET", "https://api.github.com/repos/owner/repo/issues?per_page=3", timeout=5.0
    )
    assert response.status == 200
    assert len(json.loads(response.body)) == 1
    assert response.headers["link"].endswith('page=2>; rel="next"')
    missing = fake.request("GET", "https://api.github.com/repos/owner/repo/issues/99", timeout=5.0)
    assert missing.status == 404
    unknown = fake.request("GET", "https://api.github.com/unknown", timeout=5.0)
    assert unknown.status == 404
    comments = fake.request(
        "GET", "https://api.github.com/repos/owner/repo/issues/99/comments", timeout=5.0
    )
    assert comments.status == 200
    assert json.loads(comments.body) == []
    assert fake.issue_comments(99) == []


def test_fake_github_comment_creation_update_and_errors() -> None:
    fake = FakeGitHub()
    fake.add_issue(1)
    missing = fake.request(
        "POST",
        "https://api.github.com/repos/owner/repo/issues/99/comments",
        timeout=5.0,
        body=json.dumps({"body": "x"}).encode(),
    )
    assert missing.status == 404
    not_object = fake.request(
        "POST",
        "https://api.github.com/repos/owner/repo/issues/1/comments",
        timeout=5.0,
        body=b"[]",
    )
    assert not_object.status == 404
    created = fake.request(
        "POST",
        "https://api.github.com/repos/owner/repo/issues/1/comments",
        timeout=5.0,
        body=json.dumps({"body": "first"}).encode(),
    )
    assert created.status == 201
    comment_id = int(json.loads(created.body)["id"])
    first = fake.issue_comments(1)[0]
    assert first["created_at"] == first["updated_at"]
    bad_update = fake.request(
        "PATCH",
        f"https://api.github.com/repos/owner/repo/issues/comments/{comment_id}",
        timeout=5.0,
        body=b"[]",
    )
    assert bad_update.status == 404
    unknown_update = fake.request(
        "PATCH",
        "https://api.github.com/repos/owner/repo/issues/comments/999",
        timeout=5.0,
        body=json.dumps({"body": "changed"}).encode(),
    )
    assert unknown_update.status == 404
    updated = fake.request(
        "PATCH",
        f"https://api.github.com/repos/owner/repo/issues/comments/{comment_id}",
        timeout=5.0,
        body=json.dumps({"body": "changed"}).encode(),
    )
    assert updated.status == 200
    assert fake.issue_comments(1)[0]["body"] == "changed"
    assert fake.issue_comments(1)[0]["created_at"] != fake.issue_comments(1)[0]["updated_at"]


def test_fake_executor_defaults_failure_result_and_stop() -> None:
    executor = FakeExecutor()
    handle = executor.start(
        ExecutionRequest(snapshot={}, instructions="", environment={}, arguments=())
    )
    assert executor.poll(handle) is ExecutorStatus.SUCCEEDED
    assert json.loads(executor.result(handle))["content"]["ref"] == ""
    assert executor.capabilities() == frozenset()
    executor.stop(handle)
    failing = FakeExecutor(failures={"1"})
    failed_handle = failing.start(
        ExecutionRequest(snapshot={"ref": "1"}, instructions="", environment={}, arguments=())
    )
    assert failing.poll(failed_handle) is ExecutorStatus.FAILED
    with pytest.raises(ExecutionError):
        failing.result(failed_handle)
    assert json.loads(triage_artifact_text("1", "rev", "c"))["content"]["comment"] == "c"
