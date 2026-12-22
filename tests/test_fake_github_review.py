"""Exercise the in-memory GitHub review endpoints and helpers."""

from __future__ import annotations

import base64
import json
from typing import Any

from greenhouses.fakes import FakeGitHub, FakeHttpResponse

_JSON: dict[str, str] = {"Accept": "application/json"}


def _body(response: FakeHttpResponse) -> Any:
    return json.loads(response.body.decode("utf-8"))


def test_fake_pull_request_editing_listing_and_close() -> None:
    fake = FakeGitHub(page_size=1)
    fake.add_issue(1, title="Issue", body="Old", state="open", labels=("a",))
    fake.add_pull_request(2, title="PR", body="Closes #1", head="h1", diff="+one\n")
    fake.add_pull_request(3, title="Closed PR", state="closed", head="h3")
    assert fake.pulls[2]["head"] == "h1"
    assert fake.pulls[3]["head"] == "h3"
    fake.edit_pull_request(
        2, title="New", body="Closes #1\nmore", state="open", head="h2", diff="+two\n"
    )
    assert fake.pulls[2] == {
        "title": "New",
        "body": "Closes #1\nmore",
        "state": "open",
        "head": "h2",
        "diff": "+two\n",
    }
    fake.edit_issue(1, title="Changed", body="New body", state="closed", labels=("b",))
    assert fake.issues[1]["title"] == "Changed"
    assert fake.issues[1]["labels"] == [{"name": "b"}]
    fake.close_issue(2)
    assert fake.pulls[2]["state"] == "closed"
    fake.close_issue(1)
    assert fake.issues[1]["state"] == "closed"
    response = fake.request(
        "GET", "https://api.github.com/repos/owner/repo/pulls?state=open&per_page=1", timeout=5.0
    )
    assert len(_body(response)) == 0
    fake.edit_pull_request(2, state="open")
    response = fake.request(
        "GET", "https://api.github.com/repos/owner/repo/pulls?state=open&per_page=1", timeout=5.0
    )
    assert isinstance(_body(response), list)
    response = fake.request("GET", "https://api.github.com/repos/owner/repo/pulls/2", timeout=5.0)
    assert _body(response)["head"] == {"sha": "h2"}
    diff = fake.request(
        "GET",
        "https://api.github.com/repos/owner/repo/pulls/2",
        timeout=5.0,
        headers={"accept": "application/vnd.github.v3.diff"},
    )
    assert diff.body == b"+two\n"
    plain = fake.request(
        "GET",
        "https://api.github.com/repos/owner/repo/pulls/2",
        timeout=5.0,
        headers={"other": "x"},
    )
    assert "number" in _body(plain)
    missing = fake.request("GET", "https://api.github.com/repos/owner/repo/pulls/99", timeout=5.0)
    assert missing.status == 404


def test_fake_reviews_comments_permissions_and_collaborators() -> None:
    fake = FakeGitHub(
        app_permissions={
            "pull_requests": "write",
            "contents": "read",
            "issues": "read",
            "checks": "read",
            "metadata": "read",
            "administration": "read",
        }
    )
    fake.add_pull_request(1, head="h1")
    fake.add_review(1, author="reviewer-app[bot]", body="comment", event="APPROVE")
    fake.add_review(1, author="reviewer-app[bot]", body="weird", event="OTHER")
    assert fake.pull_reviews(1)[0]["state"] == "APPROVED"
    assert fake.pull_reviews(1)[1]["state"] == "OTHER"
    created = fake.request(
        "POST",
        "https://api.github.com/repos/owner/repo/pulls/1/reviews",
        timeout=5.0,
        body=json.dumps({"body": "new"}).encode(),
    )
    assert created.status == 201
    assert fake.pull_reviews(1)[-1]["event"] == "COMMENT"
    missing = fake.request(
        "POST",
        "https://api.github.com/repos/owner/repo/pulls/99/reviews",
        timeout=5.0,
        body=b"{}",
    )
    assert missing.status == 404
    not_object = fake.request(
        "POST",
        "https://api.github.com/repos/owner/repo/pulls/1/reviews",
        timeout=5.0,
        body=b"[]",
    )
    assert not_object.status == 404
    listing = fake.request(
        "GET", "https://api.github.com/repos/owner/repo/pulls/1/reviews", timeout=5.0
    )
    assert len(_body(listing)) == 3
    fake.add_comment(1, author="maintainer", body="/review", permission="admin")
    assert fake.issue_comments(1)[-1]["author_association"] == "OWNER"
    fake.add_comment(1, author="reader", body="hi", permission="read")
    assert fake.issue_comments(1)[-1]["author_association"] == "NONE"
    fake.add_comment(1, author="direct", body="hi", author_association="COLLABORATOR")
    assert fake.issue_comments(1)[-1]["author_association"] == "COLLABORATOR"
    fake.set_permission("reader", "write")
    assert fake.issue_comments(1)[1]["author_association"] == "MEMBER"
    fake.comments[1].append({"id": 1, "body": "raw"})
    fake.set_permission("reader", "write")
    fake.add_collaborator("other", "write")
    fake.add_collaborator("viewer", "read")
    assert fake.permissions["other"] == "write"
    listed = fake.request(
        "GET",
        "https://api.github.com/repos/owner/repo/collaborators?affiliation=all&per_page=100&page=1",
        timeout=5.0,
    )
    assert listed.status == 200
    entries = {entry["login"]: entry for entry in _body(listed)}
    assert entries["other"] == {
        "login": "other",
        "permissions": {
            "admin": False,
            "maintain": False,
            "push": True,
            "triage": True,
            "pull": True,
        },
        "role_name": "write",
    }
    assert entries["viewer"] == {
        "login": "viewer",
        "permissions": {
            "admin": False,
            "maintain": False,
            "push": False,
            "triage": False,
            "pull": True,
        },
        "role_name": "read",
    }
    without_admin = FakeGitHub(app_permissions={"metadata": "read"})
    denied = without_admin.request(
        "GET",
        "https://api.github.com/repos/owner/repo/collaborators/Other/permission",
        timeout=5.0,
    )
    assert denied.status == 403


def test_fake_checks_files_and_unknown_repo_route() -> None:
    fake = FakeGitHub()
    fake.add_check_run("h1", name="ci", conclusion="neutral")
    runs = fake.request(
        "GET",
        "https://api.github.com/repos/owner/repo/commits/h1/check-runs",
        timeout=5.0,
    )
    assert _body(runs) == {
        "total_count": 1,
        "check_runs": [{"name": "ci", "status": "completed", "conclusion": "neutral"}],
    }
    paged = FakeGitHub(page_size=1)
    paged.add_check_run("h1", name="one")
    paged.add_check_run("h1", name="two")
    first = paged.request(
        "GET",
        "https://api.github.com/repos/owner/repo/commits/h1/check-runs?per_page=1&page=1",
        timeout=5.0,
    )
    assert _body(first)["total_count"] == 2
    assert [run["name"] for run in _body(first)["check_runs"]] == ["one"]
    assert "page=2" in first.headers["link"]
    second = paged.request(
        "GET",
        "https://api.github.com/repos/owner/repo/commits/h1/check-runs?per_page=1&page=2",
        timeout=5.0,
    )
    assert [run["name"] for run in _body(second)["check_runs"]] == ["two"]
    assert "link" not in second.headers
    fake.set_file("AGENTS.md", "shared\n")
    fake.set_file("AGENTS.md", "at head\n", ref="h1")
    response = fake.request(
        "GET",
        "https://api.github.com/repos/owner/repo/contents/AGENTS.md?ref=h1",
        timeout=5.0,
    )
    document = _body(response)
    assert isinstance(document, dict)
    assert base64.b64decode(document["content"]).decode() == "at head\n"
    fallback = fake.request(
        "GET",
        "https://api.github.com/repos/owner/repo/contents/AGENTS.md?ref=h2",
        timeout=5.0,
    )
    document = _body(fallback)
    assert isinstance(document, dict)
    assert base64.b64decode(document["content"]).decode() == "shared\n"
    missing = fake.request(
        "GET",
        "https://api.github.com/repos/owner/repo/contents/MISSING.md",
        timeout=5.0,
    )
    assert missing.status == 404
    unknown = fake.request("GET", "https://api.github.com/repos/owner/repo/mystery", timeout=5.0)
    assert unknown.status == 404
    no_headers = fake.request(
        "GET", "https://api.github.com/repos/owner/repo/pulls/1", timeout=5.0, headers=None
    )
    assert no_headers.status == 404
    fake.add_pull_request(1, head="h1")
    fake.add_review(1, author="someone", body="ignored")
    assert fake.pull_reviews(99) == []
    assert fake.issue_comments(99) == []


def test_fake_models_collaborator_endpoint_app_permissions() -> None:
    fake = FakeGitHub(app_permissions={"metadata": "read", "administration": "read"})
    fake.add_collaborator("Other", "admin")
    listed = fake.request(
        "GET",
        "https://api.github.com/repos/owner/repo/collaborators?per_page=100&page=1",
        timeout=5.0,
    )
    assert listed.status == 200
    assert _body(listed)[0]["permissions"] == {
        "admin": True,
        "maintain": True,
        "push": True,
        "triage": True,
        "pull": True,
    }
    permission = fake.request(
        "GET",
        "https://api.github.com/repos/owner/repo/collaborators/Other/permission",
        timeout=5.0,
    )
    assert permission.status == 200
    assert _body(permission)["permission"] == "admin"
    unknown = fake.request(
        "GET",
        "https://api.github.com/repos/owner/repo/collaborators/nobody/permission",
        timeout=5.0,
    )
    assert _body(unknown)["permission"] == "none"
    documented = FakeGitHub()
    assert documented.app_permissions["administration"] == "read"
    without_admin = FakeGitHub(app_permissions={"metadata": "read"})
    for url in (
        "https://api.github.com/repos/owner/repo/collaborators",
        "https://api.github.com/repos/owner/repo/collaborators/Other/permission",
    ):
        denied = without_admin.request("GET", url, timeout=5.0)
        assert denied.status == 403


def test_fake_enforces_documented_app_permissions() -> None:
    fake = FakeGitHub(slug="reviewer-app")
    fake.add_pull_request(1, body="Closes #10", head="h1")
    fake.add_issue(10, body="Issue")
    fake.add_comment(1, author="maintainer", body="/review", permission="write")
    fake.add_check_run("h1")
    fake.set_file("AGENTS.md", "rules", ref="h1")
    permitted = (
        "https://api.github.com/repos/owner/repo/pulls",
        "https://api.github.com/repos/owner/repo/pulls/1",
        "https://api.github.com/repos/owner/repo/issues/10",
        "https://api.github.com/repos/owner/repo/issues/1/comments",
        "https://api.github.com/repos/owner/repo/commits/h1/check-runs",
        "https://api.github.com/repos/owner/repo/contents/AGENTS.md?ref=h1",
    )
    for url in permitted:
        assert fake.request("GET", url, timeout=5.0).status == 200
    for url in (
        "https://api.github.com/repos/owner/repo/issues/1/unknown",
        "https://api.github.com/repos/owner/repo/pulls/1/unknown",
    ):
        assert fake.request("GET", url, timeout=5.0).status == 404
    without_issues = FakeGitHub(
        slug="reviewer-app",
        app_permissions={"pull_requests": "write", "contents": "read", "checks": "read"},
    )
    without_issues.add_pull_request(1, head="h1")
    for url in (
        "https://api.github.com/repos/owner/repo/issues/1/comments",
        "https://api.github.com/repos/owner/repo/issues/1",
    ):
        assert without_issues.request("GET", url, timeout=5.0).status == 403
    assert (
        without_issues.request(
            "GET", "https://api.github.com/repos/owner/repo/pulls/1", timeout=5.0
        ).status
        == 200
    )
    empty = FakeGitHub(slug="reviewer-app", app_permissions={})
    empty.add_pull_request(1, head="h1")
    for url in (
        "https://api.github.com/repos/owner/repo/pulls/1",
        "https://api.github.com/repos/owner/repo/commits/h1/check-runs",
        "https://api.github.com/repos/owner/repo/contents/AGENTS.md",
    ):
        assert empty.request("GET", url, timeout=5.0).status == 403
    root = empty.request("GET", "https://api.github.com/repos/owner/repo", timeout=5.0)
    assert root.status == 404
