"""The credential types: secret values, execution grants and the redactor.

``SecretValue`` is the one type that holds a value resolved from a store. It
renders as ``***`` through ``str``, ``repr`` and formatting, refuses JSON
serialization, and exposes the value only through ``reveal``. A store refuses a
value shorter than ``MIN_SECRET_LENGTH`` characters, because a value that short
cannot be redacted safely, and a ``Redactor`` refuses one too, whichever kind of
secret it came from.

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
from typing import Final, NoReturn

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


def _redactable(value: SecretValue) -> str:
    """Return ``value``'s text, denying one too short to redact safely.

    Every value a ``Redactor`` is built or armed with passes through here, so the
    minimum length covers each kind of secret that arms the same redactor, not only
    execution grants. A value shorter than ``MIN_SECRET_LENGTH`` would match at a
    text boundary (the empty value matches every boundary) and corrupt the output,
    so it is refused rather than used.
    """
    text = value.reveal()
    if len(text) < MIN_SECRET_LENGTH:
        raise DeniedError(
            f"a secret value shorter than {MIN_SECRET_LENGTH} characters cannot be redacted"
        )
    return text


class SecretValue:
    """A value resolved from a store, rendered as ``***`` wherever it is shown.

    The value is reachable only through ``reveal``. ``str``, ``repr`` and every
    format call render ``***``, ``json.dumps`` refuses the type because it has no
    ``__dict__`` and no encoding hook, and ``pickle`` is refused outright: a default
    pickle would embed the raw value in its bytes.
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

    def __reduce__(self) -> NoReturn:
        raise TypeError("a SecretValue cannot be pickled")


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
    of a value are out of scope; only an exact occurrence is replaced. Matches are
    found against the original text and applied in one pass, so values that overlap
    are both redacted rather than one surviving as a fragment of the other. Values
    can be added later with ``arm``: the run arms the supervisor value it starts with
    and then each grant value it hands out, so the one redactor the composition root
    shares sees every value the run resolved. A value too short to redact safely is
    refused here, so every route into the redactor carries the same minimum length.
    """

    __slots__ = ("_values",)

    def __init__(self, values: Iterable[SecretValue] = ()) -> None:
        self._values: tuple[str, ...] = ()
        self.arm(values)

    def arm(self, values: Iterable[SecretValue]) -> None:
        """Add ``values`` to the ones this redactor replaces, in place.

        ``_redactable`` runs before the assignment, so a refused value arms nothing
        and leaves the values already registered in place.
        """
        self._values = tuple({*self._values, *(_redactable(value) for value in values)})

    def redact(self, text: str) -> str:
        """Return ``text`` with every exact occurrence of a value replaced."""
        spans = self._spans(text)
        if not spans:
            return text
        pieces: list[str] = []
        cursor = 0
        for start, end in spans:
            pieces.append(text[cursor:start])
            pieces.append(REDACTED)
            cursor = end
        pieces.append(text[cursor:])
        return "".join(pieces)

    def _spans(self, text: str) -> list[tuple[int, int]]:
        """Return the sorted, disjoint spans of ``text`` covered by any value."""
        found: list[tuple[int, int]] = []
        for value in self._values:
            start = text.find(value)
            while start != -1:
                found.append((start, start + len(value)))
                start = text.find(value, start + 1)
        found.sort()
        merged: list[list[int]] = []
        for start, end in found:
            if merged and start < merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], end)
            else:
                merged.append([start, end])
        return [(start, end) for start, end in merged]

    def __repr__(self) -> str:
        return "Redactor()"
