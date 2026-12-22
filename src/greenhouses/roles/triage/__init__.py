"""The triage role: one comment artifact for one issue revision.

The role is vendor-neutral and holds no GitHub vocabulary. It hands the execution
the issue snapshot plus the work-item reference and revision, validates that a
version ``"1"`` artifact names the same work item and revision and carries a
non-empty comment, and publishes nothing of its own.
"""

from __future__ import annotations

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

ROLE: Final = "triage"
COMMENT_KEY: Final = "comment"
INSTRUCTIONS_FILE: Final = "instructions.txt"
_ARTIFACT_KEYS: Final = frozenset({REF_KEY, REVISION_KEY, COMMENT_KEY})


def instructions() -> str:
    """Return the role's instructions shipped as package data."""
    return read_instructions(__file__, INSTRUCTIONS_FILE)


class TriageRole(RoleContract):
    """Builds the triage request and validates the executor's comment artifact."""

    def role(self) -> str:
        return ROLE

    def requested_grants(self) -> frozenset[str]:
        return frozenset()

    def build_request(self, item: WorkItem) -> ExecutionRequest:
        return role_request(item, instructions())

    def validate(self, item: WorkItem, artifact: ResultArtifact) -> None:
        content = role_artifact_content(item, artifact, _ARTIFACT_KEYS, label=ROLE)
        if not content[COMMENT_KEY].strip():
            raise ArtifactError("the triage artifact has an empty comment")
