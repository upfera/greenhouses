# ADR 0002: The core defines the ports; the outside implements them

- **Status:** Accepted
- **Date:** 2026-12-13
- **Context:** Issue [#7](https://github.com/upfera/greenhouses/issues/7)

## Context

The work of a run happens in an isolated execution that holds no credential and no
power to publish; a trusted supervisor re-reads the outside world, validates a
structured result against it and only then performs the side effect under its own
identity. The core must therefore describe what it needs from the outside without
knowing any vendor, or the vendor leaks into the decisions.

## Decision

`greenhouses.core` declares the ports the run consumes as `typing.Protocol`s, and
nothing more:

- the work-item source (`read`);
- the publisher (`publish`, idempotent per run id);
- the executor (`start` returning an opaque handle, `poll`, `result`, `stop`);
- the artifact store (`put`, `get`);
- the run-state store (`get`, `put`, `claim`, `release`);
- the clock (`now`);
- the role contract (`build_request`, `validate`).

The protocols are bundled into a single `Ports` object, so the runtime is wired
with one value rather than a long argument list. `greenhouses.fakes` implements
every port in memory and provides the `echo` role, so the lifecycle runs offline
and deterministically. `greenhouses.cli` is the composition root that wires the
fakes and walks the sample run; it and the adapters yet to come are the only areas
that may reach outside the core.

The runtime polls the executor within an execution budget read from the clock, a
single named constant `EXECUTION_BUDGET` in `greenhouses.runtime`. The loop never
sleeps; the real wait belongs to a future executor adapter. When the budget is spent
the runtime calls `stop` and the run ends `failed`. The deadline is checked before a
terminal status is accepted, so a success reported at or after the deadline is not
taken: the budget bounds the work whatever the final status says.

The run-state store is the atomic idempotency boundary. Its `claim` reserves a run
id and returns an existing record in one step, so two simultaneous calls for the
same trigger cannot both execute; `release` frees the claim when the run is over.
The publisher is idempotent per run id, so a run whose completion record was lost
can be retried without repeating the side effect.

## Consequences

- The core imports only the standard library, so it can be trusted even though the
  work around it runs somewhere untrusted; the architecture tests keep it that way.
- Replacing any port is the only change a real adapter makes; the lifecycle is not
  touched.
- An in-memory implementation of every port is enough to exercise the whole run,
  which keeps the tests deterministic and free of the network.
- The first consumers are the `echo` role and the offline `run` command; later
  adapters and roles plug into the same protocols.
