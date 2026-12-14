"""The one module that builds every trigger.

A scan trigger's key is derived from the work-item reference and its current
revision, so rescanning an unchanged item yields the same key while a changed
revision yields a different one.
"""

from __future__ import annotations

from .revisions import revision_of
from .work import Trigger, TriggerSource, WorkItem, WorkItemRef


def scan_trigger(item: WorkItem) -> Trigger:
    """Build the scan trigger for ``item`` at its current revision."""
    return Trigger(
        key=revision_of({"reference": item.reference.id, "revision": item.revision}),
        reference=item.reference,
        sequence=0,
        source=TriggerSource.SCAN,
    )


def event_trigger(reference: WorkItemRef, sequence: int) -> Trigger:
    """Build the event trigger for ``reference`` at ``sequence``."""
    return Trigger(
        key=revision_of({"reference": reference.id, "sequence": str(sequence)}),
        reference=reference,
        sequence=sequence,
        source=TriggerSource.EVENT,
    )
