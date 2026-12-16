"""The credential types: ``SecretValue`` rendering, the store check and the redactor."""

from __future__ import annotations

import json
import pickle
from typing import Final

import pytest

from greenhouses.core import (
    MIN_SECRET_LENGTH,
    DeniedError,
    ExecutionGrant,
    NullSecretStore,
    Redactor,
    SecretValue,
    SupervisorCredential,
    checked_secret,
)

_VALUE: Final = "a-long-enough-value"
_SHORT: Final = "x" * (MIN_SECRET_LENGTH - 1)


def test_secret_value_renders_as_stars_through_every_route() -> None:
    value = SecretValue(_VALUE)
    assert str(value) == "***"
    assert repr(value) == "***"
    assert f"{value}" == "***"
    assert f"{value!r}" == "***"
    assert format(value, ">10") == "***"


def test_secret_value_reveals_only_through_reveal() -> None:
    assert SecretValue(_VALUE).reveal() == _VALUE


def test_secret_value_refuses_json_serialization() -> None:
    value = SecretValue(_VALUE)
    with pytest.raises(TypeError):
        json.dumps(value)
    with pytest.raises(TypeError):
        json.dumps({"value": value})


def test_secret_value_refuses_pickle() -> None:
    # A default pickle of a slotted class embeds the raw value in its bytes, so the
    # next serializer a cache, a queue or a logger reaches for is refused too.
    with pytest.raises(TypeError, match="cannot be pickled"):
        pickle.dumps(SecretValue(_VALUE))


def test_checked_secret_accepts_a_long_enough_value() -> None:
    assert checked_secret(_VALUE).reveal() == _VALUE


def test_checked_secret_refuses_a_value_too_short_to_redact() -> None:
    with pytest.raises(ValueError, match=str(MIN_SECRET_LENGTH)):
        checked_secret(_SHORT)


def test_null_secret_store_denies_every_resolution() -> None:
    with pytest.raises(DeniedError):
        NullSecretStore().resolve("token", "run")


def test_execution_grant_repr_names_the_grant_but_not_its_value() -> None:
    grant = ExecutionGrant(name="token", run_id="run", value=SecretValue(_VALUE))
    rendered = repr(grant)
    assert "token" in rendered
    assert _VALUE not in rendered


def test_supervisor_credential_repr_hides_value_and_path() -> None:
    credential = SupervisorCredential(
        name="supervisor",
        value=SecretValue(_VALUE),
        path="/run/secrets/supervisor",
    )
    rendered = repr(credential)
    assert "supervisor" in rendered
    assert _VALUE not in rendered
    assert "/run/secrets/supervisor" not in rendered


def test_supervisor_credential_resolves_an_identity_for_a_role() -> None:
    credential = SupervisorCredential(
        name="supervisor",
        value=SecretValue(_VALUE),
        path="/run/secrets/supervisor",
        identities={"triage": "triage-bot"},
    )
    assert credential.identity_for("triage") == "triage-bot"


def test_supervisor_credential_denies_a_role_without_an_identity() -> None:
    credential = SupervisorCredential(
        name="supervisor",
        value=SecretValue(_VALUE),
        path="/run/secrets/supervisor",
    )
    with pytest.raises(DeniedError):
        credential.identity_for("triage")


def test_redactor_replaces_each_exact_value() -> None:
    redactor = Redactor([SecretValue(_VALUE)])
    assert redactor.redact(f"the value is {_VALUE}!") == "the value is ***!"


def test_redactor_with_no_values_leaves_text_unchanged() -> None:
    assert Redactor().redact("nothing to hide") == "nothing to hide"


def test_redactor_replaces_a_longer_value_before_a_contained_shorter_one() -> None:
    # Replacing the shorter value first would leave the tail of the longer one.
    redactor = Redactor([SecretValue("abcdefgh"), SecretValue("abcdefghij")])
    assert redactor.redact("abcdefghij") == "***"


def test_redactor_redacts_two_overlapping_values_completely() -> None:
    # The two values share the character at index 8, so each one overlaps the other.
    # Replacing either first would leave the other as an eight-character fragment;
    # the values are collected from a set, so the survivor would even vary per run.
    redactor = Redactor([SecretValue("abcdefgh1"), SecretValue("1ABCDEFGH")])
    assert redactor.redact("abcdefgh1ABCDEFGH") == "***"


def test_redactor_merges_overlapping_spans_into_one_marker() -> None:
    # The second value starts inside the first and ends after it, so the merge must
    # extend the first span rather than keep the first value's shorter end.
    redactor = Redactor([SecretValue("abcdefgh"), SecretValue("cdefghij")])
    assert redactor.redact("abcdefghij") == "***"


def test_redactor_replaces_a_value_repeated_in_the_text() -> None:
    redactor = Redactor([SecretValue("abcdefgh")])
    assert redactor.redact("abcdefgh and abcdefgh") == "*** and ***"


def test_redactor_sees_only_the_values_it_was_built_from() -> None:
    redactor = Redactor([SecretValue(_VALUE)])
    assert _VALUE not in repr(redactor)
    assert redactor.redact("something else") == "something else"


def test_redactor_arm_adds_values_in_place() -> None:
    redactor = Redactor([SecretValue("first-value")])
    redactor.arm([SecretValue("second-value")])
    assert redactor.redact("first-value and second-value") == "*** and ***"


@pytest.mark.parametrize("value", ["", _SHORT])
def test_redactor_refuses_a_value_too_short_to_redact(value: str) -> None:
    # An empty value matches at every text boundary and a short one matches inside
    # unrelated text, so a redactor built from either would corrupt every line.
    with pytest.raises(DeniedError, match=str(MIN_SECRET_LENGTH)):
        Redactor([SecretValue(value)])


@pytest.mark.parametrize("value", ["", _SHORT])
def test_redactor_arm_refuses_a_short_value_and_keeps_the_values_it_had(value: str) -> None:
    redactor = Redactor([SecretValue("first-value")])
    with pytest.raises(DeniedError, match=str(MIN_SECRET_LENGTH)):
        redactor.arm([SecretValue(value)])
    assert redactor.redact("first-value") == "***"
    assert redactor.redact(value) == value
