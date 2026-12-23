"""Approval checks, publication guards and provider helpers."""

from __future__ import annotations

import time
from collections.abc import Mapping
from pathlib import Path

import pytest
from implement_support import Recorder, approve, artifact, make_provider
from triage_support import issue_revision, private_key_text

from greenhouses.adapters.github import GitHubError, ImplementProvider
from greenhouses.adapters.github.git import GitError
from greenhouses.adapters.github.implement import _closes, _pr_body, _time_left
from greenhouses.core import (
    ArtifactError,
    DeniedError,
    Publication,
    ResultArtifact,
    WorkItem,
    WorkItemRef,
    checked_secret,
)
from greenhouses.fakes import FakeGitHub


def _fake(*, labels: tuple[str, ...] = ()) -> FakeGitHub:
    fake = FakeGitHub(slug="developer-app")
    fake.add_issue(1, title="Issue", body="Do it.", labels=labels)
    return fake


def _api_writes(fake: FakeGitHub) -> list[tuple[str, str, bytes | None]]:
    return [write for write in fake.writes if "/access_tokens" not in write[1]]


def _revision() -> str:
    return issue_revision(title="Issue", body="Do it.")


def _read_provider(tmp_path: Path, fake: FakeGitHub) -> ImplementProvider:
    return make_provider(tmp_path, fake, tmp_path / "unused.git")


def _item(revision: str | None = None) -> WorkItem:
    content = {"title": "Issue", "state": "open", "labels": "", "body": "Do it."}
    return WorkItem(WorkItemRef("1"), revision or _revision(), content)


def _publication(
    provider: ImplementProvider,
    *,
    content: Mapping[str, str] | None = None,
    identity: str | None = None,
    fence: int = 1,
) -> Publication:
    item = _item()
    resolved = content or artifact(item).content
    return Publication.for_item(
        "implement",
        item,
        provider.bot_login if identity is None else identity,
        ResultArtifact("1", "implement", resolved),
        fence,
    )


def test_valid_approval_from_write_maintain_or_admin_reads_the_issue(tmp_path: Path) -> None:
    for permission in ("write", "maintain", "admin"):
        fake = _fake()
        approve(fake, 1, _revision(), permission=permission)
        item = _read_provider(tmp_path, fake).read(WorkItemRef("1"))
        assert item.reference == WorkItemRef("1")
        assert item.revision == _revision()


def test_no_approval_and_label_only_are_denied(tmp_path: Path) -> None:
    fake = _fake(labels=("agent-ready",))
    with pytest.raises(DeniedError, match="no approval"):
        _read_provider(tmp_path, fake).read(WorkItemRef("1"))
    assert not _api_writes(fake)


def test_malformed_short_and_non_hex_approvals_are_denied(tmp_path: Path) -> None:
    fake = _fake()
    fake.add_comment(1, author="maintainer", body="/approve abc123", permission="write")
    fake.add_comment(1, author="maintainer", body="/approve zzzzzzzzzzzz", permission="write")
    fake.add_comment(1, author="maintainer", body="/approve now", permission="write")
    with pytest.raises(DeniedError, match="malformed"):
        _read_provider(tmp_path, fake).read(WorkItemRef("1"))


def test_stale_prefix_is_denied(tmp_path: Path) -> None:
    fake = _fake()
    fake.add_comment(1, author="maintainer", body="/approve " + "0" * 12, permission="write")
    with pytest.raises(DeniedError, match="does not match"):
        _read_provider(tmp_path, fake).read(WorkItemRef("1"))


def test_edited_approval_does_not_count(tmp_path: Path) -> None:
    fake = _fake()
    comment_id = approve(fake, 1, _revision())
    fake.edit_comment(1, comment_id, updated_at="later")
    with pytest.raises(DeniedError, match="edited"):
        _read_provider(tmp_path, fake).read(WorkItemRef("1"))


def test_approver_without_write_permission_is_denied_and_cached(tmp_path: Path) -> None:
    fake = _fake()
    fake.add_comment(1, author="reader", body=f"/approve {_revision()[:12]}", permission="read")
    fake.add_comment(1, author="reader", body=f"/approve {_revision()[:12]}", permission="read")
    with pytest.raises(DeniedError, match="write permission"):
        _read_provider(tmp_path, fake).read(WorkItemRef("1"))
    permission_requests = [
        url for method, url in fake.requests if "collaborators/reader/permission" in url
    ]
    assert len(permission_requests) == 1


def test_missing_permission_access_fails_closed(tmp_path: Path) -> None:
    fake = _fake()
    approve(fake, 1, _revision())
    fake.app_permissions.pop("administration", None)
    with pytest.raises(DeniedError, match="write permission"):
        _read_provider(tmp_path, fake).read(WorkItemRef("1"))


def test_bot_missing_login_and_bad_comments_are_ignored(tmp_path: Path) -> None:
    fake = _fake()
    revision = _revision()
    fake.add_comment(1, author=fake.bot_login, body=f"/approve {revision[:12]}", permission="admin")
    fake.comments[1].extend(
        [
            {"id": 1, "body": None, "user": {"login": "x"}},
            {"id": 2, "body": f"/approve {revision[:12]}", "user": "not-a-mapping"},
            {"id": 3, "body": f"/approve {revision[:12]}", "user": {"login": ""}},
            {"id": 4, "body": "hello", "user": {"login": "x"}},
        ]
    )
    with pytest.raises(DeniedError, match="no approval"):
        _read_provider(tmp_path, fake).read(WorkItemRef("1"))


def test_permission_document_not_mapping_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _fake()
    provider = _read_provider(tmp_path, fake)
    monkeypatch.setattr(provider, "_json", lambda *args, **kwargs: [])
    assert not provider._login_has_write("someone", deadline=time.monotonic() + 5, cache={})


def test_time_left_and_deadline_errors(tmp_path: Path) -> None:
    fake = _fake()
    provider = _read_provider(tmp_path, fake)
    with pytest.raises(GitHubError, match="deadline is spent"):
        _time_left(time.monotonic() - 1)
    with pytest.raises(GitHubError, match="deadline is spent"):
        provider._login_has_write("x", deadline=time.monotonic() - 1, cache={})
    with pytest.raises(GitHubError, match="deadline is spent"):
        provider._create_pull(
            title="feat: x",
            body="b",
            head="h",
            base="main",
            deadline=time.monotonic() - 1,
        )
    with pytest.raises(GitHubError, match="deadline is spent"):
        provider._update_pull(1, title="feat: x", body="b", deadline=time.monotonic() - 1)


def test_provider_without_authentication_denies_git_access(tmp_path: Path) -> None:
    fake = _fake()
    key = tmp_path / "key.pem"
    key.write_text(private_key_text(), encoding="utf-8")
    provider = ImplementProvider(
        repository=fake.repository,
        app_id="1",
        private_key=checked_secret(key.read_text(encoding="utf-8")),
        request=fake.request,
        remote_url=str(tmp_path / "unused.git"),
    )
    with pytest.raises(GitHubError, match="authenticate"):
        provider.prepare_workspace(WorkItemRef("1"))
    provider._bot_login = "app[bot]"
    with pytest.raises(GitHubError, match="authenticate"):
        provider.prepare_workspace(WorkItemRef("1"))


def test_publish_guards_reject_bad_artifacts_before_any_write(tmp_path: Path) -> None:
    fake = _fake()
    provider = _read_provider(tmp_path, fake)
    with pytest.raises(DeniedError, match="identity"):
        provider.publish(_publication(provider, identity="other"), timeout=5.0)
    with pytest.raises(DeniedError, match="missing title"):
        provider.publish(_publication(provider, content={"ref": "1"}), timeout=5.0)
    with pytest.raises(ArtifactError, match="Conventional Commit"):
        provider.publish(
            _publication(provider, content=artifact(_item(), title="bad").content),
            timeout=5.0,
        )
    with pytest.raises(ArtifactError, match="format-patch"):
        provider.publish(
            _publication(provider, content=artifact(_item(), patch="diff --git a/a b/a\n").content),
            timeout=5.0,
        )
    with pytest.raises(ArtifactError, match=r"\.github"):
        provider.publish(
            _publication(
                provider,
                content=artifact(
                    _item(),
                    patch=artifact(_item()).content["patch"].replace("change.txt", ".github/x"),
                ).content,
            ),
            timeout=5.0,
        )
    assert not _api_writes(fake)


def test_pr_body_appends_closes_once() -> None:
    assert _closes("Closes #7", "7")
    assert not _closes("Closes #8", "7")
    without = _pr_body("What was done.", "7", "rev", 2)
    assert "Closes #7" in without
    assert without.endswith("<!-- greenhouses:implement ref=7 revision=rev fence=2 -->")
    already = _pr_body("fixes it\n\nCloses #7", "7", "rev", 2)
    assert already.count("Closes #7") == 1


def test_publish_rejects_expired_timeout(tmp_path: Path) -> None:
    fake = _fake()
    provider = _read_provider(tmp_path, fake)
    with pytest.raises(GitHubError, match="deadline is spent"):
        provider.publish(_publication(provider), timeout=0)


@pytest.mark.parametrize(
    "remote",
    [
        "https://user:pass@github.com/owner/repo.git",
        "http://github.com/owner/repo.git",
        "https://attacker.example/owner/repo.git",
        "https://github.com/owner/other.git",
        "git@github.com:owner/repo.git",
    ],
)
def test_untrusted_remote_url_is_rejected_before_any_git_command(
    tmp_path: Path, remote: str
) -> None:
    fake = _fake()
    recorder = Recorder()
    provider = make_provider(
        tmp_path,
        fake,
        tmp_path / "unused.git",
        runner=recorder,
        remote_url=remote,
    )
    with pytest.raises(GitError, match="remote URL"):
        provider.prepare_workspace(WorkItemRef("1"))
    assert recorder.calls == []
