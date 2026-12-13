"""The error family the core maps to terminal outcomes.

``DomainError`` is the one base and the four domain subclasses are the only errors
mapped to a named outcome. Every other error, including one that is not a domain
error at all, ends the run ``failed``; only its type name is ever recorded, never
its message.

``ArtifactError``, ``ExecutionError`` and ``TransitionError`` are deliberately not
``DomainError`` subclasses: the run treats them as plain failures, so the mapping
function needs no special case for them.
"""

from __future__ import annotations


class DomainError(Exception):
    """A failure the run can name and map to a terminal outcome."""


class StaleError(DomainError):
    """The re-read work item's revision differs from the one the run started with."""


class SupersededError(DomainError):
    """A trigger with a higher sequence exists for the same work item."""


class DeniedError(DomainError):
    """The role's ``validate`` or the publisher refuses."""


class LeaseLostError(DomainError):
    """The lease was lost. No producer exists yet, so only the mapping is used."""


class ArtifactError(ValueError):
    """A result artifact that is not a valid version ``"1"`` artifact."""


class ExecutionError(ValueError):
    """The executor ended in a state the run cannot accept."""


class TransitionError(ValueError):
    """A run-state move the transition table does not allow."""
