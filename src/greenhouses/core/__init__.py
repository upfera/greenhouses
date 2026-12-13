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
from .errors import (
    ArtifactError,
    ConcurrentRunError,
    DeniedError,
    DomainError,
    ExecutionError,
    LeaseLostError,
    StaleError,
    SupersededError,
    TransitionError,
)
from .outcomes import Outcome, outcome_for
from .ports import (
    ArtifactStore,
    Clock,
    Executor,
    ExecutorStatus,
    Ports,
    Publisher,
    RoleContract,
    RunStateStore,
    WorkItemSource,
)
from .revisions import revision_of
from .states import ORDER, RunState, advance, transitions
from .triggers import event_trigger, scan_trigger
from .work import Finalization, Trigger, TriggerSource, WorkItem, WorkItemRef

__all__ = [
    "ARTIFACT_VERSION",
    "MAX_ARTIFACT_BYTES",
    "ORDER",
    "ArtifactError",
    "ArtifactStore",
    "Clock",
    "ConcurrentRunError",
    "DeniedError",
    "DomainError",
    "ExecutionError",
    "Executor",
    "ExecutorStatus",
    "Finalization",
    "LeaseLostError",
    "Outcome",
    "Ports",
    "Publisher",
    "ResultArtifact",
    "RoleContract",
    "RunState",
    "RunStateStore",
    "StaleError",
    "SupersededError",
    "TransitionError",
    "Trigger",
    "TriggerSource",
    "WorkItem",
    "WorkItemRef",
    "WorkItemSource",
    "advance",
    "event_trigger",
    "outcome_for",
    "parse_artifact",
    "revision_of",
    "scan_trigger",
    "transitions",
]
