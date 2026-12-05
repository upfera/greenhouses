"""Static import-boundary checks for the ``greenhouses.core`` package.

``greenhouses.core`` is the pure domain foundation and must stay independent
of infrastructure. This module enforces that policy by walking the abstract
syntax tree of every statically declared import in the core package, including
imports nested inside functions and conditional blocks. It never imports or
executes the files it inspects, requires no network access, and is
deterministic.

Known limitation: a third-party distribution whose top-level name collides
with a standard-library module cannot be told apart from the standard library
by name alone.

The policy is fixed to the minimum supported interpreter (CPython 3.12): a
module that exists only in a newer interpreter is rejected even when the suite
runs on a newer one. The accepted standard-library names are therefore the
frozen snapshot ``_STDLIB_MODULE_NAMES_3_12`` below, not the running
interpreter's ``sys.stdlib_module_names``.
"""

from __future__ import annotations

import ast
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

CORE_PACKAGE = "greenhouses.core"
REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
SOURCE_ROOT = REPOSITORY_ROOT / "src"
CORE_DIRECTORY = SOURCE_ROOT / "greenhouses" / "core"
FIXTURE_ROOT = Path(__file__).resolve().parent / "fixtures"

# ``sys.stdlib_module_names`` as reported by the minimum supported interpreter
# (CPython 3.12). Freezing it keeps the policy stable when the suite runs on a
# newer interpreter, whose ``sys.stdlib_module_names`` lists extra modules.
_STDLIB_MODULE_NAMES_3_12 = frozenset(
    """
    __future__ _abc _aix_support _ast _asyncio _bisect _blake2 _bz2 _codecs _codecs_cn
    _codecs_hk _codecs_iso2022 _codecs_jp _codecs_kr _codecs_tw _collections _collections_abc
    _compat_pickle _compression _contextvars _crypt _csv _ctypes _curses _curses_panel _datetime
    _dbm _decimal _elementtree _frozen_importlib _frozen_importlib_external _functools _gdbm
    _hashlib _heapq _imp _io _json _locale _lsprof _lzma _markupbase _md5 _msi _multibytecodec
    _multiprocessing _opcode _operator _osx_support _overlapped _pickle _posixshmem
    _posixsubprocess _py_abc _pydatetime _pydecimal _pyio _pylong _queue _random _scproxy _sha1
    _sha2 _sha3 _signal _sitebuiltins _socket _sqlite3 _sre _ssl _stat _statistics _string
    _strptime _struct _symtable _thread _threading_local _tkinter _tokenize _tracemalloc _typing
    _uuid _warnings _weakref _weakrefset _winapi _wmi _zoneinfo abc aifc antigravity argparse
    array ast asyncio atexit audioop base64 bdb binascii bisect builtins bz2 cProfile calendar
    cgi cgitb chunk cmath cmd code codecs codeop collections colorsys compileall concurrent
    configparser contextlib contextvars copy copyreg crypt csv ctypes curses dataclasses
    datetime dbm decimal difflib dis doctest email encodings ensurepip enum errno faulthandler
    fcntl filecmp fileinput fnmatch fractions ftplib functools gc genericpath getopt getpass
    gettext glob graphlib grp gzip hashlib heapq hmac html http idlelib imaplib imghdr importlib
    inspect io ipaddress itertools json keyword lib2to3 linecache locale logging lzma mailbox
    mailcap marshal math mimetypes mmap modulefinder msilib msvcrt multiprocessing netrc nis
    nntplib nt ntpath nturl2path numbers opcode operator optparse os ossaudiodev pathlib pdb
    pickle pickletools pipes pkgutil platform plistlib poplib posix posixpath pprint profile
    pstats pty pwd py_compile pyclbr pydoc pydoc_data pyexpat queue quopri random re readline
    reprlib resource rlcompleter runpy sched secrets select selectors shelve shlex shutil signal
    site smtplib sndhdr socket socketserver spwd sqlite3 sre_compile sre_constants sre_parse ssl
    stat statistics string stringprep struct subprocess sunau symtable sys sysconfig syslog
    tabnanny tarfile telnetlib tempfile termios textwrap this threading time timeit tkinter
    token tokenize tomllib trace traceback tracemalloc tty turtle turtledemo types typing
    unicodedata unittest urllib uu uuid venv warnings wave weakref webbrowser winreg winsound
    wsgiref xdrlib xml xmlrpc zipapp zipfile zipimport zlib zoneinfo
    """.split()
)


class BoundaryViolation(Exception):
    """A file in the ``greenhouses.core`` boundary declares a forbidden import."""


def _is_permitted(absolute_name: str) -> bool:
    """Return whether an absolute dotted module name is allowed in core."""
    parts = absolute_name.split(".")
    if parts[0] == "greenhouses":
        return len(parts) >= 2 and parts[1] == "core"
    return parts[0] in _STDLIB_MODULE_NAMES_3_12


def _resolve_relative(package: str, level: int, module: str | None) -> str:
    """Resolve a relative import to an absolute dotted module name."""
    parts = package.split(".") if package else []
    # One leading dot is the current package; each extra dot moves up one.
    remaining = len(parts) - (level - 1)
    if remaining <= 0:
        return ""
    resolved = parts[:remaining]
    if module:
        resolved += module.split(".")
    return ".".join(resolved)


def _iter_imports(tree: ast.AST, package: str) -> Iterator[tuple[str, int]]:
    """Yield ``(absolute_module_name, line_number)`` for every import in ``tree``."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name, node.lineno
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                yield _resolve_relative(package, node.level, node.module), node.lineno
            else:
                yield node.module or "", node.lineno


def check_tree(tree: ast.AST, *, filename: str, package: str = CORE_PACKAGE) -> None:
    """Fail if ``tree`` contains an import forbidden by the core policy."""
    violations = [
        (name, lineno) for name, lineno in _iter_imports(tree, package) if not _is_permitted(name)
    ]
    if violations:
        detail = ", ".join(f"line {lineno}: {name!r}" for name, lineno in violations)
        raise BoundaryViolation(f"{filename} imports forbidden module(s): {detail}")


def check_source(source: str, *, filename: str, package: str = CORE_PACKAGE) -> None:
    """Parse ``source`` and check its imports, failing closed on a syntax error."""
    try:
        tree = ast.parse(source, filename=filename)
    except SyntaxError as error:
        raise BoundaryViolation(f"{filename} cannot be parsed: {error}") from error
    check_tree(tree, filename=filename, package=package)


def _package_for(directory: Path, path: Path, package: str) -> str:
    relative_parent = path.relative_to(directory).parent
    return ".".join([package, *relative_parent.parts])


def check_core(directory: Path = CORE_DIRECTORY, *, package: str = CORE_PACKAGE) -> list[Path]:
    """Check every module under ``directory``, failing closed when it is missing."""
    if not directory.is_dir():
        raise BoundaryViolation(f"{directory} is missing; cannot verify the core boundary")
    files = sorted(directory.rglob("*.py"))
    for path in files:
        check_source(
            path.read_text(encoding="utf-8"),
            filename=str(path),
            package=_package_for(directory, path, package),
        )
    return files


def _fixture_files(kind: str) -> list[Path]:
    return sorted((FIXTURE_ROOT / kind).glob("*.py"))


def test_core_directory_exists() -> None:
    assert CORE_DIRECTORY.is_dir()


def test_core_namespace_module_is_documented() -> None:
    module = CORE_DIRECTORY / "__init__.py"
    assert module.is_file()
    assert ast.get_docstring(ast.parse(module.read_text(encoding="utf-8")))


def test_core_imports_obey_the_boundary() -> None:
    check_core()


@pytest.mark.parametrize("fixture", _fixture_files("negative"), ids=lambda path: path.stem)
def test_negative_fixture_is_rejected(fixture: Path) -> None:
    with pytest.raises(BoundaryViolation) as error:
        check_source(
            fixture.read_text(encoding="utf-8"), filename=fixture.name, package=CORE_PACKAGE
        )
    assert fixture.name in str(error.value)


@pytest.mark.parametrize("fixture", _fixture_files("positive"), ids=lambda path: path.stem)
def test_positive_fixture_is_accepted(fixture: Path) -> None:
    check_source(fixture.read_text(encoding="utf-8"), filename=fixture.name, package=CORE_PACKAGE)


def test_missing_core_directory_fails_closed(tmp_path: Path) -> None:
    with pytest.raises(BoundaryViolation):
        check_core(tmp_path / "absent")


def test_unparseable_core_file_fails_closed(tmp_path: Path) -> None:
    core = tmp_path / "core"
    core.mkdir()
    (core / "broken.py").write_text("def broken(\n", encoding="utf-8")
    with pytest.raises(BoundaryViolation):
        check_core(core)


def test_relative_import_that_escapes_core_is_rejected() -> None:
    with pytest.raises(BoundaryViolation):
        check_source("from ... import infrastructure\n", filename="escape.py")


@pytest.mark.skipif(sys.version_info[:2] == (3, 12), reason="no newer stdlib modules here")
def test_newer_only_standard_library_module_is_rejected() -> None:
    newer_only = sorted(frozenset(sys.stdlib_module_names) - _STDLIB_MODULE_NAMES_3_12)
    assert newer_only, "expected this interpreter to add standard-library modules"
    with pytest.raises(BoundaryViolation):
        check_source(f"import {newer_only[0]}\n", filename="newer.py")


@pytest.mark.skipif(
    sys.version_info[:2] != (3, 12),
    reason="the snapshot is authoritative on the minimum interpreter",
)
def test_snapshot_matches_minimum_interpreter() -> None:
    assert _STDLIB_MODULE_NAMES_3_12 == frozenset(sys.stdlib_module_names)
