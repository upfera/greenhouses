"""The one typed request an execution receives, and what it may not name.

``ExecutionRequest`` is the only channel from the run to the execution: the
work-item snapshot, the instructions, an environment mapping, the arguments and
the grants the run declared. Publisher, secret store and supervisor credentials
are not reachable from it, and the executor port is annotated with it alone.

An execution may not name a publishing identity: the reserved content key
``identity`` is rejected, because the identity belongs to the run's role and the
trusted supervisor, not to the untrusted work.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Final

from .secrets import ExecutionGrant

# A result artifact carrying this content key tries to name a publishing identity.
IDENTITY_KEY: Final = "identity"


@dataclass(frozen=True)
class ExecutionRequest:
    """Everything an execution receives, and nothing more."""

    snapshot: Mapping[str, str]
    instructions: str
    environment: Mapping[str, str]
    arguments: tuple[str, ...]
    grants: Mapping[str, ExecutionGrant] = field(default_factory=dict)
