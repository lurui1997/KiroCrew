"""A gateway restart resumes the WeChat sync instead of replaying it.

The ``getupdates`` cursor lived only in process memory, so the first poll of
every run sent an empty cursor, which restarts the sync and redelivers messages
the previous run already answered. The transport now saves a checkpoint per
account, owner-only, in the data home's sandbox-masked ``routing`` folder: the
cursor up to which every message finished, plus the ids of later messages that
were already answered. The next run's first poll sends that cursor.
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

import pytest

from kiro_crew.weixin import client as client_mod
from kiro_crew.weixin import gateway as gw
from kiro_crew.weixin.client import ITEM_TEXT
from kiro_crew.weixin.transport import WeixinTransport
from kiro_crew.weixin.transport_dispatch import WeixinDispatcher


def _msg(message_id: int, text: str, sender: str = "userA") -> dict:
    return {
        "from_user_id": sender,
        "message_id": message_id,
        "item_list": [{"type": ITEM_TEXT, "text_item": {"text": text}}],
    }


#: The stand-in iLink: a cursor maps to the messages after it and the next cursor.
#: The default answers an empty cursor with message 9001; a known cursor has nothing new.
_ONE_MESSAGE: dict[str, tuple[list[dict], str]] = {"": ([_msg(9001, "rename report.txt")], "c1")}


class _Sessions:
    """Just enough of the session manager for the dispatcher's session key."""

    def max_generation(self, bucket: str) -> int:
        return -1


def _cfg(dm_scope: str = "per-channel-peer") -> SimpleNamespace:
    return SimpleNamespace(
        agent=SimpleNamespace(approval_mode="auto", default_agent="kirocrew"),
        messaging=SimpleNamespace(dm_scope=dm_scope),
    )


class _ILink:
    """A stand-in iLink client that serves ``_ILink.script``."""

    script: dict[str, tuple[list[dict], str]] = _ONE_MESSAGE
    #: How many first polls end in a client-side timeout (no server answer).
    timeouts = 0

    def __init__(self, **_: Any) -> None:
        self.sent: list[str] = []
        self.polled = asyncio.Event()
        self._handler_tasks: set[asyncio.Task[None]] = set()
        self._poll_task: asyncio.Task[None] | None = None

    async def connect(self) -> None:
        return None

    async def get_updates(self, buf: str) -> dict:
        self.sent.append(buf)
        if len(self.sent) >= 3:
            self.polled.set()
        await asyncio.sleep(0.01)
        if len(self.sent) <= self.timeouts:
            return {"ret": 0, "msgs": [], "get_updates_buf": buf, "_timed_out": True}
        msgs, cursor = self.script.get(buf, ([], buf))
        return {"ret": 0, "msgs": msgs, "get_updates_buf": cursor}

    async def close(self) -> None:
        task, self._poll_task = self._poll_task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


def _life(
    home: str,
    monkeypatch: pytest.MonkeyPatch,
    *,
    slow: str = "",
    until: Callable[[list[str]], bool] = lambda turns: True,
    saved: tuple[str, list[str]] | None = None,
) -> tuple[list[str], list[str]]:
    """One gateway life through ``maybe_start_weixin``: (cursors sent, turns run).

    A message whose text is *slow* starts a turn that never ends, so the life
    ends (as a crash or shutdown would) with that turn still running. The life
    ends once three polls went out, *until* holds for the turns run, and, when
    *saved* is given, the checkpoint on disk reads exactly that.
    """
    turns: list[str] = []

    async def handle_message(self: Any, msg: Any) -> None:
        turns.append(msg.text)
        if msg.text == slow:
            await asyncio.Event().wait()

    monkeypatch.setattr(WeixinDispatcher, "handle_message", handle_message)
    monkeypatch.setattr(gw, "WeixinClient", _ILink)
    monkeypatch.setattr(gw, "_resolve_proxy", lambda: None)
    orch = SimpleNamespace(
        _weixin_enabled=True,
        _weixin_token="tok",
        _weixin_account_id="acct1",
        _weixin_home=home,
        _weixin_allowed_user_ids=["userA", "userB"],
        _approval_mode="auto",
        _cfg=_cfg(),
        sessions=_Sessions(),
        ctx_builder=object(),
        dashboard_state=None,
    )

    async def run() -> list[str]:
        client = await gw.maybe_start_weixin(orch)
        assert client is not None, "the channel must have started"
        await asyncio.wait_for(client.polled.wait(), 10)
        # Absent only on a tree without the checkpoint store (prove.py's mutated
        # run), where there is no write to wait for and the assertions decide.
        store_cls = getattr(client_mod, "SyncCursorStore", None)
        store = store_cls(home) if store_cls is not None and saved is not None else None

        async def settled() -> None:
            while not (
                until(turns)
                and (store is None or await asyncio.to_thread(store.load, "acct1") == saved)
            ):
                await asyncio.sleep(0.01)

        await asyncio.wait_for(settled(), 10)
        await client.close()
        return client.sent

    sent = asyncio.run(run())
    return sent, turns


def _cursor(home: Path) -> str:
    return client_mod.SyncCursorStore(str(home)).load("acct1")[0]


#: A slow turn from one sender, then a quick message from ANOTHER sender.
_SLOW_THEN_OTHER: dict[str, tuple[list[dict], str]] = {
    "": ([_msg(1, "slow job")], "c1"),
    "c1": ([_msg(2, "what time is it", sender="userB")], "c2"),
}


def test_a_restart_resumes_from_the_saved_cursor_and_does_not_replay(tmp_path, monkeypatch) -> None:
    sent1, turns1 = _life(str(tmp_path), monkeypatch, saved=("c1", []))
    assert sent1[:2] == ["", "c1"]
    assert turns1 == ["rename report.txt"]

    sent2, turns2 = _life(str(tmp_path), monkeypatch)
    assert sent2[0] == "c1"
    assert turns2 == []


def test_a_message_whose_turn_had_not_finished_comes_back_after_a_restart(
    tmp_path, monkeypatch
) -> None:
    """A crash while a turn is still running (an attachment download, say) does not lose it."""
    sent1, turns1 = _life(str(tmp_path), monkeypatch, slow="rename report.txt")
    assert turns1 == ["rename report.txt"]
    # The live cursor moved on to c1, but the checkpoint did not pass the running turn.
    assert "c1" in sent1
    assert _cursor(tmp_path) == ""

    sent2, turns2 = _life(str(tmp_path), monkeypatch, saved=("c1", []))
    assert sent2[0] == ""
    assert turns2 == ["rename report.txt"]


def test_an_answered_message_behind_a_running_turn_does_not_run_twice(
    tmp_path, monkeypatch
) -> None:
    """The checkpoint waits on the running turn; the later, answered message is kept by id."""
    monkeypatch.setattr(_ILink, "script", _SLOW_THEN_OTHER)
    _, turns1 = _life(str(tmp_path), monkeypatch, slow="slow job", saved=("", ["2"]))
    assert turns1 == ["slow job", "what time is it"]

    # iLink redelivers both from the checkpoint: only the unfinished one runs.
    sent2, turns2 = _life(str(tmp_path), monkeypatch, saved=("c2", []))
    assert sent2[:3] == ["", "c1", "c2"]
    assert turns2 == ["slow job"]


def test_answered_ids_stay_saved_until_the_checkpoint_passes_them(tmp_path, monkeypatch) -> None:
    """A second crash, before the replayed turn finishes, still skips the answered message."""
    monkeypatch.setattr(_ILink, "script", _SLOW_THEN_OTHER)
    _life(str(tmp_path), monkeypatch, slow="slow job", saved=("", ["2"]))
    _, turns = _life(str(tmp_path), monkeypatch, slow="slow job", until=lambda t: "slow job" in t)
    assert turns == ["slow job"]
    assert client_mod.SyncCursorStore(str(tmp_path)).load("acct1") == ("", ["2"])


def test_a_timed_out_first_poll_keeps_the_restored_answered_ids(tmp_path, monkeypatch) -> None:
    """A poll with no server answer returns the same cursor; it must not drop the saved ids."""
    client_mod.SyncCursorStore(str(tmp_path)).save("acct1", "", ["2"])
    monkeypatch.setattr(_ILink, "script", {})
    monkeypatch.setattr(_ILink, "timeouts", 3)
    sent, turns = _life(str(tmp_path), monkeypatch)
    assert sent[:3] == ["", "", ""]
    assert turns == []
    assert client_mod.SyncCursorStore(str(tmp_path)).load("acct1") == ("", ["2"])


@pytest.mark.parametrize(
    ("dm_scope", "follow_up_sender", "rotate"),
    [
        ("per-channel-peer", "userA", False),
        # Two senders, one session: the second sender's message is steered into
        # the first sender's turn.
        ("unified", "userB", False),
        # An idle or daily reset moves the conversation to a new generation after
        # the turn was queued and before the follow-up arrives.
        ("per-channel-peer", "userA", True),
    ],
)
def test_a_follow_up_steered_into_a_running_turn_is_not_marked_answered(
    tmp_path, monkeypatch, dm_scope, follow_up_sender, rotate
) -> None:
    """Its dispatch returns at once (folded into the turn), but it is done only when the turn is.

    The turn is released only after the follow-up's dispatch returned, and every
    checkpoint written is recorded: none may name the follow-up answered while
    the turn it was folded into still runs.
    """
    monkeypatch.setattr(
        _ILink,
        "script",
        {
            "": ([_msg(1, "slow job")], "c1"),
            "c1": ([_msg(2, "also do this", sender=follow_up_sender)], "c2"),
        },
    )
    writes: list[tuple[str, list[str]]] = []
    real_save = client_mod.SyncCursorStore.save

    def save(self: Any, account_id: str, cursor: str, answered: Any = ()) -> bool:
        writes.append((cursor, list(answered)))
        return real_save(self, account_id, cursor, answered)

    monkeypatch.setattr(client_mod.SyncCursorStore, "save", save)
    gate: dict[str, asyncio.Event] = {}

    async def handle_message(self: Any, msg: Any) -> None:
        if msg.text == "slow job":
            if rotate:
                # What _drive's maybe_rotate does when the idle or daily boundary passed.
                self._conv.bump_gen(msg.user_id)
            await gate["release"].wait()
        else:
            # The follow-up returns while the turn still runs; then the turn ends.
            gate["release"].set()

    monkeypatch.setattr(WeixinDispatcher, "handle_message", handle_message)
    monkeypatch.setattr(gw, "WeixinClient", _ILink)
    monkeypatch.setattr(gw, "_resolve_proxy", lambda: None)
    orch = SimpleNamespace(
        _weixin_enabled=True,
        _weixin_token="tok",
        _weixin_account_id="acct1",
        _weixin_home=str(tmp_path),
        _weixin_allowed_user_ids=["userA", "userB"],
        _approval_mode="auto",
        _cfg=_cfg(dm_scope),
        sessions=_Sessions(),
        ctx_builder=object(),
        dashboard_state=None,
    )
    store = client_mod.SyncCursorStore(str(tmp_path))

    async def run() -> None:
        gate["release"] = asyncio.Event()
        client = await gw.maybe_start_weixin(orch)
        assert client is not None
        await asyncio.wait_for(client.polled.wait(), 10)

        async def settled() -> None:
            while await asyncio.to_thread(store.load, "acct1") != ("c2", []):
                await asyncio.sleep(0.01)

        await asyncio.wait_for(settled(), 10)
        await client.close()

    asyncio.run(run())
    assert ("", ["2"]) not in writes, writes
    assert writes[-1] == ("c2", [])


def _recorded_life(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    script: dict[str, tuple[list[dict], str]],
    handler: Callable[[Any, Any, dict[str, asyncio.Event]], Any],
    final: tuple[str, list[str]],
) -> list[tuple[str, list[str]]]:
    """Run one life with *handler* as the dispatch; return every checkpoint written.

    The life ends once the checkpoint on disk reads *final*, under a deadline, so
    a hang (two dispatches waiting on each other) fails instead of blocking.
    """
    monkeypatch.setattr(_ILink, "script", script)
    writes: list[tuple[str, list[str]]] = []
    real_save = client_mod.SyncCursorStore.save

    def save(self: Any, account_id: str, cursor: str, answered: Any = ()) -> bool:
        writes.append((cursor, list(answered)))
        return real_save(self, account_id, cursor, answered)

    monkeypatch.setattr(client_mod.SyncCursorStore, "save", save)
    gates: dict[str, asyncio.Event] = {}

    async def handle_message(self: Any, msg: Any) -> None:
        await handler(self, msg, gates)

    monkeypatch.setattr(WeixinDispatcher, "handle_message", handle_message)
    monkeypatch.setattr(gw, "WeixinClient", _ILink)
    monkeypatch.setattr(gw, "_resolve_proxy", lambda: None)
    orch = SimpleNamespace(
        _weixin_enabled=True,
        _weixin_token="tok",
        _weixin_account_id="acct1",
        _weixin_home=str(tmp_path),
        _weixin_allowed_user_ids=["userA"],
        _approval_mode="auto",
        _cfg=_cfg(),
        sessions=_Sessions(),
        ctx_builder=object(),
        dashboard_state=None,
    )
    store = client_mod.SyncCursorStore(str(tmp_path))

    async def run() -> None:
        for name in ("first", "second"):
            gates[name] = asyncio.Event()
        client = await gw.maybe_start_weixin(orch)
        assert client is not None
        await asyncio.wait_for(client.polled.wait(), 10)

        async def settled() -> None:
            while await asyncio.to_thread(store.load, "acct1") != final:
                await asyncio.sleep(0.01)

        try:
            await asyncio.wait_for(settled(), 10)
        finally:
            await client.close()

    asyncio.run(run())
    return writes


def test_a_caption_steered_into_a_later_text_turn_is_not_marked_answered(
    tmp_path, monkeypatch
) -> None:
    """A picture's caption waits on its download; a text sent meanwhile starts a turn first.

    The caption is then folded into that LATER turn, so it is done only when that
    turn is: no checkpoint may pass it, or name it answered, while the text turn
    still runs.
    """

    async def handler(self: Any, msg: Any, gates: dict[str, asyncio.Event]) -> None:
        if msg.text == "caption":
            await gates["first"].wait()  # the download, finished once the text turn runs
            gates["second"].set()  # steered into the text turn, which then ends
        else:
            gates["first"].set()
            await gates["second"].wait()

    writes = _recorded_life(
        tmp_path,
        monkeypatch,
        {"": ([_msg(1, "caption")], "c1"), "c1": ([_msg(2, "text")], "c2")},
        handler,
        final=("c2", []),
    )
    # c1 is the cursor just past the caption: saving it would drop the caption
    # from a replay while the turn that took it still runs.
    assert all(cursor != "c1" and "1" not in answered for cursor, answered in writes), writes
    assert writes[-1] == ("c2", [])


def test_two_dispatches_of_one_session_that_return_in_turn_do_not_wait_on_each_other(
    tmp_path, monkeypatch
) -> None:
    """Each waits only on dispatches still inside the dispatcher, so both finish."""

    async def handler(self: Any, msg: Any, gates: dict[str, asyncio.Event]) -> None:
        if msg.text == "one":
            await gates["first"].wait()  # returns while "two" is still running
            gates["second"].set()
        else:
            gates["first"].set()
            await gates["second"].wait()  # returns after "one" did, and while it waits

    writes = _recorded_life(
        tmp_path,
        monkeypatch,
        {"": ([_msg(1, "one")], "c1"), "c1": ([_msg(2, "two")], "c2")},
        handler,
        final=("c2", []),
    )
    assert writes[-1] == ("c2", [])


def test_past_the_id_cap_the_oldest_running_turn_is_passed_not_an_id_dropped(
    tmp_path, monkeypatch
) -> None:
    from kiro_crew.weixin import transport as transport_mod

    monkeypatch.setattr(transport_mod, "SYNC_ANSWERED_IDS_CAP", 2, raising=False)
    monkeypatch.setattr(
        _ILink,
        "script",
        {
            "": ([_msg(1, "slow job")], "c1"),
            "c1": ([_msg(2, "two", sender="userB")], "c2"),
            "c2": ([_msg(3, "three", sender="userB")], "c3"),
            "c3": ([_msg(4, "four", sender="userB")], "c4"),
        },
    )
    _, turns = _life(str(tmp_path), monkeypatch, slow="slow job", saved=("c4", []))
    assert turns == ["slow job", "two", "three", "four"]


def test_a_transport_without_a_store_keeps_no_batches(tmp_path) -> None:
    from test_weixin import _make

    t, client, _ = _make(tmp_path)
    client._handler_tasks = set()  # type: ignore[attr-defined]
    polls = [0]

    async def poll(buf: str) -> dict:
        polls[0] += 1
        if polls[0] > 20:
            t._running = False
        return {"ret": 0, "msgs": [], "get_updates_buf": f"c{polls[0]}"}

    client.get_updates = poll  # type: ignore[attr-defined]
    t._running = True
    asyncio.run(t._poll_forever())
    assert t._batches == []


def test_the_checkpoint_lives_in_the_sandbox_masked_routing_folder() -> None:
    """The agent cannot see, delete or rewrite it, so it cannot make the gateway replay."""
    from kiro_crew.config.paths import data_home
    from kiro_crew.sandbox_leaves import _CREW_HIDDEN_LEAVES
    from kiro_crew.security import is_sensitive_path

    home = data_home()
    store = client_mod.SyncCursorStore(str(home))
    assert store.save("acct1", "c9") is True
    (path,) = (home / "routing").glob("weixin-acct1.sync.json")
    assert path.parent.relative_to(home).parts == ("routing",)
    assert "routing" in _CREW_HIDDEN_LEAVES
    # Through the real predicates, and for a temp sibling too: the folder is fenced,
    # not just the file name.
    assert is_sensitive_path(str(path))
    assert is_sensitive_path(str(path.parent / "tmpAB12cdEF.tmp"))


def test_the_cursor_file_is_owner_only(tmp_path) -> None:
    store = client_mod.SyncCursorStore(str(tmp_path))
    # Building the store touches no disk; the first save creates the folder.
    assert not (tmp_path / "routing").exists()
    assert store.load("acct1") == ("", [])
    assert store.save("acct1", "c9", ["7"]) is True
    (path,) = (tmp_path / "routing").glob("*.sync.json")
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "get_updates_buf": "c9",
        "answered_ids": ["7"],
    }
    if sys.platform != "win32":
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


@pytest.mark.parametrize(
    "content", ["not json", "[1]", '{"get_updates_buf": 5}', '{"answered_ids": "x"}']
)
def test_an_unreadable_cursor_file_starts_from_an_empty_cursor(tmp_path, content) -> None:
    store = client_mod.SyncCursorStore(str(tmp_path))
    store.save("acct1", "c1")
    (path,) = (tmp_path / "routing").glob("*.sync.json")
    path.write_text(content, encoding="utf-8")
    assert store.load("acct1") == ("", [])


def test_a_failed_save_is_retried_on_the_next_poll_with_the_same_cursor(
    tmp_path, monkeypatch
) -> None:
    real_write = client_mod.atomic_write
    calls: list[str] = []

    def full_once(*a: Any, **k: Any) -> None:
        calls.append("write")
        if len(calls) == 1:
            raise OSError("disk full")
        real_write(*a, **k)

    monkeypatch.setattr(client_mod, "atomic_write", full_once)
    sent, turns = _life(str(tmp_path), monkeypatch, saved=("c1", []))
    assert sent[:3] == ["", "c1", "c1"]
    assert turns == ["rename report.txt"]
    # A later commit with the same cursor retries the failed write.
    assert len(calls) >= 2
    assert _cursor(tmp_path) == "c1"


def test_the_cursor_is_saved_only_after_the_batch_reached_dispatch(tmp_path, monkeypatch) -> None:
    events: list[str] = []
    real_receive = WeixinTransport.receive
    real_save = client_mod.SyncCursorStore.save

    async def receive(self: Any, raw: Any, **kw: Any) -> None:
        events.append("receive")
        await real_receive(self, raw, **kw)

    def save(self: Any, account_id: str, cursor: str, *a: Any) -> bool:
        events.append(f"save {cursor}")
        return real_save(self, account_id, cursor, *a)

    monkeypatch.setattr(WeixinTransport, "receive", receive)
    monkeypatch.setattr(client_mod.SyncCursorStore, "save", save)
    _life(str(tmp_path), monkeypatch, saved=("c1", []))
    assert events[:2] == ["receive", "save c1"]


def test_the_saved_cursor_is_read_off_the_event_loop(tmp_path, monkeypatch) -> None:
    client_mod.SyncCursorStore(str(tmp_path)).save("acct1", "c1")
    threads: list[threading.Thread] = []
    real_load = client_mod.SyncCursorStore.load

    def load(self: Any, account_id: str) -> tuple[str, list[str]]:
        threads.append(threading.current_thread())
        return real_load(self, account_id)

    monkeypatch.setattr(client_mod.SyncCursorStore, "load", load)
    sent, _ = _life(str(tmp_path), monkeypatch)
    assert sent[0] == "c1"
    assert threads and threading.main_thread() not in threads


@pytest.mark.parametrize(
    "account_id",
    [
        "../outside",
        "../../outside",
        "/abs/outside",
        "sub/outside",
        "sub\\outside",
        "C:outside",
        "..",
    ],
)
def test_an_account_id_cannot_place_the_cursor_file_outside_its_folder(
    tmp_path, account_id
) -> None:
    home = tmp_path / "home"
    store = client_mod.SyncCursorStore(str(home))
    store.save(account_id, "c1")
    folder = (home / "routing").resolve()
    written = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert all(p.resolve().parent == folder for p in written), written
    assert len(written) <= 1


def test_an_ordinary_ilink_account_id_round_trips(tmp_path) -> None:
    store = client_mod.SyncCursorStore(str(tmp_path))
    assert store.save("0a1b2c@im.bot", "c7") is True
    assert client_mod.SyncCursorStore(str(tmp_path)).load("0a1b2c@im.bot") == ("c7", [])


def test_an_empty_account_id_saves_nothing(tmp_path) -> None:
    store = client_mod.SyncCursorStore(str(tmp_path))
    assert store.save("", "c1") is False
    assert store.load("") == ("", [])
    assert not any(p.is_file() for p in tmp_path.rglob("*"))


def test_the_cursor_write_is_locked_to_the_owner_before_it_lands(tmp_path, monkeypatch) -> None:
    from kiro_crew import platform_compat

    locked: list[Path] = []
    real = platform_compat.restrict_to_owner

    def record(path: Any, *a: Any, **k: Any) -> Any:
        locked.append(Path(path))
        return real(path, *a, **k)

    monkeypatch.setattr(platform_compat, "restrict_to_owner", record)
    assert client_mod.SyncCursorStore(str(tmp_path)).save("acct1", "c1") is True
    folder = tmp_path / "routing"
    # The staged temp file, in the same folder, is locked down; it is not the final name.
    assert locked and all(p.parent == folder for p in locked)
    assert list(folder.glob("*.sync.json"))


def test_a_failing_session_key_still_runs_the_message(tmp_path, monkeypatch) -> None:
    """The key only orders follow-ups; a lookup error must not drop the message."""

    def boom(self: Any, user_id: str) -> str:
        raise RuntimeError("no key")

    monkeypatch.setattr(WeixinDispatcher, "_session_key", boom)
    _, turns = _life(str(tmp_path), monkeypatch, saved=("c1", []))
    assert turns == ["rename report.txt"]
