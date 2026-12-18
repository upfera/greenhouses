"""The composition root: wire the offline sample and run the lifecycle.

``greenhouses run`` builds the fixed sample work item, wires the in-memory ports,
walks the run through every state and prints a JSON summary. It exits ``0`` only
when the outcome is ``published``.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Sequence
from typing import Final

from greenhouses.core import Finalization, Outcome, Redactor, scan_trigger
from greenhouses.fakes import sample_ports, sample_work_item
from greenhouses.runtime import run

_USAGE: Final = "usage: greenhouses run"


def summarize(
    finalization: Finalization, run_id: str, redactor: Redactor | None = None
) -> dict[str, object]:
    """Return the JSON-ready summary of a run: names and states, never a value.

    The identifier is run-visible output like any other, so it is passed through the
    run's redactor: a grant value that happens to equal the run id is replaced rather
    than disclosed. Callers that ran the lifecycle pass the redactor the run armed;
    the default empty redactor leaves an identifier with no resolved value unchanged.
    """
    redact = redactor if redactor is not None else Redactor()
    return {
        "run_id": redact.redact(run_id),
        "outcome": finalization.outcome.value,
        "states": [state.value for state in finalization.states],
        "grants": list(finalization.grants),
    }


def main(argv: Sequence[str]) -> int:
    """Run the command in ``argv`` and return the process exit code."""
    if list(argv) != ["run"]:
        print(_USAGE, file=sys.stderr)
        return 2
    trigger = scan_trigger(sample_work_item())
    redactor = Redactor()
    finalization = run(trigger, sample_ports(), redactor=redactor)
    if finalization is None:  # pragma: no cover - fresh stores cannot have a duplicate
        return 1
    summary = summarize(finalization, trigger.key, redactor)
    print(json.dumps(summary, sort_keys=True, separators=(",", ":")))
    return 0 if finalization.outcome is Outcome.PUBLISHED else 1
