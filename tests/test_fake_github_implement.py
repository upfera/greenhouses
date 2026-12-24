"""Exercise the in-memory GitHub pull-request creation and update endpoints."""

from __future__ import annotations

import json
from typing import Any

from greenhouses.fakes import FakeGitHub


def _json(response: Any) -> Any:
    return json.loads(response.body.decode("utf-8"))


def test_fake_lists_pulls_by_state_head_and_branch_ref() -> None:
    fake = FakeGitHub()
    fake.add_pull_request(1, title="Plain", state="open")
    fake.add_pull_request(2, title="Branched", state="closed", branch="greenhouses/issue-2")
    listed = fake.request(
        "GET",
        "https://api.github.com/repos/owner/repo/pulls?state=all&per_page=100&page=1",
        timeout=5.0,
    )
    assert [entry["number"] for entry in _json(listed)] == [1, 2]
    plain = _json(listed)[0]
    assert plain["head"] == {"sha": "head-1"}
    assert plain["base"] == {"sha": "base"}
    branched = _json(listed)[1]
    assert branched["head"]["ref"] == "greenhouses/issue-2"
    assert branched["base"]["ref"] == "main"
    filtered = fake.request(
        "GET",
        "https://api.github.com/repos/owner/repo/pulls"
        "?state=all&head=owner:greenhouses/issue-2&per_page=100&page=1",
        timeout=5.0,
    )
    assert [entry["number"] for entry in _json(filtered)] == [2]
    default_ref = fake.request(
        "GET",
        "https://api.github.com/repos/owner/repo/pulls?head=owner:head-1",
        timeout=5.0,
    )
    assert [entry["number"] for entry in _json(default_ref)] == [1]
    open_only = fake.request(
        "GET", "https://api.github.com/repos/owner/repo/pulls?state=open", timeout=5.0
    )
    assert [entry["number"] for entry in _json(open_only)] == [1]


def test_fake_creates_and_updates_a_pull_request_through_the_api() -> None:
    fake = FakeGitHub()
    created = fake.request(
        "POST",
        "https://api.github.com/repos/owner/repo/pulls",
        timeout=5.0,
        body=json.dumps(
            {
                "title": "feat: change",
                "body": "Closes #1",
                "head": "greenhouses/issue-1",
                "base": "main",
            }
        ).encode(),
    )
    assert created.status == 201
    document = _json(created)
    number = document["number"]
    assert document["head"]["ref"] == "greenhouses/issue-1"
    assert document["base"]["ref"] == "main"
    assert fake.pulls[number]["title"] == "feat: change"

    updated = fake.request(
        "PATCH",
        f"https://api.github.com/repos/owner/repo/pulls/{number}",
        timeout=5.0,
        body=json.dumps({"title": "fix: updated"}).encode(),
    )
    assert updated.status == 200
    assert _json(updated)["title"] == "fix: updated"
    assert _json(updated)["body"] == "Closes #1"

    invalid = fake.request(
        "POST",
        "https://api.github.com/repos/owner/repo/pulls",
        timeout=5.0,
        body=b"[]",
    )
    assert invalid.status == 422
    empty = fake.request(
        "POST",
        "https://api.github.com/repos/owner/repo/pulls",
        timeout=5.0,
        body=json.dumps({"title": "feat: x", "head": "", "base": "main"}).encode(),
    )
    assert empty.status == 422
    bad_patch = fake.request(
        "PATCH",
        f"https://api.github.com/repos/owner/repo/pulls/{number}",
        timeout=5.0,
        body=b"[]",
    )
    assert bad_patch.status == 404
    missing = fake.request(
        "PATCH",
        "https://api.github.com/repos/owner/repo/pulls/99",
        timeout=5.0,
        body=b"{}",
    )
    assert missing.status == 404


def test_fake_edits_a_comment_and_ignores_missing_ids() -> None:
    fake = FakeGitHub()
    fake.add_issue(1, title="Issue")
    comment_id = fake.add_comment(1, author="maintainer", body="/approve abc", permission="write")
    fake.edit_comment(1, comment_id, body="/approve xyz", updated_at="later")
    comment = fake.issue_comments(1)[0]
    assert comment["body"] == "/approve xyz"
    assert comment["updated_at"] == "later"
    original_created = comment["created_at"]
    fake.edit_comment(1, comment_id, created_at="earlier")
    assert comment["created_at"] == "earlier"
    fake.edit_comment(1, 999, body="ignored")
    fake.edit_comment(99, comment_id, body="ignored")
    assert comment["created_at"] == "earlier"
    assert original_created != "earlier"
