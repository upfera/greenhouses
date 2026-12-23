"""The generic process-owner command runner."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from greenhouses.adapters.process import ProcessError, run_command


def test_run_command_returns_output_and_accepts_input(tmp_path: Path) -> None:
    script = "import os, sys; print(sys.stdin.read().upper()); print(os.getcwd())"
    result = run_command(
        [sys.executable, "-c", script],
        timeout=10.0,
        cwd=tmp_path,
        env={"PATH": "", "MARKER": "yes"},
        input_text="hello",
    )
    assert result.returncode == 0
    lines = result.stdout.splitlines()
    assert lines[0] == "HELLO"
    assert lines[1] == str(tmp_path)
    assert result.stderr == ""


def test_run_command_returns_nonzero_without_raising() -> None:
    result = run_command([sys.executable, "-c", "import sys; sys.exit(3)"], timeout=10.0)
    assert result.returncode == 3
    assert result.stdout == ""
    assert result.stderr == ""


def test_run_command_times_out_and_kills_the_child() -> None:
    with pytest.raises(ProcessError, match="timed out"):
        run_command([sys.executable, "-c", "import time; time.sleep(5)"], timeout=0.05)


@pytest.mark.parametrize("timeout", [0.0, -1.0, float("inf"), float("nan")])
def test_run_command_rejects_non_positive_or_non_finite_timeout(timeout: float) -> None:
    with pytest.raises(ValueError, match="finite positive"):
        run_command([sys.executable, "-c", "pass"], timeout=timeout)
