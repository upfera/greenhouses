# greenhouses

> **Not yet implemented.** This repository is being built from scratch, one issue
> at a time, and nothing here proves anything about automations yet.

Greenhouses intends to be a vendor-neutral platform for supervised automations.
The work happens in an isolated execution that holds no credential and no power
to publish; a trusted supervisor then re-reads the current state of the outside
world, validates a structured result against it, and only performs the side
effect under its own identity. The decisions live in a core that imports nothing
but the standard library, so that a vendor never leaks into the platform and the
decisions can be trusted even though the work runs somewhere untrusted.

## Status

Only the package skeleton and its quality gates exist: the `greenhouses`
distribution and its `greenhouses.core` subpackage, the test that enforces the
core boundary, and the test, lint, CI and pull-request gates. There is no domain
type, port, adapter, role, configuration or runtime behaviour yet.

## Setup

Requires Python `>=3.12` and uv `>=0.13.0` (`uv` is pinned in CI). No separate
setup step is required: the canonical command below creates the locked
environment on its first run. To synchronise the environment explicitly, run:

```sh
uv sync --locked
```

## Canonical command

```sh
uv run --locked --group test --no-build pytest
```

This runs the tests and writes `coverage.xml` with `relative_files = true`.

The lint gates are:

```sh
uv run --locked --group lint ruff check
uv run --locked --group lint ruff format --check
uv run --locked --group lint --group test mypy --strict src tests
```

## Core boundary

`greenhouses.core` may import only the standard library and `greenhouses.core`
itself. `tests/test_core_boundary.py` enforces this over the real source files
with the `ast` module, without ever executing the code it inspects and without
looking inside string literals. The rules are a closed list:

1. **Static imports.** Every `import` and `from ... import`, including those
   nested in functions or conditional blocks and wildcard imports. The standard
   library is recognised by top-level module name with `sys.stdlib_module_names`;
   relative imports are resolved, and any that leave `greenhouses.core` are
   rejected.
2. **Import machinery.** Importing `importlib` (any submodule) or `builtins`, in
   any form, is rejected even though both are standard library.
3. **Dynamic-import names.** The identifiers and attribute names `__import__`,
   `__builtins__`, `import_module`, `modules`, `eval` and `exec` are rejected
   wherever they appear.

A failure names the source file, the line and the offending construct, and every
violation in a file is reported rather than only the first. Every route outside
these three rules is deliberately left unchecked; the list is closed on purpose.
