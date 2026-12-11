"""The trusted core of the platform.

Decision logic lives here and nowhere else. ``greenhouses.core`` may import only
the standard library and ``greenhouses.core`` itself, so that the core stays
independent of any vendor and its decisions can be trusted even though the work
around it runs somewhere untrusted.

A test (``tests/test_core_boundary.py``) enforces this over the real source
files. It rejects:

1. any static import whose top-level module is not in ``sys.stdlib_module_names``,
   including imports nested in functions or conditional blocks and wildcard
   imports, and any relative import that resolves outside ``greenhouses.core``;
2. any import of ``importlib`` (including submodules) or ``builtins``;
3. the identifiers and attribute names ``__import__``, ``__builtins__``,
   ``import_module``, ``modules``, ``eval`` and ``exec`` wherever they appear.

The list is closed on purpose: it covers these rules only, and every other route
around the boundary is deliberately left unchecked.
"""
