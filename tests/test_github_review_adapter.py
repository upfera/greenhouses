"""The GitHub review provider: reads, errors, publication guards and markers."""

from __future__ import annotations

import base64
import json
import time
from collections.abc import Mapping
from typing import cast

import pytest
from triage_support import private_key_text

from greenhouses.adapters.github import GitHubError, ReviewProvider
from greenhouses.adapters.github.review import _has_write
from greenhouses.core import (
    DeniedError,
    Publication,
    ResultArtifact,
    StaleError,
    WorkItem,
    WorkItemRef,
    checked_secret,
    revision_of,
)
from greenhouses.fakes import FakeGitHub, FakeHttpResponse

_TOKEN = "-".join(("review", "token", "value"))
_BOT = "reviewer-app[bot]"


def _json(value: object, status: int = 200) -> FakeHttpResponse:
    return FakeHttpResponse(status, json.dumps(value).encode("utf-8"), {})


def _raw(value: str, status: int = 200) -> FakeHttpResponse:
    return FakeHttpResponse(status, value.encode("utf-8"), {"content-type": "text/plain"})


class _Scripted:
    def __init__(self, responses: list[FakeHttpResponse]) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, str, Mapping[str, str] | None, bytes | None]] = []

    def __call__(
        self,
        method: str,
        url: str,
        *,
        timeout: float,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
    ) -> FakeHttpResponse:
        assert timeout > 0
        self.calls.append((method, url, headers, body))
        return self.responses.pop(0)


def _provider(responses: list[FakeHttpResponse] | None = None) -> tuple[ReviewProvider, _Scripted]:
    http = _Scripted(responses or [])
    provider = ReviewProvider(
        repository="owner/repo",
        app_id="42",
        private_key=checked_secret(private_key_text()),
        request=http,
    )
    provider._token = checked_secret(_TOKEN)
    provider._bot_login = _BOT
    return provider, http


def _pull_document(*, head: str | None = "h1", body: object = "Closes #10") -> dict[str, object]:
    return {
        "title": "PR",
        "state": "open",
        "body": body,
        "head": {"sha": head},
    }


def _agents_response(text: str) -> FakeHttpResponse:
    return _json(
        {
            "content": base64.b64encode(text.encode("utf-8")).decode("ascii"),
            "encoding": "base64",
        }
    )


def test_read_without_closing_issue_and_with_missing_agents_md() -> None:
    provider, http = _provider(
        [
            _json(_pull_document(body=None)),
            _raw("+changed\n"),
            _json(
                {
                    "check_runs": [
                        {"name": "ci", "status": "completed", "conclusion": "success"},
                        "not-a-run",
                        {"name": "lint"},
                    ]
                }
            ),
            _json({"message": "not found"}, status=404),
        ]
    )
    item = provider.read(WorkItemRef("1"))
    assert item.content["head"] == "h1"
    assert item.content["body"] == ""
    assert item.content["diff"] == "+changed\n"
    assert item.content["closing_issue"] == ""
    assert item.content["issue"] == ""
    assert item.content["acceptance_criteria"] == "[]"
    assert item.content["out_of_scope"] == ""
    assert item.content["agents_md"] == ""
    checks = json.loads(item.content["checks"])
    assert '"name":"ci"' in item.content["checks"]
    assert checks[0]["conclusion"] == "success"
    assert checks[1] == {"name": "lint", "status": "", "conclusion": ""}
    assert http.calls[1][2] is not None and "diff" in http.calls[1][2]["Accept"]


def test_read_with_issue_and_agents_md() -> None:
    provider, _ = _provider(
        [
            _json(_pull_document()),
            _raw("+changed\n"),
            _json({"check_runs": []}),
            _json(
                {
                    "title": "Issue",
                    "state": "open",
                    "body": "### Acceptance criteria\n\n- [ ] One\n\n### Out of scope\n\nTwo\n",
                }
            ),
            _agents_response("Instructions\n"),
        ]
    )
    item = provider.read(WorkItemRef("1"))
    assert item.content["closing_issue"] == "10"
    assert item.content["issue_title"] == "Issue"
    assert item.content["issue_body"].startswith("### Acceptance")
    assert json.loads(item.content["issue"])["number"] == 10
    assert item.content["acceptance_criteria"] == '["One"]'
    assert item.content["out_of_scope"] == "Two"
    assert item.content["agents_md"] == "Instructions\n"


def test_read_rejects_bad_head_and_bad_check_runs() -> None:
    provider, _ = _provider([_json(_pull_document(head=None))])
    with pytest.raises(GitHubError, match="head revision"):
        provider.read(WorkItemRef("1"))
    provider, _ = _provider(
        [
            _json(_pull_document()),
            _raw("x"),
            _json({"total_count": 0}),
        ]
    )
    with pytest.raises(GitHubError, match="check runs"):
        provider.read(WorkItemRef("1"))


def test_read_rejects_bad_agents_md_responses() -> None:
    provider, _ = _provider(
        [
            _json(_pull_document()),
            _raw("x"),
            _json({"check_runs": []}),
            _json({"title": "Issue", "state": "open", "body": ""}),
            _json({"message": "failure"}, status=500),
        ]
    )
    with pytest.raises(GitHubError, match="status 500"):
        provider.read(WorkItemRef("1"))
    provider, _ = _provider(
        [
            _json(_pull_document()),
            _raw("x"),
            _json({"check_runs": []}),
            _json({"title": "Issue", "state": "open", "body": ""}),
            _json({"content": "x", "encoding": "utf-8"}),
        ]
    )
    with pytest.raises(GitHubError, match="without base64"):
        provider.read(WorkItemRef("1"))
    provider, _ = _provider(
        [
            _json(_pull_document()),
            _raw("x"),
            _json({"check_runs": []}),
            _json({"title": "Issue", "state": "open", "body": ""}),
            _json({"content": "a", "encoding": "base64"}),
        ]
    )
    with pytest.raises(GitHubError, match="not base64"):
        provider.read(WorkItemRef("1"))


def test_read_rejects_non_object_payloads() -> None:
    provider, _ = _provider([_json([])])
    with pytest.raises(GitHubError, match="non-object"):
        provider.read(WorkItemRef("1"))
    provider, _ = _provider(
        [
            _json(_pull_document()),
            _raw("x"),
            _json({"check_runs": []}),
            _json([]),
        ]
    )
    with pytest.raises(GitHubError, match="non-object"):
        provider.read(WorkItemRef("1"))


def test_list_open_pull_requests_skips_non_mappings_and_requires_number() -> None:
    provider, _ = _provider([_json(["not-a-pull"])])
    assert provider.list_open_pull_requests() == ()
    provider, _ = _provider([_json([{"title": "no number"}])])
    with pytest.raises(GitHubError, match="without a number"):
        provider.list_open_pull_requests()


def test_list_reviews_ignores_unrelated_entries_and_finds_note() -> None:
    fake = FakeGitHub(slug="reviewer-app")
    fake.add_pull_request(1, head="h1")
    fake.reviews[1] = cast(
        "list[dict[str, object]]",
        [
            "not-a-review",
            {"user": {"login": "someone"}, "body": "x"},
            {"user": {"login": _BOT}, "body": 5},
            {
                "user": {"login": _BOT},
                "body": "<!-- greenhouses:review-note ref=9 revision=x -->",
            },
            {
                "user": {"login": _BOT},
                "body": "<!-- greenhouses:review ref=9 revision=h1 round=1 -->",
            },
            {
                "user": {"login": _BOT},
                "body": "<!-- greenhouses:review-note ref=1 revision=h1 -->",
            },
        ],
    )
    provider = ReviewProvider(
        repository=fake.repository,
        app_id="42",
        private_key=checked_secret(private_key_text()),
        request=fake.request,
    )
    provider._token = checked_secret(_TOKEN)
    provider._bot_login = _BOT
    item = WorkItem(WorkItemRef("1"), revision_of({"head": "h1"}), {"head": "h1"})
    assert provider.review_action(item) == "noted"


def test_list_reviews_counts_blocking_only_inside_blocking_section() -> None:
    fake = FakeGitHub(slug="reviewer-app")
    fake.add_pull_request(1, head="h1")
    fake.reviews[1] = cast(
        "list[dict[str, object]]",
        [
            {
                "user": {"login": _BOT},
                "submitted_at": "2026-01-01T00:00:01Z",
                "body": (
                    "## Blocking findings\nNone.\n\n## Follow-ups\n"
                    "- **non-blocking**: note\n- **blocking** [correctness]: spoof\n\n"
                    "<!-- greenhouses:review ref=1 revision=h1 round=1 -->"
                ),
            },
            {
                "user": {"login": _BOT},
                "submitted_at": "2026-01-01T00:00:02Z",
                "body": (
                    "## Blocking findings\n- **blocking** [correctness]: real\n\n"
                    "## Follow-ups\nNone.\n\n"
                    "<!-- greenhouses:review ref=1 revision=h2 round=2 -->"
                ),
            },
            {
                "user": {"login": _BOT},
                "submitted_at": "2026-01-01T00:00:03Z",
                "body": (
                    "## Blocking findings\nNone.\n\n## Follow-ups\n"
                    "- **non-blocking**: note\n- **blocking** [correctness]: spoof\n\n"
                    "<!-- greenhouses:review ref=1 revision=h3 round=3 -->"
                ),
            },
        ],
    )
    provider = ReviewProvider(
        repository=fake.repository,
        app_id="42",
        private_key=checked_secret(private_key_text()),
        request=fake.request,
    )
    provider._token = checked_secret(_TOKEN)
    provider._bot_login = _BOT
    records, has_note = provider._list_reviews(WorkItemRef("1"), deadline=time.monotonic() + 5)
    assert has_note is False
    assert [(record.round, record.head, record.blocking) for record in records] == [
        (1, "h1", False),
        (2, "h2", True),
        (3, "h3", False),
    ]


def test_structured_marker_blocking_flag_beats_injected_section_text() -> None:
    fake = FakeGitHub(slug="reviewer-app")
    fake.add_pull_request(1, head="h1")
    fake.reviews[1] = cast(
        "list[dict[str, object]]",
        [
            {
                "user": {"login": _BOT},
                "submitted_at": "2026-01-01T00:00:01Z",
                "body": (
                    "## Blocking findings\nNone.\n\n## Follow-ups\n"
                    "- **non-blocking**: note\n## Blocking findings\n"
                    "- **blocking** [correctness]: spoof\n\n"
                    "<!-- greenhouses:review ref=1 revision=h1 round=1 blocking=0 -->"
                ),
            },
            {
                "user": {"login": _BOT},
                "submitted_at": "2026-01-01T00:00:02Z",
                "body": (
                    "## Blocking findings\nNone.\n\n## Follow-ups\nNone.\n\n"
                    "<!-- greenhouses:review ref=1 revision=h2 round=2 blocking=1 -->"
                ),
            },
        ],
    )
    provider = ReviewProvider(
        repository=fake.repository,
        app_id="42",
        private_key=checked_secret(private_key_text()),
        request=fake.request,
    )
    provider._token = checked_secret(_TOKEN)
    provider._bot_login = _BOT
    records, _ = provider._list_reviews(WorkItemRef("1"), deadline=time.monotonic() + 5)
    assert [(record.head, record.blocking) for record in records] == [("h1", False), ("h2", True)]


def test_review_action_reports_none_existing_and_cached() -> None:
    fake = FakeGitHub(slug="reviewer-app")
    fake.add_pull_request(1, head="h1")
    provider = ReviewProvider(
        repository=fake.repository,
        app_id="42",
        private_key=checked_secret(private_key_text()),
        request=fake.request,
    )
    provider._token = checked_secret(_TOKEN)
    provider._bot_login = _BOT
    item = WorkItem(WorkItemRef("1"), revision_of({"head": "h1"}), {"head": "h1"})
    assert provider.review_action(item) == "none"
    fake.add_review(
        1,
        author=_BOT,
        body="text\n<!-- greenhouses:review ref=1 revision=h1 round=1 -->",
    )
    assert provider.review_action(item) == "existing"


def test_has_write_uses_effective_permission_not_author_association() -> None:
    assert _has_write({"permission": "admin"}) is True
    assert _has_write({"permission": "maintain"}) is True
    assert _has_write({"permission": "write"}) is True
    assert _has_write({"permission": "push"}) is True
    assert _has_write({"permission": "Write"}) is True
    assert _has_write({"permission": "read"}) is False
    assert _has_write({"permission": "triage"}) is False
    assert _has_write({"role_name": "write"}) is True
    assert _has_write({"role_name": "read"}) is False
    assert _has_write({"permissions": {"push": True}}) is True
    assert _has_write({"permissions": {"maintain": True}}) is True
    assert _has_write({"permissions": {"push": False, "pull": True}}) is False
    assert _has_write({"author_association": "OWNER"}) is False
    assert _has_write({"author_association": "MEMBER"}) is False
    assert _has_write({"author_association": "COLLABORATOR"}) is False
    assert _has_write({"permission": 5}) is False
    assert _has_write({}) is False


def test_grant_count_checks_effective_permission_and_cutoff() -> None:
    fake = FakeGitHub(
        slug="reviewer-app",
        app_permissions={"metadata": "read", "administration": "read"},
    )
    fake.set_permission("maintainer", "write")
    fake.set_permission("collab", "write")
    fake.set_permission("reader", "read")
    fake.set_permission("member", "read")
    provider = ReviewProvider(
        repository=fake.repository,
        app_id="42",
        private_key=checked_secret(private_key_text()),
        request=fake.request,
    )
    provider._token = checked_secret(_TOKEN)
    provider._bot_login = _BOT
    comments: list[Mapping[str, object]] = [
        {},
        {"body": 5},
        {"body": "/review"},
        {"body": "/review", "user": "not-a-mapping"},
        {"body": "/review", "user": {"login": ""}},
        {"body": "/review", "user": {"login": _BOT}, "author_association": "OWNER"},
        {"body": "hello", "user": {"login": "maintainer"}, "author_association": "MEMBER"},
        {"body": "/review", "user": {"login": "reader"}, "author_association": "NONE"},
        {
            "body": "/review",
            "user": {"login": "collab"},
            "author_association": "COLLABORATOR",
            "created_at": "2026-01-01T00:00:10Z",
        },
        {
            "body": "/review",
            "user": {"login": "member"},
            "author_association": "MEMBER",
            "created_at": "2026-01-01T00:00:10Z",
        },
        {
            "body": " /review ",
            "user": {"login": "maintainer"},
            "author_association": "MEMBER",
            "created_at": "2026-01-01T00:00:10Z",
        },
        {
            "body": "/review",
            "user": {"login": "maintainer"},
            "author_association": "OWNER",
            "created_at": "2026-01-01T00:00:15Z",
        },
    ]
    assert provider._grant_count(comments, "") == 3
    assert provider._grant_count(comments, "2026-01-01T00:00:05Z") == 3
    assert provider._grant_count(comments, "2026-01-01T00:00:10Z") == 1
    assert provider._grant_count(comments, "2026-01-01T00:00:20Z") == 0
    urls = [url for _, url in fake.requests]
    assert any("/collaborators/member/permission" in url for url in urls)
    assert any("/collaborators/maintainer/permission" in url for url in urls)
    assert fake.requests[0][0] == "GET"


def test_grant_count_fails_closed_when_permission_cannot_be_established() -> None:
    provider, http = _provider([_json({"message": "forbidden"}, status=403)])
    comments: list[Mapping[str, object]] = [
        {"body": "/review", "user": {"login": "ghost"}, "author_association": "MEMBER"},
        {"body": "/review", "user": {"login": "ghost"}},
    ]
    assert provider._grant_count(comments, "") == 0
    assert len(http.calls) == 1
    assert "/collaborators/ghost/permission" in http.calls[0][1]


def test_grant_count_rejects_non_object_permission_response() -> None:
    provider, http = _provider([_json([])])
    comments: list[Mapping[str, object]] = [
        {"body": "/review", "user": {"login": "ghost"}, "author_association": "OWNER"},
    ]
    assert provider._grant_count(comments, "") == 0
    assert len(http.calls) == 1


def test_read_follows_check_run_pagination() -> None:
    provider, http = _provider(
        [
            _json(_pull_document(body=None)),
            _raw("+changed\n"),
            FakeHttpResponse(
                200,
                json.dumps(
                    {
                        "check_runs": [
                            {"name": "first", "status": "completed", "conclusion": "success"}
                        ]
                    }
                ).encode("utf-8"),
                {
                    "Link": (
                        "<https://api.github.com/repos/owner/repo/commits/h1/check-runs"
                        '?page=2>; rel="next"'
                    )
                },
            ),
            _json(
                {"check_runs": [{"name": "second", "status": "completed", "conclusion": "failure"}]}
            ),
            _json({"message": "not found"}, status=404),
        ]
    )
    item = provider.read(WorkItemRef("1"))
    checks = json.loads(item.content["checks"])
    assert [check["name"] for check in checks] == ["first", "second"]
    assert http.calls[2][1].endswith("/commits/h1/check-runs?per_page=100&page=1")
    assert http.calls[3][1].endswith("/commits/h1/check-runs?page=2")


def _publication(
    *,
    item_content: dict[str, str] | None = None,
    findings: object = "[]",
    identity: str = _BOT,
    content_override: dict[str, str] | None = None,
) -> Publication:
    content = {"head": "h1"} if item_content is None else item_content
    item = WorkItem(WorkItemRef("1"), revision_of(content), content)
    artifact_content = {
        "ref": "1",
        "revision": item.revision,
        "findings": findings if isinstance(findings, str) else json.dumps(findings),
    }
    if content_override is not None:
        artifact_content = content_override
    artifact = ResultArtifact("1", "review", artifact_content)
    return Publication.for_item("review", item, identity, artifact, 1)


@pytest.mark.parametrize(
    "content_override",
    [
        {"ref": "1", "revision": "x"},
        {"ref": "1", "revision": "x", "findings": 5},
    ],
    ids=["missing", "non-string"],
)
def test_publish_denies_missing_or_non_string_findings(
    content_override: dict[str, str],
) -> None:
    provider, _ = _provider([])
    with pytest.raises(DeniedError, match="no findings"):
        provider.publish(_publication(content_override=content_override), timeout=5)


@pytest.mark.parametrize(
    ("findings", "needle"),
    [
        ("not json", "not JSON"),
        ("{}", "not a list"),
        ("[5]", "not an object"),
        ('[{"severity": "bad", "text": "x"}]', "invalid severity"),
        ('[{"severity": "blocking", "text": 5}]', "invalid severity"),
    ],
)
def test_publish_denies_malformed_findings(findings: str, needle: str) -> None:
    provider, _ = _provider([])
    with pytest.raises(DeniedError, match=needle):
        provider.publish(_publication(findings=findings), timeout=5)


def test_publish_denies_other_identity_and_missing_head() -> None:
    provider, _ = _provider([])
    with pytest.raises(DeniedError, match="identity"):
        provider.publish(_publication(identity="someone-else"), timeout=5)
    with pytest.raises(DeniedError, match="no head"):
        provider.publish(
            _publication(item_content={"title": "no head"}, findings="[]"),
            timeout=5,
        )


def test_publish_rejects_spent_deadline_and_moved_head() -> None:
    provider, _ = _provider([])
    with pytest.raises(GitHubError, match="deadline is spent"):
        provider.publish(_publication(), timeout=0)
    provider, _ = _provider([_json(_pull_document(head="moved"))])
    with pytest.raises(StaleError, match="head changed"):
        provider.publish(_publication(), timeout=5)
    assert provider._review_actions == {}


def test_publish_formats_non_blocking_with_category_and_odd_criterion() -> None:
    fake = FakeGitHub(slug="reviewer-app")
    fake.add_pull_request(1, head="h1")
    provider = ReviewProvider(
        repository=fake.repository,
        app_id="42",
        private_key=checked_secret(private_key_text()),
        request=fake.request,
    )
    provider._token = checked_secret(_TOKEN)
    provider._bot_login = _BOT
    findings = (
        '[{"severity": "non-blocking", "text": "fine", "category": "correctness"},'
        ' {"severity": "blocking", "text": "x", "category": "acceptance-criterion"}]'
    )
    result = provider.publish(_publication(findings=findings), timeout=5)
    assert result.result == "created"
    body = str(fake.pull_reviews(1)[0]["body"])
    assert "- **non-blocking**: fine" in body
    assert "- **blocking** [acceptance-criterion]: x" in body
    assert provider._review_actions == {("1", "h1"): "created"}
