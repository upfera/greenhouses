"""The core carries no vendor vocabulary, and one module imports hashlib."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Final

from architecture import imports_of, package_name, tree_from_directory

_SOURCE_ROOT: Final = Path(__file__).resolve().parents[1] / "src" / "greenhouses"
_CORE_ROOT: Final = _SOURCE_ROOT / "core"
_VOCABULARY: Final = ("github", "gitlab", "azure", "openhands", "http://", "https://")


def test_core_source_has_no_vendor_vocabulary() -> None:
    for path in sorted(_CORE_ROOT.rglob("*.py")):
        text = path.read_text(encoding="utf-8").lower()
        offenders = [word for word in _VOCABULARY if word in text]
        assert offenders == [], f"{path.name}: {offenders}"


def test_revision_of_is_the_only_hashlib_importer() -> None:
    tree = tree_from_directory(_SOURCE_ROOT)
    importers: list[str] = []
    for path in tree.paths():
        parsed = ast.parse(tree.source(path), filename=path)
        importers.extend(
            path
            for record in imports_of(parsed, package_name(path))
            if record.module.split(".")[0] == "hashlib"
        )
    assert importers == ["greenhouses/core/revisions.py"]
