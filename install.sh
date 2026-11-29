#!/bin/sh
#
# Maintainer installer for the greenhouses command.
#
# Installs the command from this checkout as an editable uv tool. This is not the
# end-user installer: the installed command points at this checkout, so moving or
# removing the repository breaks it.
set -eu

case "$0" in
    */*) script_dir=${0%/*} ;;
    *) script_dir=. ;;
esac
repository_root=$(CDPATH= cd -- "$script_dir" && pwd)
cd "$repository_root"

required_uv_version=0.13.0

print_help() {
    cat <<'EOF'
Usage: ./install.sh [--help]

Install the greenhouses command from this checkout as an editable uv tool.

Requires uv and its tool binary directory on PATH.
EOF
}

fail() {
    printf 'install.sh: %s\n' "$1" >&2
    exit 1
}

if [ "$#" -gt 1 ]; then
    print_help >&2
    exit 2
fi

if [ "$#" -eq 1 ]; then
    case "$1" in
        --help)
            print_help
            exit 0
            ;;
        *)
            print_help >&2
            exit 2
            ;;
    esac
fi

if ! command -v uv >/dev/null 2>&1; then
    printf 'install.sh: uv is required but was not found on PATH.\n' >&2
    printf 'install.sh: install uv %s or newer: https://docs.astral.sh/uv/getting-started/installation/\n' \
        "$required_uv_version" >&2
    exit 1
fi

uv_version_output=$(uv --version 2>/dev/null || true)
case "$uv_version_output" in
    "uv "*) uv_version=${uv_version_output#uv } ;;
    *) fail "could not read the uv version from 'uv --version'." ;;
esac
uv_version=${uv_version%% *}

case "$uv_version" in
    [0-9]*) : ;;
    *) fail "could not read the uv version from 'uv --version'." ;;
esac

# Build metadata does not order a version, so ignore it.
uv_release=${uv_version%%+*}

# Anything after the release number is a pre-release, which is refused.
case "$uv_release" in
    *[!0-9.]*)
        fail "uv $uv_release is a pre-release; a stable release of $required_uv_version or newer is required."
        ;;
esac

uv_major=${uv_release%%.*}
uv_minor_rest=${uv_release#*.}
uv_minor=${uv_minor_rest%%.*}

if [ "$uv_major" -eq 0 ] && [ "$uv_minor" -lt 13 ]; then
    fail "uv $uv_version is too old; uv $required_uv_version or newer is required."
fi

uv_binary_dir=$(uv tool dir --bin)

case ":$PATH:" in
    *":$uv_binary_dir:"*) : ;;
    *)
        printf 'install.sh: %s is not on your PATH. Add it to your shell configuration:\n' \
            "$uv_binary_dir" >&2
        printf 'export PATH="%s:$PATH"\n' "$uv_binary_dir" >&2
        exit 1
        ;;
esac

uv tool install --editable --force --no-build .

"$uv_binary_dir/greenhouses" --version
