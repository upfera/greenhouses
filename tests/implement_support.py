"""Shared deterministic helpers for implementation tests."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

from triage_support import write_key

from greenhouses.adapters.github import CommandRunner, ImplementProvider
from greenhouses.adapters.process import CommandResult, run_command
from greenhouses.core import (
    Publication,
    ResultArtifact,
    WorkItem,
    WorkItemRef,
    checked_secret,
)
from greenhouses.fakes import FakeGitHub


def git(arguments: Sequence[str], *, cwd: Path | None = None) -> str:
    result = run_command(["git", *arguments], timeout=20.0, cwd=cwd)
    assert result.returncode == 0, result.stderr
    return result.stdout


def make_remote(
    tmp_path: Path,
    *,
    branch: str = "main",
    files: Mapping[str, str] | None = None,
) -> Path:
    origin = tmp_path / "origin.git"
    git(["init", "--bare", f"--initial-branch={branch}", str(origin)])
    seed = tmp_path / "seed"
    git(["init", f"--initial-branch={branch}", str(seed)])
    (seed / "README.md").write_text("base\n", encoding="utf-8")
    for path, content in (files or {}).items():
        target = seed / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    identity = ["-c", "user.name=Setup", "-c", "user.email=setup@example.com"]
    git([*identity, "add", "."], cwd=seed)
    git([*identity, "commit", "-m", "initial"], cwd=seed)
    git(["remote", "add", "origin", str(origin)], cwd=seed)
    git(["push", "origin", branch], cwd=seed)
    return origin


def commit_on_branch(  # noqa: PLR0913 - mirrors the git commit fields
    origin: Path,
    *,
    branch: str,
    path: str,
    content: str,
    name: str,
    email: str,
    subject: str = "foreign change",
) -> None:
    seed = origin.parent / f"seed-{branch.replace('/', '-')}"
    git(["clone", str(origin), str(seed)], cwd=origin.parent)
    git(["checkout", "-B", branch], cwd=seed)
    (seed / path).write_text(content, encoding="utf-8")
    git(["-c", f"user.name={name}", "-c", f"user.email={email}", "add", "."], cwd=seed)
    git(
        ["-c", f"user.name={name}", "-c", f"user.email={email}", "commit", "-m", subject],
        cwd=seed,
    )
    git(["push", "origin", branch], cwd=seed)


def make_provider(
    tmp_path: Path,
    fake: FakeGitHub,
    origin: Path,
    *,
    runner: CommandRunner | None = None,
    timeout: float = 5.0,
    remote_url: str | None = None,
) -> ImplementProvider:
    key = write_key(tmp_path)
    provider = ImplementProvider(
        repository=fake.repository,
        app_id="12345",
        private_key=checked_secret(key.read_text(encoding="utf-8")),
        request=fake.request,
        timeout=timeout,
        workspace_root=tmp_path / "workspaces",
        git_runner=runner,
        remote_url=str(origin) if remote_url is None else remote_url,
    )
    provider.authenticate()
    return provider


def approve(
    fake: FakeGitHub,
    number: int,
    revision: str,
    *,
    author: str = "maintainer",
    permission: str = "write",
    body: str | None = None,
) -> int:
    text = f"/approve {revision[:12]}" if body is None else body
    return fake.add_comment(number, author=author, body=text, permission=permission)


def patch_for(path: str, content: str, *, subject: str = "feat: change") -> str:
    lines = content.splitlines() or [""]
    body = "".join(f"+{line}\n" for line in lines)
    return (
        "From 0000000000000000000000000000000000000000 Mon Sep 17 00:00:00 2001\n"
        "From: Greenhouses <greenhouses@example.com>\n"
        "Date: Thu, 1 Jan 2026 00:00:00 +0000\n"
        f"Subject: [PATCH] {subject}\n"
        "\n---\n"
        f"diff --git a/{path} b/{path}\n"
        "new file mode 100644\n"
        "--- /dev/null\n"
        f"+++ b/{path}\n"
        f"@@ -0,0 +1,{len(lines)} @@\n"
        f"{body}"
    )


def artifact(
    item: WorkItem,
    *,
    title: str = "feat: implement the issue",
    body: str = "What was done:\n- Changed it.\n",
    patch: str | None = None,
) -> ResultArtifact:
    return ResultArtifact(
        version="1",
        summary="implement",
        content={
            "ref": item.reference.id,
            "revision": item.revision,
            "title": title,
            "body": body,
            "patch": patch_for("change.txt", "change\n") if patch is None else patch,
        },
    )


def publication(
    item: WorkItem,
    provider: ImplementProvider,
    *,
    fence: int = 1,
    title: str = "feat: implement the issue",
    body: str = "What was done:\n- Changed it.\n",
    patch: str | None = None,
) -> Publication:
    return Publication.for_item(
        "implement",
        item,
        provider.bot_login,
        artifact(item, title=title, body=body, patch=patch),
        fence,
    )


class Recorder:
    """Run real commands while recording argv, environment and cwd."""

    def __init__(self) -> None:
        self.calls: list[tuple[list[str], dict[str, str], str | None, str | None]] = []

    def __call__(
        self,
        argv: Sequence[str],
        *,
        timeout: float,
        cwd: str | Path | None = None,
        env: Mapping[str, str] | None = None,
        input_text: str | None = None,
    ) -> CommandResult:
        self.calls.append(
            (
                [str(part) for part in argv],
                dict(env or {}),
                None if cwd is None else str(cwd),
                input_text,
            )
        )
        return run_command(
            argv,
            timeout=timeout,
            cwd=cwd,
            env=env,
            input_text=input_text,
        )


def command_index(recorder: Recorder, subcommand: str) -> list[int]:
    return [index for index, call in enumerate(recorder.calls) if call[0][1] == subcommand]


def item_for(fake: FakeGitHub, number: int = 1) -> WorkItemRef:
    return WorkItemRef(str(number))
