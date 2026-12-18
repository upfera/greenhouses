"""The process owner: result, environment, arguments, timeout and failures."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

from greenhouses.adapters.process import ProcessExecutor
from greenhouses.core import (
    ExecutionError,
    ExecutionGrant,
    ExecutionRequest,
    ExecutorStatus,
    checked_secret,
)


def _request(grants: dict[str, ExecutionGrant] | None = None) -> ExecutionRequest:
    return ExecutionRequest(
        snapshot={"ref": "1"},
        instructions="go",
        environment={},
        arguments=("--extra",),
        grants={} if grants is None else grants,
    )


def _reader_script() -> str:
    return (
        "import json, os, sys\n"
        "document = {'argv': sys.argv[1:], 'env': dict(os.environ), 'stdin': sys.stdin.read()}\n"
        "print(json.dumps(document))\n"
    )


def test_process_executor_rejects_an_empty_command() -> None:
    with pytest.raises(ValueError):
        ProcessExecutor([], timeout=1.0)


def test_process_executor_reports_success_and_passes_only_allowed_environment() -> None:
    executor = ProcessExecutor(
        [sys.executable, "-c", _reader_script()],
        timeout=5.0,
        env_names=["ALLOWED", "MISSING"],
        base_env={"PATH": "/bin", "ALLOWED": "yes", "SECRET": "hidden"},
    )
    grant = ExecutionGrant("token", "run", checked_secret("grant-value-123"))
    request = _request(grants={"token": grant})
    handle = executor.start(request)
    assert executor.capabilities() == frozenset()
    assert executor.poll(handle) is ExecutorStatus.SUCCEEDED
    document = json.loads(executor.result(handle))
    assert document["argv"] == ["--extra"]
    # A Python child may add LC_CTYPE for locale coercion; nothing else is passed.
    assert set(document["env"]) - {"LC_CTYPE"} == {"PATH", "ALLOWED"}
    sent = json.loads(document["stdin"])
    assert sent["snapshot"] == {"ref": "1"}
    assert sent["instructions"] == "go"
    assert sent["arguments"] == ["--extra"]
    assert sent["grants"] == {"token": "grant-value-123"}
    executor.stop(handle)


def test_process_executor_uses_parent_environment_when_none_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GH_ALLOWED", "present")
    executor = ProcessExecutor(
        [sys.executable, "-c", _reader_script()],
        timeout=5.0,
        env_names=["GH_ALLOWED"],
    )
    handle = executor.start(_request())
    document = json.loads(executor.result(handle))
    assert document["env"]["GH_ALLOWED"] == "present"
    assert "PATH" in document["env"]


def test_process_executor_excludes_forbidden_material_from_the_environment() -> None:
    executor = ProcessExecutor(
        [sys.executable, "-c", _reader_script()],
        timeout=5.0,
        env_names=["ALLOWED", "LEAK_EXACT", "LEAK_EMBEDDED", "SECRET_NAME_XYZ"],
        base_env={
            "PATH": "/bin",
            "ALLOWED": "yes",
            "LEAK_EXACT": "secret-material",
            "LEAK_EMBEDDED": "prefix-secret-material-suffix",
            "SECRET_NAME_XYZ": "plain",
        },
        forbidden_values=("", "secret-material", "SECRET_NAME"),
    )
    handle = executor.start(_request())
    document = json.loads(executor.result(handle))
    assert set(document["env"]) - {"LC_CTYPE"} == {"PATH", "ALLOWED"}


@pytest.mark.parametrize("where", ["command", "request"])
@pytest.mark.parametrize("needle", ["secret-material", "prefix-secret-material-suffix"])
def test_process_executor_rejects_forbidden_material_in_the_effective_argv(
    where: str, needle: str
) -> None:
    command = [sys.executable, "-c", _reader_script()]
    arguments: tuple[str, ...] = ("--extra",)
    if where == "command":
        command.append(needle * 2)
    else:
        arguments = ("--extra", needle, needle)
    executor = ProcessExecutor(
        command,
        timeout=5.0,
        base_env={},
        forbidden_values=("", "secret-material", "SECRET_NAME"),
    )
    request = ExecutionRequest(
        snapshot={"ref": "1"},
        instructions="go",
        environment={},
        arguments=arguments,
    )
    with pytest.raises(ExecutionError):
        executor.start(request)


def test_process_executor_empty_forbidden_value_does_not_reject_argv() -> None:
    executor = ProcessExecutor(
        [sys.executable, "-c", _reader_script()],
        timeout=5.0,
        base_env={},
        forbidden_values=("",),
    )
    handle = executor.start(_request())
    assert executor.poll(handle) is ExecutorStatus.SUCCEEDED


def _request_with(field: str, text: str) -> ExecutionRequest:
    snapshot = {"ref": "1"}
    instructions = "go"
    environment: dict[str, str] = {}
    arguments: tuple[str, ...] = ("--extra",)
    grants: dict[str, ExecutionGrant] = {}
    if field == "snapshot-key":
        snapshot[text] = "safe"
    elif field == "snapshot-value":
        snapshot["payload"] = text
    elif field == "instructions":
        instructions = f"do {text} {text}"
    elif field == "environment-key":
        environment[text] = "safe"
    elif field == "environment-value":
        environment["INPUT"] = text
    elif field == "argument":
        arguments = ("--extra", text, text)
    elif field == "grant-name":
        grants[text] = ExecutionGrant("safe-name", "run", checked_secret("grant-value-123"))
    elif field == "grant-run-id":
        grants["token"] = ExecutionGrant("token", text, checked_secret("grant-value-123"))
    elif field == "grant-value":
        grants["token"] = ExecutionGrant("token", "run", checked_secret(f"prefix-{text}-suffix"))
    return ExecutionRequest(
        snapshot=snapshot,
        instructions=instructions,
        environment=environment,
        arguments=arguments,
        grants=grants,
    )


@pytest.mark.parametrize(
    "field",
    [
        "snapshot-key",
        "snapshot-value",
        "instructions",
        "environment-key",
        "environment-value",
        "argument",
        "grant-name",
        "grant-run-id",
        "grant-value",
    ],
)
def test_process_executor_rejects_forbidden_material_in_the_request_before_start(
    field: str, tmp_path: Path
) -> None:
    marker = tmp_path / "started"
    script = f"import pathlib; pathlib.Path({str(marker)!r}).write_text('yes')"
    executor = ProcessExecutor(
        [sys.executable, "-c", script],
        timeout=5.0,
        base_env={},
        forbidden_values=("", "secret-material", "SECRET_NAME"),
    )
    with pytest.raises(ExecutionError):
        executor.start(_request_with(field, "secret-material"))
    assert not marker.exists()


def test_process_executor_checks_raw_request_text_as_well_as_json_payload() -> None:
    # JSON escapes a newline, so a multi-line forbidden value is not a substring of
    # the serialized payload; the raw snapshot field must still reject it.
    needle = "first-line\nsecond-line"
    executor = ProcessExecutor(
        [sys.executable, "-c", _reader_script()],
        timeout=5.0,
        base_env={},
        forbidden_values=(needle,),
    )
    request = ExecutionRequest(
        snapshot={"ref": "1", "body": needle},
        instructions="go",
        environment={},
        arguments=(),
    )
    with pytest.raises(ExecutionError):
        executor.start(request)


def test_process_executor_nonzero_exit_is_failed() -> None:
    executor = ProcessExecutor(
        [sys.executable, "-c", "import sys; sys.exit(3)"],
        timeout=5.0,
        base_env={},
    )
    handle = executor.start(_request())
    assert executor.poll(handle) is ExecutorStatus.FAILED
    with pytest.raises(ExecutionError):
        executor.result(handle)


def test_process_executor_timeout_kills_the_process_and_is_failed() -> None:
    executor = ProcessExecutor(
        [sys.executable, "-c", "import time; time.sleep(10)"],
        timeout=0.1,
        base_env={},
    )
    handle = executor.start(_request())
    assert executor.poll(handle) is ExecutorStatus.FAILED
    with pytest.raises(ExecutionError):
        executor.result(handle)


def test_process_executor_timeout_does_not_wait_for_descendants_holding_the_pipes() -> None:
    script = (
        "import subprocess, sys, time\n"
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(5)'])\n"
        "time.sleep(5)\n"
    )
    executor = ProcessExecutor(
        [sys.executable, "-c", script],
        timeout=0.2,
        base_env={},
    )
    started = time.monotonic()
    handle = executor.start(_request())
    elapsed = time.monotonic() - started
    assert executor.poll(handle) is ExecutorStatus.FAILED
    assert elapsed < 3.0
