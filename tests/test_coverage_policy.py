"""Enforce the coverage policy: full statement and branch coverage, justified pragmas.

The gate itself lives in ``pyproject.toml``. ``[tool.coverage.run]`` enables branch
coverage over ``src/greenhouses`` and ``[tool.coverage.report]`` fails the canonical
command below 100%, with a closed list of three exclusion patterns. This module keeps
that gate honest: it reads the configuration with ``tomllib`` and scans the real source
tree for no-cover pragmas that carry no reason. The pragma scan uses a case-insensitive
pattern at least as broad as coverage.py's default exclusion regex, so a spelling such as
``# pragma:no cover`` or ``# PRAGMA: NO COVER`` cannot slip through unjustified.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Any, Final

import pytest

ROOT: Final = Path(__file__).resolve().parents[1]
SOURCE_ROOT: Final = ROOT / "src" / "greenhouses"
PYPROJECT: Final = ROOT / "pyproject.toml"

PRAGMA: Final = "pragma: no cover"
# coverage.py's default exclusion regex is ``#\s*(pragma|PRAGMA)[:\s]?\s*(no|NO)\s*(cover|COVER)``,
# so ``# pragma:no cover``, ``# pragma no cover`` and ``# PRAGMA: NO COVER`` all exclude code.
# This pattern is at least as broad: it matches every spelling coverage.py honours, in any case.
_PRAGMA: Final = re.compile(r"#\s*pragma[:\s]?\s*no\s*cover", re.IGNORECASE)
_REASON: Final = re.compile(r"\s*-\s*\S")

# The closed list of coverage exclusions, asserted exactly by ``test_configuration_*``.
EXCLUSION_PATTERNS: Final = (
    "if TYPE_CHECKING:",
    "@(typing\\.)?overload",
    "^\\s*\\.\\.\\.\\s*$",
)

# One line per spelling that coverage.py honours as a no-cover exclusion.
UNJUSTIFIED_PRAGMAS: Final = (
    "value = 1  # pragma: no cover",
    "value = 1  # pragma:no cover",
    "value = 1  # pragma no cover",
    "value = 1  # PRAGMA: NO COVER",
    "value = 1  #pragma: no cover",
)
JUSTIFIED_PRAGMAS: Final = (
    "value = 1  # pragma: no cover - unreachable by design",
    "value = 1  #pragma no cover - unreachable by design",
    "value = 1  # PRAGMA: NO COVER - unreachable by design",
)


def unjustified_pragmas(source: str) -> list[int]:
    """Return the 1-based lines of no-cover pragmas that carry no same-line reason."""
    unjustified: list[int] = []
    for number, line in enumerate(source.splitlines(), start=1):
        match = _PRAGMA.search(line)
        if match is not None and _REASON.match(line, match.end()) is None:
            unjustified.append(number)
    return unjustified


def _display(path: Path) -> str:
    """Render ``path`` relative to the repository root when it lives inside it."""
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def pragma_failures(root: Path) -> list[str]:
    """Return ``file:line`` messages for every unjustified pragma under ``root``."""
    failures: list[str] = []
    for path in sorted(root.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        failures.extend(
            f"{_display(path)}:{number}: {PRAGMA} without a reason"
            for number in unjustified_pragmas(source)
        )
    return failures


def coverage_configuration() -> dict[str, Any]:
    with PYPROJECT.open("rb") as handle:
        return tomllib.load(handle)


def test_source_tree_is_not_empty() -> None:
    assert sorted(SOURCE_ROOT.rglob("*.py"))


def test_every_no_cover_pragma_has_a_reason() -> None:
    assert pragma_failures(SOURCE_ROOT) == []


@pytest.mark.parametrize("line", UNJUSTIFIED_PRAGMAS)
def test_pragma_without_a_reason_is_reported(line: str) -> None:
    assert unjustified_pragmas(f"{line}\n") == [1]


@pytest.mark.parametrize("line", JUSTIFIED_PRAGMAS)
def test_pragma_with_a_reason_is_accepted(line: str) -> None:
    assert unjustified_pragmas(f"{line}\n") == []


def test_pragma_without_a_reason_names_the_file_and_line(tmp_path: Path) -> None:
    path = tmp_path / "module.py"
    path.write_text("value = 1  # pragma: no cover\n", encoding="utf-8")
    assert pragma_failures(tmp_path) == [f"{path}:1: {PRAGMA} without a reason"]


def test_pragma_with_a_reason_passes_the_file_scan(tmp_path: Path) -> None:
    path = tmp_path / "module.py"
    path.write_text("value = 1  # pragma: no cover - unreachable by design\n", encoding="utf-8")
    assert pragma_failures(tmp_path) == []


def test_configuration_requires_full_branch_coverage() -> None:
    coverage = coverage_configuration()["tool"]["coverage"]
    run = coverage["run"]
    report = coverage["report"]
    assert run["branch"] is True
    assert run["source"]
    assert run["relative_files"] is True
    assert report["fail_under"] == 100
    assert report["show_missing"] is True
    assert sorted(report["exclude_also"]) == sorted(EXCLUSION_PATTERNS)
