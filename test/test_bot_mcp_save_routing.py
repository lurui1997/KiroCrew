"""What a Bot's worker starts after a save, and what the save's answer says about it.

The MCP gateway serves some of a Bot's servers through a stub it wrote into the Bot's
overlay. A stub found there wins over the Bot's file, so a save that leaves an old one
behind keeps new workers on the old target. These tests hold both saves of the file, the
Crew API's and the Capabilities page's, to one rule: after the save a new worker starts
what the file says, or the answer says that the gateway needs a restart.

They also pin the revision a save answers: it names the file that save wrote, never one a
later hand edit left.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest
from member_goals_helpers import ORDINARY
from test_crew_api_owner_bot_mcp import ONE, Bot, audit, bot  # noqa: F401 - fixtures
from test_mcp_overlay_refresh_on_app_change import (  # noqa: F401 - fixture
    _CMD,
    _boot,
    _seed_store,
    _spec,
    _srv,
    home,
)

from kiro_crew.config.loader import _invalidate_config_cache, config_path
from kiro_crew.config.paths import mate_agents_dir
from kiro_crew.mcp_gateway import mate_overlays, overlay_refresh

#: Routed by its name; the running gateway serves it.
BY_NAME = "srv"
#: Routed only while its environment refers to a vault secret, through an alias.
BY_VAULT = "acme-mcp"
VAULT = {"command": _CMD, "args": [], "env": {"TOK": "secret://acme"}}
DIRECT = {"command": _CMD, "args": ["-c", "pass"]}
AT = {"url": "https://a.example.com/"}


class Gateway:
    """One running MCP gateway, and what a new worker of the Bot would start."""

    def __init__(self, bot: Bot, home: Any, monkeypatch: Any) -> None:  # noqa: F811
        self.bot, self.home = bot, home
        execution = SimpleNamespace(
            selection_kind="template", template_id="kirocrew-mate-worker", member_id="m-1"
        )
        from kiro_crew import mate_worker

        monkeypatch.setattr(
            "kiro_crew.execution_context.read_session_execution", lambda _key: execution
        )
        monkeypatch.setattr(mate_worker, "is_own_worker_execution", lambda _e: True)
        monkeypatch.setattr(mate_worker, "mate_file_for_member", lambda _m: ORDINARY)
        monkeypatch.setattr(
            mate_worker,
            "worker_session_spec",
            lambda _base, _key: mate_worker.member_worker_spec(ORDINARY),
        )

    def boot(self, servers: dict[str, Any], **spec: Any) -> None:
        """Start the gateway over a Bot's file that holds *servers*, each selected."""
        rows = {"tools": [f"@{name}" for name in servers], "mcpServers": servers}
        self.bot.store(**{**rows, **spec})
        self.orch = _boot(self.home, frozenset({BY_NAME, "npm:@acme/mcp"}), mate_agents_dir())

    def unshare_all(self, monkeypatch: Any) -> None:
        """Turn the last shared server off, as the MCP Servers page does."""
        import asyncio
        from unittest.mock import AsyncMock

        path = config_path()
        stored = json.loads(path.read_text(encoding="utf-8"))
        stored["mcp_gateway"] = {"stub_servers": [], "overlay_dir": str(self.home.overlay)}
        path.write_text(json.dumps(stored), encoding="utf-8")
        _invalidate_config_cache()

        async def stop() -> None:
            self.orch._mcp_gateway_manager = None
            overlay_refresh.set_overlay_refresher(None)

        from kiro_crew.config.loader import KiroCrewConfig

        self.orch._cfg = KiroCrewConfig.load()
        self.orch._mcp_gateway_pending = None
        self.orch.dashboard_state = None
        self.orch.sessions = SimpleNamespace(refresh_defaults=AsyncMock())
        monkeypatch.setattr(self.orch, "_stop_mcp_broker", stop)
        assert asyncio.run(self.orch._apply_mcp_stub())["applied"]

    def refresh_fails(self, how: str) -> None:
        async def refused(register) -> dict[str, Any]:
            await register()
            return {"applied": False, "restart_required": True}

        async def raised(register) -> None:
            await register()
            raise RuntimeError("disk full")

        overlay_refresh.set_overlay_refresher(
            {"refused": refused, "raised": raised, "no-gateway": None}[how]
        )

    def starts(self, server: str) -> str:
        """``stub`` (the gateway's own entry wins), ``file`` (the Bot's entry) or ``none``."""
        from kiro_crew import mate_worker
        from kiro_crew.mcp_cleanup import mcp_entry_is_muted, mcp_entry_is_registry_governed

        found = mate_overlays.worker_overlay_spec(self.home.overlay, "chat-1")
        assert found is not None
        if server in found["mcpServers"]:
            return "stub"
        entry = (mate_worker.member_worker_spec(ORDINARY).get("mcpServers") or {}).get(server)
        if entry is None or mcp_entry_is_muted(entry) or mcp_entry_is_registry_governed(entry):
            return "none"
        return "file"


@pytest.fixture
def gateway(home, bot, monkeypatch) -> Gateway:  # noqa: F811
    from kiro_crew.mate_config import write_mate_config

    # The gateway serves only a file this instance recorded as the Bot's own.
    bot.path.unlink()
    write_mate_config(ORDINARY)
    path = config_path()
    stored = json.loads(path.read_text(encoding="utf-8"))
    stored["mcp_gateway"] = {"stub_servers": [BY_NAME, "npm:@acme/mcp"]}
    path.write_text(json.dumps(stored), encoding="utf-8")
    _invalidate_config_cache()
    _seed_store(**{BY_NAME: ([], None, {}), BY_VAULT: ([], VAULT["env"], VAULT["env"])})
    _spec(home.agents, "host", {BY_NAME: _srv()})
    return Gateway(bot, home, monkeypatch)


SAME = {"command": _CMD}
OFF = {"disabled": True}
REGISTRY = {"type": "registry"}

#: (id, server, stored entry, body sent, what a new worker starts, restart needed)
CASES = [
    ("none-to-routed", BY_NAME, None, SAME, "stub", False),
    ("none-to-routed-new-target", BY_NAME, None, DIRECT, "file", True),
    ("none-to-direct", "plain", None, DIRECT, "file", False),
    ("none-to-direct-url", "plain", None, AT, "file", False),
    ("routed-same", BY_NAME, _srv(), SAME, "stub", False),
    ("routed-to-new-target", BY_NAME, _srv(), DIRECT, "stub", True),
    ("routed-to-url", BY_NAME, _srv(), AT, "file", False),
    ("vault-to-direct", BY_VAULT, VAULT, DIRECT, "file", False),
    ("vault-to-url", BY_VAULT, VAULT, AT, "file", False),
    ("direct-to-direct", "plain", DIRECT, SAME, "file", False),
    ("off-to-same", BY_NAME, {**_srv(), **OFF}, SAME, "none", False),
    ("registry-to-routed", BY_NAME, REGISTRY, SAME, "stub", False),
    ("registry-to-direct", "plain", REGISTRY, DIRECT, "file", False),
]


@pytest.mark.parametrize(
    "server,stored,body,starts,restart", [c[1:] for c in CASES], ids=[c[0] for c in CASES]
)
def test_a_new_worker_starts_what_was_saved_or_the_answer_says_to_restart(
    gateway, server, stored, body, starts, restart
) -> None:
    gateway.boot({} if stored is None else {server: stored})
    status, served = gateway.bot.put(body, server=server)
    assert status in (200, 201), served
    assert (gateway.starts(server), served["gateway_restart_required"]) == (starts, restart)
    assert gateway.bot.reloads, "an open worker must be reloaded onto the same choice"


def test_a_server_that_was_not_selected_is_routed_once_it_is_sent(gateway) -> None:
    gateway.boot({BY_NAME: _srv()}, tools=[])
    status, served = gateway.bot.put(SAME, server=BY_NAME)
    assert (status, served["gateway_restart_required"]) == (200, False)
    assert gateway.starts(BY_NAME) == "stub"
    assert f"@{BY_NAME}" in gateway.bot.file()["tools"]


@pytest.mark.parametrize("server,stored", [(BY_NAME, _srv()), (BY_VAULT, VAULT)])
def test_a_removed_server_starts_nothing_and_its_stub_never_serves_a_new_one(
    gateway, server, stored
) -> None:
    """The stub outlives the removal, so the next server of that name must not get it."""
    gateway.boot({server: stored})
    assert gateway.starts(server) == "stub"
    status, served = gateway.bot.send("DELETE", ONE, server=server, revision=gateway.bot.revision())
    assert status == 200, served
    assert gateway.starts(server) == "none"
    status, served = gateway.bot.put(AT, server=server)
    assert (status, served["gateway_restart_required"]) == (201, False), served
    assert gateway.starts(server) == "file"


@pytest.mark.parametrize("how", ["refused", "raised", "no-gateway"])
@pytest.mark.parametrize(
    "server,stored,body,restart",
    [
        pytest.param(BY_VAULT, VAULT, DIRECT, True, id="vault-to-direct"),
        pytest.param(BY_NAME, _srv(), AT, True, id="routed-to-url"),
        pytest.param(BY_NAME, None, SAME, True, id="none-to-routed"),
        pytest.param("plain", None, DIRECT, False, id="none-to-direct"),
        pytest.param("plain", DIRECT, AT, False, id="direct-to-url"),
    ],
)
def test_a_refresh_that_fails_is_never_answered_as_done(
    gateway, how, server, stored, body, restart
) -> None:
    gateway.boot({} if stored is None else {server: stored})
    gateway.refresh_fails(how)
    status, served = gateway.bot.put(body, server=server)
    assert status in (200, 201), served
    assert served["gateway_restart_required"] is restart
    assert restart or gateway.starts(server) == "file"


@pytest.mark.parametrize("server,stored", [(BY_NAME, _srv()), (BY_VAULT, VAULT)])
def test_a_save_after_the_last_server_is_unshared_asks_for_no_restart(
    gateway, monkeypatch, server, stored
) -> None:
    """No gateway is left to hold an old target, so no worker can start one."""
    gateway.boot({server: stored})
    assert gateway.starts(server) == "stub"
    gateway.unshare_all(monkeypatch)
    status, served = gateway.bot.put(DIRECT, server=server)
    assert (status, served["gateway_restart_required"]) == (200, False), served
    assert gateway.starts(server) == "file"


def test_a_routing_that_cannot_be_read_is_not_answered_as_done(gateway, monkeypatch) -> None:
    from kiro_crew.dashboard.handlers import agent_capabilities

    class Unreadable:
        @staticmethod
        def load() -> None:
            raise OSError("config.json")

    gateway.boot({BY_VAULT: VAULT})
    monkeypatch.setattr(agent_capabilities, "KiroCrewConfig", Unreadable)
    status, served = gateway.bot.put(DIRECT, server=BY_VAULT)
    assert (status, served["gateway_restart_required"]) == (200, True), served


def test_the_capabilities_pages_save_follows_the_same_rule(gateway) -> None:
    """Its answer names the restart only when one is needed, as it did before."""
    from kiro_crew.agent_capabilities import CapabilityService
    from kiro_crew.dashboard.handlers import agent_capabilities as page

    service = CapabilityService(lambda *_a: {}, lambda *_a: [])
    gateway.boot({BY_VAULT: VAULT})

    async def save(value: dict[str, Any]) -> dict[str, Any]:
        body = {
            "revision": gateway_revision(),
            "preview_token": "",
            "operations": [
                {"section": "mcpServers", "id": BY_VAULT, "action": "set", "value": value}
            ],
        }
        return await page.save_and_refresh_overlays(
            lambda: page._put_routed(service, ORDINARY, body)
        )

    def gateway_revision() -> str:
        from kiro_crew import mate_capabilities

        return mate_capabilities.get(ORDINARY, {})["revision"]

    import asyncio

    assert "gateway_restart_required" not in asyncio.run(save(DIRECT))
    assert gateway.starts(BY_VAULT) == "file"
    gateway.boot({BY_VAULT: VAULT})
    gateway.refresh_fails("refused")
    assert asyncio.run(save(DIRECT))["gateway_restart_required"] is True


# ── the revision a save answers ──────────────────────────────────────────────


def _edit_by_hand_after_the_write(bot: Bot, monkeypatch) -> None:  # noqa: F811
    """A hand edit of ``tickets`` lands right after the next save writes the file."""
    from kiro_crew import mate_capabilities

    real = mate_capabilities.atomic_write

    def write(path, text, **kw):
        real(path, text, **kw)
        monkeypatch.setattr(mate_capabilities, "atomic_write", real)
        edited = json.loads(text)
        edited["mcpServers"]["tickets"]["args"] = ["--by-hand"]
        path.write_text(json.dumps(edited), encoding="utf-8")

    monkeypatch.setattr(mate_capabilities, "atomic_write", write)


def test_an_answers_revision_never_stands_for_a_later_hand_edit(
    bot, monkeypatch  # noqa: F811
) -> None:
    revision = bot.revision()
    _edit_by_hand_after_the_write(bot, monkeypatch)
    status, served = bot.send("PUT", ONE, {"revision": revision, "command": "/t"})
    assert status == 201, served
    body = {"revision": served["revision"], "command": "/t2"}
    status, served = bot.send("PUT", ONE, body)
    assert (status, served["error"]["code"]) == (409, "stale_revision")
    assert bot.file()["mcpServers"]["tickets"]["args"] == ["--by-hand"]


def _page_save(revision: str, args: list[str]) -> dict[str, Any]:
    from kiro_crew import mate_capabilities

    value = {"command": "/t", "args": args}
    op = {"section": "mcpServers", "id": "tickets", "action": "set", "value": value}
    body = {"revision": revision, "operations": [op], "preview_token": ""}
    return mate_capabilities.put(ORDINARY, body, {})


def _shown_args(view: dict[str, Any]) -> Any:
    rows = [r for r in view["rows"] if (r["section"], r["id"]) == ("mcpServers", "tickets")]
    return rows[0]["value"]["args"]


def test_the_pages_save_answers_the_file_it_wrote(bot) -> None:  # noqa: F811
    from kiro_crew import mate_capabilities

    saved = _page_save(bot.revision(), ["one"])
    assert saved == mate_capabilities.get(ORDINARY, {})


def test_two_page_saves_in_a_row_do_not_conflict(bot) -> None:  # noqa: F811
    first = _page_save(bot.revision(), ["one"])
    again = _page_save(first["revision"], ["one"])
    assert again["revision"] == first["revision"]
    assert _shown_args(_page_save(again["revision"], ["two"])) == ["two"]


@pytest.mark.parametrize("when", ["during-the-save", "after-the-save"])
def test_a_page_save_over_an_unseen_hand_edit_is_refused(
    bot, monkeypatch, when  # noqa: F811
) -> None:
    from kiro_crew.agent_capabilities import CapabilityError

    revision = bot.revision()
    if when == "during-the-save":
        _edit_by_hand_after_the_write(bot, monkeypatch)
    saved = _page_save(revision, ["one"])
    # What the page shows and the revision it holds are the same file.
    assert _shown_args(saved) == ["one"]
    if when == "after-the-save":
        edited = bot.file()
        edited["mcpServers"]["tickets"]["args"] = ["--by-hand"]
        bot.path.write_text(json.dumps(edited), encoding="utf-8")
    with pytest.raises(CapabilityError) as refused:
        _page_save(saved["revision"], ["two"])
    assert refused.value.code == "stale_revision"
    assert bot.file()["mcpServers"]["tickets"]["args"] == ["--by-hand"]
