# Project memory: greenhouses

Vendor-neutral platform for supervised automations. Python >=3.12, managed by `uv`
(pinned in CI at 0.13.7). Repo `upfera/greenhouses`.

## Layout & boundaries

- `greenhouses.core` — decisions only; imports the standard library + itself, and
  a mechanical test (`tests/test_core_boundary.py`) enforces it. Holds domain types,
  the closed transition table (`core/states.py`), outcome mapping, artifact parser,
  ports (`typing.Protocol`) and `revision_of`.
- `greenhouses.runtime` — the run lifecycle walk; may import only `greenhouses.core`.
- `greenhouses.fakes` — in-memory ports + `echo` role + fixed offline sample.
- `greenhouses.cli` — composition root (`greenhouses run`), may reach any area.
- `greenhouses.core.revisions` is the **only** module under `src/greenhouses` that
  imports `hashlib`; asserted by `tests/test_core_vocabulary.py`.
- One owner per effect: HTTP only in `greenhouses.adapters.http`, processes only in
  `greenhouses.adapters.process` (enforced by `tests/test_architecture_effects.py`).

## Commands / gates

- Test (canonical): `uv run --locked --group test --no-build pytest`
  — requires **100%** statement+branch coverage of `src/greenhouses`, writes `coverage.xml`.
- Lint: `uv run --locked --group lint ruff check`
- Format: `uv run --locked --group lint ruff format --check`
- Types: `uv run --locked --group lint --group test mypy --strict src tests`
- Build: `uv build`
- No module under `src/` or `tests/` may exceed **600 lines** (test enforces this,
  plus the Ruff/pylint limits in `pyproject.toml`). Watch test-file size when adding tests.

## Conventions (from AGENTS.md)

- Conventional Commits; PR titles become squash-merge commit messages.
- **No** `Co-authored-by` / `Signed-off-by` / attribution trailers; don't invent a
  git identity. Configured identity is `greenhouses-developer[bot]`.
- Every `# noqa` / `# type: ignore` needs a reason; every `# pragma: no cover` needs a
  same-line reason. Coverage exclusion list in `pyproject.toml` is closed.
- Tests must be deterministic and must not use the network.

## Run lifecycle (issue #7 / PR #8)

- 11 states in `RunState`; one transition table: each state → successor or `finalized`;
  `finalized` is a sink. `advance` is the only mover.
- Run id == trigger idempotency key. Runtime claims the id **atomically** in the
  run-state store (`claim`), returns any recorded finalization, and `release`s the
  claim when the run is over. Concurrent duplicate → `ConcurrentRunError` → `failed`
  with no execution.
- Publishing is **idempotent per run id** (`Publisher.publish(run_id, item, artifact)`),
  so a completion whose record was lost can be retried without repeating the side effect.
- Freshness: at resolve, `item.revision` must equal `revision_of(item.content)` (else
  `stale`), and a scan's recomputed key must match the trigger key (else `stale`).
- A work-item source `read` failure leaves no record; every other step failure is
  recorded `finalized` with the mapped outcome and only the error's type name.
