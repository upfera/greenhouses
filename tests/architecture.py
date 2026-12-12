"""Shared AST walker and architecture rules.

This module holds what the core-boundary test and the architecture tests share:
the ``ast`` walk over every static import (including imports nested in functions,
conditional blocks and ``try`` blocks, and wildcard imports), the resolution of a
relative import to an absolute name, the ``Violation`` message, a virtual
``SourceTree`` that tells a package from a module file, and the rule functions.

Every rule is checked by reading the source, never by executing it. The rules are
a closed list; every route outside it is deliberately left unchecked.
"""

from __future__ import annotations

import ast
import sys
from collections.abc import Iterable, Iterator, Mapping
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
    if isinstance(node, ast.alias):
        return _present_names(node.name, node.asname)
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
    ``"*"`` for a wildcard) and is empty for a plain import. A relative import is
    resolved against ``package``; ``escaped`` marks one that leaves the tree.
    """

    module: str
    line: int
    names: tuple[str, ...]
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
                    alias=None,
                    level=node.level,
                    escaped=resolved == "",
                    is_from=True,
                )
            )
    return records


def names_of(tree: ast.AST) -> list[tuple[str, int]]:
    """Return every identifier and attribute name, as ``(name, line)``."""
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


def area_of(module: str) -> str | None:
    """Return the deepest architecture area that contains ``module``."""
    parts = module.split(".")
    if parts[0] != "greenhouses":
        return None
    if len(parts) == 1:
        return "greenhouses"
    if len(parts) >= 3 and parts[1] in {"roles", "adapters"}:
        return ".".join(parts[:3])
    return ".".join(parts[:2])


COMPOSITION_ROOT: Final = frozenset(
    {"greenhouses.cli", "greenhouses.catalogue", "greenhouses.__main__"}
)
_ALLOWED: Final[dict[str, frozenset[str]]] = {
    "greenhouses": frozenset(),
    "greenhouses.core": frozenset(),
    "greenhouses.build": frozenset({"greenhouses.core"}),
    "greenhouses.runtime": frozenset({"greenhouses.core"}),
    "greenhouses.targets": frozenset({"greenhouses.core"}),
    "greenhouses.fakes": frozenset({"greenhouses.core"}),
}
_ROLE_ALLOWED: Final = frozenset({"greenhouses.core"})
_OWNER_ALLOWED: Final = frozenset({"greenhouses.core"})
_ADAPTER_ALLOWED: Final = frozenset(
    {"greenhouses.core", "greenhouses.adapters.http", "greenhouses.adapters.process"}
)


def _is_named(area: str) -> bool:
    return (
        area in _ALLOWED
        or area in COMPOSITION_ROOT
        or area.startswith("greenhouses.roles.")
        or area.startswith("greenhouses.adapters.")
    )


def _may_import(source_area: str, target_area: str) -> bool:
    if source_area in COMPOSITION_ROOT:
        return True
    if source_area in _ALLOWED:
        return target_area in _ALLOWED[source_area]
    if source_area.startswith("greenhouses.roles."):
        return target_area in _ROLE_ALLOWED
    if source_area.startswith("greenhouses.adapters."):
        allowed = _OWNER_ALLOWED if source_area in (HTTP_OWNER, PROCESS_OWNER) else _ADAPTER_ALLOWED
        return target_area in allowed
    return False


def _within_core(module: str) -> bool:
    return module == CORE or module.startswith(f"{CORE}.")


def _tidy(violations: list[Violation]) -> list[Violation]:
    unique: list[Violation] = []
    seen: set[tuple[str, int, str]] = set()
    for violation in violations:
        key = (violation.module, violation.line, violation.construct)
        if key not in seen:
            seen.add(key)
            unique.append(violation)
    unique.sort(key=lambda violation: (violation.line, violation.construct))
    return unique


def _core_boundary_import(filename: str, record: ImportRecord) -> list[Violation]:
    module = record.module
    if record.is_from and record.level:
        if record.escaped or not _within_core(module):
            shown = module or "..."
            return [Violation(filename, record.line, f"relative import leaves {CORE} ({shown})")]
        return []
    top = module.split(".")[0] if module else ""
    if top in FORBIDDEN_MODULES:
        return [Violation(filename, record.line, f"import of forbidden module {module!r}")]
    if top in STDLIB or _within_core(module):
        return []
    return [Violation(filename, record.line, f"import of module outside the boundary {module!r}")]


def core_boundary_violations(source: str, *, filename: str, package: str) -> list[Violation]:
    """Return every core-boundary violation in ``source``.

    ``package`` is the dotted name of the package that contains the source, used
    to resolve relative imports.
    """
    parsed = ast.parse(source, filename=filename)
    violations: list[Violation] = []
    for record in imports_of(parsed, package):
        violations.extend(_core_boundary_import(filename, record))
    violations.extend(
        Violation(filename, line, f"use of forbidden name {name!r}")
        for name, line in names_of(parsed)
        if name in FORBIDDEN_NAMES
    )
    return _tidy(violations)


def _dynamic_violations(
    module: str, records: Iterable[ImportRecord], names: Iterable[tuple[str, int]]
) -> list[Violation]:
    violations: list[Violation] = []
    for record in records:
        top = record.module.split(".")[0] if record.module else ""
        if top in FORBIDDEN_MODULES:
            violations.append(
                Violation(module, record.line, f"import of forbidden module {record.module!r}")
            )
    violations.extend(
        Violation(module, line, f"use of forbidden name {name!r}")
        for name, line in names
        if name in FORBIDDEN_NAMES
    )
    return violations


def _area_violations(
    module: str, records: Iterable[ImportRecord], tree: SourceTree
) -> list[Violation]:
    source_area = area_of(module)
    if source_area is None or not _is_named(source_area):
        return [
            Violation(
                module,
                1,
                f"module belongs to area {source_area!r}, which the table does not name",
            )
        ]
    violations: list[Violation] = []
    for record in records:
        violations.extend(_area_import_violations(module, record, source_area, tree))
    return violations


def _area_import_violations(
    module: str, record: ImportRecord, source_area: str, tree: SourceTree
) -> list[Violation]:
    if record.is_from and record.level and record.escaped:
        shown = record.module or "..."
        return [Violation(module, record.line, f"relative import escapes greenhouses ({shown})")]
    base = record.module
    if not base.startswith("greenhouses"):
        return []
    if not tree.resolves(base):
        return [
            Violation(module, record.line, f"import of unresolvable greenhouses module {base!r}")
        ]
    violations: list[Violation] = []
    for target in _targets(record, base, tree):
        violations.extend(_target_violations(module, record.line, target, source_area, tree))
    return violations


def _targets(record: ImportRecord, base: str, tree: SourceTree) -> list[str]:
    if not record.is_from:
        return [base]
    targets: list[str] = []
    for name in record.names:
        candidate = f"{base}.{name}" if base else name
        targets.append(base if name == "*" or not tree.resolves(candidate) else candidate)
    return targets


def _target_violations(
    module: str, line: int, target: str, source_area: str, tree: SourceTree
) -> list[Violation]:
    if not target.startswith("greenhouses"):
        return []
    target_area = area_of(target)
    if target_area == source_area:
        return []
    if target_area is None or not _may_import(source_area, target_area):
        return [
            Violation(
                module,
                line,
                f"area {source_area!r} may not import {target_area!r} ({target})",
            )
        ]
    if target != target_area and not tree.is_package(target):
        return [Violation(module, line, f"cross-area import of module file {target!r}")]
    return []


def _matches(name: str, modules: Iterable[str]) -> bool:
    return any(name == module or name.startswith(f"{module}.") for module in modules)


def _imported_modules(record: ImportRecord) -> Iterator[str]:
    yield record.module
    if record.is_from:
        for name in record.names:
            if name != "*":
                yield f"{record.module}.{name}" if record.module else name


def _os_bound_names(records: Iterable[ImportRecord]) -> frozenset[str]:
    names: set[str] = set()
    for record in records:
        if not record.is_from and record.module.split(".")[0] == "os":
            names.add(record.alias or "os")
    return frozenset(names)


def _is_process_function(name: str) -> bool:
    return name in {"system", "popen"} or name.startswith(("spawn", "exec"))


def _effect_import_violations(
    module: str, record: ImportRecord, source_area: str | None
) -> list[Violation]:
    violations: list[Violation] = []
    for imported in _imported_modules(record):
        if source_area != HTTP_OWNER and _matches(imported, HTTP_MODULES):
            violations.append(
                Violation(
                    module,
                    record.line,
                    f"import of {imported!r} outside the http owner {HTTP_OWNER!r}",
                )
            )
        if source_area != PROCESS_OWNER and _matches(imported, PROCESS_MODULES):
            violations.append(
                Violation(
                    module,
                    record.line,
                    f"import of {imported!r} outside the process owner {PROCESS_OWNER!r}",
                )
            )
    if source_area != PROCESS_OWNER and record.is_from and record.module == "os":
        for name in record.names:
            if name == "*" or _is_process_function(name):
                violations.append(
                    Violation(
                        module,
                        record.line,
                        f"import of os.{name!r} outside the process owner {PROCESS_OWNER!r}",
                    )
                )
    return violations


def _process_use_violations(
    module: str, parsed: ast.AST, os_names: frozenset[str]
) -> list[Violation]:
    violations: list[Violation] = []
    for attribute, receiver, line in attributes_of(parsed):
        if attribute in SUBPROCESS_ATTRS:
            violations.append(
                Violation(
                    module,
                    line,
                    f"use of {attribute!r} outside the process owner {PROCESS_OWNER!r}",
                )
            )
        elif (
            _is_process_function(attribute)
            and isinstance(receiver, ast.Name)
            and receiver.id in os_names
        ):
            violations.append(
                Violation(
                    module,
                    line,
                    f"use of os.{attribute!r} outside the process owner {PROCESS_OWNER!r}",
                )
            )
    return violations


def _core_effect_violations(
    module: str, records: Iterable[ImportRecord], parsed: ast.AST
) -> list[Violation]:
    violations: list[Violation] = []
    for record in records:
        top = record.module.split(".")[0] if record.module else ""
        if top in CORE_FORBIDDEN_MODULES:
            violations.append(
                Violation(module, record.line, f"core import of forbidden module {record.module!r}")
            )
    violations.extend(
        Violation(module, line, f"core use of forbidden name {name!r}")
        for name, line in bare_names_of(parsed)
        if name in CORE_FORBIDDEN_NAMES
    )
    return violations


def _effect_violations(
    module: str, records: list[ImportRecord], parsed: ast.AST
) -> list[Violation]:
    source_area = area_of(module)
    os_names = _os_bound_names(records)
    violations: list[Violation] = []
    for record in records:
        violations.extend(_effect_import_violations(module, record, source_area))
    if source_area != PROCESS_OWNER:
        violations.extend(_process_use_violations(module, parsed, os_names))
    if source_area == CORE:
        violations.extend(_core_effect_violations(module, records, parsed))
    return violations


def size_violation(path: str, source: str) -> Violation | None:
    """Return a violation when ``source`` is longer than the line limit."""
    lines = len(source.splitlines())
    if lines > MAX_MODULE_LINES:
        return Violation(
            path,
            MAX_MODULE_LINES + 1,
            f"module has {lines} lines, over the {MAX_MODULE_LINES}-line limit",
        )
    return None


def architecture_violations(source: str, *, path: str, tree: SourceTree) -> list[Violation]:
    """Return every architecture violation in one module of ``tree``."""
    module = dotted_name(path)
    parsed = ast.parse(source, filename=module)
    records = imports_of(parsed, package_name(path))
    violations: list[Violation] = []
    violations.extend(_area_violations(module, records, tree))
    violations.extend(_dynamic_violations(module, records, names_of(parsed)))
    violations.extend(_effect_violations(module, records, parsed))
    return _tidy(violations)
