"""Own decision-card row helpers."""

from __future__ import annotations

import logging

from aiohttp import web

logger = logging.getLogger(__name__)


def _bg_shared_backend(request: web.Request) -> str | None:
    """The shared background runtime's backend, as a chat slot reports it. Never raises.

    Blocking: the backend is read from config. An unknown backend or a backend with
    no shared runtime reports ``None`` so a chat cannot be offered a lane the runner
    will refuse.
    """
    try:
        from kiro_crew.acp_backends import backend_to_stored
        from kiro_crew.decisions import impl_llm
        from kiro_crew.llm_helpers import _background_spawn_backend

        sessions = request.app["state"].sessions
        backend = _background_spawn_backend(sessions)
        if not isinstance(backend, str) or not impl_llm.has_shared_runtime(sessions):
            return None
        return backend_to_stored(backend)
    except Exception:
        logger.debug("decisions: background runtime backend unreadable; reporting none")
        return None


def _session_in_sample(request: web.Request, slot_key: str | None) -> bool:
    """Whether the named slot's effective session is in the sample. Never raises.

    The slot lookup uses the dashboard state's existing non-creating resolver, and
    ``effective_session_key`` remains the one owner of which session the slot's turns
    use. ``gate.in_bucket`` remains the one owner of the hash rule. An absent or
    unknown slot, or an unreadable config, fails closed because no chat session can
    claim the answer. Called from the consent GET's worker thread, so the config read
    cannot block the event loop.
    """
    if not slot_key:
        return False
    try:
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.dashboard.chat_utils import effective_session_key
        from kiro_crew.decisions import gate

        slot = request.app["state"].get_slot(slot_key)
        if slot is None:
            return False
        decisions = getattr(KiroCrewConfig.load(), "decisions", None)
        return decisions is not None and gate.in_bucket(
            effective_session_key(slot), getattr(decisions, "bucket", 0)
        )
    except Exception:
        logger.debug("decisions: sampled slot unreadable; reporting outside sample")
        return False


def _route_row_denied(name: str, lane: str) -> bool:
    """Whether governance denies the route row's resolved targets."""
    from kiro_crew.decisions import gate as _gate

    return _gate._targets_denied(
        None,
        None,
        name,
        _gate.lane_model(None, lane=lane, point=name),
        lane,
        audit=False,
    )


def _route_lane_sends(
    name: str,
    lane: str,
    state: dict,
    *,
    denied: bool,
    llm_denied: bool,
) -> bool:
    """Whether the gate's config-derived refusals let *name* send on *lane* now.

    No SEL row; never raises. A new governance or lane refusal outside
    ``_keystone_holds`` and ``_targets_denied`` needs a line here.
    """
    from kiro_crew.decisions import gate as _gate

    try:
        ok = (
            not llm_denied and _gate.owner_switch_on(None, state)
            if lane == _gate.LANE_LLM
            else not denied and _gate._keystone_holds(None, state, name)[0]
        )
        return ok and not _route_row_denied(name, lane)
    except Exception:
        return False
