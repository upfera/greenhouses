"""Regression tests for the SonarCloud gating in the CI workflow.

``SONAR_TOKEN`` is available only for pushes and for same-repository pull
requests that are not opened by Dependabot. The scan step must therefore skip
exactly the fork and Dependabot pull requests, where the token is unavailable,
instead of failing on the missing secret, and run everywhere else.
"""

from __future__ import annotations

from pathlib import Path

WORKFLOW = Path(__file__).resolve().parent.parent / ".github" / "workflows" / "ci.yml"


def _sonar_scan_condition() -> str:
    """Return the whitespace-normalised condition of the SonarCloud scan step."""
    lines = WORKFLOW.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if "Analyze with SonarCloud" in line)
    for line in lines[start:]:
        if line.strip().startswith("if:"):
            return "".join(line.split("if:", 1)[1].split())
    raise AssertionError("the SonarCloud scan step declares no condition")


def test_sonar_scan_runs_on_push() -> None:
    assert "github.event_name!='pull_request'" in _sonar_scan_condition()


def test_sonar_scan_runs_for_same_repository_pull_requests() -> None:
    assert "head.repo.full_name==github.repository" in _sonar_scan_condition()


def test_sonar_scan_skips_dependabot_pull_requests() -> None:
    assert "user.login!='dependabot[bot]'" in _sonar_scan_condition()
