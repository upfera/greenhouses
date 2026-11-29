"""Static import boundaries for the core package."""

import ast
import sys
from pathlib import Path

_REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
_CORE_PREFIX = "greenhouses.core"


def _is_violation(name: str) -> bool:
    if not name:
        return False
    root = name.split(".", 1)[0]
    if root in sys.stdlib_module_names:
        return False
    return name != _CORE_PREFIX and not name.startswith(_CORE_PREFIX + ".")


def _module_label(path: Path, root: Path) -> str:
    parts = list(path.relative_to(root).with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _resolve(package: list[str], level: int, module: str | None) -> str:
    if level == 0:
        return module or ""
    base = package[: len(package) - (level - 1)]
    if module:
        base = base + module.split(".")
    return ".".join(base)


def find_core_import_violations(root: Path) -> list[tuple[str, str]]:
    """Return (module, imported module) pairs that leave ``greenhouses.core``."""
    core_root = root / "greenhouses" / "core"
    violations: list[tuple[str, str]] = []
    for path in sorted(core_root.rglob("*.py")):
        module_parts = list(path.relative_to(root).with_suffix("").parts)
        package = module_parts[:-1]
        label = _module_label(path, root)
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if _is_violation(alias.name):
                        violations.append((label, alias.name))
            elif isinstance(node, ast.ImportFrom):
                resolved = _resolve(package, node.level, node.module)
                if _is_violation(resolved):
                    violations.append((label, resolved))
    return violations


def test_real_core_has_no_violations() -> None:
    assert find_core_import_violations(_REPOSITORY_ROOT / "src") == []


def test_forbidden_core_fixture_reports_cli_import() -> None:
    root = _REPOSITORY_ROOT / "tests" / "fixtures" / "forbidden_core"
    assert find_core_import_violations(root) == [("greenhouses.core.violation", "greenhouses.cli")]


def test_forbidden_core_initialiser_fixture_reports_cli_import() -> None:
    root = _REPOSITORY_ROOT / "tests" / "fixtures" / "forbidden_core_init"
    assert find_core_import_violations(root) == [("greenhouses.core", "greenhouses.cli")]
