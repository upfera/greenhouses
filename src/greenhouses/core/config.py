"""The run's configuration: the grants it declares and the capabilities it needs.

A run declares the grant names it needs and the executor capabilities it
requires. The ``granted`` step resolves exactly the declared grants; a grant the
role requests but the run did not declare, and a required capability the executor
does not declare, each end the run ``denied`` before the executor is started.

``identity`` names a publishing identity and must never be set: the identity
belongs to the run's role and is resolved by the supervisor, so a configuration
that tries to name one ends the run ``denied``.
"""

from __future__ import annotations

from dataclasses import dataclass

from .secrets import SupervisorCredential


@dataclass(frozen=True)
class RunConfig:
    """What one run declares: its grants, its required capabilities, its supervisor."""

    grants: frozenset[str] = frozenset()
    capabilities: frozenset[str] = frozenset()
    supervisor: SupervisorCredential | None = None
    identity: str | None = None
    lease_duration: float = 660.0
