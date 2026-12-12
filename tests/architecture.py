"""Shared AST walker, import records and virtual source trees.

This module holds what the core-boundary test and the architecture tests share:
the ``ast`` walk over every static import (including imports nested in functions,
conditional blocks and ``try`` blocks, and wildcard imports), the resolution of a
relative import to an absolute name, the ``Violation`` message, and a virtual
``SourceTree`` that tells a package from a module file.

The rule functions that read this walk live in ``tests/architecture_rules.py``.
Every rule is checked by reading the source, never by executing it.
"""

from __future__ import annotations

import ast
import sys
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final

CORE: Final = "greenhouses.core"
STDLIB: Final = sys.stdlib_module_names
FORBIDDEN_MODULES: Final = frozenset({"importlib", "builtins"})
FORBIDDEN_NAMES: Final = frozenset(
    {"__import__", "__builtins__", "import_module", "modules", "eval", "exec"}
)

# The two effect owners, reported by ``test_architecture_effects``.
HTTP_OWNER: Final = "greenhouses.adapters.http"
PROCESS_OWNER: Final = "greenhouses.adapters.process"

HTTP_MODULES: Final = (
    "urllib.request",
    "urllib.error",
    "http.client",
    "socket",
    "ssl",
    "requests",
    "httpx",
    "aiohttp",
    "urllib3",
)
PROCESS_MODULES: Final = ("subprocess", "multiprocessing", "pty")
SUBPROCESS_ATTRS: Final = ("create_subprocess_exec", "create_subprocess_shell")
# Modules whose ``from X import *`` binds ``SUBPROCESS_ATTRS``: ``asyncio``
# re-exports the helpers defined in ``asyncio.subprocess``, so both expose them.
SUBPROCESS_HELPER_MODULES: Final = ("asyncio", "asyncio.subprocess")
CORE_FORBIDDEN_MODULES: Final = (
    "io",
    "os",
    "shutil",
    "tempfile",
    "pathlib",
    "subprocess",
    "multiprocessing",
    "pty",
    "socket",
    "ssl",
    "http",
    "urllib",
    "ctypes",
)
CORE_FORBIDDEN_NAMES: Final = ("open",)

MAX_MODULE_LINES: Final = 600


@dataclass(frozen=True)
class Violation:
    """A single violation, naming the module, the line and the construct."""

    module: str
    line: int
    construct: str

    def __str__(self) -> str:
        return f"{self.module}:{self.line}: {self.construct}"


def _walk(node: ast.AST, line: int) -> Iterator[tuple[ast.AST, int]]:
    current: int = getattr(node, "lineno", line)
    yield node, current
    for child in ast.iter_child_nodes(node):
        yield from _walk(child, current)


def _present_names(*names: str | None) -> tuple[str, ...]:
    return tuple(name for name in names if name is not None)


def _identifiers(node: ast.AST) -> tuple[str, ...]:
    if isinstance(node, ast.Name):
        return (node.id,)
    if isinstance(node, ast.Attribute):
        return (node.attr,)
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return (node.name,)
    if isinstance(node, (ast.Global, ast.Nonlocal)):
        return tuple(node.names)
    if isinstance(node, ast.arg):
        return (node.arg,)
    if isinstance(node, ast.keyword):
        return _present_names(node.arg)
    if isinstance(node, ast.ExceptHandler):
        return _present_names(node.name)
    return _pattern_identifiers(node)


def _pattern_identifiers(node: ast.AST) -> tuple[str, ...]:
    """Identifiers carried by pattern-matching and type-parameter nodes."""
    if isinstance(node, ast.MatchClass):
        return tuple(node.kwd_attrs)
    if isinstance(node, (ast.MatchAs, ast.MatchStar)):
        return _present_names(node.name)
    if isinstance(node, ast.MatchMapping):
        return _present_names(node.rest)
    if isinstance(node, (ast.TypeVar, ast.ParamSpec, ast.TypeVarTuple)):
        return (node.name,)
    return ()


@dataclass(frozen=True)
class ImportRecord:
    """One static import, with its module resolved to an absolute name.

    ``module`` is the imported module for ``import a.b`` and the imported-from
    module for ``from X import ...``. ``names`` holds the ``from`` names (with
    ``"*"`` for a wildcard) and ``asnames`` their per-name aliases, both empty for
    a plain import; ``alias`` holds the plain import's ``as`` alias. A relative
    import is resolved against ``package``; ``escaped`` marks one that leaves the
    tree.
    """

    module: str
    line: int
    names: tuple[str, ...]
    asnames: tuple[str | None, ...]
    alias: str | None
    level: int
    escaped: bool
    is_from: bool


def _resolve_relative(package: str, level: int, module: str | None) -> str:
    parts = package.split(".")
    if level > len(parts):
        return ""
    base = ".".join(parts[: len(parts) - (level - 1)])
    if module is None:
        return base
    return f"{base}.{module}" if base else module


def imports_of(tree: ast.AST, package: str) -> list[ImportRecord]:
    """Return every static import in ``tree``, resolving relative imports."""
    records: list[ImportRecord] = []
    for node, line in _walk(tree, 1):
        if isinstance(node, ast.Import):
            records.extend(
                ImportRecord(
                    module=alias.name,
                    line=line,
                    names=(),
                    asnames=(),
                    alias=alias.asname,
                    level=0,
                    escaped=False,
                    is_from=False,
                )
                for alias in node.names
            )
        elif isinstance(node, ast.ImportFrom):
            resolved = (
                _resolve_relative(package, node.level, node.module)
                if node.level
                else (node.module or "")
            )
            records.append(
                ImportRecord(
                    module=resolved,
                    line=line,
                    names=tuple(alias.name for alias in node.names),
                    asnames=tuple(alias.asname for alias in node.names),
                    alias=None,
                    level=node.level,
                    escaped=resolved == "",
                    is_from=True,
                )
            )
    return records


def names_of(tree: ast.AST) -> list[tuple[str, int]]:
    """Return every identifier and attribute name, as ``(name, line)``.

    Import statements are excluded: the names they introduce are checked by
    ``forbidden_import_names``, which reads the ``ImportRecord``s directly.
    """
    result: list[tuple[str, int]] = []
    for node, line in _walk(tree, 1):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        result.extend((name, line) for name in _identifiers(node))
    return result


def bare_names_of(tree: ast.AST) -> list[tuple[str, int]]:
    """Return every bare ``Name``, as ``(name, line)``; attributes are excluded."""
    return [(node.id, line) for node, line in _walk(tree, 1) if isinstance(node, ast.Name)]


def attributes_of(tree: ast.AST) -> list[tuple[str, ast.AST, int]]:
    """Return ``(attribute, receiver, line)`` for every attribute access."""
    return [
        (node.attr, node.value, line)
        for node, line in _walk(tree, 1)
        if isinstance(node, ast.Attribute)
    ]


def dotted_name(path: str) -> str:
    """Return the dotted module name of a source ``path`` such as ``a/b/c.py``."""
    parts = path[:-3].split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def package_name(path: str) -> str:
    """Return the package that contains a source ``path``, for relative imports."""
    return ".".join(path[:-3].split("/")[:-1])


class SourceTree:
    """A virtual (or real) source tree: a mapping of paths to their source."""

    def __init__(self, files: Mapping[str, str]) -> None:
        self._files = dict(files)
        self._packages: set[str] = set()
        self._modules: set[str] = set()
        self._directories: set[str] = set()
        for path in self._files:
            parts = path.split("/")
            self._directories.update(".".join(parts[:index]) for index in range(1, len(parts)))
            if parts[-1] == "__init__.py":
                self._packages.add(".".join(parts[:-1]))
            else:
                self._modules.add(".".join([*parts[:-1], parts[-1][:-3]]))

    def paths(self) -> tuple[str, ...]:
        return tuple(sorted(self._files))

    def source(self, path: str) -> str:
        return self._files[path]

    def is_package(self, dotted: str) -> bool:
        """Return whether ``dotted`` is a directory that holds ``__init__.py``."""
        return dotted in self._packages

    def is_module(self, dotted: str) -> bool:
        """Return whether ``dotted`` is a module file."""
        return dotted in self._modules

    def resolves(self, dotted: str) -> bool:
        """Return whether ``dotted`` names a package, a module file or a directory."""
        return dotted in self._packages or dotted in self._modules or dotted in self._directories


def tree_from_directory(package_root: Path) -> SourceTree:
    """Build a ``SourceTree`` from a real package directory."""
    prefix = package_root.name
    files: dict[str, str] = {}
    for path in sorted(package_root.rglob("*.py")):
        relative = path.relative_to(package_root).as_posix()
        files[f"{prefix}/{relative}"] = path.read_text(encoding="utf-8")
    return SourceTree(files)
