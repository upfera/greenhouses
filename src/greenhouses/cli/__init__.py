"""Command-line entry point for the greenhouses package."""

import argparse
import sys
from typing import NoReturn

from greenhouses import __version__


class _ParserExit(Exception):
    """Report that the argument parser asked to terminate the process."""

    def __init__(self, status: int) -> None:
        super().__init__(status)
        self.status = status


class _ArgumentParser(argparse.ArgumentParser):
    """Argument parser that reports its exit instead of terminating."""

    def exit(self, status: int = 0, message: str | None = None) -> NoReturn:
        if message:
            self._print_message(message, sys.stderr)
        raise _ParserExit(status)


def _build_parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(prog="greenhouses")
    parser.add_argument("--version", action="version", version=__version__)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the greenhouses command and return its exit status."""
    parser = _build_parser()
    try:
        parser.parse_args(argv)
    except _ParserExit as exc:
        return exc.status
    parser.print_help()
    return 0
