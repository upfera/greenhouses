# greenhouses

> **Not yet implemented.** This repository is being built from scratch, one issue
> at a time, and nothing here proves anything about automations yet.

Greenhouses intends to be a vendor-neutral platform for supervised automations.
The work happens in an isolated execution that holds no credential and no power
to publish; a trusted supervisor then re-reads the current state of the outside
world, validates a structured result against it, and only performs the side
effect under its own identity. The decisions live in a core that imports nothing
but the standard library, so that a vendor never leaks into the platform and the
decisions can be trusted even though the work runs somewhere untrusted.

## Status

The first vertical slice exists: the domain types, the run lifecycle as a closed
state machine, the ports the lifecycle consumes and their in-memory
implementations, the `echo` role, and an offline `greenhouses run` command that
walks one built-in sample work item. The `greenhouses.core` subpackage holds the
decisions and `greenhouses.fakes` implements every port in memory. The credential
boundary is part of the core: supervisor credentials and run-scoped execution
grants are different types, the `granted` step resolves exactly the grants a run
declared, an execution receives one typed `ExecutionRequest`, and the run-visible
output is redacted. `greenhouses.adapters.sqlite` provides durable run state and
fenced leases across processes sharing one database file. The offline command
still uses the in-memory stores. There is no real vendor call or secret store, no role other than `echo`,
and no scheduling or webhook yet.

The lifecycle, its transition table, the port boundaries, the credential
boundary, durable leases and publication idempotency are recorded in
[`docs/adr/`](docs/adr/).

## Running the lifecycle offline

`greenhouses run` walks the fixed sample work item through all eleven states with
the in-memory ports and prints a JSON summary of the run:

```sh
python -m greenhouses run
```

```json
{"grants":[],"outcome":"published","run_id":"90b8c478c77fbdcc1041035846e0284e767361413d5c00418d5a452f6f90b21b","states":["received","resolved","configured","prepared","leased","granted","executing","artifact-persisted","validated","published","finalized"]}
```

The run id is the sample trigger's idempotency key, so the summary is
deterministic. The command exits `0` only when the outcome is `published` and
exits `2` for any argument other than `run`. The polling loop never sleeps; a real
wait belongs to a future executor adapter.

## Run state and leases

A composition root can wire `SQLiteStore(path)` from `greenhouses.adapters.sqlite`
as both `Ports.runs` and `Ports.leases`, using a caller-supplied database file and a
clock with a common time base across processes.

- The runtime atomically claims a trigger key before doing work. A duplicate
  returns the stored terminal outcome (including `failed`), or `None` if the
  original run is unfinished. It does not start work or alter the record.
- Each finalized event updates the item's sequence high-water mark in the same
  transaction as its outcome. A distinct event at or below that mark is superseded.
  Scans instead use the item reference and revision as their key and start at
  sequence zero; a changed revision is new work, independent of the event mark.
- A higher sequence can take over a live lease. Ownership is checked by run ID and
  fence immediately before publication. The execution budget starts at acquisition,
  must be shorter than the lease duration, and bounds the publisher client's wait.
- A rejected finalization does not return the `finalized` state. A failed release
  does not change a committed outcome; the lease can expire on its own.

See [ADR 0004](docs/adr/0004-run-state-ordering-and-leases.md) for the design and its
limits.

## Publication idempotency and crash recovery

A publication carries the lease fence and a stable idempotency key derived from the
publisher operation, the work-item reference and the item revision — never the run
ID, attempt number or fence. The publisher records the key, result and accepted
fence atomically at its own boundary: a recorded key returns its recorded result
before any fence comparison, a same-key attempt with a different logical payload is
rejected as an idempotency conflict, and a new key requires a positive fence above
the highest already accepted for the item. Effect deduplication for the same key is
required in addition to state convergence; a convergence-only upsert is not enough.

A client-side timeout or interruption leaves the publication outcome uncertain and
is finalized as `failed` without asserting that publication was not applied. On the
next distinct, higher-sequence delivery an expired non-finalized record is recovered
as `failed` and its lease is released when possible; a retry of the same logical
publication reuses the same key, so an already-applied result is returned without a
second external effect. A bounded stale-publication window remains accepted and is
documented with the operator recovery procedure in
[ADR 0005](docs/adr/0005-publication-idempotency-and-recovery.md) and
[`docs/operations/publication-recovery.md`](docs/operations/publication-recovery.md).

## Credentials and redaction

The credential boundary is part of the core, not of whichever adapter comes first
(see [ADR 0003](docs/adr/0003-credential-isolation.md)). Two kinds of credential
are kept apart:

- A **supervisor credential** lets trusted code read and write the outside world.
  It never reaches an execution-facing type.
- An **execution grant** is a named `SecretValue` scoped to one run. It is the only
  credential an execution may hold.

A run's configuration declares the grant names it needs and the executor
capabilities it requires. The `granted` step resolves exactly those grants and hands
the execution one `ExecutionRequest` — the work-item snapshot, the instructions, an
environment mapping, the arguments and the grants — after verifying that the completed
request contains neither the configured supervisor credential's value nor its file
path. A grant the role requests but the run did not declare, a declared grant that
cannot be resolved, and a required capability the executor does not declare each end the run
`denied`, a terminal outcome distinct from `failed`, before the executor is
started. There is no fallback to fewer permissions. Neither a result artifact nor
the run's configuration may name a publishing identity: one that tries is rejected
and the run ends `denied`, and publication otherwise uses the identity the
supervisor resolved for the run's role.

A `SecretValue` renders as `***` through `str`, `repr` and formatting, refuses JSON
and pickle serialization and exposes its value only through `reveal()`; a store
refuses a value shorter than eight characters, and the runtime refuses one too, so
a store that returns a short value cannot corrupt the redactor. The same minimum
covers the supervisor credential before its value arms the redactor: a value too
short to redact safely would match inside unrelated output, so an invalid supervisor
credential ends the run `denied` before the executor is started. One redactor,
built from the supervisor credential's value and every value handed out in the run,
replaces each exact occurrence with `***` in the stored record, the run summary, the
result artifact before it is stored, and every log line the run emits. The summary
includes the run id, so the identifier is passed through the same redactor: a grant
value that happens to equal the run id is replaced rather than disclosed. A finalized
replay arms the current supervisor value before returning its cached finalization:
the returned detail and grant names, and the caller's run-id summary, pass through
the same redactor without rewriting the stored record or repeating the side effect.
If the current supervisor value cannot arm the redactor, the replay returns
`denied` without returning any stored data or changing the stored record.
A record may name a grant and never contains its value; a grant name that carries a
resolved value is redacted the same way, so no value reaches run-visible output
through a name. The recorded failing type name is redacted too, on the walk path, the
run-state-store write path, the failed run-state-store claim and the failed
work-item source read alike, so a credential value that equals an exception type
name is replaced there as well. An execution that echoes a resolved value into
its artifact ends the run `denied` before the artifact is stored, because the
artifact is the one output that leaves the system. Logging is best-effort: a log
sink that raises is swallowed by the runtime, so it cannot change a run's outcome or
leave a published side effect without its record. **Redaction matches exact values only:** it sees only the values
it was built from and does not detect encoded, split or transformed forms such as
base64, URL encoding or substrings, and no effort is made to.

## Setup

Requires Python `>=3.12` and uv `>=0.13.0` (`uv` is pinned in CI). No separate
setup step is required: the canonical command below creates the locked
environment on its first run. To synchronise the environment explicitly, run:

```sh
uv sync --locked
```

## Canonical command

```sh
uv run --locked --group test --no-build pytest
```

This runs the tests and writes `coverage.xml` with `relative_files = true`.

The lint gates are:

```sh
uv run --locked --group lint ruff check
uv run --locked --group lint ruff format --check
uv run --locked --group lint --group test mypy --strict src tests
```

## Core boundary

`greenhouses.core` may import only the standard library and `greenhouses.core`
itself. `tests/test_core_boundary.py` enforces this over the real source files
through the shared walker in `tests/architecture.py`, without ever executing the
code it inspects and without looking inside string literals. The rules are a
closed list:

1. **Static imports.** Every `import` and `from ... import`, including those
   nested in functions or conditional blocks and wildcard imports. The standard
   library is recognised by top-level module name with `sys.stdlib_module_names`;
   relative imports are resolved, and any that leave `greenhouses.core` are
   rejected.
2. **Import machinery.** Importing `importlib` (any submodule) or `builtins`, in
   any form, is rejected even though both are standard library.
3. **Dynamic-import names.** The identifiers and attribute names `__import__`,
   `__builtins__`, `import_module`, `modules`, `eval` and `exec` are rejected
   wherever they appear.

A failure names the source file, the line and the offending construct, and every
violation in a file is reported rather than only the first. Every route outside
these three rules is deliberately left unchecked; the list is closed on purpose.

## Architecture

`tests/architecture.py` walks every module under `src/greenhouses` and every
static import — including imports nested in functions, conditional blocks and
`try` blocks, and wildcard imports — and resolves relative imports before any
rule applies. On top of that walk, the architecture tests enforce a closed list:

- **Areas.** An area is `greenhouses.<name>` for a top-level package, or
  `greenhouses.roles.<name>` and `greenhouses.adapters.<name>` for one role or
  adapter. A module belongs to the deepest area that contains it, and the area
  table says which areas it may import; a module in an area the table does not
  name is rejected.
- **Public face.** Across areas an import may name the area itself or a
  subpackage, never a module file inside the area.
- **Dynamic imports.** The three core-boundary rules above apply to the whole of
  `src/greenhouses`, with no exception.
- **One owner per effect.** Only `greenhouses.adapters.http` may reach for the
  HTTP modules, and only `greenhouses.adapters.process` may reach for the process
  modules, the `os` process functions or the `create_subprocess_exec` /
  `create_subprocess_shell` helpers. A wildcard `from os import *` binds every
  process name at once, so it is rejected at the import outside the process owner
  too, as is any `from ... import` that binds a subprocess helper; a wildcard
  `from asyncio import *` or `from asyncio.subprocess import *` binds those
  helpers without naming them and is rejected the same way; an `os` module
  rebound to a local name is still recognised as `os`. The core may not import the
  process-adjacent standard library or use the bare name `open`.
- **Limits.** No module under `src/` or `tests/` exceeds 600 lines, and
  `pyproject.toml` declares the Ruff complexity and pylint limits explicitly.

Each rule is checked by reading the source, never by executing it, and a failure
names the module, the line and the offending import or name. Like the core
boundary, each rule is a closed list, and every route outside it is deliberately
left unchecked.
