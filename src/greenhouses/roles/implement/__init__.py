"""The implement role: a validated pull-request artifact for one approved issue.

The role is vendor-neutral and holds no credential. It hands the execution the
issue snapshot plus the work-item reference and revision, validates a version
``"1"`` artifact whose title conforms to Conventional Commits, whose body is
non-empty and whose patch is a ``git format-patch`` diff that does not touch
``.github/``, and publishes nothing of its own.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Final

from greenhouses.core import (
    ArtifactError,
    ExecutionRequest,
    ResultArtifact,
    RoleContract,
    WorkItem,
    WorkItemRef,
    is_format_patch,
    touches_prefix,
    valid_title,
)
from greenhouses.runtime import (
    REF_KEY,
    REVISION_KEY,
    read_instructions,
    role_artifact_content,
    role_request,
)

ROLE: Final = "implement"
TITLE_KEY: Final = "title"
BODY_KEY: Final = "body"
PATCH_KEY: Final = "patch"
WORKSPACE_KEY: Final = "workspace"
INSTRUCTIONS_FILE: Final = "instructions.txt"
_ARTIFACT_KEYS: Final = frozenset({REF_KEY, REVISION_KEY, TITLE_KEY, BODY_KEY, PATCH_KEY})


def instructions() -> str:
    """Return the role's instructions shipped as package data."""
    return read_instructions(__file__, INSTRUCTIONS_FILE)


def validate_artifact(item: WorkItem, artifact: ResultArtifact) -> None:
    """Validate the implement artifact envelope, title, body and patch."""
    content = role_artifact_content(item, artifact, _ARTIFACT_KEYS, label=ROLE)
    if not valid_title(content[TITLE_KEY]):
        raise ArtifactError("the implement artifact title is not a Conventional Commit")
    if not content[BODY_KEY].strip():
        raise ArtifactError("the implement artifact has an empty body")
    patch = content[PATCH_KEY]
    if not is_format_patch(patch):
        raise ArtifactError("the implement artifact patch is not in git format-patch form")
    if touches_prefix(patch, ".github"):
        raise ArtifactError("the implement artifact patch touches .github/")


class ImplementRole(RoleContract):
    """Builds the implement request and validates the pull-request artifact."""

    def __init__(self, workspace: Callable[[WorkItemRef], str] | None = None) -> None:
        self._workspace = workspace

    def role(self) -> str:
        return ROLE

    def requested_grants(self) -> frozenset[str]:
        return frozenset()

    def build_request(self, item: WorkItem) -> ExecutionRequest:
        extra = (
            None if self._workspace is None else {WORKSPACE_KEY: self._workspace(item.reference)}
        )
        return role_request(item, instructions(), extra=extra)

    def validate(self, item: WorkItem, artifact: ResultArtifact) -> None:
        validate_artifact(item, artifact)
