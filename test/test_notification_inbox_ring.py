"""The notification store's ring while the Smart notification smart is on.

The store keeps 200 notes. With Smart notification on, a note that does not wait on the
person (stamped ``held``, or stored with no ``inbox`` field) leaves the ring before
any note stamped ``waiting``, in memory, in the file trim, in a rewrite and at load;
only when every note waits does the oldest waiting one leave. With Smart notification off
the oldest note leaves first, whatever it is. Clear all and Mark all read act only
on the notes the dashboard lists: with Smart notification on, the waiting ones.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from real_dashboard_state import settle_notification_writes

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard import state as dashboard_state
from kiro_crew.dashboard.handlers import messaging
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.dashboard.state_parts import notification_log
from kiro_crew.notifications import inbox
from kiro_crew.testing.wait import async_wait_until

CAP = notification_log._MAX_PERSISTED_NOTIFICATIONS


@pytest.fixture(autouse=True)
def _settle_writes():
    yield
    settle_notification_writes()


@pytest.fixture
def home(monkeypatch, tmp_path):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.notifications.settings.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.notifications.dnd.config_dir", lambda: tmp_path)
    return tmp_path


@pytest.fixture
def smart(monkeypatch):
    """Turn Smart notification on or off in the live snapshot every reader of it reads."""

    def _set(on: bool) -> None:
        cfg = KiroCrewConfig()
        cfg.dashboard.smart_notification = on
        monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: cfg)

    return _set


def _state() -> DashboardState:
    return DashboardState(
        sessions=MagicMock(count=0), crons=MagicMock(), lessons=MagicMock(), start_time=0.0
    )


def _row(ts: int, inbox_value: str | None) -> dict[str, Any]:
    row: dict[str, Any] = {"ts": f"{ts:06d}", "kind": "cron", "title": f"n{ts}", "body": "b"}
    if inbox_value is not None:
        row["inbox"] = inbox_value
    return row


class TestKeptInRing:
    def test_smart_notification_on_evicts_what_does_not_wait_first(self):
        notes = [_row(0, "waiting"), _row(1, "held"), _row(2, None), _row(3, "held")]
        assert inbox.kept_in_ring(notes, 2, on=True) == [0, 3]

    def test_smart_notification_on_evicts_the_oldest_waiting_only_when_all_wait(self):
        notes = [_row(0, "waiting"), _row(1, "waiting"), _row(2, "held")]
        assert inbox.kept_in_ring(notes, 1, on=True) == [1]

    def test_smart_notification_off_evicts_the_oldest(self):
        notes = [_row(0, "waiting"), _row(1, "held"), _row(2, "held")]
        assert inbox.kept_in_ring(notes, 2, on=False) == [1, 2]

    def test_a_ring_under_its_cap_keeps_everything(self):
        assert inbox.kept_in_ring([_row(0, "held")], 1, on=True) == [0]

    def test_the_unread_rule_gives_every_case_of_the_shared_table(self):
        """The dashboard's ``noteCountsUnread`` must give the same cases."""

        table = Path(__file__).parent / "fixtures" / "inbox_unread_cases.json"
        for case in json.loads(table.read_text(encoding="utf-8"))["cases"]:
            assert inbox.counts_unread(case["note"], on=case["on"]) is case["unread"], case["name"]

    def test_the_ring_order_gives_every_case_of_the_shared_table(self):
        """The dashboard's ``ringGone`` must give the same cases (``notificationsSlice``)."""

        table = Path(__file__).parent / "fixtures" / "inbox_ring_cases.json"
        for case in json.loads(table.read_text(encoding="utf-8"))["cases"]:
            kept = inbox.kept_in_ring(case["notes"], case["cap"], on=case["on"])
            assert kept == case["kept"], case["name"]


class TestMemoryRing:
    @staticmethod
    def _fill(state: DashboardState) -> None:
        state._deliver_note({"ts": "000000", "kind": "cron", "title": "w", "priority": "critical"})
        for index in range(1, CAP + 5):
            state._deliver_note({"ts": f"{index:06d}", "kind": "cron", "title": f"h{index}"})

    def test_smart_notification_on_keeps_the_oldest_waiting_note(self, home, smart):
        smart(True)
        state = _state()
        self._fill(state)
        log = state._notification_log
        assert len(log) == CAP
        assert log[0]["ts"] == "000000" and log[0]["inbox"] == "waiting"
        assert all(note["inbox"] == "held" for note in log[1:])
        # The held notes left oldest first.
        assert log[1]["ts"] == f"{6:06d}"

    def test_smart_notification_off_evicts_it_as_before(self, home, smart):
        smart(False)
        state = _state()
        self._fill(state)
        assert len(state._notification_log) == CAP
        assert state._notification_log[0]["ts"] == f"{5:06d}"


class TestFile:
    @staticmethod
    def _write(home, rows: list[dict[str, Any]]) -> None:
        path = dashboard_state._notifications_path()
        path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")

    def test_the_load_keeps_a_waiting_note_past_the_cap(self, home, smart):
        smart(True)
        self._write(home, [_row(0, "waiting")] + [_row(i, "held") for i in range(1, CAP + 3)])
        loaded = notification_log._load_notifications()
        assert len(loaded) == CAP
        assert loaded[0]["ts"] == "000000"

    def test_the_load_with_smart_notification_off_drops_it(self, home, smart):
        smart(False)
        self._write(home, [_row(0, "waiting")] + [_row(i, "held") for i in range(1, CAP + 3)])
        loaded = notification_log._load_notifications()
        assert loaded[0]["ts"] != "000000"

    def test_the_boot_load_reads_no_config_file_and_keeps_what_either_rule_keeps(
        self, home, monkeypatch
    ):
        """Before the watcher has a snapshot the load is on the event loop: no config read."""
        monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: None)

        def _refuse(*_a, **_k):
            raise AssertionError("the boot load read the config file")

        monkeypatch.setattr(KiroCrewConfig, "load", classmethod(_refuse))
        self._write(home, [_row(0, "waiting")] + [_row(i, "held") for i in range(1, CAP + 3)])
        loaded = notification_log._load_notifications()
        # The waiting note (the on rule) and the newest CAP (the off rule) are both kept.
        assert loaded[0]["ts"] == "000000" and len(loaded) == CAP + 1

    @pytest.mark.parametrize("on", [False, True])
    def test_the_boot_load_is_held_to_one_rule_once_the_setting_is_known(
        self, home, smart, monkeypatch, on
    ):
        """With the setting off, the log is main's newest CAP again before a request is
        served; with it on, the waiting note stays."""
        self._write(home, [_row(0, "waiting")] + [_row(i, "held") for i in range(1, CAP + 3)])
        with monkeypatch.context() as mp:
            mp.setattr("kiro_crew.config.live.snapshot", lambda: None)
            loaded = notification_log._load_notifications()
        assert len(loaded) == CAP + 1
        smart(on)
        state = _state()
        state._notification_log = loaded
        # What the gateway runs once the config watcher is primed (``config_watch``).
        state._notification_coordinator._trim_held_notes(state)
        assert len(loaded) == CAP
        assert (loaded[0]["ts"] == "000000") is on
        if not on:
            assert [n["ts"] for n in loaded] == [f"{i:06d}" for i in range(3, CAP + 3)]

    @pytest.mark.parametrize("stamp", [None, "held"])
    def test_the_boot_load_of_notes_no_rule_tells_apart_keeps_mains_newest_cap(
        self, home, monkeypatch, stamp
    ):
        """With no waiting note (never stamped, or all held) both rules keep the same
        rows, so the boot load keeps exactly the newest CAP, as it did before."""
        monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: None)
        rows = [_row(i, stamp) for i in range(CAP + 3)]
        self._write(home, rows)
        loaded = [note["ts"] for note in notification_log._load_notifications()]
        assert loaded == [row["ts"] for row in rows[-CAP:]]

    def test_the_rewrite_keeps_a_waiting_note_past_the_cap(self, home, smart):
        smart(True)
        rows = [_row(0, "waiting")] + [_row(i, None) for i in range(1, CAP + 3)]
        assert notification_log._rewrite_notifications(rows)
        lines = dashboard_state._notifications_path().read_text(encoding="utf-8").splitlines()
        assert len(lines) == CAP
        assert json.loads(lines[0])["ts"] == "000000"

    def test_the_file_trim_keeps_a_waiting_note_past_the_cap(self, home, smart):
        smart(True)
        rows = [_row(0, "waiting")] + [_row(i, "held") for i in range(1, 2 * CAP + 2)]
        self._write(home, rows)
        notification_log._maybe_trim_notifications(dashboard_state._notifications_path())
        lines = dashboard_state._notifications_path().read_text(encoding="utf-8").splitlines()
        assert len(lines) == CAP
        assert json.loads(lines[0])["ts"] == "000000"
        assert json.loads(lines[-1])["ts"] == f"{2 * CAP + 1:06d}"

    def test_the_file_trim_with_smart_notification_off_drops_it(self, home, smart):
        smart(False)
        rows = [_row(0, "waiting")] + [_row(i, "held") for i in range(1, 2 * CAP + 2)]
        self._write(home, rows)
        notification_log._maybe_trim_notifications(dashboard_state._notifications_path())
        lines = dashboard_state._notifications_path().read_text(encoding="utf-8").splitlines()
        assert json.loads(lines[0])["ts"] != "000000"


def _app(state: DashboardState) -> web.Application:
    app = web.Application()
    app["state"] = state
    app.router.add_post("/api/notifications/clear", messaging.api_notifications_clear)
    app.router.add_post("/api/notifications/ack-all", messaging.api_notifications_ack_all)
    app.router.add_post("/api/notifications/unack", messaging.api_notification_unack)
    app.router.add_get("/api/notifications", messaging.api_notifications)
    return app


def _two_notes(state: DashboardState) -> None:
    state._deliver_note({"ts": "1", "kind": "cron", "title": "waits", "priority": "critical"})
    state._deliver_note({"ts": "2", "kind": "cron", "title": "noise"})


_BULK_CASES = json.loads(
    (Path(__file__).parent / "fixtures" / "inbox_bulk_listed_cases.json").read_text(
        encoding="utf-8"
    )
)["cases"]


class TestFeedActions:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("action", ["clear", "ack-all"])
    @pytest.mark.parametrize(
        "case", [c for c in _BULK_CASES if "caller" not in c], ids=lambda case: case["name"]
    )
    async def test_a_bulk_action_acts_on_what_the_request_names(self, home, smart, action, case):
        smart(True)
        state = _state()
        _two_notes(state)
        for note in state._notification_log:
            note["acked"] = note["ts"] in case.get("acked_before", [])
        # Delivered after the press and before the gateway handles the request.
        state._deliver_note({"ts": "3", "kind": "cron", "title": "new", "priority": "critical"})
        smart(case["gateway_on"])
        body = {} if case["listed"] is None else {"json": {"listed": case["listed"]}}
        async with TestClient(TestServer(_app(state))) as client:
            resp = await client.post(f"/api/notifications/{action}", **body)
            assert resp.status == 200, await resp.text()
            answer = await resp.json()
        rows = {note["ts"]: note for note in state._notification_log}
        if action == "clear":
            assert answer.get("cleared") == case["cleared"], case["name"]
            assert sorted(rows) == case["left"], case["name"]
            stored = dashboard_state._notifications_path().read_text(encoding="utf-8")
            assert sorted(json.loads(line)["ts"] for line in stored.splitlines()) == case["left"]
        else:
            assert answer.get("acked") == case["acked"], case["name"]
            unread = sorted(ts for ts, note in rows.items() if not note.get("acked"))
            assert unread == case["unread"], case["name"]
            if case["listed"] is not None:
                # The listed notes it still holds unread, the ones the caller puts back.
                still = [ts for ts in case["listed"] if ts in case["unread"]]
                assert sorted(answer["unread"]) == still, case["name"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("action", ["clear", "ack-all"])
    async def test_a_note_delivered_while_a_listed_action_waits_is_left_as_it_arrived(
        self, home, smart, monkeypatch, action
    ):
        smart(True)
        state = _state()
        _two_notes(state)
        name = (
            "clear_visible_notifications" if action == "clear" else ("_rewrite_notifications_async")
        )
        original = getattr(state, name)

        async def _late(*args, **kwargs):
            # The action waited for the writer; a waiting note landed meanwhile.
            state._deliver_note({"ts": "3", "kind": "cron", "title": "new", "priority": "critical"})
            return await original(*args, **kwargs)

        monkeypatch.setattr(state, name, _late)
        async with TestClient(TestServer(_app(state))) as client:
            resp = await client.post(f"/api/notifications/{action}", json={"listed": ["1"]})
            assert resp.status == 200
        late = next(note for note in state._notification_log if note["ts"] == "3")
        assert not late.get("acked")

    @pytest.mark.asyncio
    async def test_a_listed_mark_all_read_that_cannot_be_saved_says_so(
        self, home, smart, monkeypatch
    ):
        smart(True)
        state = _state()
        _two_notes(state)
        sent: list = []
        monkeypatch.setattr(state, "broadcast_ws", lambda kind, data: sent.append(kind))

        async def _fail():
            return False

        monkeypatch.setattr(state, "_rewrite_notifications_async", _fail)
        async with TestClient(TestServer(_app(state))) as client:
            resp = await client.post("/api/notifications/ack-all", json={"listed": ["1"]})
            assert resp.status == 500
            assert (await resp.json())["code"] == "persist_failed"
        assert "notification_ack" not in sent
        # Memory is what the file holds, so a retry writes it again.
        assert not next(n for n in state._notification_log if n["ts"] == "1").get("acked")

    @pytest.mark.asyncio
    async def test_a_listed_clear_that_cannot_be_saved_says_so_and_changes_nothing(
        self, home, smart, monkeypatch
    ):
        from kiro_crew.dashboard.state_parts.dashboard_services import _notifications_for

        smart(True)
        state = _state()
        _two_notes(state)
        before = [dict(note) for note in state._notification_log]
        sent: list = []
        monkeypatch.setattr(state, "broadcast_ws", lambda kind, data: sent.append(kind))
        monkeypatch.setattr(_notifications_for(state), "_rewrite_all", lambda rows: False)
        async with TestClient(TestServer(_app(state))) as client:
            resp = await client.post("/api/notifications/clear", json={"listed": ["1"]})
            assert resp.status == 500
            assert (await resp.json())["code"] == "persist_failed"
        assert state._notification_log == before
        assert "notification_dismiss" not in sent

    @pytest.mark.asyncio
    async def test_a_failed_mark_all_read_corrects_a_tab_that_another_request_answered(
        self, home, smart, monkeypatch
    ):
        """Two requests read the same note; the first write fails. The second found the
        note already read in memory and answered 200, so its tab shows it read: the
        rollback announces the note unread, and every tab ends on the gateway's state."""
        import threading

        from kiro_crew.dashboard.state_parts.dashboard_services import _notifications_for

        smart(True)
        state = _state()
        _two_notes(state)
        sent: list[tuple[str, dict]] = []
        monkeypatch.setattr(state, "broadcast_ws", lambda kind, data: sent.append((kind, data)))
        coordinator = _notifications_for(state)
        first, release = threading.Event(), threading.Event()

        def _slow_then_fail(rows):
            first.set()
            assert release.wait(5), "the test never released the first write"
            return False

        monkeypatch.setattr(coordinator, "_rewrite_all", _slow_then_fail)
        async with TestClient(TestServer(_app(state))) as client:
            failing = asyncio.create_task(
                client.post("/api/notifications/ack-all", json={"listed": ["1"]})
            )
            wrote = await asyncio.to_thread(first.wait, 5)  # flake-ok: bounded, loud on a miss
            assert wrote, "Mark all read never wrote"
            second = await client.post("/api/notifications/ack-all", json={"listed": ["1"]})
            assert second.status == 200
            assert (await second.json())["unread"] == []
            release.set()
            assert (await failing).status == 500
        assert not next(n for n in state._notification_log if n["ts"] == "1").get("acked")
        assert ("notification_unack", {"ts": "1"}) in sent
        assert ("notification_ack", {"ts": "1"}) not in sent

    @pytest.mark.asyncio
    async def test_an_acknowledgment_marks_memory_before_its_write_pinned_until_the_writer_is_ordered(
        self, home, smart, monkeypatch
    ):
        """Pins today's order, the notification writer's own (memory, then the write, then
        the frame): a Mark unread that lands while the write is out wins. One ordered
        persist-first operation for every acknowledgment is deferred to its issue (the
        assertion names it); the fix must update this test."""
        from kiro_crew.dashboard.state_parts.dashboard_services import _notifications_for

        smart(True)
        state = _state()
        _two_notes(state)
        coordinator = _notifications_for(state)
        original = coordinator._rewrite_all
        seen: list[bool] = []

        def _look(rows):
            seen.append(
                bool(next(n for n in state._notification_log if n["ts"] == "1").get("acked"))
            )
            return original(rows)

        monkeypatch.setattr(coordinator, "_rewrite_all", _look)
        async with TestClient(TestServer(_app(state))) as client:
            resp = await client.post("/api/notifications/ack-all", json={"listed": ["1"]})
            assert resp.status == 200
        assert seen == [True], (
            "the acknowledgment order changed: update this pin and "
            "https://github.com/kirodotdev/KiroCrew/issues/57260"
        )

    @pytest.mark.asyncio
    async def test_a_mark_unread_sent_while_mark_all_read_is_written_wins(
        self, home, smart, monkeypatch
    ):
        """Mark all read reads its notes in memory first and then writes, as a single
        Mark read does, so a Mark unread that lands while that write is out is kept,
        in memory and on disk."""
        import threading

        from kiro_crew.dashboard.state_parts.dashboard_services import _notifications_for

        smart(True)
        state = _state()
        _two_notes(state)
        coordinator = _notifications_for(state)
        original = coordinator._rewrite_all
        first, release = threading.Event(), threading.Event()

        def _slow(rows):
            if not first.is_set():
                first.set()
                assert release.wait(5), "the test never released the first write"
            return original(rows)

        monkeypatch.setattr(coordinator, "_rewrite_all", _slow)
        async with TestClient(TestServer(_app(state))) as client:
            bulk = asyncio.create_task(
                client.post("/api/notifications/ack-all", json={"listed": ["1"]})
            )
            wrote = await asyncio.to_thread(first.wait, 5)  # flake-ok: bounded, loud on a miss
            assert wrote, "Mark all read never wrote"
            unread = asyncio.create_task(client.post("/api/notifications/unack", json={"ts": "1"}))
            note = next(n for n in state._notification_log if n["ts"] == "1")
            # The barrier: the Mark unread has reached memory, the step a single change
            # takes before it waits for the writer.
            await async_wait_until(
                lambda: not note.get("acked"), describe=lambda: f"note 1 acked={note.get('acked')}"
            )
            release.set()
            assert (await bulk).status == 200 and (await unread).status == 200
        assert not next(n for n in state._notification_log if n["ts"] == "1").get("acked")
        stored = dashboard_state._notifications_path().read_text(encoding="utf-8")
        row = next(json.loads(line) for line in stored.splitlines() if '"ts": "1"' in line)
        assert not row.get("acked")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("action", ["clear", "ack-all"])
    @pytest.mark.parametrize(
        "listed", ["1", [1], [""], ["x" * 65], [str(n) for n in range(401)]], ids=repr
    )
    async def test_a_list_past_its_bounds_is_refused_and_changes_nothing(
        self, home, smart, action, listed
    ):
        smart(True)
        state = _state()
        _two_notes(state)
        before = [dict(note) for note in state._notification_log]
        async with TestClient(TestServer(_app(state))) as client:
            resp = await client.post(f"/api/notifications/{action}", json={"listed": listed})
            assert resp.status == 400
        assert state._notification_log == before

    @pytest.mark.asyncio
    @pytest.mark.parametrize("action", ["clear", "ack-all"])
    @pytest.mark.parametrize("raw", [b"not json", b"null", b"[]", b'"x"', b"{}"], ids=repr)
    async def test_a_body_that_is_not_an_object_is_refused_and_changes_nothing(
        self, home, smart, action, raw
    ):
        smart(True)
        state = _state()
        _two_notes(state)
        before = [dict(note) for note in state._notification_log]
        async with TestClient(TestServer(_app(state))) as client:
            resp = await client.post(
                f"/api/notifications/{action}",
                data=raw,
                headers={"Content-Type": "application/json"},
            )
            assert resp.status == 400
        assert state._notification_log == before

    @pytest.mark.asyncio
    async def test_a_note_held_while_on_is_served_and_counted_as_it_was_once_off(self, home, smart):
        smart(True)
        state = _state()
        _two_notes(state)
        held = state._notification_log[-1]
        assert (held["inbox"], held["priority"]) == ("held", "passive")
        smart(False)
        async with TestClient(TestServer(_app(state))) as client:
            body = await (await client.get("/api/notifications")).json()
        served = {note["ts"]: note["priority"] for note in body["notifications"]}
        assert served["2"] == (held["held_priority"] or "default") != "passive"
        assert body["unread"] == 2
        # The stored note is unchanged, so turning the setting on holds it again.
        assert held["priority"] == "passive"

    @pytest.mark.asyncio
    async def test_with_smart_notification_on_the_unread_count_is_what_waits(self, home, smart):
        smart(False)
        state = _state()
        state._deliver_note({"ts": "1", "kind": "cron", "title": "from before"})
        smart(True)
        state._deliver_note({"ts": "2", "kind": "cron", "title": "waits", "priority": "critical"})
        async with TestClient(TestServer(_app(state))) as client:
            assert (await (await client.get("/api/notifications")).json())["unread"] == 1
            resp = await client.post("/api/notifications/ack-all", json={"listed": ["2"]})
            assert (await resp.json())["acked"] == ["2"]
            # The note from before was not listed: it stays unread, and uncounted.
            assert (await (await client.get("/api/notifications")).json())["unread"] == 0
        assert not state._notification_log[0].get("acked")


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["clear", "ack-all"])
@pytest.mark.parametrize(
    "case", [c for c in _BULK_CASES if c.get("caller") == "teammate"], ids=lambda c: c["name"]
)
async def test_a_teammate_naming_a_note_it_may_not_see_leaves_it_alone(
    tmp_path, monkeypatch, action, case
):
    from test_owner_only_notifications import RELAY_NOTE, TEAMMATE
    from test_owner_only_notifications import _app as _gated_app
    from test_owner_only_notifications import _state as _gated_state
    from test_owner_only_notifications import _team

    state = _gated_state(tmp_path, monkeypatch, "teammate")
    agent = {"source": "system", "channel": "system.agent", "body": "done"}
    state._notification_log = [
        {"ts": "1", "acked": False, "inbox": "waiting", **agent},
        {"ts": "2", "acked": False, "inbox": "held", **agent},
        # Delivered after the press and before the gateway handles the request.
        {"ts": "3", "acked": False, "inbox": "waiting", **agent},
        {"ts": "4", "acked": False, "inbox": "waiting", **RELAY_NOTE},
    ]
    ingress = _team()
    async with TestClient(TestServer(_gated_app(state, ingress))) as client:
        resp = await client.post(
            f"/api/notifications/{action}",
            json={"listed": case["listed"]},
            headers=ingress.stamp_headers([], relay_user=TEAMMATE),
        )
        assert resp.status == 200, await resp.text()
        answer = await resp.json()
    rows = {note["ts"]: note for note in state._notification_log}
    if action == "clear":
        assert (answer["cleared"], sorted(rows)) == (case["cleared"], case["left"])
    else:
        unread = sorted(ts for ts, note in rows.items() if not note["acked"])
        assert (answer["acked"], unread) == (case["acked"], case["unread"])
