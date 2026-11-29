# Greenhouses

Greenhouses is a vendor-neutral platform for supervised automations. An automation runs in
isolation, a trusted supervisor validates the structured result it produces against the current
state, and only then is any external effect applied. The first catalogue entry is planned to be a
software factory; digests, monitors and reports are expected to share the same runtime.

## Prerequisite

- `uv` 0.13.0 or newer on `PATH`.
- The uv tool binary directory on `PATH`. Print it with:

  ```sh
  uv tool dir --bin
  ```

## Installation

From a clone of this repository:

```sh
./install.sh
```

The installed `greenhouses` command points at this checkout. Moving or removing the repository
breaks the command, and `./install.sh` must be run again from the new location. This is a
maintainer installer, not the distribution model for users.

## Usage

```sh
greenhouses --version
greenhouses --help
```

## Development

Run every command from the repository root:

```sh
uv sync --locked --group test --no-build
uv run --locked --group test --no-build ruff check .
uv run --locked --group test --no-build ruff format --check .
uv run --locked --group test --no-build mypy src
uv run --locked --group test --no-build pytest --cov --cov-report=xml
```

Tests run only through `uv run --locked --group test --no-build pytest`, which synchronises the
project environment and its installed metadata. Running `pytest` outside `uv run` is not supported.

See [AGENTS.md](AGENTS.md) for the conventions and architectural boundaries that apply here.
