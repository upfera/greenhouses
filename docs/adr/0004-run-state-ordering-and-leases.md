# ADR 0004: Claim runs durably and coordinate work with fenced leases

- **Status:** Accepted
- **Date:** 2026-12-18
- **Context:** Issue [#11](https://github.com/upfera/greenhouses/issues/11)

## Context

Remembering only successful runs in memory loses idempotency on restart. It also
leaves separate supervisor processes unable to coordinate work on the same item.
A late delivery must not publish just because a more recent run already finished,
and a more recent delivery must not have to wait for slower work to finish.

## Decision

**Claim first.** `begin(trigger)` atomically creates one unfinished run record or
returns the record that already owns the key. Duplicates never start another run,
even if the original run is unfinished, failed, or lost its lease. The runtime
returns the redacted stored finalization, or `None` for an unfinished duplicate.

**Keep an event high-water mark per item.** A new event must be strictly above
the item's highest finalized event sequence. Finalization updates an unfinished
record and takes the maximum of the previous mark and that event's sequence in
one transaction. Any terminal outcome, including `failed`, participates. A late
finalization can record its own outcome but cannot lower the mark or replace an
already finalized record. Scans are revision-idempotent and use sequence zero;
they neither consult nor change the event mark. A scan that must execute a
previously finalized revision again carries a distinct occurrence identity in
its trigger key while still naming the same revision, so the earlier claim is
not returned as a duplicate and the publication key stays revision-stable. They
still need a lease.

**Fence per item.** A strictly higher sequence can replace a live lease without
waiting. Same- or lower-sequence runs must wait for release or expiry (there is no
automatic retry). Each acquisition increments a durable fence, even after release
or expiry. The active lease is current only if the item, run ID and fence match
and the injected clock is strictly before stored expiry. Release compares the
same identity so a late holder cannot release its replacement. The runtime checks
ordering again after lease acquisition in case a newer run finalized and released
while the older run was preparing.

**Budget from acquisition.** The publication deadline is acquisition time plus
the execution budget. The lease lasts strictly longer so normal lease expiry
cannot make the item available during the budget allotted to its holder. A higher
sequence can still supersede the lease. Just before publication, the supervisor
checks the current lease and computes the remaining budget. A non-current lease
or spent budget blocks the attempt; the publication client must bound its wait by
the remaining seconds. No storage transaction is held open across an external call.

**Persist before release.** SQLite uses a caller-supplied file and short write
transactions to serialize claims, finalizations and acquisitions across processes.
Lease clocks must use a common time base. A failed finalization leaves the claim
unfinished and the sequence unchanged; the returned result omits `finalized`.
Release is best-effort and cannot undo finalization: an unreleased lease can expire.
The in-memory implementations keep the offline lifecycle available without SQLite.

## Limits

The fence guards the supervisor's decision to start a publication attempt; it
cannot revoke a call already in flight or atomically couple SQLite with an external
system. Publisher-side fencing, idempotency, uncertain outcomes and recovery of
unfinished claims are covered by
[ADR 0005](0005-publication-idempotency-and-recovery.md). Automatic retries remain
out of scope.
