"""Command-line entry point: ``python -m greenhouses run``."""

from __future__ import annotations

import sys

from greenhouses.cli import main

if __name__ == "__main__":  # pragma: no cover - the interpreter runs this as a program
    raise SystemExit(main(sys.argv[1:]))
