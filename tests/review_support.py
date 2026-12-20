"""Shared deterministic helpers for review tests."""

from __future__ import annotations

import json
from pathlib import Path

from triage_support import make_config, private_key_text

from greenhouses.adapters.github import ReviewProvider
from greenhouses.cli import ReviewConfig
from greenhouses.core import WorkItem, WorkItemRef, checked_secret
from greenhouses.fakes import FakeGitHub, review_artifact_text


def review_config(tmp_path: Path, fake: FakeGitHub, *, timeout: float = 5.0) -> ReviewConfig:
    return make_config(tmp_path, fake, timeout=timeout)


def review_provider(tmp_path: Path, fake: FakeGitHub) -> ReviewProvider:
    key = tmp_path / "review-key.pem"
    key.write_text(private_key_text(), encoding="utf-8")
    provider = ReviewProvider(
        repository=fake.repository,
        app_id="12345",
        private_key=checked_secret(key.read_text(encoding="utf-8")),
        request=fake.request,
    )
    provider.authenticate()
    return provider


def read_pull_request(tmp_path: Path, fake: FakeGitHub, number: int) -> WorkItem:
    return review_provider(tmp_path, fake).read(WorkItemRef(str(number)))


def artifact_for(
    tmp_path: Path,
    fake: FakeGitHub,
    number: int,
    findings: list[dict[str, object]] | str,
) -> str:
    item = read_pull_request(tmp_path, fake, number)
    return review_artifact_text(str(number), item.revision, findings)


def issue_body(*, criteria: tuple[str, ...] = (), out_of_scope: str = "") -> str:
    lines = ["### Acceptance criteria", ""]
    lines.extend(f"- [ ] {criterion}" for criterion in criteria)
    lines.extend(["", "### Out of scope", "", out_of_scope])
    return "\n".join(lines)


def fixture(name: str) -> dict[str, object]:
    path = Path(__file__).resolve().parent / "fixtures" / "review" / name
    loaded = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded
