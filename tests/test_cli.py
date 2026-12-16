"""The ``greenhouses run`` command: the JSON summary and the exit codes."""

from __future__ import annotations

import json

import pytest

from greenhouses import __main__ as entry
from greenhouses import cli
from greenhouses.core import Finalization, Outcome, Ports, Redactor, RunState, Trigger, scan_trigger
from greenhouses.fakes import sample_work_item


def test_main_module_is_importable() -> None:
    assert entry.__doc__ is not None


def test_run_command_prints_a_summary_and_exits_zero(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["run"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["outcome"] == "published"
    assert summary["states"] == [state.value for state in RunState]
    assert summary["run_id"] == scan_trigger(sample_work_item()).key


def test_missing_command_prints_usage_and_exits_two(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main([]) == 2
    assert "usage" in capsys.readouterr().err


def test_unknown_command_exits_two(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["dance"]) == 2
    assert "usage" in capsys.readouterr().err


def _failed_run(
    trigger: Trigger, ports: Ports, *, redactor: Redactor | None = None
) -> Finalization:
    return Finalization(Outcome.FAILED, (RunState.FINALIZED,), "ArtifactError")


def test_non_published_outcome_exits_nonzero(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "run", _failed_run)
    assert cli.main(["run"]) == 1
    assert json.loads(capsys.readouterr().out)["outcome"] == "failed"
