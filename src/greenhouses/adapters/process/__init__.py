"""The one process owner: a local executor with a timeout and a minimal environment.

The process receives the ``ExecutionRequest`` as JSON on stdin and writes its
result artifact to stdout. Its environment contains only ``PATH`` and the variable
names the operator allowed, minus any entry carrying forbidden credential material.
Its arguments are the configured command followed by the request arguments. An
effective argv or a serialized stdin payload carrying forbidden credential material
is rejected before the process starts.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import signal
import subprocess
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Final, cast

from greenhouses.core import ExecutionError, ExecutionRequest, ExecutorStatus

# ``PATH`` is always passed so the configured command can be found.
_PASSTHROUGH_ALWAYS: Final = ("PATH",)


@dataclass
class _Handle:
    """The completed process state the runtime polls."""

    status: ExecutorStatus
    output: str


def _terminate(process: subprocess.Popen[str]) -> None:
    """Kill the executor and its process group without waiting on inherited pipes."""
    with contextlib.suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)
    process.kill()
    with contextlib.suppress(BrokenPipeError):
        cast(IO[str], process.stdin).close()
    cast(IO[str], process.stdout).close()
    cast(IO[str], process.stderr).close()
    process.wait()


def _request_document(request: ExecutionRequest) -> dict[str, object]:
    return {
        "snapshot": dict(request.snapshot),
        "instructions": request.instructions,
        "environment": dict(request.environment),
        "arguments": list(request.arguments),
        "grants": {name: grant.value.reveal() for name, grant in sorted(request.grants.items())},
    }


def _contains_material(text: str, forbidden: Sequence[str]) -> bool:
    return any(value and value in text for value in forbidden)


def _environment(
    base: Mapping[str, str], names: Sequence[str], forbidden: Sequence[str]
) -> dict[str, str]:
    result: dict[str, str] = {}
    for name in (*_PASSTHROUGH_ALWAYS, *names):
        if name not in base:
            continue
        value = base[name]
        if _contains_material(name, forbidden) or _contains_material(value, forbidden):
            continue
        result[name] = value
    return result


def _argv(command: Sequence[str], arguments: Sequence[str], forbidden: Sequence[str]) -> list[str]:
    effective = [*command, *arguments]
    if any(_contains_material(part, forbidden) for part in effective):
        raise ExecutionError("the executor arguments contain forbidden credential material")
    return effective


def _request_texts(request: ExecutionRequest, payload: str) -> Iterator[str]:
    # The serialized payload has JSON escapes (a private key's newlines become
    # ``\n``), so the raw fields are checked too before anything reaches stdin.
    yield payload
    yield from request.snapshot.keys()
    yield from request.snapshot.values()
    yield request.instructions
    yield from request.environment.keys()
    yield from request.environment.values()
    yield from request.arguments
    for name, grant in sorted(request.grants.items()):
        yield name
        yield grant.run_id
        yield grant.value.reveal()


def _check_request(request: ExecutionRequest, payload: str, forbidden: Sequence[str]) -> None:
    if any(_contains_material(text, forbidden) for text in _request_texts(request, payload)):
        raise ExecutionError("the execution request contains forbidden credential material")


class ProcessExecutor:
    """Starts one local process per execution and enforces its timeout."""

    def __init__(
        self,
        command: Sequence[str],
        *,
        timeout: float,
        env_names: Sequence[str] = (),
        base_env: Mapping[str, str] | None = None,
        forbidden_values: Sequence[str] = (),
    ) -> None:
        if not command:
            raise ValueError("the executor command must not be empty")
        self._command = tuple(command)
        self._timeout = timeout
        self._env_names = tuple(env_names)
        self._base_env = dict(os.environ if base_env is None else base_env)
        self._forbidden_values = tuple(forbidden_values)
        self._handles: dict[str, _Handle] = {}

    def capabilities(self) -> frozenset[str]:
        return frozenset()

    def start(self, request: ExecutionRequest) -> str:
        payload = json.dumps(_request_document(request), sort_keys=True, separators=(",", ":"))
        _check_request(request, payload, self._forbidden_values)
        argv = _argv(self._command, request.arguments, self._forbidden_values)
        environment = _environment(self._base_env, self._env_names, self._forbidden_values)
        process = subprocess.Popen(  # noqa: S603 - the command is the operator's configuration
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=environment,
            start_new_session=True,
        )
        handle = str(len(self._handles) + 1)
        try:
            stdout, _ = process.communicate(payload, timeout=self._timeout)
        except subprocess.TimeoutExpired:
            _terminate(process)
            self._handles[handle] = _Handle(ExecutorStatus.FAILED, "")
            return handle
        succeeded = process.returncode == 0
        status = ExecutorStatus.SUCCEEDED if succeeded else ExecutorStatus.FAILED
        self._handles[handle] = _Handle(status, stdout if succeeded else "")
        return handle

    def poll(self, handle: str) -> ExecutorStatus:
        return self._handles[handle].status

    def result(self, handle: str) -> str:
        state = self._handles[handle]
        if state.status is not ExecutorStatus.SUCCEEDED:
            raise ExecutionError("the executor ended without a result")
        return state.output

    def stop(self, handle: str) -> None:
        return None


@dataclass(frozen=True)
class CommandResult:
    """One command's exit code and captured output."""

    returncode: int
    stdout: str
    stderr: str


class ProcessError(Exception):
    """A command the process owner could not complete."""


def run_command(
    argv: Sequence[str],
    *,
    timeout: float,
    cwd: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    input_text: str | None = None,
) -> CommandResult:
    """Run one command with a bounded timeout and return its result.

    This is the generic command path supervisors use for their own git work; it
    takes the environment explicitly rather than inheriting the parent's, so a
    caller controls exactly what reaches the child.
    """
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("a command needs a finite positive timeout")
    process = subprocess.Popen(  # noqa: S603 - the caller configures the command
        list(argv),
        stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=None if cwd is None else str(cwd),
        env=None if env is None else dict(env),
        start_new_session=True,
    )
    try:
        stdout, stderr = process.communicate(input_text, timeout=timeout)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        process.kill()
        process.wait()
        raise ProcessError("the command timed out") from None
    return CommandResult(process.returncode, stdout or "", stderr or "")
