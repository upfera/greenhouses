"""Virtual source trees for the architecture fixtures.

A fixture is a mapping of module paths to source strings. ``build_tree`` turns
one into a ``SourceTree``, filling in an ``__init__.py`` for every package that
is not a ``roles``/``adapters`` container, so a rule can tell a package from a
module file and knows each module's area. ``tree_violations`` analyses every
module of a tree.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from architecture import SourceTree, Violation
from architecture_rules import architecture_violations

_CONTAINERS: Final = frozenset({"greenhouses/roles", "greenhouses/adapters"})
_PACKAGE_INIT: Final = '"""Support package."""\n'


def build_tree(modules: Mapping[str, str]) -> SourceTree:
    """Build a virtual tree, adding ``__init__.py`` for every non-container package."""
    files: dict[str, str] = {}
    for path, source in modules.items():
        files[path] = source
        parts = path.split("/")[:-1]
        for index in range(1, len(parts) + 1):
            directory = "/".join(parts[:index])
            if directory not in _CONTAINERS:
                files.setdefault(f"{directory}/__init__.py", _PACKAGE_INIT)
    return SourceTree(files)


def tree_violations(tree: SourceTree) -> list[Violation]:
    """Return every architecture violation across all modules of ``tree``."""
    violations: list[Violation] = []
    for path in tree.paths():
        violations.extend(architecture_violations(tree.source(path), path=path, tree=tree))
    return violations
