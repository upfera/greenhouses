"""Pull-request title and patch checks the implementation role and publisher share.

A pull-request title follows the repository's Conventional Commits pattern, a
patch is in ``git format-patch`` form and the paths it names can be compared
against a protected prefix. The checks are pure string decisions, so both the
vendor-neutral role and a provider can apply the same rule.
"""

from __future__ import annotations

import re
from typing import Final

_TITLE: Final = re.compile(
    r"^(feat|fix|docs|refactor|perf|test|build|ci|chore|revert)"
    r"(\([^()\r\n]+\))?!?: [^\r\n]+$"
)
_DIFF_GIT: Final = re.compile(r"^diff --git a/(\S+) b/(\S+)$", re.MULTILINE)
_FILE_HEADER: Final = re.compile(r"^(?:--- a/|\+\+\+ b/)(\S+)$", re.MULTILINE)
_RENAME: Final = re.compile(r"^(?:rename|copy) (?:from|to) (\S+)$", re.MULTILINE)


def valid_title(title: str) -> bool:
    """Return whether ``title`` matches the Conventional Commits pattern."""
    return _TITLE.fullmatch(title) is not None


def is_format_patch(patch: str) -> bool:
    """Return whether ``patch`` starts as a ``git format-patch`` mail and has a diff."""
    return patch.startswith("From ") and "\ndiff --git " in patch


def patch_paths(patch: str) -> tuple[str, ...]:
    """Return every path named by the diff headers in ``patch``."""
    paths: set[str] = set()
    for match in _DIFF_GIT.finditer(patch):
        paths.add(match.group(1))
        paths.add(match.group(2))
    for match in _FILE_HEADER.finditer(patch):
        paths.add(match.group(1))
    for match in _RENAME.finditer(patch):
        paths.add(match.group(1))
    return tuple(sorted(paths))


def touches_prefix(patch: str, prefix: str) -> bool:
    """Return whether ``patch`` names ``prefix`` itself or a path under it."""
    return any(path == prefix or path.startswith(f"{prefix}/") for path in patch_paths(patch))
