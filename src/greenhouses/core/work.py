"""The core domain types: references, work items, triggers and finalizations."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

from .outcomes import Outcome
from .states import RunState


@dataclass(frozen=True)
class WorkItemRef:
    """A reference to one unit of work, stable across its revisions."""

    id: str


@dataclass(frozen=True)
class WorkItem:
    """A work item: its reference, the revision of its content and the content.

    ``revision`` must describe ``content``; the runtime checks that invariant when
    it resolves the item and ends the run ``stale`` when a source returns changed
    content under an unchanged revision.
    """

    reference: WorkItemRef
    revision: str
    content: Mapping[str, str]


class TriggerSource(StrEnum):
    """Where a trigger came from."""

    SCAN = "scan"
    EVENT = "event"


@dataclass(frozen=True)
class Trigger:
    """A unit of work to run, with an idempotency key, a sequence and a source.

    A scan trigger also records the occurrence identity that differentiates two
    runs of the same scanned revision, so the runtime can recompute the key it
    was claimed with while still rejecting a changed revision.
    """

    key: str
    reference: WorkItemRef
    sequence: int
    source: TriggerSource
    occurrence: str = ""


@dataclass(frozen=True)
class Finalization:
    """How a run ended: the outcome, the states reached, the failing type name.

    ``detail`` holds only the type name of the error that ended the run, never its
    message. ``grants`` names the grants the run declared, never their values.
    """

    outcome: Outcome
    states: tuple[RunState, ...]
    detail: str | None = None
    grants: tuple[str, ...] = ()


@dataclass(frozen=True)
class RunRecord:
    """The trigger claimed by a run, and its outcome once finalized."""

    trigger: Trigger
    finalization: Finalization | None = None
