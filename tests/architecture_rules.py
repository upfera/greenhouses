"""Architecture rules over the shared walk in ``tests/architecture.py``.

The area table, the public face of an area, the dynamic-import rules, one owner
per effect, the module line limit and the entry point that applies them all. The
core-boundary rules live here too, next to the dynamic-import rules they share.

Every rule is checked by reading the source, never by executing it. The rules are
a closed list; every route outside it is deliberately left unchecked.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable, Iterator
from typing import Final

from architecture import (
    CORE,
    CORE_FORBIDDEN_MODULES,
    CORE_FORBIDDEN_NAMES,
    FORBIDDEN_MODULES,
    FORBIDDEN_NAMES,
    HTTP_MODULES,
    HTTP_OWNER,
    MAX_MODULE_LINES,
    PROCESS_MODULES,
    PROCESS_OWNER,
    STDLIB,
    SUBPROCESS_ATTRS,
    SUBPROCESS_HELPER_MODULES,
    ImportRecord,
    SourceTree,
    Violation,
    attributes_of,
    bare_names_of,
    dotted_name,
    imports_of,
    names_of,
    package_name,
)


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
_ROLE_ALLOWED: Final = frozenset({"greenhouses.core", "greenhouses.runtime"})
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
    records = imports_of(parsed, package)
    violations: list[Violation] = []
    for record in records:
        violations.extend(_core_boundary_import(filename, record))
    violations.extend(forbidden_import_names(filename, records))
    violations.extend(
        Violation(filename, line, f"use of forbidden name {name!r}")
        for name, line in names_of(parsed)
        if name in FORBIDDEN_NAMES
    )
    return _tidy(violations)


def _introduced_names(record: ImportRecord) -> Iterator[str]:
    """Return every identifier an import introduces or names, aliases included."""
    if record.is_from:
        for name, asname in zip(record.names, record.asnames, strict=True):
            yield name
            if asname is not None:
                yield asname
    elif record.alias is not None:
        yield record.alias
    elif record.module:
        yield record.module.split(".")[0]


def forbidden_import_names(module: str, records: Iterable[ImportRecord]) -> list[Violation]:
    """Return a violation for every import name or alias in ``FORBIDDEN_NAMES``."""
    return [
        Violation(module, record.line, f"use of forbidden name {name!r}")
        for record in records
        for name in _introduced_names(record)
        if name in FORBIDDEN_NAMES
    ]


def _dynamic_violations(
    module: str, records: list[ImportRecord], names: Iterable[tuple[str, int]]
) -> list[Violation]:
    violations: list[Violation] = []
    for record in records:
        top = record.module.split(".")[0] if record.module else ""
        if top in FORBIDDEN_MODULES:
            violations.append(
                Violation(module, record.line, f"import of forbidden module {record.module!r}")
            )
    violations.extend(forbidden_import_names(module, records))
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


def _os_bound_names(records: Iterable[ImportRecord], parsed: ast.AST) -> frozenset[str]:
    """Return every local name that is bound to the ``os`` module.

    ``import os`` and ``import os as alias`` bind the module directly; a simple
    ``target = value`` assignment whose value is already such a name binds it too,
    so ``other = os`` makes ``other.system`` an ``os`` use. Aliases chain, so the
    closure is taken to a fixpoint.
    """
    names: set[str] = set()
    for record in records:
        if not record.is_from and record.module.split(".")[0] == "os":
            names.add(record.alias or "os")
    aliases = _assigned_aliases(parsed)
    growing = True
    while growing:
        growing = False
        for target, value in aliases:
            if value in names and target not in names:
                names.add(target)
                growing = True
    return frozenset(names)


def _name_pair(target: ast.expr | None, value: ast.expr | None) -> tuple[str, str] | None:
    """Return ``(target, value)`` when both are simple names."""
    if isinstance(target, ast.Name) and isinstance(value, ast.Name):
        return (target.id, value.id)
    return None


def _assigned_aliases(parsed: ast.AST) -> list[tuple[str, str]]:
    """Return ``(target, value)`` for every simple ``target = value`` name binding."""
    aliases: list[tuple[str, str]] = []
    for node in ast.walk(parsed):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Name):
            aliases.extend(
                (target.id, node.value.id)
                for target in node.targets
                if isinstance(target, ast.Name)
            )
        elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)):
            pair = _name_pair(node.target, node.value)
            if pair is not None:
                aliases.append(pair)
    return aliases


def _imported_helper_names(records: Iterable[ImportRecord]) -> frozenset[str]:
    """Return every local name a ``from ... import`` binds to a subprocess helper.

    A wildcard from a module that re-exports the helpers binds them all without
    naming any, so every ``SUBPROCESS_ATTRS`` name is introduced.
    """
    names: set[str] = set()
    for record in records:
        if not record.is_from:
            continue
        if record.module in SUBPROCESS_HELPER_MODULES and "*" in record.names:
            names.update(SUBPROCESS_ATTRS)
        for name, asname in zip(record.names, record.asnames, strict=True):
            if name in SUBPROCESS_ATTRS:
                names.add(asname or name)
    return frozenset(names)


def _is_process_function(name: str) -> bool:
    return name in {"system", "popen"} or name.startswith(("spawn", "exec"))


def _receiver_name(receiver: ast.AST) -> str | None:
    """Return the name an attribute receiver evaluates to, unwrapping a walrus."""
    if isinstance(receiver, ast.Name):
        return receiver.id
    if isinstance(receiver, ast.NamedExpr) and isinstance(receiver.value, ast.Name):
        return receiver.value.id
    return None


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


def _helper_import_violations(
    module: str, record: ImportRecord, source_area: str | None
) -> list[Violation]:
    """Reject importing a subprocess helper outside its owner, whatever it is bound to."""
    if source_area == PROCESS_OWNER or not record.is_from:
        return []
    if record.module in SUBPROCESS_HELPER_MODULES and "*" in record.names:
        return [
            Violation(
                module,
                record.line,
                f"wildcard import of {record.module!r} binds subprocess helpers "
                f"outside the process owner {PROCESS_OWNER!r}",
            )
        ]
    return [
        Violation(
            module,
            record.line,
            f"import of {name!r} outside the process owner {PROCESS_OWNER!r}",
        )
        for name in record.names
        if name in SUBPROCESS_ATTRS
    ]


def _process_use_violations(
    module: str, parsed: ast.AST, os_names: frozenset[str], helper_names: frozenset[str]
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
        elif _is_process_function(attribute) and _receiver_name(receiver) in os_names:
            violations.append(
                Violation(
                    module,
                    line,
                    f"use of os.{attribute!r} outside the process owner {PROCESS_OWNER!r}",
                )
            )
    violations.extend(
        Violation(module, line, f"use of {name!r} outside the process owner {PROCESS_OWNER!r}")
        for name, line in bare_names_of(parsed)
        if name in helper_names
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
    os_names = _os_bound_names(records, parsed)
    helper_names = _imported_helper_names(records)
    violations: list[Violation] = []
    for record in records:
        violations.extend(_effect_import_violations(module, record, source_area))
        violations.extend(_helper_import_violations(module, record, source_area))
    if source_area != PROCESS_OWNER:
        violations.extend(_process_use_violations(module, parsed, os_names, helper_names))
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
