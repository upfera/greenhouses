"""The credential types: secret values, execution grants and the redactor.

``SecretValue`` is the one type that holds a value resolved from a store. It
renders as ``***`` through ``str``, ``repr`` and formatting, refuses JSON
serialization, and exposes the value only through ``reveal``. A store refuses a
value shorter than ``MIN_SECRET_LENGTH`` characters, because a value that short
cannot be redacted safely.

An ``ExecutionGrant`` is a named ``SecretValue`` scoped to one run. A
``SupervisorCredential`` is the other kind of credential: it lets trusted code
read and write the outside world and never reaches an execution-facing type.

A ``Redactor`` is built from the values handed out in a run and replaces each
exact occurrence with ``***``. It sees only those values; encoded, split or
transformed forms are out of scope and the documentation says so.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Final

from .errors import DeniedError

# A value shorter than this cannot be redacted safely, so a store refuses it.
MIN_SECRET_LENGTH: Final = 8
REDACTED: Final = "***"


def checked_secret(value: str) -> SecretValue:
    """Return a ``SecretValue`` for ``value``, refusing one too short to redact."""
    if len(value) < MIN_SECRET_LENGTH:
        raise ValueError(
            f"a secret value shorter than {MIN_SECRET_LENGTH} characters cannot be redacted"
        )
    return SecretValue(value)


class SecretValue:
    """A value resolved from a store, rendered as ``***`` wherever it is shown.

    The value is reachable only through ``reveal``. ``str``, ``repr`` and every
    format call render ``***``, and ``json.dumps`` refuses the type because it
    has no ``__dict__`` and no encoding hook.
    """

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        """Return the underlying value; the one explicit way to read it."""
        return self._value

    def __str__(self) -> str:
        return REDACTED

    def __repr__(self) -> str:
        return REDACTED

    def __format__(self, _: str) -> str:
        return REDACTED


@dataclass(frozen=True)
class ExecutionGrant:
    """A named secret scoped to one run, handed to that run's execution."""

    name: str
    run_id: str
    value: SecretValue


@dataclass(frozen=True, repr=False)
class SupervisorCredential:
    """A trusted credential, never reachable from an execution-facing type.

    ``value`` is the secret and ``path`` the file it was read from. ``identities``
    maps a role to the publishing identity the supervisor uses for it. Both the
    value and the file path are hidden from ``repr``.
    """

    name: str
    value: SecretValue
    path: str
    identities: Mapping[str, str] = field(default_factory=dict)

    def identity_for(self, role: str) -> str:
        """Return the publishing identity for ``role``, or deny the run."""
        try:
            return self.identities[role]
        except KeyError as error:
            raise DeniedError(f"no publishing identity for the role {role!r}") from error

    def __repr__(self) -> str:
        return f"SupervisorCredential(name={self.name!r})"


class Redactor:
    """Replaces each exact value it was built with by ``***`` in the text given.

    It sees only the values it is built from. Encoded, split or transformed forms
    of a value are out of scope; only an exact occurrence is replaced.
    """

    __slots__ = ("_values",)

    def __init__(self, values: Iterable[SecretValue] = ()) -> None:
        # Longest first, so a value that contains another is replaced before it.
        self._values = tuple(sorted({value.reveal() for value in values}, key=len, reverse=True))

    def redact(self, text: str) -> str:
        """Return ``text`` with every exact occurrence of a value replaced."""
        for value in self._values:
            text = text.replace(value, REDACTED)
        return text

    def __repr__(self) -> str:
        return "Redactor()"
