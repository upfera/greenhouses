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
- the publisher (`publish`);
- the executor (`start` returning an opaque handle, `poll`, `result`, `stop`);
- the artifact store (`put`, `get`);
- the run-state store (`begin`, `get`, `finalize`, `last_finalized_sequence`);
- the lease store (`acquire`, `is_current`, `release`);
- the clock (`now`);
- the role contract (`build_request`, `validate`).

The protocols are bundled into a single `Ports` object, so the runtime is wired
with one value rather than a long argument list. `greenhouses.fakes` implements
every port in memory and provides the `echo` role, so the lifecycle runs offline
and deterministically. `greenhouses.cli` is the composition root that wires the
fakes and walks the sample run. [ADR 0004](0004-run-state-ordering-and-leases.md)
describes the SQLite implementation of both state ports, trigger idempotency, and
how the budget and publication timeout relate to lease acquisition.

The runtime polls without sleeping; the real wait belongs to a future executor
adapter. When the budget is spent during polling the runtime calls `stop` and the
run ends `failed`. A success reported at or after the deadline is not accepted.

## Consequences

- The core imports only the standard library, so it can be trusted even though the
  work around it runs somewhere untrusted; the architecture tests keep it that way.
- Replacing any port is the only change a real adapter makes; the lifecycle is not
  touched.
- An in-memory implementation of every port is enough to exercise the whole run,
  which keeps the tests deterministic and free of the network.
- The first consumers are the `echo` role and the offline `run` command; later
  adapters and roles plug into the same protocols.
