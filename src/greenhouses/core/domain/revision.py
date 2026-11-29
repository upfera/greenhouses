"""Compute the content revision of a work item.

The revision identifies an item's content so that a later finalization can detect
whether the item changed after a result was produced. This is the only place a
revision is computed.
"""

import hashlib
import json
from collections.abc import Iterable


def compute_revision(
    title: str,
    state: str,
    labels: Iterable[str],
    body: str,
) -> str:
    """Return the lowercase SHA-256 digest of the item's canonical content."""
    canonical = json.dumps(
        [title, state, sorted(labels), body],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
