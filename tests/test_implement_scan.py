"""Offline end-to-end implementation scans."""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

import pytest
from implement_support import (
    approve,
    git,
    make_remote,
    patch_for,
)
from triage_support import issue_revision, make_config, private_key_text, write_key

from greenhouses.adapters.process import run_command
from greenhouses.cli import ImplementConfig, ScanLine, scan_implement
from greenhouses.core import ExecutionRequest, ExecutorStatus
from greenhouses.fakes import (
    FakeClock,
    FakeExecutor,
    FakeGitHub,
    FakeHttpResponse,
    implement_artifact_text,
)


def _scan(
    config: ImplementConfig,
    fake: FakeGitHub,
    origin: Path,
    executor: FakeExecutor,
    *,
    workspace_root: Path | None = None,
) -> list[ScanLine]:
    return scan_implement(
        config,
        http_request=fake.request,
        executor=executor,
        clock=FakeClock(step=0.01),
        workspace_root=workspace_root,
        remote_url=str(origin),
    )


def _api_writes(fake: FakeGitHub) -> list[tuple[str, str, bytes | None]]:
    return [write for write in fake.writes if "/access_tokens" not in write[1]]


def _issue_fake(number: int = 1, *, title: str = "Issue") -> tuple[FakeGitHub, str]:
    fake = FakeGitHub(slug="developer-app")
    fake.add_issue(number, title=title, body="Do it.")
    revision = issue_revision(title=title, body="Do it.")
    return fake, revision


def test_scan_implement_refusal_table_denies_without_writing_or_executing(tmp_path: Path) -> None:
    fake = FakeGitHub(slug="developer-app")
    revisions = {}
    for number in (1, 2, 3, 4):
        title = f"Issue {number}"
        fake.add_issue(number, title=title, body="Do it.")
        revisions[number] = issue_revision(title=title, body="Do it.")
    bad_prefix = ("1" if revisions[2][0] != "1" else "2") * 12
    fake.add_comment(2, author="maintainer", body=f"/approve {bad_prefix}", permission="write")
    fake.add_comment(
        3,
        author="reader",
        body=f"/approve {revisions[3][:12]}",
        permission="read",
    )
    edited = approve(fake, 4, revisions[4])
    fake.edit_comment(4, edited, updated_at="later")
    origin = make_remote(tmp_path)
    config = make_config(tmp_path, fake)
    executor = FakeExecutor()
    lines = _scan(config, fake, origin, executor, workspace_root=tmp_path / "ws")
    assert [(line.reference, line.outcome, line.action) for line in lines] == [
        ("1", "denied", None),
        ("2", "denied", None),
        ("3", "denied", None),
        ("4", "denied", None),
    ]
    assert executor.requests == []
    assert not _api_writes(fake)


@pytest.mark.parametrize(
    "defect",
    ["title", "github", "apply"],
)
def test_scan_implement_invalid_artifact_fails_without_push(tmp_path: Path, defect: str) -> None:
    fake, revision = _issue_fake()
    approve(fake, 1, revision)
    origin = make_remote(tmp_path)
    config = make_config(tmp_path, fake)
    title = "feat: valid"
    patch = patch_for("ok.txt", "ok\n")
    if defect == "title":
        title = "not conventional"
    elif defect == "github":
        patch = patch_for(".github/workflows/ci.yml", "x\n")
    else:
        patch = (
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
    artifact_text = implement_artifact_text("1", revision, title=title, patch=patch)
    lines = _scan(
        config,
        fake,
        origin,
        FakeExecutor(artifacts={"1": artifact_text}),
        workspace_root=tmp_path / "ws",
    )
    assert [(line.reference, line.outcome, line.action) for line in lines] == [
        ("1", "failed", None)
    ]
    assert not _api_writes(fake)
    branch = run_command(
        ["git", "rev-parse", "--verify", "refs/heads/greenhouses/issue-1"],
        timeout=10.0,
        cwd=origin,
    )
    assert branch.returncode != 0


def test_scan_implement_publishes_repeats_and_updates_one_pr(tmp_path: Path) -> None:
    fake, revision = _issue_fake()
    approve(fake, 1, revision)
    origin = make_remote(tmp_path)
    config = replace(make_config(tmp_path, fake), workspace_dir=str(tmp_path / "config-ws"))
    first = _scan(config, fake, origin, FakeExecutor())
    assert [(line.reference, line.outcome, line.action) for line in first] == [
        ("1", "published", "created")
    ]
    writes = len(_api_writes(fake))
    assert len(fake.pulls) == 1
    number, pull = next(iter(fake.pulls.items()))
    assert "Closes #1" in str(pull["body"])
    second = _scan(config, fake, origin, FakeExecutor())
    assert [(line.reference, line.outcome, line.action) for line in second] == [
        ("1", "published", "existing")
    ]
    assert len(_api_writes(fake)) == writes
    fake.edit_issue(1, body="Do it again.")
    new_revision = issue_revision(title="Issue", body="Do it again.")
    approve(fake, 1, new_revision)
    updated_artifact = implement_artifact_text(
        "1",
        new_revision,
        title="fix: follow up",
        patch=patch_for("second.txt", "two\n"),
    )
    third = _scan(
        config,
        fake,
        origin,
        FakeExecutor(artifacts={"1": updated_artifact}),
    )
    assert [(line.reference, line.outcome, line.action) for line in third] == [
        ("1", "published", "updated")
    ]
    assert len(fake.pulls) == 1
    assert fake.pulls[number]["title"] == "fix: follow up"
    assert int(git(["rev-list", "--count", "refs/heads/greenhouses/issue-1"], cwd=origin)) == 3


@pytest.mark.parametrize("failures", [1, 2])
def test_scan_implement_retries_failure_after_push_and_reuses_branch(
    tmp_path: Path, failures: int
) -> None:
    fake, revision = _issue_fake()
    approve(fake, 1, revision)
    origin = make_remote(tmp_path)
    config = make_config(tmp_path, fake)
    workspace = tmp_path / "ws"
    remaining = failures

    def failing_pull_create(
        method: str,
        url: str,
        *,
        timeout: float,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
    ) -> FakeHttpResponse:
        nonlocal remaining
        if method == "POST" and url.endswith("/pulls") and remaining:
            remaining -= 1
            raise RuntimeError("pull request creation failed")
        return fake.request(method, url, timeout=timeout, headers=headers, body=body)

    branch = "refs/heads/greenhouses/issue-1"
    for _ in range(failures):
        failed = scan_implement(
            config,
            http_request=failing_pull_create,
            executor=FakeExecutor(),
            clock=FakeClock(step=0.01),
            workspace_root=workspace,
            remote_url=str(origin),
        )
        assert [(line.reference, line.outcome, line.action) for line in failed] == [
            ("1", "failed", None)
        ]
        assert fake.pulls == {}
        assert int(git(["rev-list", "--count", branch], cwd=origin)) == 2

    retried = scan_implement(
        config,
        http_request=fake.request,
        executor=FakeExecutor(),
        clock=FakeClock(step=0.01),
        workspace_root=workspace,
        remote_url=str(origin),
    )
    assert [(line.reference, line.outcome, line.action) for line in retried] == [
        ("1", "published", "created")
    ]
    assert len(fake.pulls) == 1
    assert int(git(["rev-list", "--count", branch], cwd=origin)) == 2
    writes = len(_api_writes(fake))
    repeat_executor = FakeExecutor()
    repeat = scan_implement(
        config,
        http_request=fake.request,
        executor=repeat_executor,
        clock=FakeClock(step=0.01),
        workspace_root=workspace,
        remote_url=str(origin),
    )
    assert [(line.reference, line.outcome, line.action) for line in repeat] == [
        ("1", "published", "existing")
    ]
    assert repeat_executor.requests == []
    assert len(_api_writes(fake)) == writes


def test_scan_before_approval_then_approval_implements(tmp_path: Path) -> None:
    fake, revision = _issue_fake()
    fake.add_comment(1, author="maintainer", body="just a note", permission="write")
    fake.add_comment(
        1,
        author=fake.bot_login,
        body=f"/approve {revision[:12]}",
        permission="admin",
    )
    origin = make_remote(tmp_path)
    config = make_config(tmp_path, fake)
    workspace = tmp_path / "ws"
    first_executor = FakeExecutor()
    first = _scan(config, fake, origin, first_executor, workspace_root=workspace)
    assert [(line.reference, line.outcome, line.action) for line in first] == [
        ("1", "denied", None)
    ]
    assert first_executor.requests == []
    assert not _api_writes(fake)
    second_executor = FakeExecutor()
    second = _scan(config, fake, origin, second_executor, workspace_root=workspace)
    assert [(line.reference, line.outcome, line.action) for line in second] == [
        ("1", "denied", None)
    ]
    assert second_executor.requests == []
    assert not _api_writes(fake)
    approve(fake, 1, revision)
    third_executor = FakeExecutor()
    third = _scan(config, fake, origin, third_executor, workspace_root=workspace)
    assert [(line.reference, line.outcome, line.action) for line in third] == [
        ("1", "published", "created")
    ]
    assert len(third_executor.requests) == 1
    assert len(fake.pulls) == 1
    writes = len(_api_writes(fake))
    fourth_executor = FakeExecutor()
    fourth = _scan(config, fake, origin, fourth_executor, workspace_root=workspace)
    assert [(line.reference, line.outcome, line.action) for line in fourth] == [
        ("1", "published", "existing")
    ]
    assert fourth_executor.requests == []
    assert len(_api_writes(fake)) == writes


def test_scan_implement_action_lookup_failure_reports_existing(tmp_path: Path) -> None:
    fake, revision = _issue_fake()
    approve(fake, 1, revision)
    origin = make_remote(tmp_path)
    config = make_config(tmp_path, fake)
    first = _scan(config, fake, origin, FakeExecutor(), workspace_root=tmp_path / "ws")
    assert [line.outcome for line in first] == ["published"]
    writes = len(_api_writes(fake))

    def failing(
        method: str,
        url: str,
        *,
        timeout: float,
        headers: Mapping[str, str] | None = None,
        body: bytes | None = None,
    ) -> FakeHttpResponse:
        if method == "GET" and "/pulls?" in url:
            raise RuntimeError("listing failed")
        return fake.request(method, url, timeout=timeout, headers=headers, body=body)

    second_executor = FakeExecutor()
    lines = scan_implement(
        config,
        http_request=failing,
        executor=second_executor,
        clock=FakeClock(step=0.01),
        workspace_root=tmp_path / "ws",
        remote_url=str(origin),
    )
    assert [(line.reference, line.outcome, line.action) for line in lines] == [
        ("1", "published", "existing")
    ]
    assert second_executor.requests == []
    assert len(_api_writes(fake)) == writes


CAPTURE_SCRIPT = """
import json
import os
import sys
from pathlib import Path

raw = sys.stdin.read()
request = json.loads(raw)
snapshot = request["snapshot"]
ref = snapshot["ref"]
workspace = Path(snapshot["workspace"])
workspace_config = (workspace / ".git" / "config").read_text(encoding="utf-8")
workspace_files = {
    str(path.relative_to(workspace)): path.read_bytes().decode("utf-8", errors="ignore")
    for path in workspace.rglob("*")
    if path.is_file()
}
patch = (
    "From 0000000000000000000000000000000000000000 Mon Sep 17 00:00:00 2001\\n"
    "From: Greenhouses <greenhouses@example.com>\\n"
    "Date: Thu, 1 Jan 2026 00:00:00 +0000\\n"
    "Subject: [PATCH] Implement issue " + ref + "\\n"
    "\\n---\\n"
    "diff --git a/captured-" + ref + ".txt b/captured-" + ref + ".txt\\n"
    "new file mode 100644\\n"
    "--- /dev/null\\n"
    "+++ b/captured-" + ref + ".txt\\n"
    "@@ -0,0 +1 @@\\n"
    "+captured\\n"
)
artifact = {
    "version": "1",
    "summary": "implement",
    "content": {
        "ref": ref,
        "revision": snapshot["revision"],
        "title": "feat: implement issue",
        "body": "What was done:\\n- Captured.\\n",
        "patch": patch,
    },
}
with open(os.environ["CAPTURE_PATH"], "w", encoding="utf-8") as handle:
    json.dump(
        {
            "argv": sys.argv,
            "env": dict(os.environ),
            "stdin": raw,
            "workspace_config": workspace_config,
            "workspace_files": workspace_files,
        },
        handle,
    )
print(json.dumps(artifact))
"""


def test_scan_execution_clone_environment_and_arguments_have_no_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, revision = _issue_fake()
    approve(fake, 1, revision)
    origin = make_remote(tmp_path)
    script = tmp_path / "executor.py"
    script.write_text(CAPTURE_SCRIPT, encoding="utf-8")
    capture = tmp_path / "capture.json"
    monkeypatch.setenv("CAPTURE_PATH", str(capture))
    parent_secret = "-".join(("parent", "implement", "secret"))
    monkeypatch.setenv("PARENT_SECRET", parent_secret)
    key_path = write_key(tmp_path)
    monkeypatch.setenv("APP_PRIVATE_KEY", private_key_text())
    monkeypatch.setenv("APP_PRIVATE_KEY_PATH", str(key_path))
    monkeypatch.setenv("APP_TOKEN", fake.token)
    config = replace(
        make_config(tmp_path, fake),
        executor_command=(sys.executable, str(script)),
        executor_env=("CAPTURE_PATH", "APP_PRIVATE_KEY", "APP_PRIVATE_KEY_PATH", "APP_TOKEN"),
    )
    lines = scan_implement(
        config,
        http_request=fake.request,
        clock=FakeClock(step=0.01),
        workspace_root=tmp_path / "ws",
        remote_url=str(origin),
    )
    assert [(line.reference, line.outcome, line.action) for line in lines] == [
        ("1", "published", "created")
    ]
    captured = json.loads(capture.read_text(encoding="utf-8"))
    blob = json.dumps(captured)
    for secret in (
        private_key_text(),
        str(key_path),
        config.private_key_path,
        fake.token,
        parent_secret,
    ):
        assert secret not in blob
    assert not {
        "APP_PRIVATE_KEY",
        "APP_PRIVATE_KEY_PATH",
        "APP_TOKEN",
        "PARENT_SECRET",
    } & set(captured["env"])
    assert set(captured["env"]) - {"LC_CTYPE"} <= {"PATH", "CAPTURE_PATH"}
    request = json.loads(captured["stdin"])
    workspace = Path(request["snapshot"]["workspace"])
    assert workspace.parent == tmp_path / "ws"
    workspace_blob = captured["workspace_config"]
    assert fake.token not in workspace_blob
    assert str(key_path) not in workspace_blob
    for text in captured["workspace_files"].values():
        assert fake.token not in text and private_key_text() not in text
    assert not workspace.exists()
    assert request["grants"] == {}


def test_scan_implement_caps_attempts_and_reports_exhausted(tmp_path: Path) -> None:
    fake, revision = _issue_fake()
    approve(fake, 1, revision)
    origin = make_remote(tmp_path)
    config = make_config(tmp_path, fake)
    workspace = tmp_path / "ws"
    bad_patch = patch_for(".github/workflows/ci.yml", "x\n")
    artifact_text = implement_artifact_text("1", revision, title="feat: valid", patch=bad_patch)
    executor = FakeExecutor(artifacts={"1": artifact_text})
    for _ in range(3):
        lines = scan_implement(
            config,
            http_request=fake.request,
            executor=executor,
            clock=FakeClock(step=0.01),
            workspace_root=workspace,
            remote_url=str(origin),
        )
        assert [(line.reference, line.outcome, line.action) for line in lines] == [
            ("1", "failed", None)
        ]
    assert len(executor.requests) == 3
    writes = len(_api_writes(fake))
    extra = FakeExecutor(artifacts={"1": artifact_text})
    lines = scan_implement(
        config,
        http_request=fake.request,
        executor=extra,
        clock=FakeClock(step=0.01),
        workspace_root=workspace,
        remote_url=str(origin),
    )
    assert [(line.reference, line.outcome, line.action) for line in lines] == [
        ("1", "exhausted", "ArtifactError")
    ]
    assert extra.requests == []
    assert len(_api_writes(fake)) == writes


def test_scan_implement_new_approval_does_not_reset_the_attempt_cap(tmp_path: Path) -> None:
    fake, revision = _issue_fake()
    approve(fake, 1, revision)
    origin = make_remote(tmp_path)
    config = make_config(tmp_path, fake)
    workspace = tmp_path / "ws"
    bad_patch = patch_for(".github/workflows/ci.yml", "x\n")
    artifact_text = implement_artifact_text("1", revision, title="feat: valid", patch=bad_patch)
    for _ in range(3):
        lines = _scan(
            config,
            fake,
            origin,
            FakeExecutor(artifacts={"1": artifact_text}),
            workspace_root=workspace,
        )
        assert [(line.reference, line.outcome, line.action) for line in lines] == [
            ("1", "failed", None)
        ]
    writes = len(_api_writes(fake))
    approve(fake, 1, revision)
    extra = FakeExecutor(artifacts={"1": artifact_text})
    lines = _scan(config, fake, origin, extra, workspace_root=workspace)
    assert [(line.reference, line.outcome, line.action) for line in lines] == [
        ("1", "exhausted", "ArtifactError")
    ]
    assert extra.requests == []
    assert len(_api_writes(fake)) == writes


def test_scan_implement_failure_removes_the_execution_clone(tmp_path: Path) -> None:
    fake, revision = _issue_fake()
    approve(fake, 1, revision)
    origin = make_remote(tmp_path)
    config = make_config(tmp_path, fake)
    seen: list[Path] = []
    executor = FakeExecutor(
        failures={"1"},
        on_start=lambda request: seen.append(Path(request.snapshot["workspace"])),
    )
    lines = _scan(config, fake, origin, executor, workspace_root=tmp_path / "ws")
    assert [(line.reference, line.outcome, line.action) for line in lines] == [
        ("1", "failed", None)
    ]
    assert len(seen) == 1
    assert not seen[0].exists()


class _RunningExecutor:
    """An executor whose execution never finishes, to exercise the budget timeout."""

    def __init__(self) -> None:
        self.seen: list[Path] = []

    def capabilities(self) -> frozenset[str]:
        return frozenset()

    def start(self, request: ExecutionRequest) -> str:
        self.seen.append(Path(str(request.snapshot["workspace"])))
        return "handle"

    def poll(self, handle: str) -> ExecutorStatus:
        return ExecutorStatus.RUNNING

    def result(self, handle: str) -> str:
        raise AssertionError("a timed-out execution has no result")

    def stop(self, handle: str) -> None:
        return None


def test_scan_implement_timeout_removes_the_execution_clone(tmp_path: Path) -> None:
    fake, revision = _issue_fake()
    approve(fake, 1, revision)
    origin = make_remote(tmp_path)
    config = replace(make_config(tmp_path, fake), executor_timeout_seconds=0.0)
    executor = _RunningExecutor()
    lines = scan_implement(
        config,
        http_request=fake.request,
        executor=executor,
        clock=FakeClock(step=0.5),
        workspace_root=tmp_path / "ws",
        remote_url=str(origin),
    )
    assert [(line.reference, line.outcome, line.action) for line in lines] == [
        ("1", "failed", None)
    ]
    assert len(executor.seen) == 1
    assert not executor.seen[0].exists()
