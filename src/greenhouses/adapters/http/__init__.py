"""The one HTTP owner: a small ``urllib.request`` wrapper with a mandatory timeout.

Every call takes an explicit ``timeout`` and makes exactly one request, with no
retries. An HTTP error status is returned as a ``Response`` rather than raised, so
the caller can inspect the status and body; transport errors propagate.
"""

from __future__ import annotations

import math
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

DEFAULT_TIMEOUT: Final = 30.0


@dataclass(frozen=True)
class Response:
    """One HTTP response: status, raw body bytes and lower-cased headers."""

    status: int
    body: bytes
    headers: Mapping[str, str]


def _checked_timeout(timeout: float) -> float:
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("an HTTP call needs a finite positive timeout")
    return timeout


def request(
    method: str,
    url: str,
    *,
    timeout: float,
    headers: Mapping[str, str] | None = None,
    body: bytes | None = None,
) -> Response:
    """Make one HTTP request and return its response, without retrying."""
    seconds = _checked_timeout(timeout)
    prepared = urllib.request.Request(  # noqa: S310 - the HTTP adapter is the one URL owner
        url, data=body, headers=dict(headers or {}), method=method
    )
    try:
        with urllib.request.urlopen(  # noqa: S310 - the HTTP adapter is the one URL owner
            prepared, timeout=seconds
        ) as response:
            return Response(
                status=int(response.status),
                body=response.read(),
                headers={key.lower(): value for key, value in response.headers.items()},
            )
    except urllib.error.HTTPError as error:
        return Response(
            status=int(error.code),
            body=error.read(),
            headers={key.lower(): value for key, value in error.headers.items()},
        )
