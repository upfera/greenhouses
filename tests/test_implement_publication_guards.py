"""Publication guards: superseded changes, ignored files, closed pulls and cleanup."""

from __future__ import annotations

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
from triage_support import issue_revision, write_key

from greenhouses.adapters.github import ImplementProvider
from greenhouses.core import DeniedError, WorkItemRef, checked_secret
from greenhouses.fakes import FakeGitHub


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


def _format_patch(*sections: str, subject: str = "feat: change") -> str:
    return (
        "From 0000000000000000000000000000000000000000 Mon Sep 17 00:00:00 2001\n"
        "From: Greenhouses <greenhouses@example.com>\n"
        "Date: Thu, 1 Jan 2026 00:00:00 +0000\n"
        f"Subject: [PATCH] {subject}\n"
        "\n---\n" + "".join(sections)
    )


def _modify_section(path: str, old: str, new: str) -> str:
    return (
        f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-{old}\n+{new}\n"
    )


def test_newer_revision_drops_files_from_the_superseded_implementation(
    tmp_path: Path,
) -> None:
    fake, origin = _approved(tmp_path)
    provider = make_provider(tmp_path, fake, origin)
    item = provider.read(WorkItemRef("1"))
    first = publication(item, provider, patch=patch_for("old_approach.py", "old\n"))
    assert provider.publish(first, timeout=20.0).result == "created"
    fake.edit_issue(1, body="Do it another way.")
    new_revision = issue_revision(title="Issue", body="Do it another way.")
    approve(fake, 1, new_revision, author="maintainer", permission="admin")
    updated_item = provider.read(WorkItemRef("1"))
    second = publication(
        updated_item,
        provider,
        fence=2,
        title="fix: use the new approach",
        patch=patch_for("new_approach.py", "new\n"),
    )
    assert provider.publish(second, timeout=20.0).result == "updated"
    assert len(fake.pulls) == 1
    assert _commit_count(origin, "greenhouses/issue-1") == 3
    tree = git(
        ["ls-tree", "-r", "--name-only", "refs/heads/greenhouses/issue-1"], cwd=origin
    ).splitlines()
    assert tree == ["README.md", "new_approach.py"]
    diff = git(["diff", "--name-only", "main..refs/heads/greenhouses/issue-1"], cwd=origin)
    assert diff.splitlines() == ["new_approach.py"]


def test_newer_revision_uses_the_current_default_branch_without_force_push(
    tmp_path: Path,
) -> None:
    fake, origin = _approved(tmp_path)
    provider = make_provider(tmp_path, fake, origin)
    item = provider.read(WorkItemRef("1"))
    first = publication(item, provider, patch=patch_for("old_approach.py", "old\n"))
    assert provider.publish(first, timeout=20.0).result == "created"
    commit_on_branch(
        origin,
        branch="main",
        path="default-change.txt",
        content="moved\n",
        name="Maintainer",
        email="maintainer@example.com",
        subject="chore: move main",
    )
    fake.edit_issue(1, body="Do it after main moved.")
    new_revision = issue_revision(title="Issue", body="Do it after main moved.")
    approve(fake, 1, new_revision, author="maintainer", permission="admin")
    updated_item = provider.read(WorkItemRef("1"))
    recorder = Recorder()
    provider = make_provider(tmp_path, fake, origin, runner=recorder)
    second = publication(
        updated_item,
        provider,
        fence=2,
        title="fix: follow the moved default branch",
        patch=patch_for("new_approach.py", "new\n"),
    )
    assert provider.publish(second, timeout=20.0).result == "updated"
    assert len(fake.pulls) == 1
    tree = git(
        ["ls-tree", "-r", "--name-only", "refs/heads/greenhouses/issue-1"], cwd=origin
    ).splitlines()
    assert tree == ["README.md", "default-change.txt", "new_approach.py"]
    diff = git(["diff", "--name-only", "main..refs/heads/greenhouses/issue-1"], cwd=origin)
    assert diff.splitlines() == ["new_approach.py"]
    for argv, _env, _cwd, _input in recorder.calls:
        assert "--force" not in argv and "--force-with-lease" not in argv


def test_patch_adding_an_ignored_file_publishes_it(tmp_path: Path) -> None:
    fake = _fake()
    approve(fake, 1, issue_revision(title="Issue", body="Do it."))
    origin = make_remote(tmp_path, files={".gitignore": "*.log\n"})
    provider = make_provider(tmp_path, fake, origin)
    item = provider.read(WorkItemRef("1"))
    patch = _format_patch(
        _modify_section("README.md", "base", "changed"),
        _new_file_section("tests/fixture.log", "fixture\n"),
    )
    result = provider.publish(publication(item, provider, patch=patch), timeout=20.0)
    assert result.result == "created"
    tree = git(
        ["ls-tree", "-r", "--name-only", "refs/heads/greenhouses/issue-1"], cwd=origin
    ).splitlines()
    assert "tests/fixture.log" in tree
    assert git(["show", "refs/heads/greenhouses/issue-1:tests/fixture.log"], cwd=origin) == (
        "fixture\n"
    )
    assert git(["show", "refs/heads/greenhouses/issue-1:README.md"], cwd=origin) == "changed\n"


@pytest.mark.parametrize(
    ("state", "merged", "needle"),
    [
        ("closed", False, "closed"),
        ("closed", True, "merged"),
        ("open", True, "merged"),
    ],
)
def test_closed_or_merged_pull_request_is_denied_before_writing(
    tmp_path: Path, state: str, merged: bool, needle: str
) -> None:
    fake, origin = _approved(tmp_path)
    recorder = Recorder()
    provider = make_provider(tmp_path, fake, origin, runner=recorder)
    item = provider.read(WorkItemRef("1"))
    fake.add_pull_request(
        5,
        title="feat: old",
        body="Closes #1",
        state=state,
        branch="greenhouses/issue-1",
        base="main",
        merged=merged,
    )
    with pytest.raises(DeniedError, match=needle):
        provider.publish(publication(item, provider), timeout=20.0)
    assert not _api_writes(fake)
    assert not command_index(recorder, "push")


def test_release_workspace_removes_clone_cache_and_temporary_root(tmp_path: Path) -> None:
    fake = _fake()
    approve(fake, 1, issue_revision(title="Issue", body="Do it."))
    origin = make_remote(tmp_path)
    key = write_key(tmp_path)
    provider = ImplementProvider(
        repository=fake.repository,
        app_id="12345",
        private_key=checked_secret(key.read_text(encoding="utf-8")),
        request=fake.request,
        remote_url=str(origin),
    )
    provider.authenticate()
    reference = WorkItemRef("1")
    provider.release_workspace(WorkItemRef("2"))
    direct = provider.prepare_workspace(WorkItemRef("3"))
    assert direct.exists()
    provider.release_workspace(WorkItemRef("3"))
    assert not direct.exists()
    path = Path(provider.workspace_path(reference))
    root = path.parent
    assert path.exists() and root.exists()
    (root / "leftover").write_text("x", encoding="utf-8")
    provider.release_workspace(reference)
    assert not path.exists()
    assert root.exists()
    (root / "leftover").unlink()
    provider.release_workspace(reference)
    assert not root.exists()
    again = Path(provider.workspace_path(reference))
    assert again.exists()
    provider.release_workspace(reference)
    assert not again.exists()
    assert not again.parent.exists()
