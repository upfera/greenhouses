"""A lease's immutable fencing token and time window."""

from __future__ import annotations

import math
from dataclasses import dataclass

from .errors import ExecutionError
from .work import WorkItemRef


@dataclass(frozen=True)
class Lease:
    item: WorkItemRef
    run_id: str
    fence: int
    acquired_at: float
    expires_at: float

    def matches(self, other: Lease) -> bool:
        return (self.item, self.run_id, self.fence) == (other.item, other.run_id, other.fence)


def lease_expiry(now: float, duration: float) -> float:
    expiry = now + duration
    if not math.isfinite(expiry) or expiry <= now:
        raise ExecutionError("the lease expiry must be finite and later than acquisition")
    return expiry
