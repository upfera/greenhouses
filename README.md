# Greenhouses

Greenhouses is an installable, self-hosted platform for building and operating
software automations.

## Why

Automating real work with AI agents fails in predictable ways: agents hold
credentials they should not, take consequential actions nobody validates, and
produce results that cannot be trusted without independent review. Greenhouses
addresses this with one rule:

> Execution and authority are separate.

Agents perform work in isolated execution environments and return structured
results. A trusted supervisor independently validates those results against
current external state and policy, and it alone owns authorization,
credentials, and consequential external side effects.

The first application is a **software factory**: triage, development, review,
and project coordination. Other automation domains may follow.

GitHub and OpenHands are initial integrations, not product dependencies. The
core is provider- and executor-neutral: providers, executors, hosts, state
stores, and deployment targets are replaceable integrations behind boundaries
the core does not depend on.

## Status

This repository is at the bootstrap stage. `docs/architecture.md` separates what
exists today from what is planned.

**Implemented**

- The `greenhouses` distribution (version 0.1.0), `src/` layout, no runtime
  requirements.
- The `greenhouses.core` namespace and a static import-boundary check that
  keeps core independent of infrastructure.
- CI gates for dependency sync, formatting, linting, type checking, tests,
  coverage, and the SonarCloud Quality Gate.

**Planned**

Everything else, including the software-factory agents, the trusted supervisor,
provider and executor integrations, and durable state. Planned work is
described as planned, never as existing.

## Development

Requirements: [uv](https://docs.astral.sh/uv/) 0.13.0 or newer. The Python
interpreter pinned in `.python-version` (3.12) is installed automatically.

Synchronize the locked development environment:

```bash
uv sync --locked --group test --no-build
```

Run the canonical test command; it is the command CI runs and it writes
`coverage.xml`:

```bash
uv run --locked --group test --no-build pytest
```

Lint, format, and type checks:

```bash
uv run --locked --group test --no-build ruff check .
uv run --locked --group test --no-build ruff format --check .
uv run --locked --group test --no-build mypy src
```

`uv.lock` is committed and no command may modify it. Contributors follow
`AGENTS.md`.

## Continuous integration

CI runs on pushes to `main` and on pull requests. It synchronizes dependencies
from the committed lockfile, then runs Ruff, `mypy`, the test suite with
coverage, and the SonarCloud analysis, whose Quality Gate blocks the workflow.
The coverage report produced on Python 3.12 is uploaded and consumed once by a
separate Sonar job. For pull requests from forks or Dependabot, where
`SONAR_TOKEN` is unavailable, the scan step is explicitly skipped and the
change is verified by a maintainer instead.
