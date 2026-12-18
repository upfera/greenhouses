"""The one module that builds every trigger.

A scan trigger's key is derived from the work-item reference and its current
revision, so rescanning an unchanged item yields the same key while a changed
revision yields a different one. A caller that must run a previously seen
revision again, such as to converge an external effect that moved on, gives the
scan occurrence a distinct identity; the key includes it without changing the
publication key.
"""

from __future__ import annotations

from .revisions import revision_of
from .work import Trigger, TriggerSource, WorkItem, WorkItemRef


def scan_trigger(item: WorkItem, *, occurrence: str = "") -> Trigger:
    """Build the scan trigger for ``item`` at its current revision.

    An empty occurrence is the ordinary revision-idempotent scan. A non-empty
    occurrence gives this scan occurrence a distinct run identity while the
    trigger still names the same scanned revision.
    """
    canonical = {"reference": item.reference.id, "revision": item.revision}
    if occurrence:
        canonical["occurrence"] = occurrence
    return Trigger(
        key=revision_of(canonical),
        reference=item.reference,
        sequence=0,
        source=TriggerSource.SCAN,
        occurrence=occurrence,
    )


def event_trigger(reference: WorkItemRef, sequence: int) -> Trigger:
    """Build the event trigger for ``reference`` at ``sequence``."""
    return Trigger(
        key=revision_of({"reference": reference.id, "sequence": str(sequence)}),
        reference=reference,
        sequence=sequence,
        source=TriggerSource.EVENT,
    )
