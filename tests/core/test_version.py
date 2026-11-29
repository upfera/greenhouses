"""The installed distribution and the package must agree on the version."""

import importlib.metadata

import greenhouses


def test_version_matches_installed_metadata() -> None:
    # Must fail, not skip, when metadata is missing: a missing install is a broken setup.
    installed = importlib.metadata.version("greenhouses")
    assert greenhouses.__version__ == installed
