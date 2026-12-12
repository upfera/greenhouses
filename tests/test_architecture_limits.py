"""Enforce the module line limit and the explicit Ruff limits.

No module under ``src/`` or ``tests/`` may exceed ``MAX_MODULE_LINES``. The Ruff
complexity and pylint limits are declared explicitly in ``pyproject.toml``; this
test reads them with ``tomllib`` and asserts the values rather than re-measuring
the code.
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Final

from architecture import MAX_MODULE_LINES, Violation
from architecture_rules import size_violation

_ROOT: Final = Path(__file__).resolve().parents[1]
_PYPROJECT: Final = _ROOT / "pyproject.toml"


def test_module_at_the_line_limit_is_accepted() -> None:
    assert size_violation("module.py", "pass\n" * MAX_MODULE_LINES) is None


def test_module_over_the_line_limit_is_rejected() -> None:
    violation = size_violation("module.py", "pass\n" * (MAX_MODULE_LINES + 1))
    assert violation is not None
    assert violation.module == "module.py"
    assert str(MAX_MODULE_LINES) in violation.construct


def test_no_source_or_test_module_exceeds_the_line_limit() -> None:
    violations: list[Violation] = []
    for directory in ("src", "tests"):
        for path in sorted((_ROOT / directory).rglob("*.py")):
            violation = size_violation(
                path.relative_to(_ROOT).as_posix(), path.read_text(encoding="utf-8")
            )
            if violation is not None:
                violations.append(violation)
    assert not violations, "\n".join(str(violation) for violation in violations)


def test_ruff_limits_are_explicit() -> None:
    with _PYPROJECT.open("rb") as handle:
        config = tomllib.load(handle)
    lint = config["tool"]["ruff"]["lint"]
    assert lint["mccabe"]["max-complexity"] == 12
    assert lint["pylint"]["max-args"] == 6
    assert lint["pylint"]["max-branches"] == 12
    assert lint["pylint"]["max-statements"] == 50
