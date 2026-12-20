"""The review role: one findings artifact for one pull-request revision.

The role is vendor-neutral and holds no credential. It hands the execution the
snapshot read from the pull request, the closing issue and ``AGENTS.md`` at the
head, validates a version ``"1"`` artifact whose findings carry a severity and,
for every blocking finding, a category from the closed set, and publishes
nothing of its own.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Final

from greenhouses.core import (
    ArtifactError,
    ExecutionRequest,
    ResultArtifact,
    RoleContract,
    WorkItem,
)
from greenhouses.runtime import (
    REF_KEY,
    REVISION_KEY,
    read_instructions,
    role_artifact_content,
    role_request,
)

ROLE: Final = "review"
FINDINGS_KEY: Final = "findings"
INSTRUCTIONS_FILE: Final = "instructions.txt"
BLOCKING: Final = "blocking"
NON_BLOCKING: Final = "non-blocking"
SEVERITIES: Final = frozenset({BLOCKING, NON_BLOCKING})
CATEGORIES: Final = frozenset(
    {"correctness", "security-boundary", "data-loss", "acceptance-criterion"}
)
_ARTIFACT_KEYS: Final = frozenset({REF_KEY, REVISION_KEY, FINDINGS_KEY})
_CRITERION_ITEM: Final = re.compile(r"^(?:[-*]\s*(?:\[[ xX]\]\s*)?|\d+[.)]\s+)(?P<text>.+)$")


def instructions() -> str:
    """Return the role's instructions shipped as package data."""
    return read_instructions(__file__, INSTRUCTIONS_FILE)


def _bullets(text: str) -> tuple[str, ...]:
    """Extract list items from ``text``; fall back to non-heading lines."""
    items: list[str] = []
    plain: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = _CRITERION_ITEM.match(stripped)
        if match is not None:
            items.append(match.group("text").strip())
        else:
            plain.append(stripped)
    return tuple(items) if items else tuple(plain)


def _criteria_from_value(raw: str) -> tuple[str, ...]:
    """Read a JSON list of criteria or a line/bullet list from one string."""
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        parsed = None
    if isinstance(parsed, list):
        return tuple(str(item) for item in parsed)
    return _bullets(raw)


def _section_lines(body: str, title: str) -> tuple[str, ...]:
    """Return the lines under a Markdown section whose heading contains ``title``."""
    lines: list[str] = []
    inside = False
    for line in body.splitlines():
        stripped = line.strip()
        is_heading = stripped.startswith("#")
        if is_heading:
            heading = stripped.lstrip("#").strip().rstrip(":").lower()
            if title in heading:
                inside = True
                continue
            if inside:
                break
        if inside:
            lines.append(line)
    return tuple(lines)


def _issue_body(content: Mapping[str, str]) -> str:
    body = content.get("issue_body")
    if body is not None:
        return body
    issue = content.get("issue")
    if issue is None:
        return ""
    try:
        parsed = json.loads(issue)
    except json.JSONDecodeError:
        return issue
    if isinstance(parsed, Mapping):
        body_value = parsed.get("body")
        if isinstance(body_value, str):
            return body_value
    return ""


def acceptance_criteria(content: Mapping[str, str]) -> tuple[str, ...]:
    """Return the closing issue's acceptance criteria from the snapshot."""
    raw = content.get("acceptance_criteria")
    if raw is not None:
        return _criteria_from_value(raw)
    section = _section_lines(_issue_body(content), "acceptance criteria")
    if section:
        return _bullets("\n".join(section))
    return ()


def _validate_blocking(category: object, criterion_index: object, criteria_count: int) -> None:
    if category is None:
        raise ArtifactError("a blocking finding has no category")
    if not isinstance(category, str) or category not in CATEGORIES:
        raise ArtifactError(f"a blocking finding has the unknown category {category!r}")
    if category == "acceptance-criterion" and (
        isinstance(criterion_index, bool)
        or not isinstance(criterion_index, int)
        or not 1 <= criterion_index <= criteria_count
    ):
        raise ArtifactError(
            "an acceptance-criterion finding names a criterion the issue does not have"
        )


def _parse_finding(entry: object, criteria_count: int) -> dict[str, object]:
    if not isinstance(entry, Mapping):
        raise ArtifactError("a review finding is not an object")
    severity = entry.get("severity")
    if not isinstance(severity, str) or severity not in SEVERITIES:
        raise ArtifactError(f"a review finding has the unknown severity {severity!r}")
    finding_text = entry.get("text")
    if not isinstance(finding_text, str) or not finding_text.strip():
        raise ArtifactError("a review finding has an empty text")
    category = entry.get("category")
    criterion_index = entry.get("criterion_index", entry.get("criterion", entry.get("index")))
    if severity == BLOCKING:
        _validate_blocking(category, criterion_index, criteria_count)
    finding: dict[str, object] = {"severity": severity, "text": finding_text}
    if isinstance(category, str):
        finding["category"] = category
    if isinstance(criterion_index, int) and not isinstance(criterion_index, bool):
        finding["criterion_index"] = criterion_index
    return finding


def parse_findings(text: str, *, criteria_count: int) -> tuple[dict[str, object], ...]:
    """Parse and validate the review findings carried by the artifact."""
    try:
        document = json.loads(text)
    except json.JSONDecodeError as error:
        raise ArtifactError("the review findings are not JSON") from error
    if not isinstance(document, list):
        raise ArtifactError("the review findings are not a list")
    return tuple(_parse_finding(entry, criteria_count) for entry in document)


class ReviewRole(RoleContract):
    """Builds the review request and validates the executor's findings artifact."""

    def role(self) -> str:
        return ROLE

    def requested_grants(self) -> frozenset[str]:
        return frozenset()

    def build_request(self, item: WorkItem) -> ExecutionRequest:
        return role_request(item, instructions())

    def validate(self, item: WorkItem, artifact: ResultArtifact) -> None:
        content = role_artifact_content(item, artifact, _ARTIFACT_KEYS, label=ROLE)
        criteria = acceptance_criteria(item.content)
        parse_findings(content[FINDINGS_KEY], criteria_count=len(criteria))
