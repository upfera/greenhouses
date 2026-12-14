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

Recording is part of finalization. A run-state store that rejects the finalization
has not recorded the run, so the runtime does not return the outcome that could not
be stored: it maps the store error through the same outcome function, keeps only its
type name, and returns that instead. A run is therefore never reported `published`
when its finalization was not persisted, and no store failure escapes the runtime.

The trigger key is also the run's idempotency key. Before it starts any work, the
runtime reads the run-state store for that key. A key that already published returns
its stored finalization without executing again, so a repeated trigger cannot repeat
the side effect. A run that ended any other way performed no side effect, so it is
not cached and can be retried. A store that cannot be read leaves the question open,
so the run fails closed rather than risk publishing twice.

The runtime re-reads the outside world at both ends of the run. A scan trigger's key
is the revision the scan saw. Once the item is resolved, the runtime verifies that
the source returned the item the trigger named, that the item's own revision still
describes its content, and, for a scan, that the item still derives the key it was
keyed with. Just before the side effect, the `validated` step reads the item again
and requires the same reference and the same revision the run started with — the
window the supervisor exists for. Changed content ends the run `stale`; a source
that returns another item is a contract violation and ends it `failed`. Either way
the run records the finalization and never publishes content the trigger did not
name. An event trigger carries no scanned revision, but its item is still checked
against its own content and re-read before publishing.

## Consequences

- Walking the table in a test proves completeness: every allowed move succeeds,
  every other move raises, and `finalized` is a sink.
- Adding a step means changing the table and the walk in one place, and the shape
  of the lifecycle stays visible.
- The two steps without a port yet, `leased` and `granted`, are explicit no-op
  functions in `greenhouses.runtime`; each is replaced in one place when its port
  arrives.
- The state machine is complete now, so later ports do not reshape it.
- A run is recorded under the trigger key, the run id, so a finalization can be
  looked up by the unit of work it belongs to, and a repeated trigger for a key that
  already published returns that record instead of publishing again.
