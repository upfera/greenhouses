# ADR 0001: The run lifecycle is one closed state machine

- **Status:** Accepted
- **Date:** 2026-12-13
- **Context:** Issue [#7](https://github.com/upfera/greenhouses/issues/7)

## Context

Greenhouses carries one unit of supervised work through a run. The run has to be
inspectable and reproducible offline before any real adapter exists, and every
later feature — roles, adapters, digests, monitors, reports — builds on the same
lifecycle. The design therefore has to be small, exact and boring: one ordered set
of states and one place that decides which moves are legal.

The alternative, letting each step decide what may follow it, spreads the state
machine across the code and lets a step invent a transition the rest of the system
does not expect.

## Decision

The lifecycle is eleven ordered states, named by `RunState` in `greenhouses.core`:
`received`, `resolved`, `configured`, `prepared`, `leased`, `granted`, `executing`,
`artifact-persisted`, `validated`, `published`, `finalized`.

One transition table in `greenhouses.core.states` is the only source of truth:

- each state may move to its successor or to `finalized`;
- `finalized` has no outgoing move;
- every other move raises `TransitionError`;
- `advance` is the only way to move through the table, and the runtime calls it for
  every step.

An error does not get its own state. Whatever error ends the run, the runtime maps
it to a terminal outcome, records the run as `finalized` and returns. A failure of
the `resolved` step itself — the work-item source read — leaves no record at all,
because a run that never resolved a work item is not a unit of work worth keeping.

A scan trigger's key is the revision the scan saw. Once the work item is resolved,
the runtime recomputes that key from the re-read item and compares it to the
trigger's; a difference means the item moved on, so the run ends `stale` with a
record instead of executing the newer content under the old key. An event trigger
carries no revision to check, so only a scan is validated this way.

The trigger key is also the run id. Before doing any work the runtime consults the
run-state store under that key, and a key that already has a record returns that
record unchanged, so the same unit of work is never executed or published twice.

## Consequences

- Walking the table in a test proves completeness: every allowed move succeeds,
  every other move raises, and `finalized` is a sink.
- Adding a step means changing the table and the walk in one place, and the shape
  of the lifecycle stays visible.
- The two steps without a port yet, `leased` and `granted`, are explicit no-op
  functions in `greenhouses.runtime`; each is replaced in one place when its port
  arrives.
- The state machine is complete now, so later ports do not reshape it.
- Re-running a trigger is idempotent: the runtime returns the recorded finalization
  under the trigger key instead of executing and publishing a second time.
