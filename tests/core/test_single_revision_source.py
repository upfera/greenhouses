"""Hashing must be imported by the revision module alone."""

import ast
from pathlib import Path

_REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
_REVISION_MODULE = _REPOSITORY_ROOT / "src" / "greenhouses" / "core" / "domain" / "revision.py"
_HASH_MODULES = frozenset({"hashlib", "_hashlib", "_sha2", "hmac"})


def _imported_roots(path: Path) -> set[str]:
    roots: set[str] = set()
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                roots.add(alias.name.split(".", 1)[0])
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            roots.add(node.module.split(".", 1)[0])
    return roots


def test_hashing_is_imported_only_by_the_revision_module() -> None:
    offenders: dict[str, list[str]] = {}
    for path in sorted((_REPOSITORY_ROOT / "src").rglob("*.py")):
        if path == _REVISION_MODULE:
            continue
        found = _imported_roots(path) & _HASH_MODULES
        if found:
            offenders[str(path)] = sorted(found)
    assert offenders == {}
