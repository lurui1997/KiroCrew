"""The notes that wait on the person by their producer's word (``waits_on_person``).

With ``dashboard.smart_notification`` on, a reminder the person asked
for, a scheduled run held for their sign-in, a cron run a deny rule refused with an
allow on offer, and a staged skill candidate are stamped ``inbox: "waiting"``; with
Smart notification off each is delivered as it always was. The flag is delivery-only, and
neither an app push nor ``meta`` can set it.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from cron_gateway_integration_helpers import _make_gw_for_llm, _make_llm_job
from real_dashboard_state import settle_notification_writes

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.cron import CronJob, CronSchedule
from kiro_crew.dashboard import cron_deny_allow
from kiro_crew.dashboard import state as dashboard_state
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.notifications.bus import (
    _RESERVED_NOTE_KEYS,
    NotificationPayload,
    NotificationValidationError,
    payload_from_legacy,
)
from kiro_crew.slack import gateway as gw


@pytest.fixture(autouse=True)
def _settle_writes():
    """Wait for queued notification appends before the conftest home pin is undone."""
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
    """Turn Smart notification on or off in the live snapshot the delivery sink reads."""

    def _set(on: bool) -> None:
        cfg = KiroCrewConfig()
        cfg.dashboard.smart_notification = on
        monkeypatch.setattr("kiro_crew.config.live.snapshot", lambda: cfg)

    return _set


def _state() -> DashboardState:
    return DashboardState(
        sessions=MagicMock(count=0), crons=MagicMock(), lessons=MagicMock(), start_time=0.0
    )


def _last(state: DashboardState) -> dict[str, Any]:
    return state._notification_log[-1]


async def _reminder(state: DashboardState, *, one_time: bool) -> dict[str, Any]:
    gw_ = _make_gw_for_llm()
    gw_.dashboard_state = state
    gw_._deliver_cron_to_channel = AsyncMock(return_value=False)
    job = _make_llm_job(
        name="sim", message="Update the SIM", notify_only=True, delete_after_run=one_time
    )
    await gw.GatewayOrchestrator._deliver_cron_reminder(gw_, job)
    return _last(state)


async def _held_for_sign_in(state: DashboardState, *, sign_in: bool) -> dict[str, Any]:
    cfg = KiroCrewConfig()
    with patch.object(cfg, "load_credentials", return_value={"KIROCREW_OWNER_ID": "U_OWNER"}):
        orch: Any = gw.GatewayOrchestrator(cfg, no_dashboard=True, no_crons=True, no_open=True)
    orch.slack = MagicMock()
    orch.slack.post_message = AsyncMock(return_value="111.1")
    orch._open_dm_with_retry = AsyncMock(return_value="D_OWNER")
    orch._deliver_cron_to_channel = AsyncMock(return_value=False)
    orch.dashboard_state = state
    job = CronJob(
        id="j", name="watcher", message="m", schedule=CronSchedule(kind="every", every_secs=600)
    )
    job.record_failure()
    with patch.object(gw, "sel", lambda: MagicMock()):
        await orch._alert_cron_failure(job, "sign in again", awaiting_sign_in=sign_in)
    return _last(state)


def _refused(state: DashboardState, *, offer: bool) -> dict[str, Any]:
    job = SimpleNamespace(id="job1", name="nightly")
    key = r"\bterraform\s+destroy\b"
    cron_deny_allow.notify_refused(state, job, {key: ("terraform destroy", True)}, {key: offer})
    return _last(state)


def _skill_candidate(state: DashboardState, monkeypatch) -> dict[str, Any]:
    from kiro_crew.dashboard import server

    staged: list = []
    monkeypatch.setattr(server, "set_pending_staged_hook", staged.append)
    monkeypatch.setattr(server, "set_pending_consumed_hook", lambda _hook: None)
    server._register_pending_skill_hooks(state)
    staged[0]({"slug": "tidy", "name": "tidy", "description": "d", "kind": "new"})
    return _last(state)


class TestTheFourProducers:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("one_time", [True, False], ids=["one-time", "recurring"])
    async def test_a_reminder_waits(self, home, smart, one_time):
        smart(True)
        note = await _reminder(_state(), one_time=one_time)
        assert note["title"] == "Reminder: sim"
        assert (note["inbox"], note["priority"]) == ("waiting", "default")

    @pytest.mark.asyncio
    async def test_a_run_held_for_the_sign_in_waits(self, home, smart):
        smart(True)
        note = await _held_for_sign_in(_state(), sign_in=True)
        assert note["inbox"] == "waiting"

    @pytest.mark.asyncio
    async def test_a_plain_run_failure_is_held(self, home, smart):
        smart(True)
        note = await _held_for_sign_in(_state(), sign_in=False)
        assert note["inbox"] == "held"

    def test_a_refused_run_that_offers_the_allow_waits(self, home, smart, monkeypatch):
        monkeypatch.setenv("KIROCREW_HOME", str(home / "home"))
        smart(True)
        state = _state()
        assert _refused(state, offer=True)["inbox"] == "waiting"
        # One no allow can reach only reports.
        assert _refused(state, offer=False)["inbox"] == "held"

    def test_a_skill_candidate_waits_without_a_sound(self, home, smart, monkeypatch):
        smart(True)
        note = _skill_candidate(_state(), monkeypatch)
        assert note["channel"] == "system.skills"
        assert (note["inbox"], note["priority"], note["no_sound"]) == ("waiting", "default", True)

    def test_a_plain_cron_result_is_held(self, home, smart):
        smart(True)
        state = _state()
        state.notify("cron", "Cron: report", "done", meta={"job_id": "j"})
        assert (_last(state)["inbox"], _last(state)["priority"]) == ("held", "passive")


class TestSettingOff:
    @staticmethod
    def _unchanged(notes: list[dict[str, Any]], titles: list[str]) -> None:
        assert [note["title"] for note in notes] == titles
        for note in notes:
            assert "inbox" not in note
            assert "waits_on_person" not in note
            assert note["priority"] == "default"
        settle_notification_writes()
        stored = dashboard_state._notifications_path().read_text(encoding="utf-8")
        assert "waits_on_person" not in stored

    @pytest.mark.asyncio
    async def test_the_cron_producers_are_unchanged(self, home, smart):
        smart(False)
        state = _state()
        notes = [
            await _reminder(state, one_time=False),
            await _held_for_sign_in(state, sign_in=True),
        ]
        self._unchanged(notes, ["Reminder: sim", "Cron: watcher"])

    def test_the_refusal_and_the_skill_candidate_are_unchanged(self, home, smart, monkeypatch):
        monkeypatch.setenv("KIROCREW_HOME", str(home / "home"))
        smart(False)
        state = _state()
        notes = [_refused(state, offer=True), _skill_candidate(state, monkeypatch)]
        self._unchanged(notes, ["Cron job nightly was refused", notes[1]["title"]])
        assert notes[1]["channel"] == "system.skills"


class TestTheFlag:
    def test_it_is_delivery_only(self, home, smart):
        smart(True)
        state = _state()
        broadcast: list[dict] = []
        state._broadcast = broadcast.append
        state.notify("cron", "Reminder: x", "y", waits_on_person=True)
        note = _last(state)
        assert note["inbox"] == "waiting"
        assert "waits_on_person" not in note
        assert broadcast == [note]
        stored = dashboard_state._notifications_path().read_text(encoding="utf-8")
        assert "waits_on_person" not in stored

    def test_meta_cannot_set_it(self, home, smart):
        smart(True)
        assert "waits_on_person" in _RESERVED_NOTE_KEYS
        state = _state()
        state.notify("cron", "Cron: report", "done", meta={"waits_on_person": True})
        assert _last(state)["inbox"] == "held"

    def test_it_changes_nothing_about_do_not_disturb(self, home, smart):
        from kiro_crew.notifications.dnd import DoNotDisturb

        smart(True)
        state = _state()
        state.notification_dnd = DoNotDisturb(lambda: 1_800_000_000.0)
        state.notification_dnd.set_manual()
        state.notify("cron", "Reminder: x", "y", waits_on_person=True)
        note = _last(state)
        # Silenced as before, and still listed as waiting, so it is not lost.
        assert (note["silenced"], note["priority"], note["inbox"]) == (True, "passive", "waiting")

    @pytest.mark.parametrize("bad", ["yes", 1, None])
    def test_a_non_boolean_is_refused(self, bad):
        with pytest.raises(NotificationValidationError):
            NotificationPayload(
                source="system", channel="system.cron", title="t", body="", waits_on_person=bad
            ).validate()

    def test_the_legacy_adapter_carries_it(self):
        assert payload_from_legacy("cron", "t", "b", waits_on_person=True).waits_on_person is True

    @pytest.mark.asyncio
    async def test_an_app_push_cannot_set_it(self, home, smart, monkeypatch):
        from kiro_crew.dashboard.handlers.notifications_push import api_push_notification

        smart(True)
        state = _state()

        @web.middleware
        async def as_app(request, handler):
            request["app"] = "radar"
            return await handler(request)

        app = web.Application(middlewares=[as_app])
        app["state"] = state
        app.router.add_post("/api/notifications/push", api_push_notification)
        monkeypatch.setattr(
            "kiro_crew.dashboard.handlers.notifications_push._resolve_app_channels",
            lambda *_a, **_k: {"ticket": "default"},
        )
        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                "/api/notifications/push",
                json={
                    "channel": "ticket",
                    "title": "t",
                    "body": "b",
                    "waits_on_person": True,
                    "meta": {"waits_on_person": True, "inbox": "waiting"},
                },
            )
            assert resp.status == 200, await resp.text()
        note = _last(state)
        assert note["source"] == "app:radar"
        assert (note["inbox"], note["priority"]) == ("held", "passive")

    def test_the_crew_api_takes_no_such_field(self):
        from kiro_crew.dashboard import crew_api_notifications

        assert "waits_on_person" not in crew_api_notifications._FIELDS


def test_the_dead_turn_note_waits(home, smart):
    """A chat turn that died is ``dnd_exempt``, so it waits on the person."""
    import kiro_crew.dashboard.chat_runner as cr

    smart(True)
    state = _state()
    slot = state.get_or_create_slot("chat-1-123")
    cr._notify_turn_died(
        SimpleNamespace(slot=slot, state=state, session_key="sid-1"), "chat_stopped_error"
    )
    note = _last(state)
    assert note["channel"] == "system.turn"
    assert (note["inbox"], note["priority"]) == ("waiting", "default")


#: Every note field the inbox rule reads to name a wait, fold a note into one, settle
#: it or say it waits (``notifications.inbox``, ``inbox_settle``, ``member_message_notes``,
#: the dashboard's ``sameWait`` / ``mirrorsChatWait``): each is gateway-stamped.
_INBOX_IDENTITY_FIELDS = (
    "inbox",
    "waits_on_person",
    "dnd_exempt",
    "held_priority",
    "reply_ts",
    "offers_choices",
    "asks_options",
    "kas_ask",
    "acked",
    "silenced",
)
_FORGED = {
    "inbox": "waiting",
    "waits_on_person": True,
    "dnd_exempt": True,
    "held_priority": "critical",
    "reply_ts": "t1",
    "offers_choices": True,
    "asks_options": ["Short", "Long"],
    "kas_ask": "wf-1:node-2",
    "acked": True,
    "silenced": True,
}


class TestNoProducerCanForgeAWait:
    def test_every_field_the_inbox_rule_reads_is_reserved(self):
        assert set(_INBOX_IDENTITY_FIELDS) <= _RESERVED_NOTE_KEYS

    def test_a_gateway_or_agent_notification_meta_cannot_set_them(self, home, smart):
        smart(True)
        state = _state()
        state.notify("agent", "t", "b", meta={"slot": "chat-1", **_FORGED})
        note = _last(state)
        assert note["inbox"] == "held" and not note.get("acked") and not note.get("silenced")
        for field in (
            "waits_on_person",
            "dnd_exempt",
            "reply_ts",
            "offers_choices",
            "asks_options",
            "kas_ask",
        ):
            assert field not in note, field
        assert note.get("held_priority") != "critical"

    @pytest.mark.asyncio
    async def test_an_app_push_meta_cannot_set_them(self, home, smart, monkeypatch):
        from kiro_crew.dashboard.handlers.notifications_push import api_push_notification

        smart(True)
        state = _state()

        @web.middleware
        async def as_app(request, handler):
            request["app"] = "radar"
            return await handler(request)

        app = web.Application(middlewares=[as_app])
        app["state"] = state
        app.router.add_post("/api/notifications/push", api_push_notification)
        monkeypatch.setattr(
            "kiro_crew.dashboard.handlers.notifications_push._resolve_app_channels",
            lambda *_a, **_k: {"ticket": "default"},
        )
        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                "/api/notifications/push",
                json={
                    "channel": "ticket",
                    "title": "t",
                    "body": "b",
                    "meta": {"slot": "chat-1", **_FORGED},
                },
            )
            assert resp.status == 200, await resp.text()
        note = _last(state)
        assert note["source"] == "app:radar" and note["inbox"] == "held"
        for field in (
            "waits_on_person",
            "dnd_exempt",
            "reply_ts",
            "offers_choices",
            "asks_options",
            "kas_ask",
        ):
            assert field not in note, field

    def test_the_crew_api_takes_none_of_them(self):
        from kiro_crew.dashboard import crew_api_notifications

        assert not set(_INBOX_IDENTITY_FIELDS) & crew_api_notifications._FIELDS

    def test_the_gateway_producers_stamp_them_as_fields(self, home, smart):
        smart(True)
        state = _state()
        state.notify(
            "agent", "t", "b", meta={"slot": "chat-1"}, asks_options=("A", "B"), kas_ask="k"
        )
        note = _last(state)
        assert (note["asks_options"], note["kas_ask"]) == (["A", "B"], "k")

    def test_a_choice_list_past_the_bounds_names_no_choices(self):
        from kiro_crew.notifications import bus, inbox

        assert inbox.asks_options_for(["A", "B"]) == ("A", "B")
        assert inbox.asks_options_for(["x"] * (bus.ASKS_OPTIONS_MAX + 1)) == ()
        assert inbox.asks_options_for(["x" * (bus.ASKS_OPTION_CHARS + 1)]) == ()
        with pytest.raises(NotificationValidationError):
            NotificationPayload(
                source="system",
                channel="system.agent",
                title="t",
                body="",
                asks_options=("x",) * (bus.ASKS_OPTIONS_MAX + 1),
            ).validate()
