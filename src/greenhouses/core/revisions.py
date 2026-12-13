"""The content revision: the SHA-256 of the canonical JSON of a content mapping.

This is the only module in ``src/greenhouses`` that imports ``hashlib``, and a test
proves it. Canonical JSON is UTF-8 with sorted keys and compact separators, so the
same content always yields the same revision.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping


def revision_of(content: Mapping[str, str]) -> str:
    """Return the SHA-256 of the canonical JSON of ``content``."""
    canonical = json.dumps(dict(content), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
