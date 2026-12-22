"""The notification inbox rule: only a note that waits on the person announces itself.

Behind the Smart notification setting ``dashboard.smart_notification`` (Settings >
Notifications, default off). While it is on, ``NotificationCoordinator.deliver`` stamps every note that Do Not
Disturb or a session mute has not already silenced with :data:`INBOX_FIELD`:

- :data:`INBOX_WAITING` when the note waits on the person: the test Do Not Disturb
  uses to let a note through (the producer asked for ``critical``, the channel is
  protected (``system.approval``), the producer marked it ``dnd_exempt``, or the
  user's channel settings made it ``critical``), or the producer marked it
  ``waits_on_person``. A waiting note that is passive only by its channel's default
  is delivered as ``default``, so it announces itself; nothing else about it changes.
- :data:`INBOX_HELD` for every other note. It is stored, and its priority
  becomes ``passive``, which already keeps it out of the sound, the banner, the OS
  toast, Web Push and the unread count; the bridge skips it on the field, since a
  route at floor ``all`` admits passive notes.

With the setting off nothing is stamped. The bus stays policy-free: the field is only
a reserved note key there, so producer ``meta`` cannot set it.

A held note is still stored, so turning the setting off shows it again; while the
setting is on the dashboard lists only waiting notes, and the notification store's
ring evicts a note that does not wait before one that does (:func:`kept_in_ring`).
"""

from __future__ import annotations

from collections.abc import Mapping, MutableMapping, Sequence
from typing import Any

#: The setting that turns the rule on: ``dashboard.smart_notification``, default off.
SETTING_FIELD = "smart_notification"
SETTING_KEY = f"dashboard.{SETTING_FIELD}"

#: The note field the delivery sink stamps, and its two values.
INBOX_FIELD = "inbox"
INBOX_WAITING = "waiting"
INBOX_HELD = "held"
#: The priority a held note had before the rule made it passive. Its alerts read the
#: held ``priority``; what it would have kept reads this one (:func:`expiry_priority`).
HELD_PRIORITY_FIELD = "held_priority"


def _on(cfg: Any) -> bool:
    """Whether *cfg* turns Smart notification on: only an exact ``True`` does."""
    dashboard = getattr(cfg, "dashboard", None)
    return getattr(dashboard, SETTING_FIELD, None) is True


def enabled() -> bool:
    """Whether the Smart notification setting is on, as the serving loop may read it.

    Reads the config watcher's live snapshot only, never the config file: delivery
    runs on the event loop, and a load there would block it. No snapshot and an
    unreadable value read as off, and it never raises.
    """
    try:
        from kiro_crew.config import live

        snapshot = live.snapshot()
        return snapshot is not None and _on(snapshot)
    except Exception:  # noqa: BLE001 -- unreadable reads as off
        return False


def enabled_off_loop() -> bool:
    """:func:`enabled` for a caller off the event loop: the live snapshot when the
    watcher is armed, else the config file. Never raises; unreadable reads as off."""
    try:
        from kiro_crew.config import live

        snapshot = live.snapshot()
        if snapshot is None:
            from kiro_crew.config.loader import KiroCrewConfig

            snapshot = KiroCrewConfig.load()
        return _on(snapshot)
    except Exception:  # noqa: BLE001 -- unreadable reads as off
        return False


def stamp(
    note: MutableMapping[str, Any],
    *,
    urgent: bool,
    dnd_exempt: bool,
    waits_on_person: bool = False,
    passive_by_default: bool = False,
    channel_critical: bool = False,
) -> None:
    """Stamp *note* ``waiting`` or ``held``.

    A note Do Not Disturb or a session mute silenced keeps their mark and its
    priority: it gets only the ``inbox`` field, so one that waits is still listed
    (Do Not Disturb never loses a note) while every interrupt and every unread count
    leaves it out (``counts_unread``).

    *urgent* is the producer's own urgency (``critical`` or a protected channel), read
    before channel settings; *dnd_exempt* and *waits_on_person* are the producer's
    delivery-only flags. The note's ``priority`` is the effective one, after channel
    settings. *passive_by_default* says that priority is ``passive`` only because the
    channel's default is: the producer asked for nothing else and the person set no
    priority for the channel. *channel_critical* says the person raised the note's
    channel to ``critical``: it waits even when a mute then made it passive, so the
    mute keeps its alerts and its count quiet without taking it off the list.
    """
    waits = (
        urgent
        or dnd_exempt
        or waits_on_person
        or channel_critical
        or note.get("priority") == "critical"
    )
    if note.get("silenced"):
        note[INBOX_FIELD] = INBOX_WAITING if waits else INBOX_HELD
        return
    if waits:
        note[INBOX_FIELD] = INBOX_WAITING
        # The one place a waiting note's priority changes: a channel that is quiet by
        # default (a Bot's messages) would keep a note that waits on the person from
        # sounding, showing a banner and pushing, which is the one thing the rule promises it.
        # A priority the person chose for the channel is theirs and is kept.
        if passive_by_default and note.get("priority") == "passive":
            note["priority"] = "default"
        return
    note[HELD_PRIORITY_FIELD] = note.get("priority")
    note["priority"] = "passive"
    note[INBOX_FIELD] = INBOX_HELD


def is_held(note: Any) -> bool:
    """Whether *note* is one the inbox rule held."""
    return isinstance(note, Mapping) and note.get(INBOX_FIELD) == INBOX_HELD


def expiry_priority(note: Mapping[str, Any]) -> Any:
    """The priority that decides whether *note* may expire by its ``ttl``.

    A held note's own priority from before the rule, so holding a note never makes it
    expire when it would have been kept (only passive notes expire), and turning the
    setting off still finds it. Every other note's ``priority``.
    """
    if is_held(note) and HELD_PRIORITY_FIELD in note:
        return note.get(HELD_PRIORITY_FIELD)
    return note.get("priority")


def as_served(notes: Sequence[Any], *, on: bool) -> list[Any]:
    """*notes* as a list read serves them: with Smart notification off, each held note
    carries the priority it had before it was held (``held_priority``), so turning the
    setting off shows and counts it as it was. The stored notes are not changed, so
    turning it on again holds them as before. With it on, *notes* as they are.
    """
    if on:
        return list(notes)
    return [
        # A note produced with no priority was delivered as the default one.
        (
            {**note, "priority": note.get(HELD_PRIORITY_FIELD) or "default"}
            if is_held(note) and HELD_PRIORITY_FIELD in note
            else note
        )
        for note in notes
    ]


def wait_fields(
    *,
    asks_options: Sequence[str] = (),
    kas_ask: str = "",
    reply_ts: str = "",
    offers_choices: bool = False,
) -> dict[str, Any]:
    """The wait-naming keywords for a notify call, only those that carry a value.

    A producer that names no wait makes the call it made before these fields
    existed, as ``dnd_exempt`` and ``waits_on_person`` are stored only when true.
    """
    fields: dict[str, Any] = {
        "asks_options": tuple(asks_options),
        "kas_ask": kas_ask,
        "reply_ts": reply_ts,
        "offers_choices": offers_choices,
    }
    return {key: value for key, value in fields.items() if value}


def asks_options_for(options: Sequence[Any]) -> tuple[str, ...]:
    """The ``asks_options`` a ``send_message`` note names, or none past the bus bounds.

    A note whose choices are past the bounds names none, so it is listed on its own
    rather than folded by a cut list that no live reply offers.
    """
    from kiro_crew.notifications.bus import ASKS_OPTION_CHARS, ASKS_OPTIONS_MAX

    labels = tuple(str(option) for option in options)
    if len(labels) > ASKS_OPTIONS_MAX or any(len(label) > ASKS_OPTION_CHARS for label in labels):
        return ()
    return labels


def counts_unread(note: Mapping[str, Any], *, on: bool) -> bool:
    """Whether *note* counts as unread: the one rule of every server count.

    Not read, not silenced (Do Not Disturb or a mute holds it from every count), and,
    with Smart notification *on*, stamped waiting; off, not passive. The dashboard's
    ``noteCountsUnread`` is the same rule; both read
    ``test/fixtures/inbox_unread_cases.json``.
    """
    if note.get("acked") or note.get("silenced"):
        return False
    if on:
        return is_waiting(note)
    return note.get("priority") != "passive"


def same_wait(note: Any, *, slot: str, reply_ts: str, options: Sequence[str]) -> bool:
    """Whether stored *note* mirrors the live choice of chat *slot*: the reply stamped
    *reply_ts* that offers *options*.

    The one identity of a wait that reaches the inbox twice, as a note and as the
    chat's live ``[OPTIONS:]`` reply: the note's chat plus the reply it was cut from
    (``reply_ts``, stamped by its producer), or, for a ``send_message`` note that
    names no reply, the same choices (``asks_options``). The inbox route and the
    dashboard (``notificationInboxModel.ts``) both read it, so each lists the wait once.
    """
    if not isinstance(note, Mapping) or not slot or str(note.get("slot") or "") != slot:
        return False
    ref = note.get("reply_ts")
    if isinstance(ref, str) and ref:
        return ref == reply_ts
    asked = note.get("asks_options")
    return isinstance(asked, list) and bool(asked) and [str(a) for a in asked] == list(options)


def mirrors_chat_wait(note: Any, *, slot: str) -> bool:
    """Whether stored *note* stands for the wait chat *slot* is listed by with Open chat.

    A KAS workflow step's ask is both a ``system.approval`` note (``kas_ask``) and the
    chat's own needs-input wait, answered in the chat; the note names that ask, so it is
    the same wait. The inbox route and the dashboard both read this rule.
    """
    return (
        isinstance(note, Mapping)
        and bool(slot)
        and str(note.get("slot") or "") == slot
        and isinstance(note.get("kas_ask"), str)
        and bool(note.get("kas_ask"))
    )


def is_waiting(note: Any) -> bool:
    """Whether *note* is one the inbox rule stamped as waiting on the person."""
    return isinstance(note, Mapping) and note.get(INBOX_FIELD) == INBOX_WAITING


def kept_in_ring(notes: Sequence[Any], cap: int, *, on: bool) -> list[int]:
    """The indexes of *notes* (oldest first) a ring of *cap* keeps, in their order.

    With Smart notification *on*, an unread waiting note leaves only once no other
    note is left to go: every other note (held, stored with no ``inbox`` field, or
    waiting and already read) leaves first, oldest first, as with it off. So neither
    a burst of notes that need nothing nor a run of notes marked Done can push out one
    that still waits, and a held note is kept as long as an off ring would keep it,
    which is how turning the setting off shows it again. With it off, the oldest
    note leaves first, whatever it is. The
    dashboard's ring (``ringGone``) keeps the same order; both read
    ``test/fixtures/inbox_ring_cases.json``.
    """
    overflow = len(notes) - cap
    if overflow <= 0:
        return list(range(len(notes)))
    if not on:
        return list(range(overflow, len(notes)))

    def group(index: int) -> int:
        note = notes[index]
        return 1 if is_waiting(note) and not note.get("acked") else 0

    gone = set(sorted(range(len(notes)), key=lambda index: (group(index), index))[:overflow])
    return [index for index in range(len(notes)) if index not in gone]
