"""Settle the stored notes a chat's live ``[OPTIONS:]`` reply mirrors once it is answered.

One wait can reach the Smart notification inbox twice: as the chat's live choice and as
a stored note cut from the same reply (``notifications.inbox.same_wait``). The answer
lands as a live user row in that chat, whichever path sent it (the bell, the chat, the
inbox route, another device or a chat app), or as a follow-up note chip's note, so the
gateway reads the mirrored notes at that point, once, instead of each client doing it.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Sequence
from typing import Any

logger = logging.getLogger(__name__)

_pending: set[asyncio.Task[Any]] = set()


async def acknowledge_then_announce(state: Any, notes: list[dict[str, Any]]) -> bool:
    """Mark *notes* read the way a single Mark read does, and announce it once saved.

    Memory first, then the ordered rewrite, so a Mark unread that lands while the
    write is out is the one the next rewrite keeps. Each read is announced only once
    the file holds it; when the write fails the notes go back to unread in memory and
    that is announced too (``notification_unack``, the frame a Mark unread sends), so
    a tab that saw them read meanwhile (another request's answer, which found them
    already read in memory) ends on the gateway's state, and the caller may try again.
    The order itself (memory, then the write) is the notification writer's own; one
    ordered persist-first operation for every acknowledgment is tracked in the issue
    the pinning test names.
    """
    for note in notes:
        note["acked"] = True
    if not notes:
        return True
    if not await state._rewrite_notifications_async():
        for note in notes:
            note["acked"] = False
            state.broadcast_ws("notification_unack", {"ts": note.get("ts")})
        return False
    for note in notes:
        state.broadcast_ws("notification_ack", {"ts": note.get("ts")})
    return True


def settle_answered(
    state: Any, slot_key: str, reply: Callable[[], tuple[str, Sequence[str]] | None]
) -> None:
    """Read every unread waiting note that mirrors *reply*, the live choice of *slot_key*
    that a row being appended now answers.

    *reply* gives ``(options_ts, options)`` as the slot list offers it (the slot's
    ``_live_choice``), and is called only when an unread waiting note names this chat,
    so the answered reply is the listed one and its labels carry the
    same redaction a stored note's do. It runs whatever Smart notification is set to:
    the setting decides which notes are stamped waiting, and a wait stamped while it
    was on is still answered after it is turned off. Called from the slot's live append,
    before the row is added. Never raises: settling must not cost the message.
    """
    try:
        from kiro_crew.notifications import inbox

        if state is None:
            return
        log = getattr(state, "_notification_log", None) or []
        if not any(
            not note.get("acked")
            and inbox.is_waiting(note)
            and str(note.get("slot") or "") == slot_key
            for note in log
        ):
            return
        live = reply()
        if live is None:
            return
        reply_ts, options = live
        names = {
            note.get("ts")
            for note in log
            if not note.get("acked")
            and inbox.is_waiting(note)
            and inbox.same_wait(note, slot=slot_key, reply_ts=reply_ts, options=list(options))
        }
        if not names:
            return
        loop = asyncio.get_running_loop()
        # Read in memory now and then written, as a single Mark read is, so a Mark
        # unread that arrives later wins.
        notes = [note for note in log if note.get("ts") in names and not note.get("acked")]
        task = loop.create_task(acknowledge_then_announce(state, notes))
        _pending.add(task)
        task.add_done_callback(_pending.discard)
    except RuntimeError:
        return
    except Exception:  # noqa: BLE001 -- settling must never cost the message
        logger.debug("could not settle the notes an answered reply mirrors", exc_info=True)
