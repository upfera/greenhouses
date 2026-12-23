"""Implement configuration loading and the command-line wiring."""

from __future__ import annotations

from pathlib import Path

import pytest
from triage_support import BASE_CONFIG, toml_text

from greenhouses import cli
from greenhouses.cli import ImplementConfig, ScanLine, load_implement_config


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "implement.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_load_implement_config_reads_the_shared_and_workspace_keys(tmp_path: Path) -> None:
    values = {**BASE_CONFIG, "workspace_dir": "/var/lib/greenhouses/work"}
    path = _write(tmp_path, toml_text(values))
    config = load_implement_config(path)
    assert config == ImplementConfig(
        repository="owner/repo",
        app_id="12345",
        private_key_path="/etc/greenhouses/app.pem",
        state_path="/var/lib/greenhouses/state.sqlite3",
        executor_command=("/usr/bin/executor",),
        executor_timeout_seconds=30.0,
        executor_env=("HOME", "LANG"),
        workspace_dir="/var/lib/greenhouses/work",
    )


def test_main_implement_scan_prints_lines_and_exits_zero(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = _write(tmp_path, toml_text())
    seen: list[ImplementConfig] = []

    def fake_scan(config: ImplementConfig) -> list[ScanLine]:
        seen.append(config)
        return [
            ScanLine("1", "published", "created"),
            ScanLine("2", "denied"),
        ]

    monkeypatch.setattr(cli, "scan_implement", fake_scan)
    assert cli.main(["implement", "scan", "--config", str(path)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "issue 1: published created",
        "issue 2: denied",
    ]
    assert seen[0].repository == "owner/repo"


def test_main_implement_scan_accepts_equals_config_and_fails_nonzero(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = _write(tmp_path, toml_text())
    monkeypatch.setattr(
        cli,
        "scan_implement",
        lambda config: [ScanLine("1", "failed"), ScanLine("2", "published", "created")],
    )
    assert cli.main(["implement", "scan", f"--config={path}"]) == 1
    assert capsys.readouterr().out.splitlines() == [
        "issue 1: failed",
        "issue 2: published created",
    ]


def test_main_implement_bad_config_exits_two(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _write(tmp_path, toml_text({**BASE_CONFIG, "surprise": 1}))
    assert cli.main(["implement", "scan", "--config", str(path)]) == 2
    assert "surprise" in capsys.readouterr().err


def test_scan_implement_rejects_an_openhands_configuration(tmp_path: Path) -> None:
    config = cli.TriageConfig(
        repository="owner/repo",
        app_id="12345",
        private_key_path=str(tmp_path / "missing.pem"),
        state_path=str(tmp_path / "state.sqlite3"),
        executor_command=(),
        executor_timeout_seconds=5.0,
        executor_env=(),
        executor="openhands",
        openhands_url="https://openhands.example",
        openhands_api_key_path="/etc/greenhouses/openhands.key",
    )
    with pytest.raises(ValueError, match="openhands"):
        cli.scan_implement(config)
