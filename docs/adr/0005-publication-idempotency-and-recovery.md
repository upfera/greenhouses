# ADR 0005: Publication idempotency, fencing and crash recovery

- **Status:** Accepted
- **Date:** 2026-12-18
- **Context:** Issue [#13](https://github.com/upfera/greenhouses/issues/13)

## Context

Publication is an external effect performed by the trusted supervisor under its own
identity. A retry, interruption or crash must not create a second external effect,
and a later trigger must be able to recover a run that stopped before finalizing.
Lease fencing in [ADR 0004](0004-run-state-ordering-and-leases.md) guards the
supervisor's decision to start a publication, but a fence alone does not deduplicate
effects and does not record what the provider already accepted.

Two guarantees are distinct:

- **Effect deduplication** means repeating a publication key does not create a
  second external effect. This needs provider-side idempotency or an equivalent
  guarantee in the adapter.
- **State convergence** means repeated operations may execute more than once but
  converge the visible state to the intended result. It does not prevent repeated
  notifications or audit events.

An operation is supported only when its publisher contract provides both same-key
effect deduplication and state convergence. An ordinary upsert that only converges
state is not sufficient.

## Decision

**Stable publication key.** A publication carries a stable idempotency key derived
from the canonical publisher operation (the role name in the core slice), the
work-item reference and the item revision. Run ID, attempt number and lease fence
are not part of the key. A publication also carries the lease fence, the resolved
publishing identity and the validated artifact.

**Publisher contract.** The publisher records the publication key, result and
accepted fence atomically at its own boundary and does not depend on the lease store.
A key it has already recorded returns the recorded result before comparing any
fence, including when the incoming fence is lower or non-positive. Reusing a key
with a different logical payload (operation, item, identity or artifact) is an
idempotency conflict and is rejected. For a new key the publisher refuses a fence
of zero or below and a fence not above the highest fence it has already accepted for
the item; the fence is compared before the item revision. The in-memory publisher
implements this contract.

**Accepted stale-publication window.** One interleaving remains accepted: a
publisher that has accepted no fence for an item can accept a stale run's
publication before observing a newer fence. The resulting stale state is temporary,
and a later publication of the current revision converges without a duplicate
same-key effect. Fencing does not prevent every stale intermediate publication and
cannot cancel a provider operation already accepted. This window is accepted only
for operations whose publisher contract provides both same-key effect
deduplication and state convergence; a non-idempotent operation or one with only
state convergence is unsupported.

**Uncertain outcomes.** A client-side timeout, connection loss or interruption can
leave the publication outcome uncertain. It does not prove that the provider did
not apply the operation and does not claim to cancel work already accepted. If the
lifecycle can finalize an outcome for the interrupted attempt, it records `failed`;
that outcome does not assert that publication was not applied. Resolve an uncertain
outcome by retrying the same logical publication with the same idempotency key.

**Publication without finalization.** A successful publication is an external
effect; successful lifecycle finalization is a separate durable transition. If
publication succeeds but finalization fails, the publisher has recorded the effect
while the lifecycle record remains non-finalized.

**Crash recovery.** On the next distinct, higher-sequence delivery for an item, an
expired non-finalized record is recovered as `failed` and its lease is released when
possible; otherwise the lease is allowed to expire. If publication had succeeded,
the new run retries the same logical publication with the same idempotency key, so
the publisher returns the already-applied result without a second external effect.
If publication had not succeeded, the new run can publish normally. A record whose
`failed` outcome has already been finalized has advanced the item's high-water
sequence, so recovery after it requires a still higher trigger.

## Failure table

The failure-injection table in `tests/test_publication_failures.py` injects a
failure at every operation of every port used by the lifecycle. It distinguishes
three outcomes in particular:

| Failure point | External effect | Durable record | Lease state | Redelivery behavior |
| --- | --- | --- | --- | --- |
| Interruption before publication | none | `failed` finalized, or unfinished if the process crashed | released, or held until expiry after a crash | duplicate returns the stored result; a higher-sequence trigger retries normally |
| Publication succeeds, finalization fails | applied exactly once | non-finalized claim; publisher record holds key, result and accepted fence | released by the runtime, or allowed to expire after a crash | the next higher-sequence trigger recovers an expired claim as `failed` and retries the same key; the publisher returns the recorded result with no second effect |
| Finalization succeeds, lease release fails | applied exactly once | `published` finalized | live until expiry | same- or lower-sequence event triggers are superseded; a strictly higher-sequence trigger may supersede the lease or the operator may wait for expiry |
| Client-side timeout or connection loss | uncertain; may have been applied | `failed` finalized if the lifecycle can record it | released | deliver a new trigger; the same logical publication uses the same key and the publisher returns the applied result without a second effect |

A store that is unavailable cannot durably record its own failure; the table does
not claim otherwise. A claim with a failed finalization write stays unfinished and
a failed begin leaves no record.

## Operator response

Recovery uses a new trigger for the item. Operators never edit records, leases,
fences or published content by hand. The operator procedure is in
[`docs/operations/publication-recovery.md`](../operations/publication-recovery.md):
find the latest lifecycle record and the publisher record, resolve uncertain
outcomes with a new trigger, recover expired non-finalized records with a higher
sequence, handle a live lease after a failed release, and inspect a stale-fence
refusal before deciding whether another trigger is needed.

## Consequences

- Retried, concurrent and crash-recovered publications with the same operation,
  item revision and logical payload do not create a second external effect.
- The accepted stale-publication window is bounded and documented; eliminating it
  is a follow-up, not a property of this decision.
- A real provider adapter must implement same-key effect deduplication and
  convergence; a real provider adapter, coordination across machines that do not
  share the database file, a message queue, automatic retries, lease renewal and
  schema changes remain out of scope.
