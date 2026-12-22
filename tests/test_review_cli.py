"""Configuration loading and the review command-line wiring."""

from __future__ import annotations

from pathlib import Path

import pytest
from triage_support import BASE_CONFIG, toml_text

from greenhouses import cli
from greenhouses.cli import ReviewConfig, ScanLine, load_review_config


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "review.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_load_review_config_reads_the_shared_keys(tmp_path: Path) -> None:
    path = _write(tmp_path, toml_text())
    config = load_review_config(path)
    assert config == ReviewConfig(
        repository="owner/repo",
        app_id="12345",
        private_key_path="/etc/greenhouses/app.pem",
        state_path="/var/lib/greenhouses/state.sqlite3",
        executor_command=("/usr/bin/executor",),
        executor_timeout_seconds=30.0,
        executor_env=("HOME", "LANG"),
    )
    assert config.executor == "process"


def test_load_review_config_names_a_bad_key(tmp_path: Path) -> None:
    path = _write(tmp_path, toml_text({**BASE_CONFIG, "surprise": 1}))
    with pytest.raises(ValueError, match="'surprise'"):
        load_review_config(path)


def test_main_review_scan_prints_lines_and_exits_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _write(tmp_path, toml_text())
    seen: list[ReviewConfig] = []

    def fake_scan(config: ReviewConfig) -> list[ScanLine]:
        seen.append(config)
        return [
            ScanLine("1", "published", "created", label="pull request"),
            ScanLine("2", "stale", label="pull request"),
        ]

    monkeypatch.setattr(cli, "scan_review", fake_scan)
    assert cli.main(["review", "scan", "--config", str(path)]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out == ["pull request 1: published created", "pull request 2: stale"]
    assert seen[0].repository == "owner/repo"


def test_main_review_scan_accepts_equals_config_and_fails_nonzero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _write(tmp_path, toml_text())
    monkeypatch.setattr(
        cli,
        "scan_review",
        lambda config: [
            ScanLine("1", "failed", label="pull request"),
            ScanLine("2", "published", "created", label="pull request"),
        ],
    )
    assert cli.main(["review", "scan", f"--config={path}"]) == 1
    assert capsys.readouterr().out.splitlines() == [
        "pull request 1: failed",
        "pull request 2: published created",
    ]


def test_main_review_unknown_arguments_print_usage(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["review", "scan", "--config"]) == 2
    assert cli.main(["review", "other", "--config", "x"]) == 2
    assert "usage" in capsys.readouterr().err


def test_main_review_bad_config_exits_two_with_the_key_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _write(tmp_path, toml_text({**BASE_CONFIG, "surprise": 1}))
    assert cli.main(["review", "scan", "--config", str(path)]) == 2
    assert "surprise" in capsys.readouterr().err
