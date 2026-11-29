# Architecture

Status: partial. This architecture grows with the issues that implement each layer.

## Package structure

```
src/greenhouses/
    __init__.py          # distribution version
    cli/                 # public entry point: the greenhouses command
    core/                # domain logic, standard library only
        domain/
            revision.py  # compute_revision, the only place a revision is computed
```

## Dependency direction

Dependencies point inwards, towards `core`, which depends on nothing outside itself and the
standard library:

- `core` depends on nothing in `runtime/`, `roles/`, `cli/`, `profiles/`, any provider or
  infrastructure.
- `cli` and `profiles` resolve user configuration from environment variables and configuration
  files; the CLI's only other environment access is the standard library locale lookup for messages.
- `runtime` operations may access the filesystem and external systems, through explicit interfaces.
- Providers and catalogue code depend on `core`; provider-specific behaviour does not leak back into
  `core`.

## Implemented

- The installable `greenhouses` command with `--version`, `--help` and no-argument usage.
- `greenhouses.core.domain.revision.compute_revision`, the sole revision computation.

## Planned

- A runtime for supervised automations: execution in isolation, then validation and external effects
  through a trusted supervisor. Not implemented here.
- The software factory as the first catalogue entry of that runtime. Not implemented here.
- `roles`, `profiles` and provider adapters. Not implemented here.

Nothing above the "Implemented" heading exists yet.

## Installation

Installation from a clone only. The installed command points at the checkout; network installation
and tagged releases come with the first tag.
