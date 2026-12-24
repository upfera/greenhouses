"""The composition root: the offline sample and the triage scan command.

``greenhouses run`` builds the fixed sample work item, wires the in-memory ports,
walks the run through every state and prints a JSON summary. ``greenhouses triage
scan --config <path>`` reads one TOML configuration, authenticates the GitHub App,
scans the repository's open issues and prints one outcome line per issue.
"""

from __future__ import annotations

import json
import math
import sys
import time
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Final
from urllib.parse import urlsplit

from greenhouses.adapters import http
from greenhouses.adapters.github import (
    CommandRunner,
    GitHubProvider,
    HttpRequest,
    ImplementProvider,
    ReviewProvider,
)
from greenhouses.adapters.openhands import DEFAULT_WORKSPACE_DIR, OpenHandsExecutor
from greenhouses.adapters.process import ProcessExecutor
from greenhouses.adapters.sqlite import SQLiteStore
from greenhouses.core import (
    Clock,
    Executor,
    Finalization,
    Outcome,
    Ports,
    Redactor,
    RunConfig,
    SecretValue,
    SupervisorCredential,
    checked_secret,
    scan_trigger,
)
from greenhouses.fakes import InMemoryArtifactStore, sample_ports, sample_work_item
from greenhouses.roles.implement import ROLE as IMPLEMENT_ROLE
from greenhouses.roles.implement import ImplementRole
from greenhouses.roles.review import ROLE as REVIEW_ROLE
from greenhouses.roles.review import ReviewRole
from greenhouses.roles.triage import ROLE as TRIAGE_ROLE
from greenhouses.roles.triage import TriageRole
from greenhouses.runtime import retryable_scan_trigger, run

_USAGE: Final = (
    "usage: greenhouses run | greenhouses triage scan --config <path> | "
    "greenhouses review scan --config <path> | greenhouses implement scan --config <path>"
)
_EXECUTORS: Final = frozenset({"process", "openhands"})
_BASE_KEYS: Final = frozenset(
    {
        "repository",
        "app_id",
        "private_key_path",
        "state_path",
        "executor_timeout_seconds",
    }
)
_PROCESS_ONLY_KEYS: Final = frozenset({"executor_command", "executor_env"})
_OPENHANDS_ONLY_KEYS: Final = frozenset(
    {
        "openhands_url",
        "openhands_api_key_path",
        "openhands_request_timeout_seconds",
        "openhands_workspace_dir",
    }
)
_OPENHANDS_REQUIRED_KEYS: Final = frozenset({"openhands_url", "openhands_api_key_path"})
_CONFIG_KEYS: Final = (
    _BASE_KEYS | _PROCESS_ONLY_KEYS | _OPENHANDS_ONLY_KEYS | {"executor", "workspace_dir"}
)


@dataclass(frozen=True)
class TriageConfig:
    """The validated triage scan configuration."""

    repository: str
    app_id: str
    private_key_path: str
    state_path: str
    executor_command: tuple[str, ...]
    executor_timeout_seconds: float
    executor_env: tuple[str, ...]
    executor: str = "process"
    openhands_url: str | None = None
    openhands_api_key_path: str | None = None
    openhands_request_timeout_seconds: float | None = None
    openhands_workspace_dir: str | None = None
    workspace_dir: str | None = None


ReviewConfig = TriageConfig
ImplementConfig = TriageConfig


@dataclass(frozen=True)
class ScanLine:
    """One work item's outcome line."""

    reference: str
    outcome: str
    action: str | None = None
    label: str = field(default="issue", compare=False, repr=False)

    def render(self) -> str:
        suffix = "" if self.action is None else f" {self.action}"
        return f"{self.label} {self.reference}: {self.outcome}{suffix}"


class _SystemClock:
    def now(self) -> float:
        return time.time()


def _noop_sleep(_: float) -> None:
    return None


def _require_string(data: dict[str, object], key: str) -> str:
    value = data[key]
    if not isinstance(value, str):
        raise ValueError(f"configuration key {key!r} must be a string")
    return value


def _string_list(data: dict[str, object], key: str) -> tuple[str, ...]:
    value = data[key]
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"configuration key {key!r} must be a list of strings")
    return tuple(value)


def _positive_number(data: dict[str, object], key: str) -> float:
    value = data[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"configuration key {key!r} must be a number")
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise ValueError(f"configuration key {key!r} must be finite and positive")
    return number


def _optional_string(data: dict[str, object], key: str) -> str | None:
    if key not in data:
        return None
    return _require_string(data, key)


def _optional_string_list(data: dict[str, object], key: str) -> tuple[str, ...] | None:
    if key not in data:
        return None
    return _string_list(data, key)


def _http_url(data: dict[str, object], key: str) -> str:
    value = _require_string(data, key)
    parts = urlsplit(value)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise ValueError(f"configuration key {key!r} must be an http or https URL")
    if "?" in value or "#" in value:
        raise ValueError(f"configuration key {key!r} must not have a query or fragment")
    return value


def _absolute_path(data: dict[str, object], key: str) -> str:
    value = _require_string(data, key)
    if not value or not PurePosixPath(value).is_absolute():
        raise ValueError(f"configuration key {key!r} must be an absolute path")
    return value


def _executor_name(data: dict[str, object]) -> str:
    value = data.get("executor", "process")
    if not isinstance(value, str):
        raise ValueError("configuration key 'executor' must be a string")
    if value not in _EXECUTORS:
        raise ValueError("configuration key 'executor' must be 'process' or 'openhands'")
    return value


def _check_executor_keys(data: dict[str, object], executor: str) -> None:
    disallowed = _OPENHANDS_ONLY_KEYS if executor == "process" else _PROCESS_ONLY_KEYS
    mismatched = sorted(disallowed & set(data))
    if mismatched:
        raise ValueError(
            f"configuration key {mismatched[0]!r} is not valid with executor {executor!r}"
        )


def load_config(path: str | Path) -> TriageConfig:
    """Read and validate one TOML scan configuration, naming any offending key."""
    with Path(path).open("rb") as handle:  # NOSONAR - the operator supplies this path
        data = tomllib.load(handle)
    unknown = sorted(set(data) - _CONFIG_KEYS)
    if unknown:
        raise ValueError(f"unknown configuration key {unknown[0]!r}")
    executor = _executor_name(data)
    _check_executor_keys(data, executor)
    required = _BASE_KEYS | (
        _PROCESS_ONLY_KEYS if executor == "process" else _OPENHANDS_REQUIRED_KEYS
    )
    missing = sorted(required - set(data))
    if missing:
        raise ValueError(f"missing configuration key {missing[0]!r}")
    app_id = data["app_id"]
    if isinstance(app_id, bool) or not isinstance(app_id, (str, int)):
        raise ValueError("configuration key 'app_id' must be a string or integer")
    command = _optional_string_list(data, "executor_command") or ()
    if executor == "process" and not command:
        raise ValueError("configuration key 'executor_command' must not be empty")
    env = _optional_string_list(data, "executor_env") or ()
    openhands_url = _http_url(data, "openhands_url") if "openhands_url" in data else None
    openhands_key_path = _optional_string(data, "openhands_api_key_path")
    if executor == "openhands" and not openhands_key_path:
        raise ValueError("configuration key 'openhands_api_key_path' must not be empty")
    openhands_request_timeout = (
        _positive_number(data, "openhands_request_timeout_seconds")
        if "openhands_request_timeout_seconds" in data
        else None
    )
    openhands_workspace_dir = (
        _absolute_path(data, "openhands_workspace_dir")
        if "openhands_workspace_dir" in data
        else None
    )
    return TriageConfig(
        repository=_require_string(data, "repository"),
        app_id=str(app_id),
        private_key_path=_require_string(data, "private_key_path"),
        state_path=_require_string(data, "state_path"),
        executor_command=command,
        executor_timeout_seconds=_positive_number(data, "executor_timeout_seconds"),
        executor_env=env,
        executor=executor,
        openhands_url=openhands_url,
        openhands_api_key_path=openhands_key_path,
        openhands_request_timeout_seconds=openhands_request_timeout,
        openhands_workspace_dir=openhands_workspace_dir,
        workspace_dir=_optional_string(data, "workspace_dir"),
    )


load_review_config = load_config
load_implement_config = load_config


def _resolve_executor(
    config: TriageConfig,
    *,
    request: HttpRequest,
    private_key: SecretValue,
    token: SecretValue,
    redactor: Redactor,
    clock: Clock | None,
) -> Executor:
    forbidden = (
        private_key.reveal(),
        config.private_key_path,
        str(Path(config.private_key_path).resolve()),
        token.reveal(),
    )
    if config.executor == "openhands":
        if config.openhands_url is None or config.openhands_api_key_path is None:
            raise ValueError(
                "the openhands executor needs openhands_url and openhands_api_key_path"
            )
        openhands_key = checked_secret(
            Path(config.openhands_api_key_path).read_text(encoding="utf-8").strip()
        )
        redactor.arm([openhands_key])
        request_timeout = (
            config.openhands_request_timeout_seconds
            if config.openhands_request_timeout_seconds is not None
            else min(config.executor_timeout_seconds, http.DEFAULT_TIMEOUT)
        )
        return OpenHandsExecutor(
            config.openhands_url,
            openhands_key,
            timeout=request_timeout,
            request=request,
            forbidden_values=(
                *forbidden,
                openhands_key.reveal(),
                config.openhands_api_key_path,
                str(Path(config.openhands_api_key_path).resolve()),
            ),
            sleep=None if clock is None else _noop_sleep,
            workspace_dir=(
                config.openhands_workspace_dir
                if config.openhands_workspace_dir is not None
                else DEFAULT_WORKSPACE_DIR
            ),
        )
    if config.executor == "process":
        return ProcessExecutor(
            config.executor_command,
            timeout=config.executor_timeout_seconds,
            env_names=config.executor_env,
            forbidden_values=forbidden,
        )
    raise ValueError(f"unknown executor {config.executor!r}")


def scan_triage(
    config: TriageConfig,
    *,
    http_request: HttpRequest | None = None,
    executor: Executor | None = None,
    clock: Clock | None = None,
) -> list[ScanLine]:
    """Scan every open issue of the configured repository and return its lines."""
    private_key = checked_secret(Path(config.private_key_path).read_text(encoding="utf-8"))
    request: HttpRequest = http.request if http_request is None else http_request
    provider = GitHubProvider(
        repository=config.repository,
        app_id=config.app_id,
        private_key=private_key,
        request=request,
    )
    token = provider.authenticate()
    redactor = Redactor([token])
    supervisor = SupervisorCredential(
        name="github-app",
        value=private_key,
        path=config.private_key_path,
        identities={TRIAGE_ROLE: provider.bot_login},
    )
    store = SQLiteStore(config.state_path)
    resolved_clock: Clock = _SystemClock() if clock is None else clock
    if executor is not None:
        resolved_executor = executor
    else:
        resolved_executor = _resolve_executor(
            config,
            request=request,
            private_key=private_key,
            token=token,
            redactor=redactor,
            clock=clock,
        )
    budget = config.executor_timeout_seconds + 1.0
    run_config = RunConfig(supervisor=supervisor, lease_duration=budget + 60.0)
    artifacts = InMemoryArtifactStore()
    lines: list[ScanLine] = []
    for item in provider.list_open_issues():
        trigger = scan_trigger(item)
        if store.get(trigger.key) is not None:
            try:
                managed = provider.managed_state(item.reference)
            except Exception:  # noqa: BLE001 - one lookup failure must not abort the scan
                lines.append(ScanLine(item.reference.id, Outcome.FAILED.value))
                continue
            if managed is not None and managed[0] != item.revision:
                trigger = scan_trigger(item, occurrence=str(managed[1]))
        ports = Ports(
            source=provider,
            role=TriageRole(),
            executor=resolved_executor,
            artifacts=artifacts,
            runs=store,
            publisher=provider,
            clock=resolved_clock,
            leases=store,
        )
        finalization = run(trigger, ports, budget, config=run_config, redactor=redactor)
        if finalization is None:  # pragma: no cover - an unfinished duplicate is not final
            lines.append(ScanLine(item.reference.id, Outcome.FAILED.value))
            continue
        action: str | None = None
        if finalization.outcome is Outcome.PUBLISHED:
            try:
                action = provider.comment_action(item)
            except Exception:  # noqa: BLE001 - outcome reporting must not abort the scan
                action = "updated"
        lines.append(ScanLine(item.reference.id, finalization.outcome.value, action))
    return lines


def scan_review(
    config: ReviewConfig,
    *,
    http_request: HttpRequest | None = None,
    executor: Executor | None = None,
    clock: Clock | None = None,
) -> list[ScanLine]:
    """Scan every open pull request of the configured repository and return lines."""
    private_key = checked_secret(Path(config.private_key_path).read_text(encoding="utf-8"))
    request: HttpRequest = http.request if http_request is None else http_request
    provider = ReviewProvider(
        repository=config.repository,
        app_id=config.app_id,
        private_key=private_key,
        request=request,
    )
    token = provider.authenticate()
    redactor = Redactor([token])
    supervisor = SupervisorCredential(
        name="github-app",
        value=private_key,
        path=config.private_key_path,
        identities={REVIEW_ROLE: provider.bot_login},
    )
    store = SQLiteStore(config.state_path)
    resolved_clock: Clock = _SystemClock() if clock is None else clock
    if executor is not None:
        resolved_executor = executor
    else:
        resolved_executor = _resolve_executor(
            config,
            request=request,
            private_key=private_key,
            token=token,
            redactor=redactor,
            clock=clock,
        )
    budget = config.executor_timeout_seconds + 1.0
    run_config = RunConfig(supervisor=supervisor, lease_duration=budget + 60.0)
    artifacts = InMemoryArtifactStore()
    lines: list[ScanLine] = []
    for item in provider.list_open_pull_requests():
        trigger = scan_trigger(item)
        ports = Ports(
            source=provider,
            role=ReviewRole(),
            executor=resolved_executor,
            artifacts=artifacts,
            runs=store,
            publisher=provider,
            clock=resolved_clock,
            leases=store,
        )
        finalization = run(trigger, ports, budget, config=run_config, redactor=redactor)
        if finalization is None:  # pragma: no cover - an unfinished duplicate is not final
            lines.append(ScanLine(item.reference.id, Outcome.FAILED.value, label="pull request"))
            continue
        action: str | None = None
        if finalization.outcome is Outcome.PUBLISHED:
            try:
                action = provider.review_action(item)
            except Exception:  # noqa: BLE001 - outcome reporting must not abort the scan
                action = "existing"
        lines.append(
            ScanLine(item.reference.id, finalization.outcome.value, action, label="pull request")
        )
    return lines


def scan_implement(  # noqa: PLR0913 - composition mirrors the other scan commands
    config: ImplementConfig,
    *,
    http_request: HttpRequest | None = None,
    executor: Executor | None = None,
    clock: Clock | None = None,
    git_runner: CommandRunner | None = None,
    workspace_root: str | Path | None = None,
    remote_url: str | None = None,
) -> list[ScanLine]:
    """Scan every open issue of the configured repository and implement approved ones."""
    if executor is None and config.executor == "openhands":
        raise ValueError("the openhands executor is not supported for implement scans")
    private_key = checked_secret(Path(config.private_key_path).read_text(encoding="utf-8"))
    request: HttpRequest = http.request if http_request is None else http_request
    provider = ImplementProvider(
        repository=config.repository,
        app_id=config.app_id,
        private_key=private_key,
        request=request,
        workspace_root=workspace_root if workspace_root is not None else config.workspace_dir,
        git_runner=git_runner,
        remote_url=remote_url,
    )
    token = provider.authenticate()
    redactor = Redactor([token])
    supervisor = SupervisorCredential(
        name="github-app",
        value=private_key,
        path=config.private_key_path,
        identities={IMPLEMENT_ROLE: provider.bot_login},
    )
    store = SQLiteStore(config.state_path)
    resolved_clock: Clock = _SystemClock() if clock is None else clock
    if executor is not None:
        resolved_executor = executor
    else:
        resolved_executor = _resolve_executor(
            config,
            request=request,
            private_key=private_key,
            token=token,
            redactor=redactor,
            clock=clock,
        )
    budget = config.executor_timeout_seconds + 1.0
    run_config = RunConfig(supervisor=supervisor, lease_duration=budget + 60.0)
    artifacts = InMemoryArtifactStore()
    role = ImplementRole(workspace=provider.workspace_path)
    lines: list[ScanLine] = []
    for item in provider.list_open_issues():
        retry = retryable_scan_trigger(item, store, provider.approval_occurrence)
        if retry.trigger is None:
            lines.append(ScanLine(item.reference.id, "exhausted", retry.detail))
            continue
        ports = Ports(
            source=provider,
            role=role,
            executor=resolved_executor,
            artifacts=artifacts,
            runs=store,
            publisher=provider,
            clock=resolved_clock,
            leases=store,
        )
        try:
            finalization = run(retry.trigger, ports, budget, config=run_config, redactor=redactor)
            if finalization is None:  # pragma: no cover - an unfinished duplicate is not final
                lines.append(ScanLine(item.reference.id, Outcome.FAILED.value))
                continue
            action: str | None = None
            if finalization.outcome is Outcome.PUBLISHED:
                try:
                    action = provider.implement_action(item)
                except Exception:  # noqa: BLE001 - outcome reporting must not abort the scan
                    action = "existing"
            lines.append(ScanLine(item.reference.id, finalization.outcome.value, action))
        finally:
            provider.release_workspace(item.reference)
    return lines


def summarize(
    finalization: Finalization, run_id: str, redactor: Redactor | None = None
) -> dict[str, object]:
    """Return the JSON-ready summary of a run: names and states, never a value.

    The identifier is run-visible output like any other, so it is passed through the
    run's redactor: a grant value that happens to equal the run id is replaced rather
    than disclosed. Callers that ran the lifecycle pass the redactor the run armed;
    the default empty redactor leaves an identifier with no resolved value unchanged.
    """
    redact = redactor if redactor is not None else Redactor()
    return {
        "run_id": redact.redact(run_id),
        "outcome": finalization.outcome.value,
        "states": [state.value for state in finalization.states],
        "grants": list(finalization.grants),
    }


def _config_spec(argv: Sequence[str]) -> tuple[str, str] | None:
    for kind in ("triage", "review", "implement"):
        if len(argv) == 4 and list(argv[:3]) == [kind, "scan", "--config"]:
            return kind, argv[3]
        if len(argv) == 3 and list(argv[:2]) == [kind, "scan"] and argv[2].startswith("--config="):
            return kind, argv[2].removeprefix("--config=")
    return None


def main(argv: Sequence[str]) -> int:
    """Run the command in ``argv`` and return the process exit code."""
    if list(argv) == ["run"]:
        trigger = scan_trigger(sample_work_item())
        redactor = Redactor()
        finalization = run(trigger, sample_ports(), redactor=redactor)
        if finalization is None:  # pragma: no cover - fresh stores cannot have a duplicate
            return 1
        summary = summarize(finalization, trigger.key, redactor)
        print(json.dumps(summary, sort_keys=True, separators=(",", ":")))
        return 0 if finalization.outcome is Outcome.PUBLISHED else 1
    spec = _config_spec(argv)
    if spec is None:
        print(_USAGE, file=sys.stderr)
        return 2
    kind, config_path = spec
    try:
        if kind == "review":
            config = load_review_config(config_path)
            lines = scan_review(config)
        elif kind == "implement":
            config = load_implement_config(config_path)
            lines = scan_implement(config)
        else:
            config = load_config(config_path)
            lines = scan_triage(config)
    except (OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 2
    for line in lines:
        print(line.render())
    return 1 if any(line.outcome in {Outcome.FAILED.value, "exhausted"} for line in lines) else 0
