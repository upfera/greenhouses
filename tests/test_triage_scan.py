"""Offline end-to-end triage scans over the in-memory provider and executor."""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path

import pytest
from triage_support import issue_revision, make_config

from greenhouses.cli import ScanLine, TriageConfig, scan_triage
from greenhouses.core import ExecutionRequest
from greenhouses.fakes import (
    FakeClock,
    FakeExecutor,
    FakeGitHub,
    FakeHttpResponse,
    triage_artifact_text,
)

MARKER = re.compile(
    r"<!-- greenhouses:triage ref=(?P<ref>\S+) revision=(?P<revision>\S+) "
    r"fence=(?P<fence>\d+) -->"
)


def _scan(config: TriageConfig, fake: FakeGitHub, executor: FakeExecutor) -> list[ScanLine]:
    return scan_triage(
        config, http_request=fake.request, executor=executor, clock=FakeClock(step=0.01)
    )


def _comment_writes(fake: FakeGitHub) -> list[tuple[str, str]]:
    return [
        request
        for request in fake.requests
        if request[0] in {"POST", "PATCH"} and "/comments" in request[1]
    ]


def _login(comment: dict[str, object]) -> object:
    user = comment.get("user")
    return user.get("login") if isinstance(user, Mapping) else None


def _managed(fake: FakeGitHub, number: int) -> list[dict[str, object]]:
    return [comment for comment in fake.issue_comments(number) if _login(comment) == fake.bot_login]


def test_scan_creates_one_managed_comment_per_open_issue_across_pages(tmp_path: Path) -> None:
    fake = FakeGitHub(page_size=2)
    for number in (1, 2, 3):
        fake.add_issue(number, title=f"Issue {number}", body=f"Body {number}")
    fake.add_issue(4, title="A pull request", pull_request=True)
    fake.add_issue(5, title="Closed", state="closed")
    config = make_config(tmp_path, fake)
    executor = FakeExecutor()
    lines = _scan(config, fake, executor)
    assert [(line.reference, line.outcome, line.action) for line in lines] == [
        ("1", "published", "created"),
        ("2", "published", "created"),
        ("3", "published", "created"),
    ]
    assert all("published created" in line.render() for line in lines)
    issue_pages = [
        url for method, url in fake.requests if method == "GET" and "/issues?state=open" in url
    ]
    assert len(issue_pages) >= 2
    assert _managed(fake, 4) == []
    assert fake.issue_comments(5) == []
    for number in (1, 2, 3):
        comments = fake.issue_comments(number)
        assert len(comments) == 1
        assert _login(comments[0]) == fake.bot_login
        body = str(comments[0]["body"])
        assert f"Triage comment for issue {number}." in body
        match = MARKER.search(body)
        assert match is not None
        assert match.group("ref") == str(number)
        revision = issue_revision(title=f"Issue {number}", body=f"Body {number}")
        assert match.group("revision") == revision
    before = {number: list(fake.issue_comments(number)) for number in (1, 2, 3)}
    writes = len(_comment_writes(fake))
    second = _scan(config, fake, FakeExecutor())
    assert [(line.reference, line.outcome) for line in second] == [
        ("1", "published"),
        ("2", "published"),
        ("3", "published"),
    ]
    assert all(line.action in {"created", "updated"} for line in second)
    assert len(_comment_writes(fake)) == writes
    assert {number: list(fake.issue_comments(number)) for number in (1, 2, 3)} == before


def test_edit_updates_the_same_comment_and_ignores_a_foreign_marker(tmp_path: Path) -> None:
    fake = FakeGitHub()
    for number in (1, 2, 3):
        fake.add_issue(number, title=f"Issue {number}")
    fake.add_comment(
        3,
        author="someone-else",
        body=(
            "foreign\n\n<!-- greenhouses:triage "
            f"ref=3 revision={issue_revision(title='Issue 3')} fence=1 -->"
        ),
    )
    config = make_config(tmp_path, fake)
    _scan(config, fake, FakeExecutor())
    old_one = _managed(fake, 1)[0]
    old_two = _managed(fake, 2)[0]
    foreign_before = list(fake.issue_comments(3))
    fake.edit_issue(1, title="Edited issue")
    fake.edit_issue(2, body="Edited body", labels=("z", "a"))
    lines = _scan(config, fake, FakeExecutor())
    assert [(line.reference, line.outcome, line.action) for line in lines] == [
        ("1", "published", "updated"),
        ("2", "published", "updated"),
        ("3", "published", "created"),
    ]
    comments_one = _managed(fake, 1)
    comments_two = _managed(fake, 2)
    assert len(comments_one) == 1 and comments_one[0]["id"] == old_one["id"]
    assert len(comments_two) == 1 and comments_two[0]["id"] == old_two["id"]
    assert issue_revision(title="Edited issue") in str(comments_one[0]["body"])
    assert issue_revision(title="Issue 2", body="Edited body", labels=("z", "a")) in str(
        comments_two[0]["body"]
    )
    comments_three = fake.issue_comments(3)
    assert len(comments_three) == 2
    assert comments_three[0] == foreign_before[0]
    assert _login(comments_three[1]) == fake.bot_login
    assert len(_managed(fake, 3)) == 1


def test_marker_shaped_text_in_the_comment_does_not_shadow_the_managed_marker(
    tmp_path: Path,
) -> None:
    fake = FakeGitHub()
    fake.add_issue(1, title="Issue")
    old_revision = issue_revision(title="Issue")
    embedded = f"<!-- greenhouses:triage ref=1 revision={old_revision} fence=999 -->"
    comment = f"Triage text\n\n{embedded}"
    config = make_config(tmp_path, fake)
    first = _scan(
        config,
        fake,
        FakeExecutor(artifacts={"1": triage_artifact_text("1", old_revision, comment)}),
    )
    assert [(line.reference, line.outcome, line.action) for line in first] == [
        ("1", "published", "created")
    ]
    old_comment = _managed(fake, 1)[0]
    fake.edit_issue(1, title="Edited")
    new_revision = issue_revision(title="Edited")
    second = _scan(
        config,
        fake,
        FakeExecutor(artifacts={"1": triage_artifact_text("1", new_revision, comment)}),
    )
    assert [(line.reference, line.outcome, line.action) for line in second] == [
        ("1", "published", "updated")
    ]
    managed = _managed(fake, 1)
    assert len(managed) == 1
    assert managed[0]["id"] == old_comment["id"]
    body = str(managed[0]["body"])
    assert embedded in body
    assert body.endswith(f"revision={new_revision} fence=2 -->")


def test_closed_or_edited_issue_between_snapshot_and_publication_is_stale(
    tmp_path: Path,
) -> None:
    fake = FakeGitHub()
    for number in (1, 2, 3):
        fake.add_issue(number, title=f"Issue {number}")

    def mutate(request: ExecutionRequest) -> None:
        ref = str(request.snapshot["ref"])
        if ref == "1":
            fake.close_issue(1)
        elif ref == "2":
            fake.edit_issue(2, title="Changed while running")

    config = make_config(tmp_path, fake)
    lines = _scan(config, fake, FakeExecutor(on_start=mutate))
    assert [(line.reference, line.outcome) for line in lines] == [
        ("1", "stale"),
        ("2", "stale"),
        ("3", "published"),
    ]
    assert fake.issue_comments(1) == []
    assert fake.issue_comments(2) == []
    assert len(_managed(fake, 3)) == 1


def test_artifact_defects_end_failed_and_publish_nothing(tmp_path: Path) -> None:
    fake = FakeGitHub()
    for number in (1, 2, 3, 4, 5):
        fake.add_issue(number, title="issue")
    revision = issue_revision()
    artifacts = {
        "1": "not json",
        "2": triage_artifact_text("999", revision, "wrong ref"),
        "3": triage_artifact_text("3", "wrong revision", "wrong revision"),
        "4": triage_artifact_text("4", revision, "   "),
    }
    config = make_config(tmp_path, fake)
    lines = _scan(config, fake, FakeExecutor(artifacts=artifacts))
    assert [(line.reference, line.outcome) for line in lines] == [
        ("1", "failed"),
        ("2", "failed"),
        ("3", "failed"),
        ("4", "failed"),
        ("5", "published"),
    ]
    for number in (1, 2, 3, 4):
        assert fake.issue_comments(number) == []
    assert len(_managed(fake, 5)) == 1


def test_executor_failures_end_that_issue_failed_and_scan_continues(tmp_path: Path) -> None:
    fake = FakeGitHub()
    for number in (1, 2, 3):
        fake.add_issue(number, title=f"Issue {number}")
    config = make_config(tmp_path, fake)
    executor = FakeExecutor(failures={"1", "2"})
    lines = _scan(config, fake, executor)
    assert [(line.reference, line.outcome) for line in lines] == [
        ("1", "failed"),
        ("2", "failed"),
        ("3", "published"),
    ]
    assert fake.issue_comments(1) == []
    assert fake.issue_comments(2) == []
    assert len(_managed(fake, 3)) == 1
    assert len(executor.requests) == 3


def test_restored_revision_converges_the_single_managed_comment(tmp_path: Path) -> None:
    fake = FakeGitHub()
    fake.add_issue(1, title="Issue 1")
    config = make_config(tmp_path, fake)
    first_revision = issue_revision(title="Issue 1")
    assert [(line.outcome, line.action) for line in _scan(config, fake, FakeExecutor())] == [
        ("published", "created")
    ]
    comment_id = _managed(fake, 1)[0]["id"]
    fake.edit_issue(1, title="Edited issue")
    edited_revision = issue_revision(title="Edited issue")
    assert [(line.outcome, line.action) for line in _scan(config, fake, FakeExecutor())] == [
        ("published", "updated")
    ]
    fake.edit_issue(1, title="Issue 1")
    assert [(line.outcome, line.action) for line in _scan(config, fake, FakeExecutor())] == [
        ("published", "updated")
    ]
    comments = _managed(fake, 1)
    assert len(comments) == 1 and comments[0]["id"] == comment_id
    body = str(comments[0]["body"])
    assert first_revision in body
    assert edited_revision not in body
    # A second round trip to the edited revision and back also gets a distinct
    # occurrence rather than colliding with the first return to that revision.
    fake.edit_issue(1, title="Edited issue")
    assert [(line.outcome, line.action) for line in _scan(config, fake, FakeExecutor())] == [
        ("published", "updated")
    ]
    fake.edit_issue(1, title="Issue 1")
    assert [(line.outcome, line.action) for line in _scan(config, fake, FakeExecutor())] == [
        ("published", "updated")
    ]
    comments = _managed(fake, 1)
    assert len(comments) == 1 and comments[0]["id"] == comment_id
    assert first_revision in str(comments[0]["body"])
    writes = len(_comment_writes(fake))
    quiet = FakeExecutor()
    second = _scan(config, fake, quiet)
    assert [(line.outcome) for line in second] == ["published"]
    assert len(_comment_writes(fake)) == writes
    assert quiet.requests == []


def test_a_failed_old_revision_still_converges_when_it_returns(tmp_path: Path) -> None:
    fake = FakeGitHub()
    fake.add_issue(1, title="Issue 1")
    config = make_config(tmp_path, fake)
    assert _scan(config, fake, FakeExecutor(failures={"1"}))[0].outcome == "failed"
    assert fake.issue_comments(1) == []
    fake.edit_issue(1, title="Edited issue")
    assert _scan(config, fake, FakeExecutor())[0].action == "created"
    fake.edit_issue(1, title="Issue 1")
    lines = _scan(config, fake, FakeExecutor())
    assert [(line.outcome, line.action) for line in lines] == [("published", "updated")]
    comments = _managed(fake, 1)
    assert len(comments) == 1
    assert issue_revision(title="Issue 1") in str(comments[0]["body"])


def test_a_failed_scan_without_a_comment_remains_a_duplicate_trigger(tmp_path: Path) -> None:
    fake = FakeGitHub()
    fake.add_issue(1, title="Issue 1")
    config = make_config(tmp_path, fake)
    assert _scan(config, fake, FakeExecutor(failures={"1"}))[0].outcome == "failed"
    quiet = FakeExecutor()
    assert _scan(config, fake, quiet)[0].outcome == "failed"
    assert quiet.requests == []
    assert fake.issue_comments(1) == []


def _issue_from_comments_url(url: str) -> str:
    return url.split("/issues/", 1)[1].split("/", 1)[0].split("?", 1)[0]


def _is_comment_listing(method: str, url: str) -> bool:
    return method == "GET" and "/issues/" in url and "/comments" in url


def test_scan_makes_no_comment_lookup_after_publishing(tmp_path: Path) -> None:
    fake = FakeGitHub()
    for number in (1, 2, 3):
        fake.add_issue(number, title=f"Issue {number}")
    published: set[str] = set()

    def request(
        method: str,
        url: str,
        *,
        timeout: float,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
    ) -> FakeHttpResponse:
        if _is_comment_listing(method, url) and _issue_from_comments_url(url) in published:
            raise AssertionError(f"post-publication lookup for {url}")
        response = fake.request(method, url, timeout=timeout, headers=headers, body=body)
        if method == "POST" and url.split("?", 1)[0].endswith("/comments"):
            published.add(_issue_from_comments_url(url))
        return response

    config = make_config(tmp_path, fake)
    lines = scan_triage(
        config, http_request=request, executor=FakeExecutor(), clock=FakeClock(step=0.01)
    )
    assert [(line.reference, line.outcome, line.action) for line in lines] == [
        ("1", "published", "created"),
        ("2", "published", "created"),
        ("3", "published", "created"),
    ]
    assert all(len(_managed(fake, number)) == 1 for number in (1, 2, 3))


@pytest.mark.parametrize("failure", ["transport", "status"])
def test_post_publication_reporting_failure_does_not_abort_scan(
    tmp_path: Path, failure: str
) -> None:
    fake = FakeGitHub()
    for number in (1, 2):
        fake.add_issue(number, title=f"Issue {number}")
    config = make_config(tmp_path, fake)
    _scan(config, fake, FakeExecutor())
    fake.comments[1] = []
    calls = 0

    def request(
        method: str,
        url: str,
        *,
        timeout: float,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
    ) -> FakeHttpResponse:
        nonlocal calls
        if _is_comment_listing(method, url) and _issue_from_comments_url(url) == "1":
            calls += 1
            if calls == 2:
                if failure == "transport":
                    raise RuntimeError("transport failure")
                return FakeHttpResponse(500, b"{}", {})
        return fake.request(method, url, timeout=timeout, headers=headers, body=body)

    executor = FakeExecutor()
    lines = scan_triage(config, http_request=request, executor=executor, clock=FakeClock(step=0.01))
    assert [(line.reference, line.outcome, line.action) for line in lines] == [
        ("1", "published", "updated"),
        ("2", "published", "created"),
    ]
    assert executor.requests == []


@pytest.mark.parametrize("failure", ["transport", "status"])
def test_managed_state_lookup_failure_marks_one_issue_failed_and_continues(
    tmp_path: Path, failure: str
) -> None:
    fake = FakeGitHub()
    for number in (1, 2):
        fake.add_issue(number, title=f"Issue {number}")
    config = make_config(tmp_path, fake)
    _scan(config, fake, FakeExecutor())

    def request(
        method: str,
        url: str,
        *,
        timeout: float,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
    ) -> FakeHttpResponse:
        if _is_comment_listing(method, url) and _issue_from_comments_url(url) == "1":
            if failure == "transport":
                raise RuntimeError("transport failure")
            return FakeHttpResponse(500, b"{}", {})
        return fake.request(method, url, timeout=timeout, headers=headers, body=body)

    executor = FakeExecutor()
    lines = scan_triage(config, http_request=request, executor=executor, clock=FakeClock(step=0.01))
    assert [(line.reference, line.outcome, line.action) for line in lines] == [
        ("1", "failed", None),
        ("2", "published", "created"),
    ]
    assert executor.requests == []
