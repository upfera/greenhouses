# AGENTS.md

Instructions for AI coding agents and automation working in this repository. Humans: see the
organization's [CONTRIBUTING.md](https://github.com/upfera/.github/blob/main/CONTRIBUTING.md).

## Workflow

- Work from an issue. Branch from `main`; never commit directly to `main`.
- One focused change per pull request, linked with `Closes #N`.
- Pull request titles and commit messages follow [Conventional Commits](https://www.conventionalcommits.org/).
- Pull requests are squash-merged; the PR title becomes the commit message.
- Never force-push to `main`.

## Commits

- Commits are signed and authored by the configured git identity. Do not change `user.name` or `user.email`.
- Do not add `Co-authored-by` or `Signed-off-by` trailers, or any other attribution lines.

## Quality

- Run the project's build, tests, and linters before opening a pull request, and say what you ran in the PR.
- Update documentation together with the code it describes.
- Never commit secrets or credentials. Local configuration belongs in `.env` (ignored); document variables in `.env.example`.

## Project commands

- Build: `uv build`
- Test: `uv run --locked --group test --no-build pytest`
- Lint/format: `uv run --locked --group test --no-build ruff check .` and
  `uv run --locked --group test --no-build ruff format --check .`
- Types: `uv run --locked --group test --no-build mypy src`

## Architecture

- Keep `greenhouses.core` pure and infrastructure-independent.
- No provider-, executor-, host-, or vendor-specific concepts in core.
- Roles describe responsibilities, not provider identities, and never own publishing or other
  external finalization authority.
- No implicit resolution of environment variables, secrets, or external configuration inside core.
- No speculative ports, adapters, registries, plugin systems, or abstractions without a
  demonstrated use case.
- The core import boundary is enforced by `tests/test_core_boundary.py`; keep its negative
  fixtures and fail-closed behaviour intact.

## Testing

- The canonical command is `uv run --locked --group test --no-build pytest`; do not replace it with
  unmanaged pytest or ad-hoc dependency installation.
- Tests are deterministic and require no network access.
- Add regression tests for defects and negative tests for enforced architectural constraints.

## Implementation discipline

- Read the relevant code and documentation before changing it.
- Prefer the smallest implementation that satisfies the task.
- No runtime dependency without concrete justification.
- Never weaken tests or quality gates to make a build pass.
- Report verification results accurately.
- Update documentation when a change alters an established contract.
- Keep `AGENTS.md` to rules that stay valid across future tasks.

## Attribution

The organization template governs attribution and currently forbids `Co-authored-by` and
`Signed-off-by` trailers. Never invent a name or an email address. If the organization policy
changes, this repository follows it.

## More context

Longer agent-facing material (specs, decisions, prompts, skills) lives in [`.ai/`](.ai/).
