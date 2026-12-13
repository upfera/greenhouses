"""The closed transition table and the error-to-outcome mapping."""

from __future__ import annotations

from typing import Final

import pytest

from greenhouses.core import (
    ORDER,
    DeniedError,
    DomainError,
    LeaseLostError,
    Outcome,
    RunState,
    StaleError,
    SupersededError,
    TransitionError,
    advance,
    outcome_for,
    transitions,
)

_FINAL: Final = RunState.FINALIZED


def _allowed(state: RunState) -> frozenset[RunState]:
    if state is _FINAL:
        return frozenset()
    index = ORDER.index(state)
    return frozenset({ORDER[index + 1], _FINAL})


def test_transition_table_walks_every_allowed_and_rejected_move() -> None:
    for state in ORDER:
        allowed = _allowed(state)
        assert transitions(state) == allowed
        for target in RunState:
            if target in allowed:
                assert advance(state, target) is target
            else:
                with pytest.raises(TransitionError):
                    advance(state, target)


def test_finalized_has_no_outgoing_move() -> None:
    assert transitions(RunState.FINALIZED) == frozenset()
    for target in RunState:
        with pytest.raises(TransitionError):
            advance(RunState.FINALIZED, target)


def test_advance_error_names_both_states() -> None:
    with pytest.raises(TransitionError) as info:
        advance(RunState.RECEIVED, RunState.EXECUTING)
    assert RunState.RECEIVED.value in str(info.value)
    assert RunState.EXECUTING.value in str(info.value)


def test_every_state_may_reach_finalized() -> None:
    for state in ORDER:
        if state is _FINAL:
            continue
        assert RunState.FINALIZED in transitions(state)


@pytest.mark.parametrize(
    ("error", "outcome"),
    [
        (StaleError("x"), Outcome.STALE),
        (SupersededError("x"), Outcome.SUPERSEDED),
        (DeniedError("x"), Outcome.DENIED),
        (LeaseLostError("x"), Outcome.LEASE_LOST),
    ],
)
def test_each_domain_error_maps_to_its_outcome(error: BaseException, outcome: Outcome) -> None:
    assert outcome_for(error) is outcome


@pytest.mark.parametrize("error", [DomainError("x"), RuntimeError("x"), ValueError("x")])
def test_other_errors_map_to_failed(error: BaseException) -> None:
    assert outcome_for(error) is Outcome.FAILED


def test_outcome_vocabulary_is_closed() -> None:
    assert {outcome.value for outcome in Outcome} == {
        "published",
        "stale",
        "superseded",
        "denied",
        "failed",
        "lease-lost",
    }
