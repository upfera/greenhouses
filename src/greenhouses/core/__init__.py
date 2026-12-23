"""The trusted core of the platform.

Decision logic lives here and nowhere else. ``greenhouses.core`` may import only
the standard library and ``greenhouses.core`` itself, so that the core stays
independent of any vendor and its decisions can be trusted even though the work
around it runs somewhere untrusted.

A test (``tests/test_core_boundary.py``) enforces this over the real source
files. It rejects:

1. any static import whose top-level module is not in ``sys.stdlib_module_names``,
   including imports nested in functions or conditional blocks and wildcard
   imports, and any relative import that resolves outside ``greenhouses.core``;
2. any import of ``importlib`` (including submodules) or ``builtins``;
3. the identifiers and attribute names ``__import__``, ``__builtins__``,
   ``import_module``, ``modules``, ``eval`` and ``exec`` wherever they appear.

The list is closed on purpose: it covers these rules only, and every other route
around the boundary is deliberately left unchecked.

The modules above re-export the public face of the core: the domain types, the
lifecycle and its closed transition table, the outcome mapping, the result-artifact
parser and the ports the run consumes.
"""

from __future__ import annotations

from .artifacts import ARTIFACT_VERSION, MAX_ARTIFACT_BYTES, ResultArtifact, parse_artifact
from .config import RunConfig
from .errors import (
    ArtifactError,
    DeniedError,
    DomainError,
    ExecutionError,
    LeaseLostError,
    SourceError,
    StaleError,
    SupersededError,
    TransitionError,
)
from .execution import IDENTITY_KEY, ExecutionRequest
from .leases import Lease, lease_expiry
from .outcomes import Outcome, outcome_for
from .ports import (
    ArtifactStore,
    Clock,
    Executor,
    ExecutorStatus,
    LeaseStore,
    Log,
    NullLog,
    NullSecretStore,
    Ports,
    Publisher,
    RoleContract,
    RunStateStore,
    SecretStore,
    WorkItemSource,
)
from .publications import Publication, PublicationResult, publication_key
from .pull_requests import is_format_patch, patch_paths, touches_prefix, valid_title
from .revisions import revision_of
from .secrets import (
    MIN_SECRET_LENGTH,
    REDACTED,
    ExecutionGrant,
    Redactor,
    SecretValue,
    SupervisorCredential,
    checked_secret,
)
from .states import ORDER, RunState, advance, transitions
from .triggers import event_trigger, scan_trigger
from .work import Finalization, RunRecord, Trigger, TriggerSource, WorkItem, WorkItemRef

__all__ = [
    "ARTIFACT_VERSION",
    "IDENTITY_KEY",
    "MAX_ARTIFACT_BYTES",
    "MIN_SECRET_LENGTH",
    "ORDER",
    "REDACTED",
    "ArtifactError",
    "ArtifactStore",
    "Clock",
    "DeniedError",
    "DomainError",
    "ExecutionError",
    "ExecutionGrant",
    "ExecutionRequest",
    "Executor",
    "ExecutorStatus",
    "Finalization",
    "Lease",
    "LeaseLostError",
    "LeaseStore",
    "Log",
    "NullLog",
    "NullSecretStore",
    "Outcome",
    "Ports",
    "Publication",
    "PublicationResult",
    "Publisher",
    "Redactor",
    "ResultArtifact",
    "RoleContract",
    "RunConfig",
    "RunRecord",
    "RunState",
    "RunStateStore",
    "SecretStore",
    "SecretValue",
    "SourceError",
    "StaleError",
    "SupersededError",
    "SupervisorCredential",
    "TransitionError",
    "Trigger",
    "TriggerSource",
    "WorkItem",
    "WorkItemRef",
    "WorkItemSource",
    "advance",
    "checked_secret",
    "event_trigger",
    "is_format_patch",
    "lease_expiry",
    "outcome_for",
    "parse_artifact",
    "patch_paths",
    "publication_key",
    "revision_of",
    "scan_trigger",
    "touches_prefix",
    "transitions",
    "valid_title",
]
