"""Whether the pid a run recorded still names the run's own process.

``state.json`` carries, beside ``pid``, the process's identity (``pid_incarnation``) and the
wall-clock instant the pid was written (``pid_recorded_at``). The identity decides: it is
the kernel's start ticks plus the boot UUID, so no wall-clock step changes it and no later
process repeats it. The instant decides only for a record that has no identity.
"""

from __future__ import annotations

import sys
from collections.abc import Callable

from .. import platform_compat


def pid_incarnation(pid: int) -> str | None:
    """The identity to record with *pid*, or None where only its time is recorded.

    Linux only: the restart sweep signals a recorded pid on no other platform, and an
    identity in the record would let it.
    """
    return platform_compat.process_incarnation_id(pid) if sys.platform == "linux" else None


def is_recorded_process(
    state: dict, pid: int, started_by_record_time: Callable[[int, float], bool]
) -> bool:
    """Whether the live *pid* is the process *state* recorded, not a later one on its pid.

    *started_by_record_time* is the manager's ``_is_orphan_process``, asked only when the
    record has no identity (one an earlier version wrote, or whose identity could not be
    read). A recorded identity that cannot be read back now is not confirmed.
    """
    recorded = state.get("pid_incarnation")
    if isinstance(recorded, str) and recorded:
        return platform_compat.process_incarnation_id(pid) == recorded
    # ``started`` is the folder's creation, which can precede the process under load.
    recorded_at = state.get("pid_recorded_at", state.get("started", 0))
    if isinstance(recorded_at, bool) or not isinstance(recorded_at, (int, float)):
        recorded_at = 0.0
    return started_by_record_time(pid, recorded_at)
