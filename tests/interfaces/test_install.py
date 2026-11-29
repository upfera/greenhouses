"""Tests for the maintainer installer, exercised against a fake ``uv``."""

import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest

_REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
_INSTALLER = _REPOSITORY_ROOT / "install.sh"
_SH = shutil.which("sh") or "/bin/sh"

_FAKE_UV = """\
#!/bin/sh
printf '%s\\n' "$*" >> "$FAKE_UV_LOG"
if [ "$1" = "--version" ]; then
    if [ "${FAKE_UV_VERSION_FAIL:-0}" -eq 1 ]; then
        exit 1
    fi
    printf 'uv %s\\n' "$FAKE_UV_VERSION"
    exit 0
fi
if [ "$1" = "tool" ] && [ "$2" = "dir" ] && [ "$3" = "--bin" ]; then
    printf '%s\\n' "$FAKE_UV_TOOL_BIN"
    exit 0
fi
if [ "$1" = "tool" ] && [ "$2" = "install" ]; then
    exit "$FAKE_UV_INSTALL_STATUS"
fi
exit 0
"""

_FAKE_GREENHOUSES = """\
#!/bin/sh
printf '%s\\n' "$*" >> "$FAKE_GREENHOUSES_LOG"
printf '%s\\n' "0.1.0"
"""


def _write_executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


class _Harness:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.fake_bin = tmp_path / "fake-bin"
        self.fake_bin.mkdir()
        self.tool_bin = tmp_path / "tool-bin"
        self.tool_bin.mkdir()
        self.shadow_bin = tmp_path / "shadow-bin"
        self.shadow_bin.mkdir()
        self.sandbox_bin = tmp_path / "sandbox-bin"
        self.sandbox_bin.mkdir()
        cat = shutil.which("cat")
        if cat is not None:
            (self.sandbox_bin / "cat").symlink_to(cat)

        self.uv_log = tmp_path / "uv.log"
        self.uv_log.write_text("", encoding="utf-8")
        self.greenhouses_log = tmp_path / "greenhouses.log"
        self.greenhouses_log.write_text("", encoding="utf-8")

        _write_executable(self.fake_bin / "uv", _FAKE_UV)
        _write_executable(self.tool_bin / "greenhouses", _FAKE_GREENHOUSES)

    def run(
        self,
        *,
        args: Sequence[str] = (),
        with_uv: bool = True,
        with_tool_bin: bool = False,
        uv_version: str = "0.13.9",
        install_status: int = 0,
        version_fail: bool = False,
        prepend: Sequence[Path] = (),
    ) -> subprocess.CompletedProcess[str]:
        parts: list[Path] = [*prepend]
        if with_uv:
            parts.append(self.fake_bin)
        if with_tool_bin:
            parts.append(self.tool_bin)
        parts.append(self.sandbox_bin)

        env = {
            "PATH": ":".join(str(part) for part in parts),
            "FAKE_UV_LOG": str(self.uv_log),
            "FAKE_UV_VERSION": uv_version,
            "FAKE_UV_TOOL_BIN": str(self.tool_bin),
            "FAKE_UV_INSTALL_STATUS": str(install_status),
            "FAKE_UV_VERSION_FAIL": "1" if version_fail else "0",
            "FAKE_GREENHOUSES_LOG": str(self.greenhouses_log),
        }
        return subprocess.run(
            [_SH, str(_INSTALLER), *args],
            cwd=str(_REPOSITORY_ROOT),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )


@pytest.fixture
def harness(tmp_path: Path) -> _Harness:
    return _Harness(tmp_path)


def test_help_exits_zero(harness: _Harness) -> None:
    result = harness.run(args=("--help",), with_uv=False)
    assert result.returncode == 0
    assert "Usage" in result.stdout


def test_unknown_argument_exits_two(harness: _Harness) -> None:
    result = harness.run(args=("bogus",), with_uv=False)
    assert result.returncode == 2
    assert "Usage" in result.stderr


def test_missing_uv_exits_one_and_logs_nothing(harness: _Harness) -> None:
    result = harness.run(with_uv=False)
    assert result.returncode == 1
    assert "uv" in result.stderr
    assert harness.uv_log.read_text() == ""


def test_tool_bin_absent_from_path_exits_before_installing(harness: _Harness) -> None:
    result = harness.run(with_uv=True, with_tool_bin=False)
    assert result.returncode == 1
    assert f'export PATH="{harness.tool_bin}:$PATH"' in result.stderr
    assert "tool install" not in harness.uv_log.read_text()


def test_successful_install_runs_installed_command(harness: _Harness) -> None:
    result = harness.run(with_uv=True, with_tool_bin=True)
    assert result.returncode == 0
    assert "tool install --editable --force --no-build ." in harness.uv_log.read_text()
    assert harness.greenhouses_log.read_text().strip() == "--version"
    assert result.stdout.strip() == "0.1.0"


def test_uv_below_floor_is_refused(harness: _Harness) -> None:
    result = harness.run(with_uv=True, uv_version="0.12.24")
    assert result.returncode == 1
    assert "0.13.0" in result.stderr
    assert harness.uv_log.read_text().strip() == "--version"


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        ("0.12.24", 1),
        ("0.13.0rc1", 1),
        ("0.14.0-dev.1", 1),
        ("0.13.0", 0),
        ("0.13.1", 0),
        ("0.14.0", 0),
        ("0.13.0+build5", 0),
    ],
)
def test_version_policy(harness: _Harness, version: str, expected: int) -> None:
    result = harness.run(with_uv=True, with_tool_bin=True, uv_version=version)
    assert result.returncode == expected


def test_unreadable_version_exits_before_anything_else(harness: _Harness) -> None:
    result = harness.run(with_uv=True, version_fail=True)
    assert result.returncode == 1
    assert harness.uv_log.read_text().strip() == "--version"


def test_unparsable_version_exits_one(harness: _Harness) -> None:
    result = harness.run(with_uv=True, uv_version="not-a-version")
    assert result.returncode == 1
    assert harness.uv_log.read_text().strip() == "--version"


def test_installed_command_wins_over_shadowed_greenhouses(harness: _Harness) -> None:
    _write_executable(harness.shadow_bin / "greenhouses", "#!/bin/sh\nprintf '%s\\n' '9.9.9'\n")
    result = harness.run(with_uv=True, with_tool_bin=True, prepend=(harness.shadow_bin,))
    assert result.returncode == 0
    assert result.stdout.strip() == "0.1.0"


def test_failing_install_exits_non_zero_without_version(harness: _Harness) -> None:
    result = harness.run(with_uv=True, with_tool_bin=True, install_status=1)
    assert result.returncode != 0
    assert "0.1.0" not in result.stdout
