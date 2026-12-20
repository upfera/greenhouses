"""The triage role: one comment artifact for one issue revision.

The role is vendor-neutral and holds no GitHub vocabulary. It hands the execution
the issue snapshot plus the work-item reference and revision, validates that a
version ``"1"`` artifact names the same work item and revision and carries a
non-empty comment, and publishes nothing of its own.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

from greenhouses.core import (
    ArtifactError,
    ExecutionRequest,
    ResultArtifact,
    RoleContract,
    WorkItem,
)

ROLE: Final = "triage"
REF_KEY: Final = "ref"
REVISION_KEY: Final = "revision"
COMMENT_KEY: Final = "comment"
INSTRUCTIONS_FILE: Final = "instructions.txt"
_ARTIFACT_KEYS: Final = frozenset({REF_KEY, REVISION_KEY, COMMENT_KEY})


def instructions() -> str:
    """Return the role's instructions shipped as package data."""
    return Path(__file__).with_name(INSTRUCTIONS_FILE).read_text(encoding="utf-8")


class TriageRole(RoleContract):
    """Builds the triage request and validates the executor's comment artifact."""

    def role(self) -> str:
        return ROLE

    def requested_grants(self) -> frozenset[str]:
        return frozenset()

    def build_request(self, item: WorkItem) -> ExecutionRequest:
        snapshot = dict(item.content)
        snapshot[REF_KEY] = item.reference.id
        snapshot[REVISION_KEY] = item.revision
        return ExecutionRequest(
            snapshot=snapshot,
            instructions=instructions(),
            environment={},
            arguments=(),
        )

    def validate(self, item: WorkItem, artifact: ResultArtifact) -> None:
        content = artifact.content
        unknown = set(content) - _ARTIFACT_KEYS
        if unknown:
            raise ArtifactError(f"the triage artifact has the unknown key {min(unknown)!r}")
        missing = _ARTIFACT_KEYS - set(content)
        if missing:
            raise ArtifactError(f"the triage artifact misses the key {min(missing)!r}")
        if content[REF_KEY] != item.reference.id:
            raise ArtifactError("the triage artifact names a different work item")
        if content[REVISION_KEY] != item.revision:
            raise ArtifactError("the triage artifact names a different revision")
        if not content[COMMENT_KEY].strip():
            raise ArtifactError("the triage artifact has an empty comment")
