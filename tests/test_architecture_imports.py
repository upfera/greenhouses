"""Enforce the architecture: the area table, the public face and dynamic imports.

Every rule is checked by reading the source, never by executing it. The fixtures
below are small virtual source trees; ``tests/architecture.py`` holds the shared
walk and the rule functions enforced here. The rules are a closed list, and every
route outside them is deliberately left unchecked.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Final

import pytest
from architecture import Violation, tree_from_directory
from architecture_fixtures import build_tree, tree_violations
from architecture_rules import architecture_violations

_SOURCE_ROOT: Final = Path(__file__).resolve().parents[1] / "src" / "greenhouses"

# Each rejected fixture is a ``(tree, needle)`` pair; ``needle`` must appear in
# the failure output, alongside the module and the line.
_REJECTED: Final = {
    "core imports urllib": ({"greenhouses/core/mod.py": "import urllib\n"}, "urllib"),
    "core calls open": ({"greenhouses/core/mod.py": "open('x')\n"}, "open"),
    "role imports role": (
        {
            "greenhouses/roles/triage/mod.py": "import greenhouses.roles.review\n",
            "greenhouses/roles/review/__init__.py": "",
        },
        "greenhouses.roles.review",
    ),
    "role imports role in function": (
        {
            "greenhouses/roles/triage/mod.py": (
                "def run():\n    import greenhouses.roles.review\n"
            ),
            "greenhouses/roles/review/__init__.py": "",
        },
        "greenhouses.roles.review",
    ),
    "role imports role in conditional": (
        {
            "greenhouses/roles/triage/mod.py": ("if True:\n    import greenhouses.roles.review\n"),
            "greenhouses/roles/review/__init__.py": "",
        },
        "greenhouses.roles.review",
    ),
    "role imports role in try": (
        {
            "greenhouses/roles/triage/mod.py": (
                "try:\n    import greenhouses.roles.review\nexcept ImportError:\n    pass\n"
            ),
            "greenhouses/roles/review/__init__.py": "",
        },
        "greenhouses.roles.review",
    ),
    "role wildcard imports role": (
        {
            "greenhouses/roles/triage/mod.py": "from greenhouses.roles.review import *\n",
            "greenhouses/roles/review/__init__.py": "",
        },
        "greenhouses.roles.review",
    ),
    "adapter imports role": (
        {
            "greenhouses/adapters/other.py": "import greenhouses.roles.triage\n",
            "greenhouses/roles/triage/__init__.py": "",
        },
        "greenhouses.roles.triage",
    ),
    "module file import form": (
        {
            "greenhouses/roles/triage/mod.py": "import greenhouses.core.internal\n",
            "greenhouses/core/internal.py": "",
        },
        "greenhouses.core.internal",
    ),
    "module file from form": (
        {
            "greenhouses/roles/triage/mod.py": "from greenhouses.core import internal\n",
            "greenhouses/core/internal.py": "",
        },
        "greenhouses.core.internal",
    ),
    "relative import escapes": (
        {"greenhouses/roles/triage/mod.py": "from .... import x\n"},
        "escapes greenhouses",
    ),
    "unresolvable greenhouses import": (
        {"greenhouses/roles/triage/mod.py": "import greenhouses.nonexistent\n"},
        "unresolvable",
    ),
    "importlib alias": (
        {"greenhouses/roles/triage/mod.py": "import importlib as il\n"},
        "importlib",
    ),
    "aliased forbidden import": (
        {
            "greenhouses/roles/triage/mod.py": (
                "from some_module import eval as evaluate\nevaluate('1')\n"
            )
        },
        "eval",
    ),
    "renamed forbidden import": (
        {"greenhouses/roles/triage/mod.py": "from some_module import helper as eval\n"},
        "eval",
    ),
    "aliased forbidden module import": (
        {"greenhouses/roles/triage/mod.py": "import some_module as modules\n"},
        "modules",
    ),
    "area missing from the table": (
        {"greenhouses/mystery/mod.py": "import greenhouses.core\n"},
        "does not name",
    ),
}

_ACCEPTED: Final = {
    "stdlib import": {"greenhouses/roles/triage/mod.py": "import json\n"},
    "aliased import of an allowed name": {
        "greenhouses/roles/triage/mod.py": "from some_module import evaluate as evaluate_name\n"
    },
    "import of an allowed name": {
        "greenhouses/roles/triage/mod.py": "from some_module import evaluate\n"
    },
    "core and its subpackages": {
        "greenhouses/roles/triage/mod.py": (
            "import greenhouses.core\nimport greenhouses.core.sub\n"
        ),
        "greenhouses/core/sub/__init__.py": "",
    },
    "module of its own area": {
        "greenhouses/roles/triage/mod.py": "import greenhouses.roles.triage.helper\n",
        "greenhouses/roles/triage/helper.py": "",
    },
    "role imports shared runtime": {
        "greenhouses/roles/triage/mod.py": "import greenhouses.runtime\n",
        "greenhouses/runtime.py": "",
    },
    "adapter imports http package": {
        "greenhouses/adapters/other.py": "from greenhouses.adapters import http\n",
        "greenhouses/adapters/http/__init__.py": "",
    },
    "adapter imports http module file": {
        "greenhouses/adapters/other.py": "import greenhouses.adapters.http\n",
        "greenhouses/adapters/http.py": "",
    },
    "adapter imports core": {
        "greenhouses/adapters/other.py": "import greenhouses.core\n",
        "greenhouses/core/__init__.py": "",
    },
    "fakes import core": {
        "greenhouses/fakes.py": "import greenhouses.core\n",
        "greenhouses/core/__init__.py": "",
    },
    "relative import inside its own area": {
        "greenhouses/roles/triage/mod.py": "from . import helper\n",
        "greenhouses/roles/triage/helper.py": "",
    },
    "composition root imports a role": {
        "greenhouses/cli/main.py": "import greenhouses.roles.triage\n",
        "greenhouses/roles/triage/__init__.py": "",
    },
    "domain attribute named open": {"greenhouses/core/mod.py": "item.open()\n"},
    "platform dot system": {
        "greenhouses/roles/triage/mod.py": "import platform\nplatform.system()\n"
    },
}


@pytest.mark.parametrize(
    ("modules", "needle"),
    list(_REJECTED.values()),
    ids=list(_REJECTED),
)
def test_rejected_fixture_reports_a_named_violation(
    modules: Mapping[str, str], needle: str
) -> None:
    violations = tree_violations(build_tree(modules))
    assert violations, "expected a violation"
    rendered = "\n".join(str(violation) for violation in violations)
    assert needle in rendered, rendered
    for violation in violations:
        assert violation.module
        assert violation.line >= 1
        assert violation.construct
        assert str(violation).startswith(f"{violation.module}:{violation.line}: ")


@pytest.mark.parametrize("modules", list(_ACCEPTED.values()), ids=list(_ACCEPTED))
def test_accepted_fixture_has_no_violations(modules: Mapping[str, str]) -> None:
    assert tree_violations(build_tree(modules)) == []


def test_imports_nested_in_functions_conditionals_and_try_are_detected() -> None:
    modules = {
        "greenhouses/roles/triage/mod.py": (
            "def run():\n"
            "    import greenhouses.roles.review\n"
            "if True:\n"
            "    import greenhouses.roles.review\n"
            "try:\n"
            "    import greenhouses.roles.review\n"
            "except ImportError:\n"
            "    pass\n"
        ),
        "greenhouses/roles/review/__init__.py": "",
    }
    violations = tree_violations(build_tree(modules))
    assert [violation.line for violation in violations] == [2, 4, 6]


def test_each_aliased_forbidden_import_is_reported_at_its_line() -> None:
    modules = {
        "greenhouses/roles/triage/mod.py": (
            "from some_module import eval as first\nfrom some_module import helper as exec\n"
        )
    }
    violations = tree_violations(build_tree(modules))
    assert [violation.line for violation in violations] == [1, 2]
    rendered = "\n".join(str(violation) for violation in violations)
    assert "eval" in rendered
    assert "exec" in rendered


def test_relative_import_is_resolved_before_rules_apply() -> None:
    modules = {
        "greenhouses/roles/triage/mod.py": "from .. import other\n",
        "greenhouses/roles/other/__init__.py": "",
    }
    violations = tree_violations(build_tree(modules))
    rendered = "\n".join(str(violation) for violation in violations)
    assert "greenhouses.roles.other" in rendered


def test_violation_message_names_module_line_and_construct() -> None:
    modules = {"greenhouses/roles/triage/mod.py": "import greenhouses.roles.review\n"}
    violations = tree_violations(build_tree(modules))
    assert violations
    rendered = str(violations[0])
    assert rendered.startswith("greenhouses.roles.triage.mod:1: ")
    assert "greenhouses.roles.review" in rendered


def test_real_sources_respect_the_architecture() -> None:
    tree = tree_from_directory(_SOURCE_ROOT)
    violations: list[Violation] = []
    for path in tree.paths():
        violations.extend(architecture_violations(tree.source(path), path=path, tree=tree))
    assert not violations, "\n".join(str(violation) for violation in violations)


def test_real_source_tree_is_not_empty() -> None:
    assert tree_from_directory(_SOURCE_ROOT).paths()
