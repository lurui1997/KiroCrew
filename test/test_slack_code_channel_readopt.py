"""A code channel Slack refused, unbound and then adopted again, publishes again.

The real routing, command sync and workspace service over their JSON stores; Slack,
the dashboard and the session are the fakes of ``slack_code_channel_surface_helpers``.
"""

from __future__ import annotations

import asyncio
import dataclasses
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from slack_code_channel_surface_helpers import (  # noqa: F401 - fixture by name
    CH,
    _bind,
    _calls,
    env_fixture,
)
from slack_code_channels_helpers import OWNER

from kiro_crew.slack.code_channels import commands, routing
from kiro_crew.slack.code_channels.binding import SessionSpec
from kiro_crew.slack.code_channels.models import CodeChannelApiError
from kiro_crew.slack.code_channels.store import Binding
from kiro_crew.slack.code_channels.surface_store import SurfaceStore
from kiro_crew.slack.code_channels.surface_store import set_store as set_surface_store
from kiro_crew.slack.code_channels.surface_store import store as surface_store
from kiro_crew.slack.code_channels.workspace import core, service
from kiro_crew.slack.code_channels.workspace.store import WorkspaceStore

SET_COMMANDS = "agents.conversations.setCommands"
REFUSED = "not_authorized"


class BarClient:
    """The workspace's Slack client: records each bar, or refuses it with *error*."""

    def __init__(self) -> None:
        self.error = ""
        self.bars: list[Any] = []

    async def set_context_bar(self, _channel: str, items: Any) -> None:
        self.bars.append(items)
        if self.error:
            raise CodeChannelApiError("agents.conversations.setProperties", self.error)


@pytest.fixture
def world(env: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:  # noqa: F811
    """*env* with an installed workspace service and a (non-git) project folder."""
    project = tmp_path / "notes"
    project.mkdir()
    monkeypatch.setattr(service, "_gate_open", lambda: True)
    monkeypatch.setattr(routing, "_queue_seed_context", lambda _b, _f: True)

    async def spec(*_a: Any, **_k: Any) -> SessionSpec:
        return SessionSpec(folder_id="", agent="builder", model="", project_dir=str(project))

    monkeypatch.setattr(routing, "resolve_session_spec", spec)
    client = BarClient()

    def restart() -> Any:
        """New stores and a new service over the same files."""
        svc = service.WorkspaceService(
            lambda: client, store=WorkspaceStore(tmp_path / "workspaces.json")
        )
        monkeypatch.setattr(core, "_SERVICE", svc)
        set_surface_store(SurfaceStore(tmp_path / "surface.json"))
        return svc

    restart()
    return SimpleNamespace(env=env, client=client, project=str(project), restart=restart)


def _refuse(world: Any, code: str) -> None:
    world.client.error = code
    world.env.api.responses[SET_COMMANDS] = {"ok": not code, "error": code}


async def _say(env: Any, text: str, ts: str) -> None:
    """One message in the channel, through the inbound gate and the dispatch."""
    event = {"type": "message", "user": OWNER, "channel": CH, "ts": ts, "text": text, "team": "T1"}
    result = await routing.inbound_gate(
        env.orch, event, text=text, sender_id=OWNER, authorized=True, from_trusted_bot=False
    )
    if result.gate is routing.Gate.DIRECTED:
        await routing.dispatch(
            env.orch, result, event=event, clean_text=text, sender_id=OWNER, was_mention=False
        )


async def _publish(binding: Binding) -> None:
    await commands.sync_commands(binding)
    svc = core.service()
    assert svc is not None
    await svc.ensure(binding)


def _codes() -> tuple[str, str]:
    svc = core.service()
    assert svc is not None
    surface, record = surface_store().get(CH), svc.store.get("T1", CH)
    assert surface is not None and record is not None
    return surface.commands_off, record.slack_off


async def _unbind_and_adopt(env: Any) -> Binding:
    env.info(CH, bots=("UOTHERBOT",))
    await _say(env, "still there?", "301.0")
    assert env.store.was_revoked(CH)
    routing.recognition.clear_cache()
    env.info(CH)
    await _say(env, "you are back", "302.0")
    binding = env.store.get_binding(CH)
    assert binding is not None and not env.store.was_revoked(CH)
    return binding


@pytest.mark.parametrize("still_refused", [False, True])
def test_a_channel_adopted_again_asks_slack_once_more(world: Any, still_refused: bool) -> None:
    async def scenario() -> None:
        env = world.env
        first = _bind(env, slot="chat-9-1", project=world.project)
        await _publish(first)  # both landed, so their digests are stored
        _refuse(world, REFUSED)
        surface_store().update(CH, commands_digest="an older set")
        record = core.service().store.get("T1", CH)
        await core.service()._call("set_context_bar", record, [])
        core.service().store.put(record)
        await commands.sync_commands(first)
        assert _codes() == (REFUSED, REFUSED) and len(env.notified) == 1

        if not still_refused:
            _refuse(world, "")
        bars, sent = len(world.client.bars), len(_calls(env, SET_COMMANDS))
        again = await _unbind_and_adopt(env)
        assert again.session_key != first.session_key
        world.restart()
        await _publish(again)
        await _publish(again)  # a refusal is stored, a success is current: not asked twice
        assert len(world.client.bars) == bars + 1
        assert len(_calls(env, SET_COMMANDS)) == sent + 1
        assert _codes() == ((REFUSED, REFUSED) if still_refused else ("", ""))
        assert len(env.notified) == (2 if still_refused else 1)

    asyncio.run(scenario())


def test_a_replacement_session_keeps_the_refusal(world: Any) -> None:
    """Its channel was never unbound, so what Slack said about it still stands."""

    async def scenario() -> None:
        env = world.env
        _refuse(world, REFUSED)
        first = _bind(env, slot="chat-9-1", project=world.project)
        await _publish(first)
        env.state.linked.clear()  # the session was closed in the dashboard
        env.info(CH)
        await _say(env, "go on", "301.0")
        assert env.store.get_binding(CH).session_key != first.session_key
        assert _codes() == (REFUSED, REFUSED)

    asyncio.run(scenario())


def test_a_refresh_begun_before_the_adoption_brings_no_refusal_back(
    world: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        _refuse(world, REFUSED)
        first = _bind(world.env, project=world.project)
        await _publish(first)
        svc = core.service()

        async def adopted_meanwhile(_binding: Any) -> None:
            await commands.forget_refusals("T1", CH, required=True)

        monkeypatch.setattr(svc, "_board_for", adopted_meanwhile)
        await svc.refresh(first)
        assert _codes() == ("", "")

    asyncio.run(scenario())


def test_a_takedown_begun_before_the_adoption_brings_no_refusal_back(
    world: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        await _publish(_bind(world.env, project=world.project))
        svc = core.service()
        svc.store.put(dataclasses.replace(svc.store.get("T1", CH), diff_workers=True))

        async def refused_late(record: Any) -> bool:
            record.slack_off = REFUSED
            await commands.forget_refusals("T1", CH, required=True)
            return False

        monkeypatch.setattr(svc, "_clear_diff", refused_late)
        await svc._take_down_owed("T1", CH)
        assert _codes() == ("", "")

    asyncio.run(scenario())


def _full(*_a: Any, **_k: Any) -> None:
    raise OSError("disk full")


@pytest.mark.parametrize("failing", ["commands", "views"])
def test_an_adoption_whose_reset_fails_waits_for_the_next_message(
    world: Any, monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    """Bound over a kept refusal, the channel would never have it cleared."""

    async def scenario() -> None:
        env = world.env
        _refuse(world, REFUSED)
        await _publish(_bind(env, slot="chat-9-1", project=world.project))
        _refuse(world, "")
        env.store.drop_binding(CH)
        env.info(CH)
        with monkeypatch.context() as broken:
            if failing == "commands":
                broken.setattr(surface_store(), "update", _full)
            else:
                broken.setattr(core.service().store, "put", _full)
            await _say(env, "you are back", "302.0")
            assert env.store.get_binding(CH) is None and env.store.was_revoked(CH)
            assert env.routed == [] and routing.UNROUTED_TEXT in [p[1] for p in env.slack.posts]

        await _say(env, "try again", "303.0")
        binding = env.store.get_binding(CH)
        assert binding is not None and _codes() == ("", "")
        await _publish(binding)
        assert len(_calls(env, SET_COMMANDS)) == 2 and len(world.client.bars) == 2

    asyncio.run(scenario())


def test_an_unreadable_surface_store_does_not_stop_a_first_adoption(
    world: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        monkeypatch.setattr(surface_store(), "get", _full)
        world.env.info(CH)
        await _say(world.env, "start", "301.0")
        assert world.env.store.get_binding(CH) is not None

    asyncio.run(scenario())
