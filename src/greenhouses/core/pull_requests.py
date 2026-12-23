"""Pull-request title and patch checks the implementation role and publisher share.

A pull-request title follows the repository's Conventional Commits pattern, a
patch is in ``git format-patch`` form and the paths it names can be compared
against a protected prefix. Git C-quotes paths with unusual bytes and emits
unquoted paths with spaces, so the header parser decodes both forms and treats
an unparseable diff header as protected. The checks are pure string decisions,
so both the vendor-neutral role and a provider can apply the same rule.
"""

from __future__ import annotations

import re
from typing import Final

_TITLE: Final = re.compile(
    r"^(feat|fix|docs|refactor|perf|test|build|ci|chore|revert)"
    r"(\([^()\r\n]+\))?!?: [^\r\n]+$"
)
_ESCAPES: Final = {
    "a": "\a",
    "b": "\b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "v": "\v",
    "\\": "\\",
    '"': '"',
}
_OCTAL: Final = frozenset("01234567")
_FILE_HEADERS: Final = (("--- ", "a/"), ("+++ ", "b/"))
_NAME_HEADERS: Final = ("rename from ", "rename to ", "copy from ", "copy to ")
_HUNK: Final = re.compile(r"^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")


def valid_title(title: str) -> bool:
    """Return whether ``title`` matches the Conventional Commits pattern."""
    return _TITLE.fullmatch(title) is not None


def is_format_patch(patch: str) -> bool:
    """Return whether ``patch`` starts as a ``git format-patch`` mail and has a diff."""
    return patch.startswith("From ") and "\ndiff --git " in patch


def _decode_quoted(text: str, start: int) -> tuple[str, int] | None:
    """Decode a Git C-quoted string at ``start`` as UTF-8 and return it with its end."""
    out = bytearray()
    index = start + 1
    while index < len(text):
        char = text[index]
        if char == '"':
            return out.decode("utf-8", errors="surrogateescape"), index + 1
        if char != "\\":
            out.extend(char.encode("utf-8"))
            index += 1
            continue
        escape = text[index + 1 : index + 2]
        if escape in _ESCAPES:
            out.extend(_ESCAPES[escape].encode("ascii"))
            index += 2
            continue
        digits = text[index + 1 : index + 4]
        if len(digits) != 3 or any(digit not in _OCTAL for digit in digits):
            return None
        value = int(digits, 8)
        if value > 0o377:
            return None
        out.append(value)
        index += 4
    return None


def _line_path(text: str) -> str | None:
    """Return the path on one header line, quoted or not."""
    if not text.startswith('"'):
        return text or None
    decoded = _decode_quoted(text, 0)
    if decoded is None or decoded[1] != len(text):
        return None
    return decoded[0]


def _unquoted_pair(text: str) -> set[str] | None:
    """Return every plausible ``a/`` and ``b/`` pair on an unquoted diff line."""
    paths: set[str] = set()
    for separator in (" b/", ' "b/'):
        start = text.find(separator)
        while start != -1 and start > 2:
            old = text[2:start]
            new = _line_path(text[start + 1 :])
            if new is not None:
                paths.add(old)
                paths.add(new[2:])
            start = text.find(separator, start + 1)
    return paths or None


def _diff_paths(text: str) -> set[str] | None:
    """Return the pair of paths on a ``diff --git`` line, or ``None`` if unparseable."""
    if text.startswith('"'):
        first = _decode_quoted(text, 0)
        if first is None or text[first[1] : first[1] + 1] != " ":
            return None
        new = _line_path(text[first[1] + 1 :])
        if new is None or not first[0].startswith("a/") or not new.startswith("b/"):
            return None
        return {first[0][2:], new[2:]}
    if not text.startswith("a/"):
        return None
    return _unquoted_pair(text)


def _parse_header_line(line: str, paths: set[str]) -> bool:
    """Read one non-diff header line into ``paths`` and return if it was parseable."""
    for prefix, strip in _FILE_HEADERS:
        if line.startswith(prefix):
            path = _line_path(line[len(prefix) :])
            if path is None:
                return False
            if path.startswith(strip):
                paths.add(path[len(strip) :])
            return True
    for name in _NAME_HEADERS:
        if line.startswith(name):
            path = _line_path(line[len(name) :])
            if path is None:
                return False
            paths.add(path)
            return True
    return True


def _hunk_remaining(line: str) -> tuple[int, int] | None:
    """Return a hunk header's old and new line counts, or ``None`` if malformed."""
    match = _HUNK.match(line)
    if match is None:
        return None
    old = int(match.group(1) or "1")
    new = int(match.group(2) or "1")
    return old, new


def _hunk_counts(line: str, old_left: int, new_left: int) -> tuple[int, int] | None:
    """Apply one hunk body line to the remaining counts, or return ``None`` if invalid."""
    if line.startswith("\\"):
        return old_left, new_left
    if line.startswith("-"):
        return old_left - 1, new_left
    if line.startswith("+"):
        return old_left, new_left - 1
    if line.startswith(" ") or line == "":
        return old_left - 1, new_left - 1
    return None


def _parse_patch(patch: str) -> tuple[tuple[str, ...], bool]:
    """Return the headers' paths and whether every diff header was recognised."""
    paths: set[str] = set()
    complete = True
    in_hunk = False
    old_left = 0
    new_left = 0
    for line in patch.splitlines():
        if line.startswith("diff --git "):
            if in_hunk:
                complete = False
            in_hunk = False
            found = _diff_paths(line[len("diff --git ") :])
            if found is None:
                complete = False
            else:
                paths.update(found)
            continue
        if in_hunk:
            if line.startswith("@@"):
                complete = False
                in_hunk = False
                continue
            counts = _hunk_counts(line, old_left, new_left)
            if counts is None:
                complete = False
                continue
            old_left, new_left = counts
            in_hunk = old_left > 0 or new_left > 0
            continue
        if line.startswith("@@"):
            remaining = _hunk_remaining(line)
            if remaining is None:
                complete = False
                continue
            old_left, new_left = remaining
            in_hunk = old_left > 0 or new_left > 0
        elif not _parse_header_line(line, paths):
            complete = False
    if in_hunk:
        complete = False
    return tuple(sorted(paths)), complete


def patch_paths(patch: str) -> tuple[str, ...]:
    """Return every path named by the diff headers in ``patch``."""
    return _parse_patch(patch)[0]


def touches_prefix(patch: str, prefix: str) -> bool:
    """Return whether ``patch`` names ``prefix`` itself or a path under it.

    An unparseable diff header is treated as touching the prefix, so an unusual
    path form cannot slip a protected path past the check.
    """
    paths, complete = _parse_patch(patch)
    if not complete:
        return True
    return any(path == prefix or path.startswith(f"{prefix}/") for path in paths)
