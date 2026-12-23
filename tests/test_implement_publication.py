"""Git publication, approval revisions, credential isolation and branch reuse."""

from __future__ import annotations

import time
from collections.abc import Mapping
from pathlib import Path

import pytest
from implement_support import (
    Recorder,
    approve,
    command_index,
    commit_on_branch,
    git,
    make_provider,
    make_remote,
    patch_for,
    publication,
)
from triage_support import issue_revision, private_key_text

from greenhouses.adapters.github import GitHubError
from greenhouses.core import ArtifactError, DeniedError, WorkItemRef
from greenhouses.fakes import FakeGitHub, FakeHttpResponse


def _fake() -> FakeGitHub:
    fake = FakeGitHub(slug="developer-app")
    fake.add_issue(1, title="Issue", body="Do it.")
    return fake


def _approved(tmp_path: Path, *, branch: str = "main") -> tuple[FakeGitHub, Path]:
    fake = _fake()
    approve(fake, 1, issue_revision(title="Issue", body="Do it."))
    origin = make_remote(tmp_path, branch=branch)
    return fake, origin


def _api_writes(fake: FakeGitHub) -> list[tuple[str, str, bytes | None]]:
    return [write for write in fake.writes if "/access_tokens" not in write[1]]


def _commit_count(origin: Path, branch: str) -> int:
    output = git(["rev-list", "--count", f"refs/heads/{branch}"], cwd=origin)
    return int(output.strip())


def _author_identity(origin: Path, branch: str) -> list[tuple[str, ...]]:
    output = git(["log", "--format=%an%x00%ae", f"main..refs/heads/{branch}"], cwd=origin)
    return [tuple(line.split("\0")) for line in output.splitlines() if line]


def test_publish_creates_branch_and_pr_and_isolates_credentials(
    tmp_path: Path,
) -> None:
    fake, origin = _approved(tmp_path)
    recorder = Recorder()
    provider = make_provider(tmp_path, fake, origin, runner=recorder)
    item = provider.read(WorkItemRef("1"))
    result = provider.publish(publication(item, provider), timeout=20.0)
    assert result.result == "created"
    assert len(fake.pulls) == 1
    number, pull = next(iter(fake.pulls.items()))
    assert fake.pull_refs[number] == {"head": "greenhouses/issue-1", "base": "main"}
    assert pull["title"] == "feat: implement the issue"
    body = str(pull["body"])
    assert "Closes #1" in body
    assert "<!-- greenhouses:implement ref=1 revision=" in body
    assert _commit_count(origin, "greenhouses/issue-1") == 2
    assert _commit_count(origin, "main") == 1
    authors = _author_identity(origin, "greenhouses/issue-1")
    assert authors == [("developer-app[bot]", "12345+developer-app[bot]@users.noreply.github.com")]

    token = fake.token
    key = private_key_text()
    key_path = str(tmp_path / "app.pem")
    for argv, _env, _cwd, _input in recorder.calls:
        joined = " ".join(argv)
        assert token not in joined
        assert key not in joined
        assert key_path not in joined
        assert "--force" not in argv and "-f" not in argv
        assert "--force-with-lease" not in argv
        assert "merge" not in argv and "config" not in argv
    clone_calls = command_index(recorder, "clone")
    push_calls = command_index(recorder, "push")
    assert clone_calls and push_calls
    for _argv, env, _cwd, _input in recorder.calls:
        values = " ".join(env.values())
        assert token not in values
        assert key not in values and key_path not in values
    push_argv = recorder.calls[push_calls[0]][0]
    assert push_argv[-1] == "refs/heads/greenhouses/issue-1:refs/heads/greenhouses/issue-1"

    workspace = Path(provider.workspace_path(WorkItemRef("1")))
    config_text = (workspace / ".git" / "config").read_text(encoding="utf-8")
    assert token not in config_text
    assert key_path not in config_text and key not in config_text
    assert "credential" not in config_text.lower()
    assert str(origin) in config_text
    assert git(["remote", "get-url", "origin"], cwd=workspace).strip() == str(origin)
    for path in workspace.rglob("*"):
        if path.is_file():
            data = path.read_bytes().decode("utf-8", errors="ignore")
            assert token not in data and key_path not in data and key not in data
    first = provider.workspace_path(WorkItemRef("1"))
    assert first == str(workspace)
    assert len(command_index(recorder, "clone")) == 2


def test_repeat_same_revision_writes_nothing(tmp_path: Path) -> None:
    fake, origin = _approved(tmp_path)
    recorder = Recorder()
    provider = make_provider(tmp_path, fake, origin, runner=recorder)
    item = provider.read(WorkItemRef("1"))
    first = publication(item, provider, fence=1)
    assert provider.publish(first, timeout=20.0).result == "created"
    writes = len(fake.writes)
    pushes = len(command_index(recorder, "push"))
    second = publication(item, provider, fence=2)
    result = provider.publish(second, timeout=20.0)
    assert result.result == "existing"
    assert len(fake.writes) == writes
    assert len(command_index(recorder, "push")) == pushes
    assert _commit_count(origin, "greenhouses/issue-1") == 2
    assert provider.implement_action(item) == "existing"


def test_newer_revision_adds_commits_to_the_same_pull_request(tmp_path: Path) -> None:
    fake, origin = _approved(tmp_path)
    recorder = Recorder()
    provider = make_provider(tmp_path, fake, origin, runner=recorder)
    item = provider.read(WorkItemRef("1"))
    first = publication(
        item,
        provider,
        patch=patch_for("one.txt", "one\n"),
    )
    assert provider.publish(first, timeout=20.0).result == "created"
    number = next(iter(fake.pulls))
    fake.edit_issue(1, body="Do it again.")
    new_revision = issue_revision(title="Issue", body="Do it again.")
    approve(fake, 1, new_revision, author="maintainer", permission="admin")
    updated_item = provider.read(WorkItemRef("1"))
    second = publication(
        updated_item,
        provider,
        fence=2,
        title="fix: follow up",
        patch=patch_for("two.txt", "two\n"),
    )
    assert provider.publish(second, timeout=20.0).result == "updated"
    assert len(fake.pulls) == 1
    assert fake.pulls[number]["title"] == "fix: follow up"
    assert f"revision={updated_item.revision}" in str(fake.pulls[number]["body"])
    assert _commit_count(origin, "greenhouses/issue-1") == 3
    assert len(command_index(recorder, "push")) == 2
    assert len(_author_identity(origin, "greenhouses/issue-1")) == 2
    post_pulls = [
        write for write in fake.writes if write[0] == "POST" and write[1].endswith("/pulls")
    ]
    assert len(post_pulls) == 1
    assert any(write[0] == "PATCH" for write in fake.writes)


def test_failed_push_run_leaves_and_reuses_the_branch(tmp_path: Path) -> None:
    fake, origin = _approved(tmp_path)
    provider = make_provider(tmp_path, fake, origin)
    item = provider.read(WorkItemRef("1"))

    def failing(
        method: str,
        url: str,
        *,
        timeout: float,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
    ) -> FakeHttpResponse:
        if method == "POST" and url.endswith("/pulls"):
            return FakeHttpResponse(500, b"{}", {})
        return fake.request(method, url, timeout=timeout, headers=headers, body=body)

    provider._request = failing
    with pytest.raises(GitHubError, match="status 500"):
        provider.publish(publication(item, provider), timeout=20.0)
    assert _commit_count(origin, "greenhouses/issue-1") == 2
    assert fake.pulls == {}
    provider._request = fake.request
    result = provider.publish(publication(item, provider, fence=2), timeout=20.0)
    assert result.result == "created"
    assert _commit_count(origin, "greenhouses/issue-1") == 2
    assert len(fake.pulls) == 1


def test_foreign_author_branch_is_denied(tmp_path: Path) -> None:
    fake, origin = _approved(tmp_path)
    commit_on_branch(
        origin,
        branch="greenhouses/issue-1",
        path="foreign.txt",
        content="x\n",
        name="Intruder",
        email="intruder@example.com",
    )
    recorder = Recorder()
    provider = make_provider(tmp_path, fake, origin, runner=recorder)
    item = provider.read(WorkItemRef("1"))
    with pytest.raises(DeniedError, match="another author"):
        provider.publish(publication(item, provider), timeout=20.0)
    assert not _api_writes(fake)
    assert not command_index(recorder, "push")
    assert _commit_count(origin, "greenhouses/issue-1") == 2


def test_foreign_commit_with_the_app_name_and_email_is_denied(tmp_path: Path) -> None:
    fake, origin = _approved(tmp_path)
    commit_on_branch(
        origin,
        branch="greenhouses/issue-1",
        path="prior.txt",
        content="x\n",
        name="developer-app[bot]",
        email="12345+developer-app[bot]@users.noreply.github.com",
    )
    recorder = Recorder()
    provider = make_provider(tmp_path, fake, origin, runner=recorder)
    item = provider.read(WorkItemRef("1"))
    with pytest.raises(DeniedError, match="not attributable"):
        provider.publish(publication(item, provider), timeout=20.0)
    assert not _api_writes(fake)
    assert not command_index(recorder, "push")
    assert _commit_count(origin, "greenhouses/issue-1") == 2


def test_patch_that_does_not_apply_fails_without_pushing(tmp_path: Path) -> None:
    fake, origin = _approved(tmp_path)
    recorder = Recorder()
    provider = make_provider(tmp_path, fake, origin, runner=recorder)
    item = provider.read(WorkItemRef("1"))
    bad = (
        "From 0000000000000000000000000000000000000000 Mon Sep 17 00:00:00 2001\n"
        "From: Greenhouses <greenhouses@example.com>\n"
        "Date: Thu, 1 Jan 2026 00:00:00 +0000\n"
        "Subject: [PATCH] feat: change\n"
        "\n---\n"
        "diff --git a/README.md b/README.md\n"
        "--- a/README.md\n"
        "+++ b/README.md\n"
        "@@ -1,1 +1,1 @@\n"
        "-missing\n"
        "+changed\n"
    )
    with pytest.raises(ArtifactError, match="does not apply cleanly"):
        provider.publish(publication(item, provider, patch=bad), timeout=20.0)
    assert not command_index(recorder, "push")
    assert not _api_writes(fake)


def test_refuses_to_publish_to_the_default_branch(tmp_path: Path) -> None:
    fake, origin = _approved(tmp_path, branch="greenhouses/issue-1")
    provider = make_provider(tmp_path, fake, origin)
    item = provider.read(WorkItemRef("1"))
    with pytest.raises(DeniedError, match="default branch"):
        provider.publish(publication(item, provider), timeout=20.0)
    assert not _api_writes(fake)
    assert _commit_count(origin, "greenhouses/issue-1") == 1


def test_existing_pr_without_remote_branch_returns_existing(tmp_path: Path) -> None:
    fake, origin = _approved(tmp_path)
    item = make_provider(tmp_path, fake, origin).read(WorkItemRef("1"))
    fake.add_pull_request(
        5,
        title="feat: old",
        body=f"Closes #1\n\n<!-- greenhouses:implement ref=1 revision={item.revision} fence=1 -->",
        branch="greenhouses/issue-1",
        base="main",
    )
    provider = make_provider(tmp_path, fake, origin)
    result = provider.publish(publication(item, provider, fence=2), timeout=20.0)
    assert result.result == "existing"
    assert not _api_writes(fake)


def test_existing_pr_with_default_branch_name_is_denied(tmp_path: Path) -> None:
    fake, origin = _approved(tmp_path, branch="greenhouses/issue-1")
    item = make_provider(tmp_path, fake, origin).read(WorkItemRef("1"))
    fake.add_pull_request(
        5,
        title="feat: old",
        body=f"Closes #1\n\n<!-- greenhouses:implement ref=1 revision={item.revision} fence=1 -->",
        branch="greenhouses/issue-1",
        base="main",
    )
    provider = make_provider(tmp_path, fake, origin)
    with pytest.raises(DeniedError, match="default branch"):
        provider.publish(publication(item, provider, fence=2), timeout=20.0)


def test_existing_pr_with_foreign_branch_is_denied(tmp_path: Path) -> None:
    fake, origin = _approved(tmp_path)
    item = make_provider(tmp_path, fake, origin).read(WorkItemRef("1"))
    fake.add_pull_request(
        5,
        title="feat: old",
        body=f"Closes #1\n\n<!-- greenhouses:implement ref=1 revision={item.revision} fence=1 -->",
        branch="greenhouses/issue-1",
        base="main",
    )
    commit_on_branch(
        origin,
        branch="greenhouses/issue-1",
        path="foreign.txt",
        content="x\n",
        name="Intruder",
        email="intruder@example.com",
    )
    provider = make_provider(tmp_path, fake, origin)
    with pytest.raises(DeniedError, match="another author"):
        provider.publish(publication(item, provider, fence=2), timeout=20.0)


def test_implement_action_reports_existing_updated_and_created(tmp_path: Path) -> None:
    fake, origin = _approved(tmp_path)
    provider = make_provider(tmp_path, fake, origin)
    item = provider.read(WorkItemRef("1"))
    assert provider.implement_action(item) == "created"
    fake.add_pull_request(
        5,
        title="feat: old",
        body="no marker yet",
        branch="greenhouses/issue-1",
        base="main",
    )
    assert provider.implement_action(item) == "updated"
    fake.edit_pull_request(
        5,
        body="<!-- greenhouses:implement ref=1 revision=old fence=1 -->",
    )
    assert provider.implement_action(item) == "updated"
    fake.edit_pull_request(
        5,
        body=f"<!-- greenhouses:implement ref=1 revision={item.revision} fence=1 -->",
    )
    assert provider.implement_action(item) == "existing"


def test_pull_listing_ignores_unrelated_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, origin = _approved(tmp_path)
    provider = make_provider(tmp_path, fake, origin)
    monkeypatch.setattr(
        provider,
        "_pages",
        lambda *args, **kwargs: [
            "not a mapping",
            {"head": {"ref": "other"}, "number": 1},
            {"head": "not a mapping", "number": "bad"},
            {"head": {"ref": "greenhouses/issue-1"}, "number": "bad"},
            {"head": {"sha": "x"}, "number": 3},
        ],
    )
    found = provider._pull_for_branch("greenhouses/issue-1", deadline=time.monotonic() + 5)
    assert found is not None and found[1] == 3


def _new_file_section(path: str, content: str) -> str:
    lines = content.splitlines()
    body = "".join(f"+{line}\n" for line in lines)
    return (
        f"diff --git a/{path} b/{path}\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        f"+++ b/{path}\n"
        f"@@ -0,0 +1,{len(lines)} @@\n"
        f"{body}"
    )


def _deletion_section(path: str, content: str) -> str:
    lines = content.splitlines()
    body = "".join(f"-{line}\n" for line in lines)
    return (
        f"diff --git a/{path} b/{path}\n"
        "deleted file mode 100644\n"
        f"--- a/{path}\n"
        "+++ /dev/null\n"
        f"@@ -1,{len(lines)} +0,0 @@\n"
        f"{body}"
    )


def test_newer_revision_overcomes_overlapping_changes(tmp_path: Path) -> None:
    fake, origin = _approved(tmp_path)
    provider = make_provider(tmp_path, fake, origin)
    item = provider.read(WorkItemRef("1"))
    first = publication(
        item,
        provider,
        patch=(patch_for("one.txt", "one\n") + _new_file_section("kept.txt", "kept\n")),
    )
    assert provider.publish(first, timeout=20.0).result == "created"
    fake.edit_issue(1, body="Do it better.")
    new_revision = issue_revision(title="Issue", body="Do it better.")
    approve(fake, 1, new_revision, author="maintainer", permission="admin")
    updated_item = provider.read(WorkItemRef("1"))
    second = publication(
        updated_item,
        provider,
        fence=2,
        title="fix: update the overlap",
        patch=patch_for("one.txt", "two\n") + _deletion_section("README.md", "base\n"),
    )
    assert provider.publish(second, timeout=20.0).result == "updated"
    assert len(fake.pulls) == 1
    assert _commit_count(origin, "greenhouses/issue-1") == 3
    assert git(["show", "refs/heads/greenhouses/issue-1:one.txt"], cwd=origin) == "two\n"
    assert git(["show", "refs/heads/greenhouses/issue-1:kept.txt"], cwd=origin) == "kept\n"
    tree = git(
        ["ls-tree", "-r", "--name-only", "refs/heads/greenhouses/issue-1"], cwd=origin
    ).splitlines()
    assert "README.md" not in tree and "one.txt" in tree


@pytest.mark.parametrize(
    ("first_path", "first_content", "second_path", "second_content", "expected"),
    [
        ("tools", "tool\n", "tools/worker.py", "worker\n", ["README.md", "tools/worker.py"]),
        ("tools/worker.py", "worker\n", "tools", "tool\n", ["README.md", "tools"]),
    ],
    ids=["file-to-directory", "directory-to-file"],
)
def test_newer_revision_reconciles_ancestor_and_descendant_path_changes(
    tmp_path: Path,
    first_path: str,
    first_content: str,
    second_path: str,
    second_content: str,
    expected: list[str],
) -> None:
    fake, origin = _approved(tmp_path)
    provider = make_provider(tmp_path, fake, origin)
    item = provider.read(WorkItemRef("1"))
    first = publication(
        item,
        provider,
        patch=patch_for(first_path, first_content),
    )
    assert provider.publish(first, timeout=20.0).result == "created"
    fake.edit_issue(1, body="Do it differently.")
    new_revision = issue_revision(title="Issue", body="Do it differently.")
    approve(fake, 1, new_revision, author="maintainer", permission="admin")
    updated_item = provider.read(WorkItemRef("1"))
    second = publication(
        updated_item,
        provider,
        fence=2,
        title="fix: reconcile the layout",
        patch=patch_for(second_path, second_content),
    )
    assert provider.publish(second, timeout=20.0).result == "updated"
    assert len(fake.pulls) == 1
    assert _commit_count(origin, "greenhouses/issue-1") == 3
    tree = git(
        ["ls-tree", "-r", "--name-only", "refs/heads/greenhouses/issue-1"], cwd=origin
    ).splitlines()
    assert sorted(tree) == expected
    assert git(["show", f"refs/heads/greenhouses/issue-1:{second_path}"], cwd=origin) == (
        second_content
    )


def test_newer_revision_tolerates_deleting_a_path_the_branch_lacks(tmp_path: Path) -> None:
    fake, origin = _approved(tmp_path)
    provider = make_provider(tmp_path, fake, origin)
    item = provider.read(WorkItemRef("1"))
    first = publication(
        item,
        provider,
        patch=patch_for("one.txt", "one\n") + _deletion_section("README.md", "base\n"),
    )
    assert provider.publish(first, timeout=20.0).result == "created"
    fake.edit_issue(1, body="Do it again.")
    new_revision = issue_revision(title="Issue", body="Do it again.")
    approve(fake, 1, new_revision, author="maintainer", permission="admin")
    updated_item = provider.read(WorkItemRef("1"))
    second = publication(
        updated_item,
        provider,
        fence=2,
        title="fix: update the branch",
        patch=patch_for("two.txt", "two\n") + _deletion_section("README.md", "base\n"),
    )
    assert provider.publish(second, timeout=20.0).result == "updated"
    tree = git(
        ["ls-tree", "-r", "--name-only", "refs/heads/greenhouses/issue-1"], cwd=origin
    ).splitlines()
    assert sorted(tree) == ["one.txt", "two.txt"]
