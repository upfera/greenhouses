"""Contract checks for the installed ``greenhouses`` distribution."""

from __future__ import annotations

from importlib.metadata import metadata, requires, version

import greenhouses.core


def test_core_namespace_is_importable() -> None:
    assert greenhouses.core.__doc__


def test_distribution_name_and_version() -> None:
    distribution = metadata("greenhouses")
    assert distribution["Name"] == "greenhouses"
    assert version("greenhouses") == "0.1.0"


def test_requires_python_matches_the_minimum_supported_version() -> None:
    assert metadata("greenhouses")["Requires-Python"] == ">=3.12"


def test_distribution_has_no_runtime_requirements() -> None:
    assert not requires("greenhouses")
