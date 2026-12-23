"""Direct edge cases of the git workspace helper."""

from __future__ import annotations

import base64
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
    remote_accepts_token,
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
        trusted_origin="https://example.invalid/repo.git",
        bot_login="app[bot]",
        app_id="7",
        signing_key=checked_secret("signing-key-value"),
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


def _detail(name: str, email: str, body: str) -> CommandResult:
    return _ok(f"{name}\0{email}\0tree\0parent\0{body}")


def test_check_branch_authors_denies_foreign_and_unattributed_commits(tmp_path: Path) -> None:
    blank = _workspace(Scripted([_ok("\n")]))
    blank.check_branch_authors(
        tmp_path,
        branch="greenhouses/issue-1",
        default_branch="main",
        deadline=time.monotonic() + 5,
    )
    foreign = _workspace(
        Scripted([_ok("abc\n"), _detail("Someone", "someone@example.com", "feat: forged")])
    )
    with pytest.raises(DeniedError, match="another author"):
        foreign.check_branch_authors(
            tmp_path,
            branch="greenhouses/issue-1",
            default_branch="main",
            deadline=time.monotonic() + 5,
        )
    wrong_email = _workspace(
        Scripted(
            [
                _ok("abc\n"),
                _detail("app[bot]", "other@example.com", "feat: forged"),
            ]
        )
    )
    with pytest.raises(DeniedError, match="another author"):
        wrong_email.check_branch_authors(
            tmp_path,
            branch="greenhouses/issue-1",
            default_branch="main",
            deadline=time.monotonic() + 5,
        )
    missing = _workspace(
        Scripted(
            [
                _ok("abc\n"),
                _detail(
                    "app[bot]",
                    "7+app[bot]@users.noreply.github.com",
                    "feat: x\n\nGreenhouses-Revision: rev\nGreenhouses-Issue: #1",
                ),
            ]
        )
    )
    with pytest.raises(DeniedError, match="not attributable"):
        missing.check_branch_authors(
            tmp_path,
            branch="greenhouses/issue-1",
            default_branch="main",
            deadline=time.monotonic() + 5,
        )
    forged = _workspace(
        Scripted(
            [
                _ok("abc\n"),
                _detail(
                    "app[bot]",
                    "7+app[bot]@users.noreply.github.com",
                    "feat: x\n\nGreenhouses-Revision: rev\nGreenhouses-Issue: #1\n"
                    + "Greenhouses-Signature: "
                    + "0" * 64,
                ),
            ]
        )
    )
    with pytest.raises(DeniedError, match="not attributable"):
        forged.check_branch_authors(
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
        _ok("tree\n"),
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


_TRUSTED = "https://github.com/owner/repo.git"


@pytest.mark.parametrize(
    "remote",
    [
        "",
        "relative/path",
        "https://user:pass@github.com/owner/repo.git",
        "https://token@github.com/owner/repo.git",
        "git@github.com:owner/repo.git",
        "http://github.com/owner/repo.git",
        "https://attacker.example/owner/repo.git",
        "https://github.com/other/repo.git",
        "https://github.com/owner/repo.git?x=1",
        "https://github.com/owner/repo.git#frag",
        "file://host/srv/repo.git",
        "file:///srv/repo.git?x=1",
        "file:///srv/repo.git#frag",
    ],
)
def test_remote_urls_outside_the_trusted_origin_are_rejected(remote: str) -> None:
    with pytest.raises(GitError, match="remote URL"):
        remote_accepts_token(remote, trusted_origin=_TRUSTED)


@pytest.mark.parametrize(
    ("remote", "accepts_token"),
    [
        ("https://github.com/owner/repo.git", True),
        ("https://github.com/owner/repo", True),
        ("/srv/repo.git", False),
        ("file:///srv/repo.git", False),
        ("file://localhost/srv/repo.git", False),
    ],
)
def test_remote_validation_accepts_only_the_trusted_origin_or_local_tests(
    remote: str, accepts_token: bool
) -> None:
    assert remote_accepts_token(remote, trusted_origin=_TRUSTED) is accepts_token


def test_token_is_attached_only_to_the_trusted_https_origin(tmp_path: Path) -> None:
    token = checked_secret("token-value")
    deadline = time.monotonic() + 5
    trusted_runner = Scripted([_ok(), _ok()])
    trusted = GitWorkspace(
        remote_url=_TRUSTED,
        trusted_origin=_TRUSTED,
        bot_login="app[bot]",
        app_id="7",
        signing_key=checked_secret("signing-key-value"),
        runner=trusted_runner,
    )
    trusted.clone(tmp_path / "trusted", token=token, deadline=deadline)
    trusted.push(tmp_path, branch="greenhouses/issue-1", token=token, deadline=deadline)
    expected = "Authorization: Basic " + base64.b64encode(b"x-access-token:token-value").decode(
        "ascii"
    )
    for _argv, env in trusted_runner.calls:
        assert expected in (env or {}).values()
        assert "Authorization: Bearer token-value" not in (env or {}).values()

    local_runner = Scripted([_ok(), _ok()])
    local = GitWorkspace(
        remote_url=str(tmp_path / "origin.git"),
        trusted_origin=_TRUSTED,
        bot_login="app[bot]",
        app_id="7",
        signing_key=checked_secret("signing-key-value"),
        runner=local_runner,
    )
    local.clone(tmp_path / "local", token=token, deadline=deadline)
    local.push(tmp_path, branch="greenhouses/issue-1", token=token, deadline=deadline)
    for _argv, env in local_runner.calls:
        assert "token-value" not in " ".join((env or {}).values())
