"""Shared deterministic helpers for triage tests."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Final

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from greenhouses.cli import TriageConfig
from greenhouses.core import revision_of
from greenhouses.fakes import FakeGitHub


@lru_cache(maxsize=1)
def _private_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def private_key_text() -> str:
    return (
        _private_key()
        .private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        .decode("utf-8")
    )


def public_key_text() -> str:
    return (
        _private_key()
        .public_key()
        .public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode("utf-8")
    )


def issue_content(
    *,
    title: str = "issue",
    state: str = "open",
    labels: tuple[str, ...] = (),
    body: str = "",
) -> dict[str, str]:
    return {
        "title": title,
        "state": state,
        "labels": ",".join(sorted(labels)),
        "body": body,
    }


def issue_revision(
    *,
    title: str = "issue",
    state: str = "open",
    labels: tuple[str, ...] = (),
    body: str = "",
) -> str:
    return revision_of(issue_content(title=title, state=state, labels=labels, body=body))


def write_key(tmp_path: Path) -> Path:
    path = tmp_path / "app.pem"
    path.write_text(private_key_text(), encoding="utf-8")
    return path


def make_config(
    tmp_path: Path,
    fake: FakeGitHub,
    *,
    executor_command: tuple[str, ...] = ("python", "-c", "pass"),
    executor_env: tuple[str, ...] = (),
    timeout: float = 5.0,
) -> TriageConfig:
    key = write_key(tmp_path)
    return TriageConfig(
        repository=fake.repository,
        app_id="12345",
        private_key_path=str(key),
        state_path=str(tmp_path / "state.sqlite3"),
        executor_command=executor_command,
        executor_timeout_seconds=timeout,
        executor_env=executor_env,
    )


BASE_CONFIG: Final = {
    "repository": "owner/repo",
    "app_id": 12345,
    "private_key_path": "/etc/greenhouses/app.pem",
    "state_path": "/var/lib/greenhouses/state.sqlite3",
    "executor_command": ["/usr/bin/executor"],
    "executor_timeout_seconds": 30,
    "executor_env": ["HOME", "LANG"],
}


def _render(value: object) -> str:
    import json

    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, list):
        return "[" + ", ".join(_render(item) for item in value) + "]"
    return json.dumps(value)


def toml_text(values: dict[str, object] | None = None) -> str:
    data = dict(BASE_CONFIG if values is None else values)
    lines = [f"{key} = {_render(value)}" for key, value in data.items()]
    return "\n".join(lines) + "\n"
