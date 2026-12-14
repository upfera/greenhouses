"""The result artifact and the one function that parses it.

Version ``"1"`` is a JSON object with exactly ``version``, ``summary`` and
``content``: a string, a string, and an object mapping strings to strings. The text
is rejected above ``MAX_ARTIFACT_BYTES`` (the limit is named in the error), on a
duplicate key, on the constants ``NaN`` and ``Infinity``, on an unknown version or
key, on a missing key and on a wrong type. Text that cannot be encoded to UTF-8,
text nested deeply enough to exhaust the decoder's recursion, and an integer longer
than the interpreter's digit-conversion limit are rejected as well, so every
rejection is an ``ArtifactError``. Nothing is truncated.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final, NoReturn, cast

from .errors import ArtifactError

ARTIFACT_VERSION: Final = "1"
MAX_ARTIFACT_BYTES: Final = 1_048_576
_KEYS: Final = frozenset({"version", "summary", "content"})


@dataclass(frozen=True)
class ResultArtifact:
    """A structured result an execution produced and the role validated."""

    version: str
    summary: str
    content: Mapping[str, str]


def parse_artifact(text: str) -> ResultArtifact:
    """Parse ``text`` as a version ``"1"`` artifact, or raise ``ArtifactError``."""
    if len(text) > MAX_ARTIFACT_BYTES:
        # Each character is at least one UTF-8 byte, so this rejects an oversized
        # string before encoding can allocate a copy proportional to its full size.
        raise ArtifactError(f"artifact text is above the {MAX_ARTIFACT_BYTES}-byte limit")
    try:
        size = len(text.encode("utf-8"))
    except UnicodeEncodeError as error:
        raise ArtifactError("artifact text is not UTF-8 encodable") from error
    if size > MAX_ARTIFACT_BYTES:
        raise ArtifactError(f"artifact text is above the {MAX_ARTIFACT_BYTES}-byte limit")
    try:
        document = json.loads(text, object_pairs_hook=_object, parse_constant=_constant)
    except ArtifactError:
        # The hooks above raise this from inside the decoder; keep its message.
        raise
    except json.JSONDecodeError as error:
        raise ArtifactError(f"artifact text is not JSON: {error.msg}") from error
    except RecursionError as error:
        raise ArtifactError("artifact text is too deeply nested") from error
    except ValueError as error:
        # An integer with more digits than the interpreter's conversion limit makes
        # json.loads raise a bare ValueError rather than a JSONDecodeError, and a
        # digit limit well below the byte limit means the text can still fit. It is
        # invalid content, not a caller bug, so it becomes the parser's own error.
        raise ArtifactError(f"artifact text is not JSON: {error}") from error
    return _artifact(document)


def _object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Build an object, rejecting a duplicate key that would be silently dropped."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ArtifactError(f"artifact repeats the key {key!r}")
        result[key] = value
    return result


def _constant(name: str) -> NoReturn:
    """Reject the ``NaN`` and ``Infinity`` constants that plain JSON would accept."""
    raise ArtifactError(f"artifact contains the constant {name!r}")


def _artifact(document: Any) -> ResultArtifact:
    if not isinstance(document, dict):
        raise ArtifactError("artifact text is not a JSON object")
    unknown = set(document) - _KEYS
    if unknown:
        raise ArtifactError(f"artifact has an unknown key {min(unknown)!r}")
    missing = _KEYS - set(document)
    if missing:
        raise ArtifactError(f"artifact misses the key {min(missing)!r}")
    version = document["version"]
    if version != ARTIFACT_VERSION:
        raise ArtifactError(f"artifact version {version!r} is not {ARTIFACT_VERSION!r}")
    return ResultArtifact(
        version=ARTIFACT_VERSION,
        summary=_string(document, "summary"),
        content=_content(document["content"]),
    )


def _string(document: Mapping[str, Any], key: str) -> str:
    value = document[key]
    if not isinstance(value, str):
        raise ArtifactError(f"artifact {key!r} is not a string")
    return value


def _content(value: Any) -> Mapping[str, str]:
    if not isinstance(value, dict):
        raise ArtifactError("artifact 'content' is not an object")
    for item in value.values():
        if not isinstance(item, str):
            raise ArtifactError("artifact 'content' is not a mapping of strings")
    # JSON object keys are always strings, so the cast is safe.
    return cast("Mapping[str, str]", value)
