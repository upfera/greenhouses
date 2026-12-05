"""Pure domain foundation for Greenhouses.

This package holds domain logic and must remain independent of
infrastructure. Imports are limited to the Python standard library and
``greenhouses.core`` itself; third-party packages and every other
``greenhouses`` namespace are forbidden. The policy is enforced statically by
the boundary test in ``tests/test_core_boundary.py``.

It deliberately contains no functionality yet: the namespace and its
enforcement exist before the first module so that the first module cannot be
written outside the rule.
"""
