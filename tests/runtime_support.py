"""Lifecycle tests that expect a result rather than an unfinished duplicate."""

from greenhouses.core import Finalization, Ports, Redactor, RunConfig, Trigger
from greenhouses.runtime import EXECUTION_BUDGET
from greenhouses.runtime import run as run_trigger


def run(
    trigger: Trigger,
    ports: Ports,
    budget: float = EXECUTION_BUDGET,
    *,
    config: RunConfig | None = None,
    redactor: Redactor | None = None,
) -> Finalization:
    result = run_trigger(trigger, ports, budget, config=config, redactor=redactor)
    assert result is not None
    return result
