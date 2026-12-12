"""Enforce the ``greenhouses.core`` import boundary.

``greenhouses.core`` may import only the standard library and itself. This test
parses the real core sources, plus source-string fixtures, with the ``ast``
module. It never executes the code it inspects and never looks inside string
literals. Every violation is reported with its file, line and construct.

The AST walk, the resolution of relative imports and the ``Violation`` message
live in ``tests/architecture.py`` and are shared with the architecture tests. The
rules here are a closed list:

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

from pathlib import Path
from typing import Final

import pytest
from architecture import CORE, Violation
from architecture_rules import core_boundary_violations

import greenhouses.core

# Each fixture is a ``(source, package)`` pair; ``package`` resolves relative imports.
_REJECTED: Final = {
    "direct import": ("import forbidden\n", CORE),
    "from import": ("from forbidden import thing\n", CORE),
    "wildcard from import": ("from forbidden import *\n", CORE),
    "relative import leaving core": ("from .... import thing\n", CORE),
    "relative import one level above core": ("from .. import thing\n", CORE),
    "nested in function": ("def function():\n    import forbidden\n", CORE),
    "nested in conditional": ("if True:\n    import forbidden\n", CORE),
    "nested in try": ("try:\n    import forbidden\nexcept ImportError:\n    pass\n", CORE),
    "importlib": ("import importlib\n", CORE),
    "importlib submodule": ("import importlib.util\n", CORE),
    "importlib wildcard": ("from importlib import *\n", CORE),
    "importlib alias": ("import importlib as il\n", CORE),
    "builtins": ("import builtins\n", CORE),
    "builtins from": ("from builtins import str\n", CORE),
    "dunder import call": ('__import__("os")\n', CORE),
    "import_module call": ('importlib.import_module("os")\n', CORE),
    "aliased dunder import": ("load = __import__\n", CORE),
    "aliased forbidden import": ("import os as modules\n", CORE),
    "renamed forbidden from import": ("from collections import abc as exec\n", CORE),
    "aliased forbidden from name": ("from collections import eval as evaluate\n", CORE),
    "sys.modules lookup": ('sys.modules["builtins"]\n', CORE),
    "eval call": ('eval("1")\n', CORE),
    "exec call": ('exec("1")\n', CORE),
    "match class keyword attribute": (
        "import sys\nmatch sys:\n    case object(modules=m):\n        m\n",
        CORE,
    ),
    "match capture name": ("match x:\n    case eval:\n        pass\n", CORE),
    "match mapping rest": ("match x:\n    case {**modules}:\n        pass\n", CORE),
    "match star name": ("match x:\n    case [*modules]:\n        pass\n", CORE),
    "type parameter name": ("def f[eval]():\n    pass\n", CORE),
    "type parameter tuple name": ("def f[*modules]():\n    pass\n", CORE),
    "param spec name": ("def f[**modules]():\n    pass\n", CORE),
}

_ACCEPTED: Final = {
    "stdlib import": ("import os\n", CORE),
    "stdlib submodule": ("import collections.abc\n", CORE),
    "stdlib from submodule": ("from collections.abc import Mapping\n", CORE),
    "relative within core": ("from . import thing\n", CORE),
    "relative within core submodule": ("from .sub import thing\n", CORE),
    "relative one level up within core": ("from .. import thing\n", f"{CORE}.sub"),
    "type parameter name": ("def f[T]():\n    pass\n", CORE),
    "match class keyword attribute": (
        "match x:\n    case object(value=thing):\n        pass\n",
        CORE,
    ),
    "match wildcard": ("match x:\n    case _:\n        pass\n", CORE),
}


def _analyze(source: str, package: str) -> list[Violation]:
    return core_boundary_violations(source, filename="fixture.py", package=package)


@pytest.mark.parametrize(
    ("source", "package"),
    list(_REJECTED.values()),
    ids=list(_REJECTED),
)
def test_rejected_fixture_reports_violations(source: str, package: str) -> None:
    assert _analyze(source, package), source


@pytest.mark.parametrize(
    ("source", "package"),
    list(_ACCEPTED.values()),
    ids=list(_ACCEPTED),
)
def test_accepted_fixture_has_no_violations(source: str, package: str) -> None:
    assert _analyze(source, package) == []


def test_violation_names_file_line_and_construct() -> None:
    violations = core_boundary_violations(
        "import forbidden\n",
        filename="src/greenhouses/core/module.py",
        package=CORE,
    )
    assert len(violations) == 1
    rendered = str(violations[0])
    assert rendered.startswith("src/greenhouses/core/module.py:1: ")
    assert "forbidden" in rendered


def test_every_violation_in_a_file_is_reported() -> None:
    violations = core_boundary_violations(
        "import forbidden\nimport another\n",
        filename="fixture.py",
        package=CORE,
    )
    assert [violation.line for violation in violations] == [1, 2]


def test_nested_import_reports_the_import_line() -> None:
    violations = core_boundary_violations(
        "def function():\n    import forbidden\n",
        filename="fixture.py",
        package=CORE,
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
        violations = core_boundary_violations(
            source,
            filename=str(path.relative_to(repository_root)),
            package=_package_for(path, core),
        )
        assert not violations, "\n".join(str(violation) for violation in violations)


def test_core_directory_is_not_empty() -> None:
    assert sorted(_core_directory().rglob("*.py"))


def test_core_package_is_importable() -> None:
    assert greenhouses.core.__doc__ is not None
