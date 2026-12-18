"""The publication contract: stable keys, requests and recorded results.

A publication is addressed by a stable idempotency key derived from the canonical
publisher operation, the work-item reference and the item revision. Run ID, attempt
number and lease fence are deliberately not part of the key, so a retried,
recovered or concurrent run addresses the same logical effect.
"""

from __future__ import annotations

from dataclasses import dataclass

from .artifacts import ResultArtifact
from .revisions import revision_of
from .work import WorkItem, WorkItemRef


def publication_key(operation: str, reference: WorkItemRef, revision: str) -> str:
    """Return the stable idempotency key for one logical publication."""
    return revision_of({"operation": operation, "reference": reference.id, "revision": revision})


@dataclass(frozen=True)
class Publication:
    """One publication attempt carrying its stable key and lease fence."""

    key: str
    operation: str
    item: WorkItem
    identity: str
    artifact: ResultArtifact
    fence: int

    @classmethod
    def for_item(
        cls,
        operation: str,
        item: WorkItem,
        identity: str,
        artifact: ResultArtifact,
        fence: int,
    ) -> Publication:
        """Build a publication whose key is derived from the canonical fields."""
        return cls(
            key=publication_key(operation, item.reference, item.revision),
            operation=operation,
            item=item,
            identity=identity,
            artifact=artifact,
            fence=fence,
        )


@dataclass(frozen=True)
class PublicationResult:
    """What a publisher recorded for one publication key."""

    key: str
    revision: str
    result: str
    fence: int
