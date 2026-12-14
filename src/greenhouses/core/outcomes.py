"""Terminal outcomes and the one function that maps an error to one.

A successful publish takes the outcome ``published`` directly, not through the
mapping. ``outcome_for`` maps each of the four domain errors to its named outcome
and every other error, domain or not, to ``failed``.
"""

from __future__ import annotations

from enum import StrEnum

from .errors import DeniedError, LeaseLostError, StaleError, SupersededError


class Outcome(StrEnum):
    """How a run ended."""

    PUBLISHED = "published"
    STALE = "stale"
    SUPERSEDED = "superseded"
    DENIED = "denied"
    FAILED = "failed"
    LEASE_LOST = "lease-lost"


def outcome_for(error: BaseException) -> Outcome:
    """Return the terminal outcome for ``error``.

    A domain error other than the four named here, and every error that is not a
    domain error, maps to ``failed``.
    """
    if isinstance(error, StaleError):
        return Outcome.STALE
    if isinstance(error, SupersededError):
        return Outcome.SUPERSEDED
    if isinstance(error, DeniedError):
        return Outcome.DENIED
    if isinstance(error, LeaseLostError):
        return Outcome.LEASE_LOST
    return Outcome.FAILED
