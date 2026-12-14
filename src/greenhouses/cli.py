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

from greenhouses.core import Finalization, Outcome, scan_trigger
from greenhouses.fakes import sample_ports, sample_work_item
from greenhouses.runtime import run

_USAGE: Final = "usage: greenhouses run"


def summarize(finalization: Finalization, run_id: str) -> dict[str, object]:
    """Return the JSON-ready summary of a run: names and states, never a value."""
    return {
        "run_id": run_id,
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
    finalization = run(trigger, sample_ports())
    print(json.dumps(summarize(finalization, trigger.key), sort_keys=True, separators=(",", ":")))
    return 0 if finalization.outcome is Outcome.PUBLISHED else 1
