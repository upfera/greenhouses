"""The run lifecycle as one closed transition table.

Eleven ordered states. Each may move to its successor or to ``finalized``;
``finalized`` has no outgoing move. ``advance`` is the only way to move, and any
other move raises ``TransitionError``. The table below is the single source of
truth.
"""

from __future__ import annotations

import itertools
from enum import StrEnum
from typing import Final

from .errors import TransitionError


class RunState(StrEnum):
    """One state in the run lifecycle, in order."""

    RECEIVED = "received"
    RESOLVED = "resolved"
    CONFIGURED = "configured"
    PREPARED = "prepared"
    LEASED = "leased"
    GRANTED = "granted"
    EXECUTING = "executing"
    ARTIFACT_PERSISTED = "artifact-persisted"
    VALIDATED = "validated"
    PUBLISHED = "published"
    FINALIZED = "finalized"


ORDER: Final = (
    RunState.RECEIVED,
    RunState.RESOLVED,
    RunState.CONFIGURED,
    RunState.PREPARED,
    RunState.LEASED,
    RunState.GRANTED,
    RunState.EXECUTING,
    RunState.ARTIFACT_PERSISTED,
    RunState.VALIDATED,
    RunState.PUBLISHED,
    RunState.FINALIZED,
)

# Each state mapped to its successor; the last state, ``finalized``, has none.
_SUCCESSOR: Final = dict(itertools.pairwise(ORDER))


def transitions(state: RunState) -> frozenset[RunState]:
    """Return every state ``state`` may move to.

    The successor and ``finalized``; for the last non-final state the two
    coincide, and ``finalized`` itself has no successor.
    """
    successor = _SUCCESSOR.get(state)
    if successor is None:
        return frozenset()
    return frozenset({successor, RunState.FINALIZED})


def advance(state: RunState, target: RunState) -> RunState:
    """Return ``target`` when the table allows the move, else raise."""
    if target not in transitions(state):
        raise TransitionError(f"{state.value} cannot move to {target.value}")
    return target
