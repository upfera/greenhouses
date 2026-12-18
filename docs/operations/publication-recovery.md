# Recovering a publication

Recovery uses a new trigger for the item. Never edit lifecycle records, leases,
fences or published content by hand: doing so bypasses the idempotency key, the
fence and the durable claim that make retries safe.

1. Find the item's latest lifecycle record, its outcome and its lease; then inspect
   the publisher's record for the publication key, revision, result and accepted
   fence. A publication key is derived from the publisher operation, the work-item
   reference and the item revision; it does not include the run ID, attempt number
   or fence.
2. If the outcome of a publication attempt is uncertain (for example a client
   timeout, connection loss or interruption), deliver a new trigger for the item.
   The same logical publication uses the same key, so the publisher returns an
   already-applied result without creating a second external effect.
3. If a non-finalized record has an expired lease, the next distinct,
   higher-sequence delivery recovers it as `failed` before proceeding. If a
   `failed` record is already finalized, use a trigger with a still higher
   sequence.
4. If a finalized record's lease remains live after its release failed, same- or
   lower-sequence triggers are superseded. A strictly higher-sequence trigger may
   supersede the lease, or the operator may wait for expiry before delivering it.
5. A stale-fence refusal proves only that this attempt was rejected by the
   publisher's fence check. Inspect the publisher's accepted publication and the
   current item revision before deciding whether another trigger is needed.

## Failure reference

| Failure point | External effect | Record state | Lease state | Redelivery behavior |
| --- | --- | --- | --- | --- |
| Interruption before publication | none | `failed` finalized, or unfinished after a crash | released, or expires after a crash | duplicate returns the stored result; a higher sequence retries normally |
| Publication succeeded, finalization failed | applied once | non-finalized claim; publisher has key, result and accepted fence | released by the runtime, or expires after a crash | next higher sequence recovers an expired claim as `failed` and replays the same key with no second effect |
| Finalization succeeded, release failed | applied once | `published` finalized | live until expiry | same/lower event triggers superseded; higher sequence may supersede the lease or wait for expiry |
| Client-side timeout or connection loss | uncertain, may have applied | `failed` if the lifecycle can record it | released | deliver a new trigger; same key replays the applied result without a second effect |

An unavailable store cannot durably record its own failure; state may remain
unfinished or unknown until the store is available. The accepted stale-publication
window (a publisher that has accepted no fence for an item can accept a stale run
before observing a newer fence) is documented in
[ADR 0005](../adr/0005-publication-idempotency-and-recovery.md).
