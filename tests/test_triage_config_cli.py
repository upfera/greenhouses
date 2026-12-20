"""Configuration loading and the triage command-line wiring."""

from __future__ import annotations

from pathlib import Path
from typing import Final

import pytest
from triage_support import BASE_CONFIG, toml_text

from greenhouses import cli
from greenhouses.cli import ScanLine, TriageConfig, load_config


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "triage.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_load_config_reads_every_key(tmp_path: Path) -> None:
    config = load_config(_write(tmp_path, toml_text()))
    assert config == TriageConfig(
        repository="owner/repo",
        app_id="12345",
        private_key_path="/etc/greenhouses/app.pem",
        state_path="/var/lib/greenhouses/state.sqlite3",
        executor_command=("/usr/bin/executor",),
        executor_timeout_seconds=30.0,
        executor_env=("HOME", "LANG"),
    )
    assert config.executor == "process"


OPENHANDS_CONFIG: Final = {
    "repository": "owner/repo",
    "app_id": 12345,
    "private_key_path": "/etc/greenhouses/app.pem",
    "state_path": "/var/lib/greenhouses/state.sqlite3",
    "executor_timeout_seconds": 30,
    "executor": "openhands",
    "openhands_url": "https://openhands.example",
    "openhands_api_key_path": "/etc/greenhouses/openhands.key",
    "openhands_request_timeout_seconds": 15,
}


def test_load_config_accepts_the_openhands_executor(tmp_path: Path) -> None:
    config = load_config(_write(tmp_path, toml_text(OPENHANDS_CONFIG)))
    assert config.executor == "openhands"
    assert config.openhands_url == "https://openhands.example"
    assert config.openhands_api_key_path == "/etc/greenhouses/openhands.key"
    assert config.executor_command == ()
    assert config.executor_env == ()
    assert config.openhands_request_timeout_seconds == 15.0
    assert config.openhands_workspace_dir is None


def test_load_config_accepts_an_openhands_workspace_dir(tmp_path: Path) -> None:
    values = {**OPENHANDS_CONFIG, "openhands_workspace_dir": "/srv/greenhouses/workspace"}
    config = load_config(_write(tmp_path, toml_text(values)))
    assert config.openhands_workspace_dir == "/srv/greenhouses/workspace"


def test_load_config_accepts_an_explicit_process_executor(tmp_path: Path) -> None:
    values = {**BASE_CONFIG, "executor": "process"}
    assert load_config(_write(tmp_path, toml_text(values))).executor == "process"


def test_load_config_accepts_a_string_app_id(tmp_path: Path) -> None:
    values = {**BASE_CONFIG, "app_id": "abc"}
    assert load_config(_write(tmp_path, toml_text(values))).app_id == "abc"


@pytest.mark.parametrize("executor", [5, True, "shell", ""])
def test_invalid_executor_is_rejected(tmp_path: Path, executor: object) -> None:
    values = {**BASE_CONFIG, "executor": executor}
    with pytest.raises(ValueError, match="executor"):
        load_config(_write(tmp_path, toml_text(values)))


@pytest.mark.parametrize("missing", ["openhands_url", "openhands_api_key_path"])
def test_missing_openhands_key_fails_with_the_key_named(tmp_path: Path, missing: str) -> None:
    values = {key: value for key, value in OPENHANDS_CONFIG.items() if key != missing}
    with pytest.raises(ValueError, match=f"'{missing}'"):
        load_config(_write(tmp_path, toml_text(values)))


@pytest.mark.parametrize(
    ("value", "needle"),
    [
        ("not-a-url", "http or https URL"),
        ("ftp://openhands.example", "http or https URL"),
        ("https://", "http or https URL"),
        ("https://openhands.example?tenant=acme", "query or fragment"),
        ("https://openhands.example?", "query or fragment"),
        ("https://openhands.example#section", "query or fragment"),
        ("https://openhands.example/api/v1?x=1#y", "query or fragment"),
        (5, "openhands_url"),
    ],
)
def test_invalid_openhands_url_is_rejected(tmp_path: Path, value: object, needle: str) -> None:
    values = {**OPENHANDS_CONFIG, "openhands_url": value}
    with pytest.raises(ValueError, match=needle):
        load_config(_write(tmp_path, toml_text(values)))


@pytest.mark.parametrize(
    "value",
    [
        "https://openhands.example",
        "https://openhands.example/",
        "https://openhands.example/prefix",
        "https://openhands.example/api",
        "https://openhands.example/api/v1",
    ],
)
def test_openhands_url_accepts_base_forms(tmp_path: Path, value: str) -> None:
    values = {**OPENHANDS_CONFIG, "openhands_url": value}
    assert load_config(_write(tmp_path, toml_text(values))).openhands_url == value


@pytest.mark.parametrize(
    ("value", "needle"),
    [
        ("", "absolute path"),
        (".", "absolute path"),
        ("./workspace", "absolute path"),
        ("relative/workspace", "absolute path"),
        ("C:\\workspace", "absolute path"),
        (5, "openhands_workspace_dir"),
    ],
)
def test_invalid_openhands_workspace_dir_is_rejected(
    tmp_path: Path, value: object, needle: str
) -> None:
    values = {**OPENHANDS_CONFIG, "openhands_workspace_dir": value}
    with pytest.raises(ValueError, match=needle):
        load_config(_write(tmp_path, toml_text(values)))


@pytest.mark.parametrize("value", ["", 5])
def test_invalid_openhands_api_key_path_is_rejected(tmp_path: Path, value: object) -> None:
    values = {**OPENHANDS_CONFIG, "openhands_api_key_path": value}
    with pytest.raises(ValueError, match="openhands_api_key_path"):
        load_config(_write(tmp_path, toml_text(values)))


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("openhands_url", "https://openhands.example"),
        ("openhands_api_key_path", "/etc/greenhouses/openhands.key"),
        ("openhands_request_timeout_seconds", 30),
        ("openhands_workspace_dir", "/srv/greenhouses/workspace"),
    ],
)
def test_process_executor_rejects_openhands_keys(tmp_path: Path, key: str, value: object) -> None:
    values = {**BASE_CONFIG, key: value}
    with pytest.raises(ValueError, match=f"'{key}'"):
        load_config(_write(tmp_path, toml_text(values)))


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("executor_command", ["/usr/bin/executor"]),
        ("executor_env", ["HOME"]),
    ],
)
def test_openhands_executor_rejects_process_keys(tmp_path: Path, key: str, value: object) -> None:
    values = {**OPENHANDS_CONFIG, key: value}
    with pytest.raises(ValueError, match=f"'{key}'"):
        load_config(_write(tmp_path, toml_text(values)))


@pytest.mark.parametrize(
    ("value", "needle"),
    [
        ("fast", "number"),
        (True, "number"),
        (0, "finite and positive"),
        (float("nan"), "finite and positive"),
        (float("inf"), "finite and positive"),
    ],
)
def test_invalid_openhands_request_timeout_is_rejected(
    tmp_path: Path, value: object, needle: str
) -> None:
    values = {**OPENHANDS_CONFIG, "openhands_request_timeout_seconds": value}
    with pytest.raises(ValueError, match=needle):
        load_config(_write(tmp_path, toml_text(values)))


def test_unknown_key_fails_with_the_key_named(tmp_path: Path) -> None:
    values = {**BASE_CONFIG, "mystery": "value"}
    with pytest.raises(ValueError, match="'mystery'"):
        load_config(_write(tmp_path, toml_text(values)))


def test_missing_key_fails_with_the_key_named(tmp_path: Path) -> None:
    values = {key: value for key, value in BASE_CONFIG.items() if key != "repository"}
    with pytest.raises(ValueError, match="'repository'"):
        load_config(_write(tmp_path, toml_text(values)))


@pytest.mark.parametrize(
    ("key", "value", "needle"),
    [
        ("app_id", True, "app_id"),
        ("app_id", 1.5, "app_id"),
        ("repository", 5, "repository"),
        ("private_key_path", 5, "private_key_path"),
        ("state_path", 5, "state_path"),
        ("executor_command", "run", "executor_command"),
        ("executor_command", [1], "executor_command"),
        ("executor_command", [], "not be empty"),
        ("executor_env", "HOME", "executor_env"),
        ("executor_env", [1], "executor_env"),
        ("executor_timeout_seconds", "fast", "number"),
        ("executor_timeout_seconds", True, "number"),
        ("executor_timeout_seconds", 0, "finite and positive"),
        ("executor_timeout_seconds", float("nan"), "finite and positive"),
        ("executor_timeout_seconds", float("inf"), "finite and positive"),
    ],
)
def test_invalid_config_value_names_the_key(
    tmp_path: Path, key: str, value: object, needle: str
) -> None:
    values = {**BASE_CONFIG, key: value}
    with pytest.raises(ValueError, match=needle):
        load_config(_write(tmp_path, toml_text(values)))


def test_main_triage_scan_prints_lines_and_exits_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _write(tmp_path, toml_text())
    seen: list[TriageConfig] = []

    def fake_scan(config: TriageConfig) -> list[ScanLine]:
        seen.append(config)
        return [
            ScanLine("1", "published", "created"),
            ScanLine("2", "stale"),
        ]

    monkeypatch.setattr(cli, "scan_triage", fake_scan)
    assert cli.main(["triage", "scan", "--config", str(path)]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out == ["issue 1: published created", "issue 2: stale"]
    assert seen[0].repository == "owner/repo"


def test_main_triage_scan_accepts_equals_config_and_exits_nonzero_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _write(tmp_path, toml_text())
    monkeypatch.setattr(
        cli,
        "scan_triage",
        lambda config: [ScanLine("1", "failed"), ScanLine("2", "published", "updated")],
    )
    assert cli.main(["triage", "scan", f"--config={path}"]) == 1
    assert capsys.readouterr().out.splitlines() == [
        "issue 1: failed",
        "issue 2: published updated",
    ]


def test_main_unknown_triage_arguments_print_usage(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["triage", "scan", "--config"]) == 2
    assert cli.main(["triage", "scan", "--other", "x"]) == 2
    assert "usage" in capsys.readouterr().err


def test_main_bad_config_exits_two_with_the_key_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    values = {**BASE_CONFIG, "surprise": 1}
    path = _write(tmp_path, toml_text(values))
    assert cli.main(["triage", "scan", "--config", str(path)]) == 2
    assert "surprise" in capsys.readouterr().err


def test_main_missing_config_file_exits_two(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["triage", "scan", "--config", str(tmp_path / "missing.toml")]) == 2
    assert capsys.readouterr().err
