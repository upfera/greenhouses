# AGENTS.md

Instructions for AI coding agents and automation working in this repository. Humans: see the
organization's [CONTRIBUTING.md](https://github.com/upfera/.github/blob/main/CONTRIBUTING.md).

## Workflow

- Work from an issue. Branch from `main`; never commit directly to `main`.
- One focused change per pull request.
- Pull request titles and commit messages follow [Conventional Commits](https://www.conventionalcommits.org/).
- Pull requests are squash-merged; the pull request title becomes the commit message.
- Findings that fall outside an issue's scope go to Follow-ups, not into the change.

## Commits

- Commits are signed and authored by the configured git identity. Do not change `user.name` or
  `user.email`, and do not invent an identity.
- Do not add `Co-authored-by` or `Signed-off-by` trailers, or any other attribution lines.

## Quality

- Run the project's build, tests and linters before opening a pull request, and say what you ran.
- Never weaken a test or a gate to make a change pass; report verification honestly.
- Keep the smallest implementation that satisfies the issue. Add no runtime dependency without a
  justification.
- Written rules that can be mechanical are mechanical: a boundary kept only in prose decays with
  the first change that crosses it.
- Update documentation together with the code it describes.
- Tests must be deterministic and must not use the network.
- Every `# noqa` and `# type: ignore` carries a reason.
- `src/greenhouses` holds full statement and branch coverage, and every `# pragma: no cover`
  carries a reason on the same line.
- Never commit secrets or credentials. Local configuration belongs in `.env`, which is ignored.

## Project commands

- Setup: `uv sync --locked`
- Build: `uv build`
- Test: `uv run --locked --group test --no-build pytest`
- Lint/format: `uv run --locked --group lint ruff check`
- Format check: `uv run --locked --group lint ruff format --check`
- Types: `uv run --locked --group lint --group test mypy --strict src tests`

The `tests/**` path ignores the bandit `S101` rule, because pytest assertions are the point of a
test suite. Everything else in the selected Ruff rule set applies everywhere.

## Core boundary

`greenhouses.core` may import only the standard library and `greenhouses.core` itself.
`tests/test_core_boundary.py` enforces this over the real source files through the shared walker in
`tests/architecture.py`, without ever executing the code it inspects and without looking inside
string literals. The rules are a closed list:

1. **Static imports.** Every `import` and `from ... import`, including those nested in functions or
   conditional blocks and wildcard imports. The standard library is recognised by top-level module
   name with `sys.stdlib_module_names`; relative imports are resolved, and any that leave
   `greenhouses.core` are rejected.
2. **Import machinery.** Importing `importlib` (any submodule) or `builtins`, in any form, is
   rejected even though both are standard library.
3. **Dynamic-import names.** The identifiers and attribute names `__import__`, `__builtins__`,
   `import_module`, `modules`, `eval` and `exec` are rejected wherever they appear.

A failure names the source file, the line and the offending construct, and every violation in a
file is reported rather than only the first. Every route outside these three rules is deliberately
left unchecked; the list is closed on purpose, and a reviewer must not request changes for routes
outside it.

## Architecture

`tests/architecture.py` shares the AST walk, relative-import resolution and violation message with
the architecture tests. Over the whole of `src/greenhouses` those tests enforce a closed list: the
area import table (each role may reach the core and the shared `greenhouses.runtime` role
plumbing, each adapter may reach the core and the effect owners, the composition root
`greenhouses.cli`/`greenhouses.catalogue`/`greenhouses.__main__` may reach any area, and a module
in an area the table does not name is rejected); the public face of an area (itself or a
subpackage, never a module file inside it); the dynamic-import rules above; one owner per effect
(only `greenhouses.adapters.http` for HTTP and `greenhouses.adapters.process` for processes,
including a wildcard `from os import *` that would name a process function without naming it, a
`from ... import` that binds a `create_subprocess_exec`/`create_subprocess_shell` helper, and an
`os` module rebound to a local name); and the 600-line module limit. `pyproject.toml` declares the
Ruff complexity and pylint limits explicitly, and a test asserts them.

## More context

Longer agent-facing material (specs, decisions, prompts, skills) lives in [`.ai/`](.ai/).
