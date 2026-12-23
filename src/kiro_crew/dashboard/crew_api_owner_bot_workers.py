"""Whether sub-agents or a workflow of one Bot's own chat run: ``running``, ``none`` or
``unknown``.

They can run with no turn in the chat, so ``status`` does not tell. Four places know of
them: the sub-agent manager (Kiro Crew's own, one that waits to start included), the
workflow service, the engine's client (the engine's own sub-agents and Workflow runs,
``acp.raw_sdk_tasks``) and the records of KAS jobs and workflows. One that is known to run
is enough for ``running``. ``none`` is said only when every place could be read in full;
when one could not, or keeps fewer than ran, the answer is ``unknown``. A background shell
command is no sub-agent and is not counted.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger(__name__)

NONE: Final = "none"
RUNNING: Final = "running"
UNKNOWN: Final = "unknown"


async def workers(state: DashboardState, key: str) -> str:
    """What is known of the sub-agents and workflows of the chat session *key*."""
    looks: tuple[Callable[[DashboardState, str], Awaitable[bool | None]], ...] = (
        _sub_agents,
        _workflows,
        _engine_agents,
        _kas_work,
    )
    known = True
    for look in looks:
        try:
            found = await look(state, key)
        except Exception:  # noqa: BLE001 - what cannot be read may be running
            logger.warning("Bot health: the workers of %s cannot be read", key, exc_info=True)
            found = None
        if found:
            return RUNNING
        known = known and found is not None
    return NONE if known else UNKNOWN


async def _sub_agents(state: DashboardState, key: str) -> bool | None:
    runs: Any = state.subagents
    if runs is None:
        return False
    if runs.has_in_memory_pending_work_for(key) or any(
        run.parent_session_key == key for run in runs.running
    ):
        return True
    queued = await runs.queued_count_or_none_async(key)
    return None if queued is None else queued > 0


async def _workflows(state: DashboardState, key: str) -> bool | None:
    service = state.workflow_service
    # None until the runs of the last gateway process are read back, or when that failed.
    return None if service is None else service.registry.has_pending_work_for(key)


async def _engine_agents(state: DashboardState, key: str) -> bool | None:
    from kiro_crew.agent_sdk.drivers.acp_vocab import agents_at_work

    provider = state.sessions.get_provider(key)
    return False if provider is None else agents_at_work(getattr(provider, "client", None))


async def _kas_work(state: DashboardState, key: str) -> bool:
    from kiro_crew.agent_sdk.background_tasks import (
        BACKEND_KAS,
        KIND_SHELL,
        STORE,
        provider_session,
    )
    from kiro_crew.dashboard.kas_workflow_triggers import idle_held_sessions
    from kiro_crew.kas_workflows import router as router_mod

    session_id, _backend = provider_session(state.sessions.get_provider(key))
    if any(t.backend == BACKEND_KAS and t.kind != KIND_SHELL for t in STORE.running(session_id)):
        return True
    router = getattr(router_mod, "_ROUTER", None)
    if router is not None:
        router.rows()  # raises when the runs cannot be read; ``idle_held_sessions`` does not
    return key in idle_held_sessions(state)
