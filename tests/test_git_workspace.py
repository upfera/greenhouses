"""Direct edge cases of the git workspace helper."""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from greenhouses.adapters.github import CommandRunner
from greenhouses.adapters.github.git import (
    CommitSpec,
    GitError,
    GitWorkspace,
    _remaining,
)
from greenhouses.adapters.process import CommandResult, ProcessError
from greenhouses.core import ArtifactError, DeniedError, checked_secret


class Scripted:
    def __init__(self, results: list[CommandResult | Exception]) -> None:
        self.results = list(results)
        self.calls: list[tuple[list[str], Mapping[str, str] | None]] = []

    def __call__(
        self,
        argv: Sequence[str],
        *,
        timeout: float,
        cwd: str | Path | None = None,
        env: Mapping[str, str] | None = None,
        input_text: str | None = None,
    ) -> CommandResult:
        self.calls.append(([str(part) for part in argv], env))
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def _ok(stdout: str = "", stderr: str = "", code: int = 0) -> CommandResult:
    return CommandResult(code, stdout, stderr)


def _workspace(runner: CommandRunner) -> GitWorkspace:
    return GitWorkspace(
        remote_url="https://example.invalid/repo.git",
        bot_login="app[bot]",
        app_id="7",
        runner=runner,
    )


def test_remaining_and_key_identity() -> None:
    workspace = _workspace(Scripted([]))
    assert workspace.bot_email == "7+app[bot]@users.noreply.github.com"
    with pytest.raises(GitError, match="deadline is spent"):
        _remaining(time.monotonic() - 1)


def test_default_branch_reports_failures(tmp_path: Path) -> None:
    with pytest.raises(GitError, match="timed out"):
        _workspace(Scripted([ProcessError("timed out")])).default_branch(
            tmp_path, deadline=time.monotonic() + 5
        )
    with pytest.raises(GitError, match="no default branch"):
        _workspace(Scripted([_ok("")])).default_branch(tmp_path, deadline=time.monotonic() + 5)
    with pytest.raises(GitError, match="oops"):
        _workspace(Scripted([_ok("oops", "", 1)])).default_branch(
            tmp_path, deadline=time.monotonic() + 5
        )


def test_check_branch_authors_ignores_blank_lines_and_denies_foreign(tmp_path: Path) -> None:
    runner = Scripted([_ok("\napp[bot]\x007+app[bot]@users.noreply.github.com\n\n")])
    _workspace(runner).check_branch_authors(
        tmp_path,
        branch="greenhouses/issue-1",
        default_branch="main",
        deadline=time.monotonic() + 5,
    )
    foreign = _workspace(Scripted([_ok("Someone\x00someone@example.com\n")]))
    with pytest.raises(DeniedError, match="another author"):
        foreign.check_branch_authors(
            tmp_path,
            branch="greenhouses/issue-1",
            default_branch="main",
            deadline=time.monotonic() + 5,
        )
    wrong_email = _workspace(Scripted([_ok("app[bot]\x00other@example.com\n")]))
    with pytest.raises(DeniedError, match="another author"):
        wrong_email.check_branch_authors(
            tmp_path,
            branch="greenhouses/issue-1",
            default_branch="main",
            deadline=time.monotonic() + 5,
        )


@pytest.mark.parametrize("branch", ["refs/heads/x", "a:b", "-flag"])
def test_push_refuses_unsafe_branch_names(tmp_path: Path, branch: str) -> None:
    workspace = _workspace(Scripted([]))
    with pytest.raises(GitError, match="plain branch"):
        workspace.push(
            tmp_path,
            branch=branch,
            token=checked_secret("token-value"),
            deadline=time.monotonic() + 5,
        )


def _apply_results(last: CommandResult) -> list[CommandResult | Exception]:
    return [
        _ok(),
        _ok(),
        _ok(),
        _ok(),
        _ok("tree\n"),
        _ok(),
        _ok(""),
        last,
    ]


def test_apply_and_commit_rejects_empty_and_unreadable_staged_state(tmp_path: Path) -> None:
    spec = CommitSpec(
        branch="greenhouses/issue-1",
        title="feat: x",
        patch="From abc\n\ndiff --git a/a b/a\n",
        revision="rev",
        issue="1",
    )
    empty = _workspace(Scripted(_apply_results(_ok("", "", 0))))
    with pytest.raises(ArtifactError, match="changes nothing"):
        empty.apply_and_commit(tmp_path, spec=spec, deadline=time.monotonic() + 5)
    broken = _workspace(Scripted(_apply_results(_ok("", "", 2))))
    with pytest.raises(GitError, match="inspect the staged"):
        broken.apply_and_commit(tmp_path, spec=spec, deadline=time.monotonic() + 5)
