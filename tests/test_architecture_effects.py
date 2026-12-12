"""Enforce one owner per effect: HTTP, processes and the core's reach outside.

Each owner is a module path in a constant this module reports. Only
``greenhouses.adapters.http`` may import the HTTP modules, only
``greenhouses.adapters.process`` may import the process modules and reach for
``os`` process functions or the ``create_subprocess_exec`` /
``create_subprocess_shell`` helpers, and the core may not import the
process-adjacent standard library or use the bare name ``open``. A wildcard
``from os import *`` binds every process name at once, so it is rejected at the
import, outside its owner, like ``from os import <name>`` itself; so is a
``from ... import`` that binds a subprocess helper, a wildcard ``from asyncio
import *`` or ``from asyncio.subprocess import *`` that binds the helpers without
naming them, and an ``os`` module rebound to a local name still counts as ``os``.
The lists are closed.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

import pytest
from architecture import (
    CORE_FORBIDDEN_MODULES,
    HTTP_MODULES,
    HTTP_OWNER,
    PROCESS_MODULES,
    PROCESS_OWNER,
    SUBPROCESS_ATTRS,
    SUBPROCESS_HELPER_MODULES,
)
from architecture_fixtures import build_tree, tree_violations

_OS_USES: Final = {
    "os dot system": "import os\nos.system('x')\n",
    "os dot popen": "import os\nos.popen('x')\n",
    "os dot spawnv": "import os\nos.spawnv(0, 'x', [])\n",
    "os dot execv": "import os\nos.execv('x', [])\n",
    "aliased os": "import os as operating\noperating.system('x')\n",
    "from os import system": "from os import system\n",
    "from os import system as run": "from os import system as run\n",
    "from os import system and popen": "from os import system, popen\n",
    "wildcard from os": "from os import *\nsystem('x')\n",
    "wildcard from os in function": "def run():\n    from os import *\n",
    "wildcard from os in try": "try:\n    from os import *\nexcept ImportError:\n    pass\n",
}

# The core forbids these standard-library modules; no other area does.
_CORE_ONLY_MODULES: Final = tuple(
    module
    for module in CORE_FORBIDDEN_MODULES
    if module not in HTTP_MODULES and module not in PROCESS_MODULES
)

# Indirect routes to the process effect: a helper reached by ``from ... import``
# (so the call is a bare name, not an attribute) and an ``os`` module rebound to a
# local name (so the receiver is no longer the imported alias).
_BYPASS_USES: Final = {
    "imported helper name": (
        "from asyncio import create_subprocess_shell\ncreate_subprocess_shell('x')\n"
    ),
    "imported helper alias": ("from asyncio import create_subprocess_exec as spawn\nspawn('x')\n"),
    "imported helpers": (
        "from asyncio import create_subprocess_exec, create_subprocess_shell as shell\n"
        "create_subprocess_exec('x')\nshell('x')\n"
    ),
    "reassigned os": "import os\nother = os\nother.system('x')\n",
    "annotated os alias": "import os\nother: object = os\nother.popen('x')\n",
    "walrus os alias": "import os\n(other := os).system('x')\n",
    "chained os alias": "import os\nfirst = os\nsecond = first\nsecond.execv('x', [])\n",
    "wildcard helper import": "from asyncio.subprocess import *\n",
    "wildcard helper import and call": (
        "from asyncio.subprocess import *\ncreate_subprocess_exec('x')\n"
    ),
    "wildcard asyncio import and call": "from asyncio import *\ncreate_subprocess_shell('x')\n",
}


def _rendered(modules: Mapping[str, str]) -> str:
    return "\n".join(str(violation) for violation in tree_violations(build_tree(modules)))


def test_effect_owners_are_reported() -> None:
    assert HTTP_OWNER == "greenhouses.adapters.http"
    assert PROCESS_OWNER == "greenhouses.adapters.process"


@pytest.mark.parametrize("module", HTTP_MODULES)
def test_http_module_outside_the_owner_is_rejected(module: str) -> None:
    rendered = _rendered({"greenhouses/roles/triage/mod.py": f"import {module}\n"})
    assert rendered, "expected a violation"
    assert HTTP_OWNER in rendered


@pytest.mark.parametrize("module", HTTP_MODULES)
def test_http_module_inside_the_owner_is_accepted(module: str) -> None:
    tree = build_tree({f"{HTTP_OWNER}.py": f"import {module}\n"})
    assert tree_violations(tree) == []


@pytest.mark.parametrize("module", PROCESS_MODULES)
def test_process_module_outside_the_owner_is_rejected(module: str) -> None:
    rendered = _rendered({"greenhouses/adapters/other.py": f"import {module}\n"})
    assert rendered, "expected a violation"
    assert PROCESS_OWNER in rendered


@pytest.mark.parametrize("module", PROCESS_MODULES)
def test_process_module_inside_the_owner_is_accepted(module: str) -> None:
    tree = build_tree({f"{PROCESS_OWNER}.py": f"import {module}\n"})
    assert tree_violations(tree) == []


@pytest.mark.parametrize("source", list(_OS_USES.values()), ids=list(_OS_USES))
def test_os_process_use_outside_the_owner_is_rejected(source: str) -> None:
    rendered = _rendered({"greenhouses/roles/triage/mod.py": source})
    assert rendered, "expected a violation"
    assert PROCESS_OWNER in rendered


@pytest.mark.parametrize("source", list(_OS_USES.values()), ids=list(_OS_USES))
def test_os_process_use_inside_the_owner_is_accepted(source: str) -> None:
    tree = build_tree({f"{PROCESS_OWNER}.py": source})
    assert tree_violations(tree) == []


@pytest.mark.parametrize("source", list(_BYPASS_USES.values()), ids=list(_BYPASS_USES))
def test_process_bypass_outside_the_owner_is_rejected(source: str) -> None:
    rendered = _rendered({"greenhouses/roles/triage/mod.py": source})
    assert rendered, "expected a violation"
    assert PROCESS_OWNER in rendered


@pytest.mark.parametrize("source", list(_BYPASS_USES.values()), ids=list(_BYPASS_USES))
def test_process_bypass_inside_the_owner_is_accepted(source: str) -> None:
    tree = build_tree({f"{PROCESS_OWNER}.py": source})
    assert tree_violations(tree) == []


def test_imported_helper_alias_use_is_reported_at_the_use_line() -> None:
    modules = {
        "greenhouses/roles/triage/mod.py": (
            "from asyncio import create_subprocess_exec as spawn\nspawn('x')\n"
        )
    }
    lines = [violation.line for violation in tree_violations(build_tree(modules))]
    assert 2 in lines


def test_reassigned_os_use_is_reported_at_the_use_line() -> None:
    modules = {"greenhouses/roles/triage/mod.py": "import os\nother = os\nother.system('x')\n"}
    violations = tree_violations(build_tree(modules))
    assert [violation.line for violation in violations] == [3]


@pytest.mark.parametrize("module", SUBPROCESS_HELPER_MODULES)
def test_wildcard_helper_import_outside_the_owner_is_rejected(module: str) -> None:
    violations = tree_violations(
        build_tree({"greenhouses/roles/triage/mod.py": f"from {module} import *\n"})
    )
    assert [violation.line for violation in violations] == [1]
    rendered = "\n".join(str(violation) for violation in violations)
    assert module in rendered
    assert PROCESS_OWNER in rendered


@pytest.mark.parametrize("module", SUBPROCESS_HELPER_MODULES)
def test_wildcard_helper_import_inside_the_owner_is_accepted(module: str) -> None:
    tree = build_tree({f"{PROCESS_OWNER}.py": f"from {module} import *\n"})
    assert tree_violations(tree) == []


@pytest.mark.parametrize("attribute", SUBPROCESS_ATTRS)
def test_wildcard_helper_import_flags_the_subsequent_call(attribute: str) -> None:
    modules = {
        "greenhouses/roles/triage/mod.py": (f"from asyncio.subprocess import *\n{attribute}('x')\n")
    }
    violations = tree_violations(build_tree(modules))
    assert [violation.line for violation in violations] == [1, 2]
    rendered = "\n".join(str(violation) for violation in violations)
    assert attribute in rendered


def test_unrelated_wildcard_import_stays_legal() -> None:
    tree = build_tree({"greenhouses/roles/triage/mod.py": "from collections import *\n"})
    assert tree_violations(tree) == []


@pytest.mark.parametrize("attribute", SUBPROCESS_ATTRS)
def test_subprocess_attribute_outside_the_owner_is_rejected(attribute: str) -> None:
    rendered = _rendered({"greenhouses/roles/triage/mod.py": f"loop.{attribute}()\n"})
    assert rendered, "expected a violation"
    assert PROCESS_OWNER in rendered


@pytest.mark.parametrize("attribute", SUBPROCESS_ATTRS)
def test_subprocess_attribute_inside_the_owner_is_accepted(attribute: str) -> None:
    tree = build_tree({f"{PROCESS_OWNER}.py": f"loop.{attribute}()\n"})
    assert tree_violations(tree) == []


def test_non_os_receiver_stays_legal() -> None:
    tree = build_tree({"greenhouses/roles/triage/mod.py": "import platform\nplatform.system()\n"})
    assert tree_violations(tree) == []


@pytest.mark.parametrize("module", CORE_FORBIDDEN_MODULES)
def test_core_forbidden_module_is_rejected(module: str) -> None:
    rendered = _rendered({"greenhouses/core/mod.py": f"import {module}\n"})
    assert rendered, "expected a violation"
    assert "core import of forbidden module" in rendered


@pytest.mark.parametrize("module", _CORE_ONLY_MODULES)
def test_non_core_forbidden_module_is_not_checked(module: str) -> None:
    tree = build_tree({"greenhouses/roles/triage/mod.py": f"import {module}\n"})
    assert tree_violations(tree) == []


def test_core_bare_open_is_rejected() -> None:
    rendered = _rendered({"greenhouses/core/mod.py": "open('x')\n"})
    assert rendered, "expected a violation"
    assert "open" in rendered


def test_core_domain_attribute_open_is_accepted() -> None:
    tree = build_tree({"greenhouses/core/mod.py": "item.open()\n"})
    assert tree_violations(tree) == []


def test_non_core_bare_open_is_not_checked() -> None:
    tree = build_tree({"greenhouses/roles/triage/mod.py": "open('x')\n"})
    assert tree_violations(tree) == []
