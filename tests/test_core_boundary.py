"""Enforce the ``greenhouses.core`` import boundary.

``greenhouses.core`` may import only the standard library and itself. This test
parses the real core sources, plus source-string fixtures, with the ``ast``
module. It never executes the code it inspects and never looks inside string
literals. Every violation is reported with its file, line and construct.

The rules are a closed list:

1. Static imports: every ``import`` and ``from ... import``, including those
   nested in functions or conditional blocks and wildcard imports. The standard
   library is recognised by top-level module name with
   ``sys.stdlib_module_names``; relative imports are resolved, and any that leave
   ``greenhouses.core`` are rejected.
2. Import machinery: importing ``importlib`` (any submodule) or ``builtins``, in
   any form, is rejected even though both are standard library.
3. Dynamic-import names: the identifiers and attribute names ``__import__``,
   ``__builtins__``, ``import_module``, ``modules``, ``eval`` and ``exec`` are
   rejected wherever they appear.
"""

from __future__ import annotations

import ast
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import pytest

import greenhouses.core

CORE: Final = "greenhouses.core"
FORBIDDEN_MODULES: Final = frozenset({"importlib", "builtins"})
FORBIDDEN_NAMES: Final = frozenset(
    {"__import__", "__builtins__", "import_module", "modules", "eval", "exec"}
)
STDLIB: Final = sys.stdlib_module_names


@dataclass(frozen=True)
class Violation:
    """A single boundary violation, naming the file, the line and the construct."""

    filename: str
    line: int
    construct: str

    def __str__(self) -> str:
        return f"{self.filename}:{self.line}: {self.construct}"


def _within_core(module: str) -> bool:
    return module == CORE or module.startswith(f"{CORE}.")


def _resolve_relative(package: str, level: int, module: str | None) -> str:
    parts = package.split(".")
    if level > len(parts):
        return ""
    base = ".".join(parts[: len(parts) - (level - 1)])
    if module is None:
        return base
    return f"{base}.{module}" if base else module


def _check_absolute(filename: str, line: int, module: str) -> Violation | None:
    top_level = module.split(".")[0]
    if top_level in FORBIDDEN_MODULES:
        return Violation(filename, line, f"import of forbidden module {module!r}")
    if top_level in STDLIB or _within_core(module):
        return None
    return Violation(filename, line, f"import of module outside the boundary {module!r}")


def _check_import(filename: str, node: ast.Import) -> list[Violation]:
    return [
        violation
        for alias in node.names
        for violation in (_check_absolute(filename, node.lineno, alias.name),)
        if violation is not None
    ]


def _check_import_from(filename: str, node: ast.ImportFrom, package: str) -> list[Violation]:
    if node.level:
        resolved = _resolve_relative(package, node.level, node.module)
        if _within_core(resolved):
            return []
        shown = resolved or "..."
        return [Violation(filename, node.lineno, f"relative import leaves {CORE} ({shown})")]
    violation = _check_absolute(filename, node.lineno, node.module or "")
    return [violation] if violation is not None else []


def _identifiers(node: ast.AST) -> tuple[str, ...]:
    if isinstance(node, ast.Name):
        return (node.id,)
    if isinstance(node, ast.Attribute):
        return (node.attr,)
    if isinstance(node, ast.alias):
        return (node.name, node.asname) if node.asname is not None else (node.name,)
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return (node.name,)
    if isinstance(node, (ast.Global, ast.Nonlocal)):
        return tuple(node.names)
    if isinstance(node, ast.arg):
        return (node.arg,)
    if isinstance(node, ast.keyword):
        return (node.arg,) if node.arg is not None else ()
    if isinstance(node, ast.ExceptHandler):
        return (node.name,) if node.name is not None else ()
    return ()


def _check_names(filename: str, node: ast.AST, line: int) -> list[Violation]:
    return [
        Violation(filename, line, f"use of forbidden name {name!r}")
        for name in _identifiers(node)
        if name in FORBIDDEN_NAMES
    ]


def _walk(node: ast.AST, line: int) -> Iterator[tuple[ast.AST, int]]:
    current: int = getattr(node, "lineno", line)
    yield node, current
    for child in ast.iter_child_nodes(node):
        yield from _walk(child, current)


def find_violations(source: str, *, filename: str, package: str) -> list[Violation]:
    """Return every boundary violation in ``source``.

    ``package`` is the dotted name of the package that contains the source, used
    to resolve relative imports.
    """
    tree = ast.parse(source, filename=filename)
    violations: list[Violation] = []
    for node, line in _walk(tree, 1):
        if isinstance(node, ast.Import):
            violations.extend(_check_import(filename, node))
        elif isinstance(node, ast.ImportFrom):
            violations.extend(_check_import_from(filename, node, package))
        else:
            violations.extend(_check_names(filename, node, line))
    violations.sort(key=lambda violation: (violation.line, violation.construct))
    return violations


_REJECTED: Final = {
    "direct import": "import forbidden\n",
    "from import": "from forbidden import thing\n",
    "wildcard from import": "from forbidden import *\n",
    "relative import leaving core": "from .... import thing\n",
    "nested in function": "def function():\n    import forbidden\n",
    "nested in conditional": "if True:\n    import forbidden\n",
    "importlib": "import importlib\n",
    "importlib submodule": "import importlib.util\n",
    "importlib wildcard": "from importlib import *\n",
    "builtins": "import builtins\n",
    "builtins from": "from builtins import str\n",
    "dunder import call": '__import__("os")\n',
    "import_module call": 'importlib.import_module("os")\n',
    "aliased dunder import": "load = __import__\n",
    "sys.modules lookup": 'sys.modules["builtins"]\n',
    "eval call": 'eval("1")\n',
    "exec call": 'exec("1")\n',
}

_ACCEPTED: Final = {
    "stdlib import": "import os\n",
    "stdlib submodule": "import collections.abc\n",
    "stdlib from submodule": "from collections.abc import Mapping\n",
    "relative within core": "from . import thing\n",
    "relative within core submodule": "from .sub import thing\n",
}

FIXTURE_PACKAGE: Final = CORE


@pytest.mark.parametrize("source", list(_REJECTED.values()), ids=list(_REJECTED))
def test_rejected_fixture_reports_violations(source: str) -> None:
    violations = find_violations(source, filename="fixture.py", package=FIXTURE_PACKAGE)
    assert violations, source


@pytest.mark.parametrize("source", list(_ACCEPTED.values()), ids=list(_ACCEPTED))
def test_accepted_fixture_has_no_violations(source: str) -> None:
    assert find_violations(source, filename="fixture.py", package=FIXTURE_PACKAGE) == []


def test_violation_names_file_line_and_construct() -> None:
    violations = find_violations(
        "import forbidden\n",
        filename="src/greenhouses/core/module.py",
        package=FIXTURE_PACKAGE,
    )
    assert len(violations) == 1
    rendered = str(violations[0])
    assert rendered.startswith("src/greenhouses/core/module.py:1: ")
    assert "forbidden" in rendered


def test_every_violation_in_a_file_is_reported() -> None:
    violations = find_violations(
        "import forbidden\nimport another\n",
        filename="fixture.py",
        package=FIXTURE_PACKAGE,
    )
    assert [violation.line for violation in violations] == [1, 2]


def test_nested_import_reports_the_import_line() -> None:
    violations = find_violations(
        "def function():\n    import forbidden\n",
        filename="fixture.py",
        package=FIXTURE_PACKAGE,
    )
    assert [violation.line for violation in violations] == [2]


def _core_directory() -> Path:
    return Path(__file__).resolve().parents[1] / "src" / "greenhouses" / "core"


def _package_for(path: Path, core: Path) -> str:
    return ".".join([CORE, *path.relative_to(core).parent.parts])


def test_real_core_sources_respect_the_boundary() -> None:
    core = _core_directory()
    repository_root = core.parents[2]
    for path in sorted(core.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        violations = find_violations(
            source,
            filename=str(path.relative_to(repository_root)),
            package=_package_for(path, core),
        )
        assert not violations, "\n".join(str(violation) for violation in violations)


def test_core_directory_is_not_empty() -> None:
    assert sorted(_core_directory().rglob("*.py"))


def test_core_package_is_importable() -> None:
    assert greenhouses.core.__doc__ is not None
