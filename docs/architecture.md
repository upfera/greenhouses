# Architecture

Status: partial. This document grows with the tasks that implement each layer.

## Principles

Greenhouses separates execution from authority. The following principles are
established by the bootstrap task and remain binding as the platform grows.

- **Execution and trusted supervision are separate responsibilities.** Agents
  work in isolated execution environments; a supervisor owns the decisions
  that follow.
- **Agents return results but do not own finalization authority.** An agent's
  output is a proposal, never a completed external side effect.
- **The supervisor independently validates results before external side
  effects.** Validation is against current external state and policy, not
  against the agent's own report.
- **Credentials and authorization belong to trusted infrastructure, not to
  agents by default.** An agent receives neither unless explicitly and
  minimally granted.
- **Core domain logic is pure and infrastructure-independent.** The
  `greenhouses.core` package depends only on the Python standard library and
  on itself.
- **Providers, executors, hosts, state stores, and deployment targets are
  replaceable integrations.** GitHub and OpenHands are initial integrations,
  not dependencies of the core.
- **Unknown or unavailable capabilities must fail closed.** Absent information
  is never treated as permission or success.
- **Abstractions must be justified by real boundaries and implementation
  requirements.** No speculative ports, adapters, or registries.

## Layers

The core is the pure domain foundation. Infrastructure — integrations with
concrete providers, executors, hosts, and stores — depends on the core, never
the other way around. `greenhouses.core` must not encode provider-, executor-,
host-, or vendor-specific concepts, must not resolve environment variables,
secrets, or external configuration, and its roles describe responsibilities,
not provider identities.

The boundary is enforced statically by a test: imports inside
`greenhouses.core` are limited to the standard library and `greenhouses.core`
itself, and importing a forbidden third-party package or another
`greenhouses` namespace fails the suite. The check inspects all statically
declared imports, including imports nested inside functions and conditional
blocks, and fails closed. It is an architectural dependency check, not a
sandbox: it does not constrain dynamic or malicious code.

## Implemented

- The `greenhouses` distribution, version 0.1.0, with a `src/` layout and no
  runtime requirements.
- The `greenhouses.core` namespace, which currently carries only its
  documented `__init__.py`, and the static import-boundary checker.
- CI quality gates: dependency sync from the committed lockfile, Ruff lint and
  format checks, `mypy src`, the test suite with coverage, and the blocking
  SonarCloud Quality Gate.

## Planned

Not implemented yet; each belongs to its own task:

- The software-factory application: triage, development, review, and project
  coordination.
- The trusted supervisor and its validation and authorization responsibilities.
- Provider and executor integrations (including GitHub and OpenHands), hosts,
  state stores, and deployment targets.
- Durable state, scheduling, and result-artifact contracts.

Nothing is described as existing unless a test or a command in this repository
exercises it.
