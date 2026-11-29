"""Tests for the greenhouses command-line interface."""

import builtins
import os
from collections.abc import Iterator, MutableMapping

import pytest

from greenhouses.cli import main

_LOCALE_KEYS = frozenset({"LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG"})


class _RecordingEnviron(MutableMapping[str, str]):
    """An ``os.environ`` stand-in that records reads and rejects foreign keys.

    ``argparse`` formats help through the standard library translation lookup, which
    consults only the four locale variables. The help formatter also probes ``COLUMNS``
    and ``LINES`` through ``shutil.get_terminal_size``; that probe tolerates a missing
    key, so those lookups raise ``KeyError`` and are not recorded as reads.
    """

    def __init__(self) -> None:
        self._values: dict[str, str] = {}
        self.read_keys: set[str] = set()

    def __getitem__(self, key: str) -> str:
        if key not in _LOCALE_KEYS:
            raise KeyError(key)
        self.read_keys.add(key)
        return self._values[key]

    def __setitem__(self, key: str, value: str) -> None:
        self._values[key] = value

    def __delitem__(self, key: str) -> None:
        del self._values[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._values)

    def __len__(self) -> int:
        return len(self._values)


def test_version_prints_the_version(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--version"]) == 0
    captured = capsys.readouterr()
    assert captured.out == "0.1.0\n"
    assert captured.err == ""


def test_help_prints_usage(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--help"]) == 0
    captured = capsys.readouterr()
    assert captured.out.startswith("usage: greenhouses")
    assert captured.err == ""


def test_no_arguments_prints_usage(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 0
    captured = capsys.readouterr()
    assert captured.out.startswith("usage: greenhouses")
    assert captured.err == ""


def test_unknown_argument_reports_to_stderr(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--unknown"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "usage: greenhouses" in captured.err
    assert "--unknown" in captured.err


def test_help_reads_only_the_locale_variables(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # --help performs the standard-library locale lookup. That lookup is the only
    # environment access the command causes, and it opens no file.
    recorder = _RecordingEnviron()
    opened: list[tuple[object, ...]] = []

    def _forbidden_open(*args: object, **kwargs: object) -> object:
        opened.append(args)
        raise AssertionError("the CLI must not open files")

    monkeypatch.setattr(os, "environ", recorder)
    monkeypatch.setattr(builtins, "open", _forbidden_open)

    assert main(["--help"]) == 0
    capsys.readouterr()

    assert recorder.read_keys == set(_LOCALE_KEYS)
    assert opened == []
