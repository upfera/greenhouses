# ADR 0003: Execution grants and credential isolation

- **Status:** Accepted
- **Date:** 2026-12-14
- **Context:** Issue [#9](https://github.com/upfera/greenhouses/issues/9)

## Context

A run separates trusted code from untrusted work. The trusted supervisor re-reads
the outside world, validates a structured result and performs the side effect
under its own identity; the execution runs in isolation and must hold no
credential and no power to publish. The boundary between the two therefore cannot
be a property of whichever adapter is written first: it belongs to the core, and
it has to fail closed when anything is missing or undeclared.

Two kinds of credential meet here. A supervisor credential lets trusted code read
and write the outside world. An execution grant is a named secret scoped to one
run and is the only credential an execution may hold. Treating them as one type
would let a supervisor secret leak into an execution-facing type, so the core
keeps them apart.

## Decision

**Secret values.** `SecretValue` is the one type that holds a value resolved from a
store. `str`, `repr` and every format call render `***`, so f-string and
`str.format` interpolation cannot reveal it. It has neither a `__dict__` nor an
encoding hook, so `json.dumps` refuses it with the standard `TypeError`. The value
is reachable only through an explicit `reveal()`. A store refuses a value shorter
than `MIN_SECRET_LENGTH` (8) characters, because a value that short cannot be
redacted safely.

**One minimum for every value that arms the redactor.** The redactor refuses any
value shorter than `MIN_SECRET_LENGTH`, whichever credential kind it came from, so
the minimum is not a rule of the grant path alone. A supervisor value that short
would replace every occurrence of a common character, or match at every text
boundary when empty, so the runtime validates it before arming the redactor and
ends the run `denied` before the executor is started.

**Two credential kinds.** `SupervisorCredential` carries the supervisor's secret
value, the file path it was read from and the identities it resolves, and its
`repr` hides both the value and the path. It never reaches an execution-facing
type. `ExecutionGrant` is a named `SecretValue` scoped to one run; it is what an
execution may hold. The two types are distinct on purpose.

**One grant channel.** A `SecretStore` port with a single method
`resolve(name, run_id)` is the run's only source of values. The `granted` step
resolves exactly the grant names the run declared and hands the execution an
`ExecutionRequest` built from the work-item snapshot, the instructions, an
environment mapping, the arguments and the resolved grants, after verifying that none
of them contains the configured supervisor credential's value or file path. The request
is the only channel: the publisher, the secret store and the supervisor credential are
not reachable from it or from the executor port.

**Fail closed.** A run's `RunConfig` declares the grant names it needs and the
capabilities it requires. A grant the role requests but the run did not declare, a
declared grant the store cannot resolve, and a required capability the executor
does not declare each end the run `denied` before the executor is started. There
is no fallback to fewer permissions, and `denied` is a terminal outcome distinct
from `failed`.

**Redaction.** One `Redactor` is built from the supervisor credential's value and
from every grant value the run hands out, and replaces each exact occurrence with
`***` in the stored record, the run summary, the result artifact before it is
stored, and every log line the run emits. The supervisor value is included because
the publisher is the code that holds it and an error it raises may echo it. It sees
only those values. It matches exact values only: encoded, split or transformed
forms (base64, URL encoding, substrings, case changes) are out of scope and are not
detected. A record may name a grant and never contains its value; a grant name that
carries a resolved value is redacted the same way, so no value reaches run-visible
output through a name. The recorded `detail` — the failing error's type name — is
run-visible output too, so it is redacted before the finalization is built, on the
walk path, the run-state-store write path, the failed run-state-store read and the
failed work-item source read alike: a credential value that happens to equal a type
name (a supervisor value of `RuntimeError`, say) becomes `***` in the returned and
stored record, exactly as in the log line that carries it. The idempotency fast path
is not an exception: a finalized replay arms the current supervisor value before
returning the cached finalization and redacts its returned detail and grant names.
That also arms the caller's summary redactor for a run id equal to the value; the
stored record is not rewritten and the side effect is not repeated. If the current
supervisor value cannot arm the redactor, the replay returns `denied` without
exposing cached data, rewriting the record or repeating the side effect.
An execution that echoes a resolved value into the artifact
ends the run `denied` before the artifact is persisted or published, because the
artifact is the one output that leaves the system.

**One identity per role.** The supervisor resolves the publishing identity from the
run's role, in the `granted` step, so a role without an identity denies the run
before the executor is started. With no supervisor credential the identity is the
role name; that fallback exists only for the in-memory slice and goes when the
first real publisher lands. Neither a result artifact nor the run's configuration
may name an identity — a configuration that sets one, or an artifact whose content
carries the reserved key `identity`, is rejected and the run ends `denied`.
Publication otherwise uses the identity the supervisor resolved for the role.

## Consequences

- The credential boundary is expressed once, in the core domain types and the
  lifecycle, so a real adapter inherits it instead of implementing it.
- An execution cannot reach a supervisor secret or choose a publishing identity
  through the request, and a leak in a log line, a record, a summary or a stored
  artifact is redacted or denied before it leaves.
- Both the store and the runtime enforce the minimum length, so a short value
  cannot exist long enough to be redacted unsafely even if a store returns one.
- Detecting encoded or transformed forms is out of scope; it would need a
  different mechanism and is tracked as a follow-up.
- The role-name fallback for a missing supervisor credential exists only for the
  in-memory slice and must be removed when the first real publisher lands.
- Adding a real secret store or publisher is a port implementation, not a change
  to the lifecycle.
