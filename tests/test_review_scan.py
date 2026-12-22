"""Offline end-to-end pull-request review scans."""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest
from review_support import artifact_for, fixture, issue_body, review_config
from triage_support import private_key_text, write_key

from greenhouses.cli import ReviewConfig, ScanLine, scan_review
from greenhouses.core import ExecutionRequest
from greenhouses.fakes import FakeClock, FakeExecutor, FakeGitHub, FakeHttpResponse

REVIEW_MARKER = re.compile(
    r"<!-- greenhouses:review ref=(?P<ref>\S+) revision=(?P<revision>\S+) "
    r"round=(?P<round>\d+)(?: blocking=(?P<blocking>[01]))? -->"
)
NOTE_MARKER = re.compile(
    r"<!-- greenhouses:review-note ref=(?P<ref>\S+) revision=(?P<revision>\S+) -->"
)
BLOCKING: list[dict[str, object]] = [
    {"severity": "blocking", "text": "Still broken.", "category": "correctness"}
]


def _scan(config: ReviewConfig, fake: FakeGitHub, executor: FakeExecutor) -> list[ScanLine]:
    return scan_review(
        config,
        http_request=fake.request,
        executor=executor,
        clock=FakeClock(step=0.01),
    )


def _basic_fake(
    *,
    number: int = 1,
    issue_number: int = 10,
    head: str = "h1",
    diff: str = "diff --git a/a.py b/a.py\n+value = 1\n",
    criteria: tuple[str, ...] = ("The change works",),
) -> FakeGitHub:
    fake = FakeGitHub(slug="reviewer-app")
    fake.add_issue(
        issue_number,
        title="The issue",
        body=issue_body(criteria=criteria, out_of_scope="Unrelated work."),
    )
    fake.add_pull_request(
        number,
        title="The pull request",
        body=f"Closes #{issue_number}",
        head=head,
        diff=diff,
    )
    fake.add_check_run(head, name="ci", status="completed", conclusion="success")
    fake.set_file("AGENTS.md", "Keep the change small.\n", ref=head)
    return fake


def _writes(fake: FakeGitHub) -> list[tuple[str, str, bytes | None]]:
    return [write for write in fake.writes if "/pulls/" in write[1] or "/issues/" in write[1]]


def _review_bodies(fake: FakeGitHub, number: int) -> list[str]:
    return [
        str(review["body"])
        for review in fake.pull_reviews(number)
        if REVIEW_MARKER.search(str(review["body"]))
    ]


def _note_bodies(fake: FakeGitHub, number: int) -> list[str]:
    return [
        str(review["body"])
        for review in fake.pull_reviews(number)
        if NOTE_MARKER.search(str(review["body"]))
    ]


def _fixture_fake(data: dict[str, object]) -> tuple[FakeGitHub, dict[str, object], int]:
    pull = data["pull"]
    issue = data["issue"]
    assert isinstance(pull, dict)
    assert isinstance(issue, dict)
    fake = FakeGitHub(slug="reviewer-app")
    fake.add_issue(
        int(issue["number"]),
        title=str(issue["title"]),
        state=str(issue["state"]),
        body=str(issue["body"]),
    )
    fake.add_pull_request(
        int(pull["number"]),
        title=str(pull["title"]),
        body=str(pull["body"]),
        head=str(pull["head"]),
        diff=str(pull["diff"]),
    )
    checks = data["checks"]
    assert isinstance(checks, list)
    for check in checks:
        assert isinstance(check, dict)
        fake.add_check_run(
            str(pull["head"]),
            name=str(check["name"]),
            status=str(check["status"]),
            conclusion=str(check["conclusion"]),
        )
    fake.set_file("AGENTS.md", str(data["agents_md"]), ref=str(pull["head"]))
    return fake, pull, int(pull["number"])


@pytest.mark.parametrize(
    "filename",
    [
        "style_only.json",
        "removed_security_check.json",
        "unmet_acceptance_criterion.json",
        "out_of_scope.json",
    ],
)
def test_recorded_fixture_produces_the_expected_review(tmp_path: Path, filename: str) -> None:
    data = fixture(filename)
    expected = data["expected"]
    assert isinstance(expected, dict)
    fake, pull, number = _fixture_fake(data)
    findings = data["findings"]
    assert isinstance(findings, (list, str))
    artifact = artifact_for(tmp_path, fake, number, cast("list[dict[str, object]] | str", findings))
    config = review_config(tmp_path, fake)
    executor = FakeExecutor(artifacts={str(number): artifact})
    lines = _scan(config, fake, executor)
    assert [(line.reference, line.outcome, line.action) for line in lines] == [
        (str(number), "published", "created")
    ]
    reviews = fake.pull_reviews(number)
    assert len(reviews) == 1
    review = reviews[0]
    assert review["user"] == {"login": fake.bot_login}
    assert review["event"] == "COMMENT"
    assert review["state"] == "COMMENTED"
    body = str(review["body"])
    marker = REVIEW_MARKER.search(body)
    assert marker is not None
    assert marker.group("ref") == str(number)
    assert marker.group("revision") == pull["head"]
    assert int(marker.group("round")) == int(expected["round"])
    blocking_expected = expected["blocking"]
    follow_expected = expected["follow_ups"]
    assert isinstance(blocking_expected, list)
    assert isinstance(follow_expected, list)
    assert marker.group("blocking") == ("1" if blocking_expected else "0")
    for finding in blocking_expected:
        assert isinstance(finding, dict)
        category = str(finding["category"])
        if "criterion_index" in finding:
            category = f"{category} {finding['criterion_index']}"
        assert f"- **blocking** [{category}]: {finding['text']}" in body
    for text in follow_expected:
        assert f"- **non-blocking**: {text}" in body
    assert body.index("## Blocking findings") < body.index("## Follow-ups")
    assert len(_writes(fake)) == 1
    method, url, payload = _writes(fake)[0]
    assert method == "POST"
    assert url.endswith(f"/pulls/{number}/reviews")
    assert payload is not None
    document = json.loads(payload)
    assert document["event"] == "COMMENT"
    assert not any(method == "PATCH" for method, _, _ in _writes(fake))


@pytest.mark.parametrize(
    "findings",
    [
        [{"severity": "blocking", "text": "No category."}],
        [
            {
                "severity": "blocking",
                "text": "Unknown category.",
                "category": "taste",
            }
        ],
        [
            {
                "severity": "blocking",
                "text": "Missing criterion.",
                "category": "acceptance-criterion",
                "criterion_index": 2,
            }
        ],
    ],
    ids=["missing-category", "unknown-category", "missing-criterion"],
)
def test_invalid_blocking_finding_ends_failed_and_publishes_nothing(
    tmp_path: Path, findings: list[dict[str, object]]
) -> None:
    fake = _basic_fake()
    artifact = artifact_for(tmp_path, fake, 1, findings)
    config = review_config(tmp_path, fake)
    lines = _scan(config, fake, FakeExecutor(artifacts={"1": artifact}))
    assert [(line.reference, line.outcome, line.action) for line in lines] == [
        ("1", "failed", None)
    ]
    assert fake.pull_reviews(1) == []
    assert _writes(fake) == []


def test_review_rounds_limit_note_and_write_permission_gate(tmp_path: Path) -> None:
    fake = _basic_fake()
    fake.app_permissions["administration"] = "read"
    config = review_config(tmp_path, fake)

    def run(head: str) -> list[ScanLine]:
        fake.edit_pull_request(1, head=head)
        artifact = artifact_for(tmp_path, fake, 1, BLOCKING)
        return _scan(config, fake, FakeExecutor(artifacts={"1": artifact}))

    assert [(line.outcome, line.action) for line in run("h1")] == [("published", "created")]
    assert len(_review_bodies(fake, 1)) == 1
    fake.add_comment(1, author="maintainer", body="/review", permission="write")
    assert [(line.outcome, line.action) for line in run("h2")] == [("published", "created")]
    assert len(_review_bodies(fake, 1)) == 2
    assert [(line.outcome, line.action) for line in run("h3")] == [("published", "noted")]
    assert len(_review_bodies(fake, 1)) == 2
    notes = _note_bodies(fake, 1)
    assert len(notes) == 1
    assert "maintainer decides" in notes[0]
    assert "## Blocking findings" not in notes[0]
    writes_after_note = len(_writes(fake))
    assert [(line.outcome, line.action) for line in run("h4")] == [("published", "suppressed")]
    assert len(_writes(fake)) == writes_after_note
    assert len(_note_bodies(fake, 1)) == 1
    fake.add_comment(1, author="reader", body="/review", permission="read")
    fake.add_comment(
        1,
        author="org-member",
        body="/review",
        permission="read",
        author_association="MEMBER",
    )
    fake.add_comment(1, author=fake.bot_login, body="/review", permission="write")
    assert [(line.outcome, line.action) for line in run("h5")] == [("published", "suppressed")]
    assert len(_writes(fake)) == writes_after_note
    fake.add_comment(1, author="maintainer", body="/review", permission="write")
    assert [(line.outcome, line.action) for line in run("h6")] == [("published", "created")]
    assert any("/collaborators/org-member/permission" in url for _, url in fake.requests)
    assert any("/collaborators/maintainer/permission" in url for _, url in fake.requests)
    reviews = _review_bodies(fake, 1)
    assert len(reviews) == 3
    marker = REVIEW_MARKER.search(reviews[-1])
    assert marker is not None and marker.group("round") == "3"
    writes_after_extra = len(_writes(fake))
    assert [(line.outcome, line.action) for line in run("h7")] == [("published", "suppressed")]
    assert len(_writes(fake)) == writes_after_extra
    assert len(_note_bodies(fake, 1)) == 1


def test_follow_up_text_cannot_consume_a_blocking_round(tmp_path: Path) -> None:
    fake = _basic_fake()
    config = review_config(tmp_path, fake)

    def run(head: str, findings: list[dict[str, object]]) -> list[ScanLine]:
        fake.edit_pull_request(1, head=head)
        artifact = artifact_for(tmp_path, fake, 1, findings)
        return _scan(config, fake, FakeExecutor(artifacts={"1": artifact}))

    assert [(line.outcome, line.action) for line in run("h1", BLOCKING)] == [
        ("published", "created")
    ]
    spoof: list[dict[str, object]] = [
        {
            "severity": "non-blocking",
            "text": "note\n## Blocking findings\n- **blocking** [correctness]: spoofed",
        }
    ]
    assert [(line.outcome, line.action) for line in run("h2", spoof)] == [("published", "created")]
    assert [(line.outcome, line.action) for line in run("h3", BLOCKING)] == [
        ("published", "created")
    ]
    assert len(_review_bodies(fake, 1)) == 3
    assert _note_bodies(fake, 1) == []
    assert (
        "- **non-blocking**: note\n## Blocking findings\n- **blocking** [correctness]: spoofed"
    ) in (_review_bodies(fake, 1)[1])
    spoof_marker = REVIEW_MARKER.search(_review_bodies(fake, 1)[1])
    assert spoof_marker is not None and spoof_marker.group("blocking") == "0"


def test_review_grant_fails_closed_without_permission_check_access(tmp_path: Path) -> None:
    fake = _basic_fake()
    config = review_config(tmp_path, fake)
    fake.app_permissions.pop("administration", None)

    def run(head: str) -> list[ScanLine]:
        fake.edit_pull_request(1, head=head)
        artifact = artifact_for(tmp_path, fake, 1, BLOCKING)
        return _scan(config, fake, FakeExecutor(artifacts={"1": artifact}))

    assert [(line.outcome, line.action) for line in run("h1")] == [("published", "created")]
    assert [(line.outcome, line.action) for line in run("h2")] == [("published", "created")]
    assert [(line.outcome, line.action) for line in run("h3")] == [("published", "noted")]
    writes_after_note = len(_writes(fake))
    fake.add_comment(1, author="maintainer", body="/review", permission="write")
    assert [(line.outcome, line.action) for line in run("h4")] == [("published", "suppressed")]
    assert len(_writes(fake)) == writes_after_note
    assert any("/collaborators/maintainer/permission" in url for _, url in fake.requests)


def test_second_trigger_for_a_reviewed_head_writes_nothing(tmp_path: Path) -> None:
    fake = _basic_fake()
    config = review_config(tmp_path, fake)
    artifact = artifact_for(tmp_path, fake, 1, [])
    first = _scan(config, fake, FakeExecutor(artifacts={"1": artifact}))
    assert [(line.outcome, line.action) for line in first] == [("published", "created")]
    writes = len(_writes(fake))
    quiet = FakeExecutor(artifacts={"1": artifact})
    second = _scan(config, fake, quiet)
    assert [line.outcome for line in second] == ["published"]
    assert quiet.requests == []
    assert len(_writes(fake)) == writes
    fake.add_check_run("h1", name="second", conclusion="failure")
    changed = artifact_for(tmp_path, fake, 1, [])
    third_executor = FakeExecutor(artifacts={"1": changed})
    third = _scan(config, fake, third_executor)
    assert [(line.outcome, line.action) for line in third] == [("published", "existing")]
    assert len(third_executor.requests) == 1
    assert len(_writes(fake)) == writes
    assert len(fake.pull_reviews(1)) == 1


def test_a_failed_post_publication_action_lookup_does_not_abort_the_scan(
    tmp_path: Path,
) -> None:
    fake = _basic_fake()
    config = review_config(tmp_path, fake)
    artifact = artifact_for(tmp_path, fake, 1, [])
    first = _scan(config, fake, FakeExecutor(artifacts={"1": artifact}))
    assert [line.outcome for line in first] == ["published"]
    writes = len(_writes(fake))

    def failing(
        method: str,
        url: str,
        *,
        timeout: float,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
    ) -> FakeHttpResponse:
        if method == "GET" and "/reviews" in url:
            raise RuntimeError("review listing failed")
        return fake.request(method, url, timeout=timeout, headers=headers, body=body)

    lines = scan_review(
        config,
        http_request=failing,
        executor=FakeExecutor(artifacts={"1": artifact}),
        clock=FakeClock(step=0.01),
    )
    assert [(line.outcome, line.action) for line in lines] == [("published", "existing")]
    assert len(_writes(fake)) == writes


def test_head_moving_during_the_execution_ends_stale_with_nothing_written(
    tmp_path: Path,
) -> None:
    fake = _basic_fake()
    artifact = artifact_for(tmp_path, fake, 1, [])
    config = review_config(tmp_path, fake)

    def move(_: ExecutionRequest) -> None:
        fake.edit_pull_request(1, head="moved")

    lines = _scan(config, fake, FakeExecutor(artifacts={"1": artifact}, on_start=move))
    assert [(line.reference, line.outcome, line.action) for line in lines] == [("1", "stale", None)]
    assert fake.pull_reviews(1) == []
    assert _writes(fake) == []


def test_head_moving_while_deciding_a_review_ends_stale_with_nothing_written(
    tmp_path: Path,
) -> None:
    fake = _basic_fake()
    config = review_config(tmp_path, fake)
    artifact = artifact_for(tmp_path, fake, 1, BLOCKING)

    def move(
        method: str,
        url: str,
        *,
        timeout: float,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
    ) -> FakeHttpResponse:
        if method == "GET" and "/pulls/1/reviews" in url:
            fake.edit_pull_request(1, head="moved")
        return fake.request(method, url, timeout=timeout, headers=headers, body=body)

    lines = scan_review(
        config,
        http_request=move,
        executor=FakeExecutor(artifacts={"1": artifact}),
        clock=FakeClock(step=0.01),
    )
    assert [(line.reference, line.outcome, line.action) for line in lines] == [("1", "stale", None)]
    assert fake.pull_reviews(1) == []
    assert _writes(fake) == []


def test_head_moving_while_deciding_the_maintainer_note_ends_stale(tmp_path: Path) -> None:
    fake = _basic_fake()
    config = review_config(tmp_path, fake)

    def run(head: str) -> list[ScanLine]:
        fake.edit_pull_request(1, head=head)
        artifact = artifact_for(tmp_path, fake, 1, BLOCKING)
        return _scan(config, fake, FakeExecutor(artifacts={"1": artifact}))

    assert [(line.outcome, line.action) for line in run("h1")] == [("published", "created")]
    assert [(line.outcome, line.action) for line in run("h2")] == [("published", "created")]
    fake.edit_pull_request(1, head="h3")
    artifact = artifact_for(tmp_path, fake, 1, BLOCKING)
    writes_before = len(_writes(fake))

    def move(
        method: str,
        url: str,
        *,
        timeout: float,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
    ) -> FakeHttpResponse:
        if method == "GET" and "/issues/1/comments" in url:
            fake.edit_pull_request(1, head="moved")
        return fake.request(method, url, timeout=timeout, headers=headers, body=body)

    lines = scan_review(
        config,
        http_request=move,
        executor=FakeExecutor(artifacts={"1": artifact}),
        clock=FakeClock(step=0.01),
    )
    assert [(line.reference, line.outcome, line.action) for line in lines] == [("1", "stale", None)]
    assert _note_bodies(fake, 1) == []
    assert len(_writes(fake)) == writes_before


CAPTURE_SCRIPT = """
import json
import os
import sys

raw = sys.stdin.read()
request = json.loads(raw)
snapshot = request["snapshot"]
artifact = {
    "version": "1",
    "summary": "review",
    "content": {
        "ref": snapshot["ref"],
        "revision": snapshot["revision"],
        "findings": "[]",
    },
}
with open(os.environ["CAPTURE_PATH"], "w", encoding="utf-8") as handle:
    json.dump({"argv": sys.argv, "env": dict(os.environ), "stdin": raw}, handle)
print(json.dumps(artifact))
"""


def test_execution_never_sees_the_app_key_its_path_or_the_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _basic_fake()
    script = tmp_path / "executor.py"
    script.write_text(CAPTURE_SCRIPT, encoding="utf-8")
    capture = tmp_path / "capture.json"
    monkeypatch.setenv("CAPTURE_PATH", str(capture))
    parent_secret = "-".join(("parent", "review", "secret"))
    monkeypatch.setenv("PARENT_" + "SECRET", parent_secret)
    key_path = write_key(tmp_path)
    monkeypatch.setenv("APP_PRIVATE_KEY", private_key_text())
    monkeypatch.setenv("APP_PRIVATE_KEY_PATH", str(key_path))
    monkeypatch.setenv("APP_TOKEN", fake.token)
    config = replace(
        review_config(tmp_path, fake),
        executor_command=(sys.executable, str(script)),
        executor_env=("CAPTURE_PATH", "APP_PRIVATE_KEY", "APP_PRIVATE_KEY_PATH", "APP_TOKEN"),
    )
    lines = _scan_default(config, fake)
    assert [(line.reference, line.outcome) for line in lines] == [("1", "published")]
    captured = json.loads(capture.read_text(encoding="utf-8"))
    blob = json.dumps(captured)
    assert private_key_text() not in blob
    assert str(key_path) not in blob
    assert str(config.private_key_path) not in blob
    assert fake.token not in blob
    assert parent_secret not in blob
    assert "PARENT_SECRET" not in captured["env"]
    assert not {
        "APP_PRIVATE_KEY",
        "APP_PRIVATE_KEY_PATH",
        "APP_TOKEN",
    } & set(captured["env"])
    request = json.loads(captured["stdin"])
    assert set(request["snapshot"]) >= {
        "head",
        "diff",
        "checks",
        "issue_body",
        "acceptance_criteria",
        "out_of_scope",
        "agents_md",
    }
    assert request["snapshot"]["diff"]


def _scan_default(config: ReviewConfig, fake: FakeGitHub) -> list[ScanLine]:
    return scan_review(
        config,
        http_request=fake.request,
        clock=FakeClock(step=0.01),
    )
