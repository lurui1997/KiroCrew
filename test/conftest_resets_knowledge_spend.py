"""Per-test reset of the Sources list's running cost estimates.

Part of ``test/conftest.py``, which imports and re-binds this name so pytest registers
the fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _fresh_spend_estimates():
    """Start every test with no Sources estimate running or remembered.

    ``knowledge_sources._running_estimates`` keeps, per event loop, the latest estimate
    task for each stall key and its results. The task holds its loop, so an entry left
    by one test keeps that test's closed loop, task and fixture results alive for the
    rest of the worker's run. Cleared before and after each test, the second time for
    a test that first loaded the module. Only when loaded, so the floor imports nothing.
    """
    _clear()
    yield
    _clear()


def _clear() -> None:
    handlers = sys.modules.get("kiro_crew.dashboard.handlers.knowledge_sources")
    running = getattr(handlers, "_running_estimates", None)
    if running is not None:
        running.clear()
