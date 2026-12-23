"""The Owner routes of one Bot's MCP servers: ``/v1/crew/owner/bots/{slug}/mcp-servers``.

A command server is a program this machine runs, so these tests pin who may add one: the
machine owner, and no app, teammate, entry-port, internal or agent caller. They pin what
leaves: no value of an environment variable or a header is in any answer, log line, audit
row or memory line, through a write, a change, a removal and a failure. And they
pin what a write does to the Bot's file: the revision is compared, nothing is stored when
the audit log or the disk refuses, adding a server approves none of its tools, and the
approvals of a server whose launch changed are removed.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from guide_route_helpers import FakeState, run_guide_app
from member_goals_helpers import ORDINARY, _seed, _slug
from test_shared_crew_teammate_owner_access import TEAMMATES, _publish

from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache
from kiro_crew.config.paths import mate_agents_dir
from kiro_crew.dashboard import crew_api_owner_bot_mcp as bot_mcp
from kiro_crew.dashboard import route_access
from kiro_crew.dashboard import routes as routes_pkg
from kiro_crew.dashboard.crew_api_errors import answers_refusals_in_contract_shape
from kiro_crew.dashboard.crew_api_scopes import OWNER, ROUTES
from kiro_crew.mate_worker import MATE_WORKER_AGENT
from kiro_crew.testing.synthetic_credentials import github_classic

BASE = "/v1/crew/owner/bots/{slug}/mcp-servers"
ONE = BASE + "/{server}"
SERVED = {("GET", BASE), ("GET", ONE), ("PUT", ONE), ("DELETE", ONE)}
#: Shapeless on purpose: no redaction rule can know it, so only the design keeps it in.
SECRET = "plum-harbor-ninety-two"
COMMAND = {"command": "/opt/tools/tickets", "args": ["--stdio"]}
#: An entry that only points at the organization's MCP registry.
REGISTRY = {"type": "registry"}


@functools.cache
def _registered() -> tuple[tuple[str, str, Any], ...]:
    """The routes as the gateway registers them, with the HEAD each GET brings."""
    app = web.Application()
    routes_pkg.register_all(app)
    return tuple(
        (route.method, route.resource.canonical, route.handler)
        for route in app.router.routes()
        if route.resource is not None and route.resource.canonical.startswith(BASE)
    )


def _routes() -> tuple[tuple[str, str, Any], ...]:
    return tuple(route for route in _registered() if route[0] != "HEAD")


class _Log:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []
        self.fail_critical = False

    def log_api_access(self, **kw: Any) -> None:
        if kw.get("critical") and self.fail_critical:
            raise OSError("disk full")
        self.rows.append(kw)

    def ours(self) -> list[tuple[str, str, dict[str, Any]]]:
        return [
            (r["operation"].rsplit(".", 1)[1], r["outcome"], json.loads(r["resources"]))
            for r in self.rows
            if str(r.get("operation", "")).startswith("crew_api.owner_bots.mcp_servers.")
        ]


@pytest.fixture
def audit(monkeypatch) -> _Log:
    import kiro_crew.sel as sel_mod

    log = _Log()
    monkeypatch.setattr(sel_mod, "sel", lambda: log)
    monkeypatch.setattr(sel_mod, "sel_is_warm", lambda: True)
    return log


class _State(FakeState):
    def __init__(self) -> None:
        super().__init__()
        self.conversation_log = None
        self._agent_folder_signatures: dict[str, Any] = {}
        self.refreshed: list[str] = []

    def push_refresh(self, kind: str) -> None:
        self.refreshed.append(kind)


class Bot:
    """One Bot that owns its agent file, and the calls the tests make about it."""

    def __init__(self, reloads: list[str]) -> None:
        self.state = _State()
        self.slug = _slug(ORDINARY)
        self.path = mate_agents_dir() / f"{ORDINARY}.json"
        self.reloads = reloads

    def file(self) -> dict[str, Any]:
        return json.loads(self.path.read_text(encoding="utf-8"))

    def store(self, **spec: Any) -> None:
        self.path.write_text(json.dumps({"name": ORDINARY, **spec}), encoding="utf-8")

    def send(
        self, method: str, path: str = BASE, body: Any = None, *, server="tickets", who="owner", **q
    ) -> tuple[int, Any]:
        async def go(client):
            url = path.format(slug=self.slug, server=server)
            r = await client.request(method, url, json=body, params=q, headers={"X-Test-Auth": who})
            sent_json = r.content_type == "application/json" and method != "HEAD"
            return r.status, await r.json() if sent_json else None

        return run_guide_app(go, self.state, extra_routes=_registered())

    def revision(self) -> str:
        status, served = self.send("GET")
        assert status == 200, served
        return served["revision"]

    def put(self, body: dict[str, Any], server: str = "tickets", **kw: Any) -> tuple[int, Any]:
        return self.send("PUT", ONE, {"revision": self.revision(), **body}, server=server, **kw)


@pytest.fixture
def bot(audit, monkeypatch) -> Bot:
    from kiro_crew.dashboard import crewmate_worker_reload

    _seed()
    cfg = KiroCrewConfig.load()
    cfg.agents[ORDINARY].kiro_agent = ORDINARY
    cfg.save()
    _invalidate_config_cache()
    folder = mate_agents_dir()
    folder.mkdir(parents=True, exist_ok=True)
    base = {
        "name": MATE_WORKER_AGENT,
        "tools": ["@kirocrew-core", "@shared"],
        "mcpServers": {"kirocrew-core": {"command": "x"}, "shared": {"command": "y"}},
    }
    (folder / f"{MATE_WORKER_AGENT}.json").write_text(json.dumps(base), encoding="utf-8")
    reloads: list[str] = []
    monkeypatch.setattr(
        crewmate_worker_reload, "schedule_reload_workers", lambda _s, m, **_k: reloads.append(m)
    )
    made = Bot(reloads)
    made.store(tools=[], mcpServers={})
    return made


def _code(served: Any) -> str:
    return served["error"]["code"]


# ── who may call ─────────────────────────────────────────────────────────────

CALLS = [
    ("GET", BASE, None),
    ("GET", ONE, None),
    ("PUT", ONE, {"revision": "r", **COMMAND}),
    ("DELETE", ONE, None),
]


def test_no_route_tries_a_server_and_no_text_says_one_does() -> None:
    """The four routes are all there is, in every table and in the published contract."""
    root = Path(__file__).resolve().parents[1]
    spec = json.loads(
        (root / "packages/crew-sdk/spec/crew-api.openapi.json").read_text(encoding="utf-8")
    )
    published = {
        (method.upper(), path)
        for path, item in spec["paths"].items()
        if path.startswith(BASE)
        for method in item
        if method in ("get", "put", "post", "patch", "delete")
    }
    assert published == SERVED
    for table in (ROUTES, route_access.ROUTES):
        assert {key for key in table if key[1].startswith(BASE)} == SERVED
    assert not answers_refusals_in_contract_shape(f"{ONE}/check".format(slug="s", server="t"))
    said = json.dumps([item for path, item in spec["paths"].items() if path.startswith(BASE)])
    said += json.dumps(
        [s for name, s in spec["components"]["schemas"].items() if "BotMcpServer" in name]
    )
    said += Path(bot_mcp.__file__).read_text(encoding="utf-8")
    said += (root / "packages/crew-sdk/tools/operation_names.json").read_text(encoding="utf-8")
    for word in (
        "mcp-servers/{server}/check",
        "mcp_servers_server_check",
        "McpServerCheck",
        "check_in_progress",
        "needs_sign_in",
        "probe_server",
        "checked status",
    ):
        assert word not in said, word


def test_each_route_is_an_owner_row_that_refuses_in_the_contracts_shape() -> None:
    assert {(m, p) for m, p, _ in _routes()} == SERVED
    for key in SERVED:
        assert ROUTES[key].api_tier == OWNER, key
        assert key in route_access.ROUTES, key
        assert answers_refusals_in_contract_shape(key[1].format(slug="s", server="t")), key


@pytest.mark.parametrize("method,path,body", CALLS)
@pytest.mark.parametrize("who", ["app", "internal", "internal-unattested", "internal-app", ""])
def test_a_caller_that_is_not_the_owner_is_refused(bot, who, method, path, body) -> None:
    """An app, an agent's own tool call, a bare internal secret, and no credential."""
    before = bot.path.read_bytes()
    status, served = bot.send(method, path, body, who=who)
    assert (status, _code(served)) == (403, "owner_only")
    assert bot.path.read_bytes() == before


@pytest.mark.parametrize("method,path,body", CALLS)
@pytest.mark.parametrize("who", TEAMMATES)
def test_a_shared_crew_teammate_is_refused(bot, monkeypatch, who, method, path, body) -> None:
    monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "1")
    before = bot.path.read_bytes()
    app = web.Application()
    bot.state.owner_id = "U_HOST_OWNER"
    app["state"] = bot.state
    names = {"slug": bot.slug, "server": "tickets"}
    request = make_mocked_request(method, path.format(**names), app=app, match_info=names)
    _publish(request, who)
    handler = {(m, p): h for m, p, h in _routes()}[(method, path)]
    response = asyncio.run(handler(request))
    assert (response.status, _code(json.loads(response.body))) == (403, "owner_only")
    assert bot.path.read_bytes() == before


@pytest.mark.parametrize("method,path,body", CALLS)
def test_the_entry_port_refuses_the_owners_own_credential(bot, method, path, body):
    """The gate of the entry port, in front of the routes the gateway registers."""
    from kiro_crew.dashboard import entry_gate

    class _Gate(entry_gate.EntryGate):
        def __init__(self) -> None:
            pass

        def owns(self, _request: web.Request) -> bool:
            return True

    before = bot.path.read_bytes()

    async def go() -> tuple[int, Any]:
        from aiohttp.test_utils import TestClient, TestServer

        ref = entry_gate.GateRef()
        ref.gate = _Gate()
        app = web.Application(middlewares=[entry_gate.entry_gate_middleware])
        app["state"] = bot.state
        app[entry_gate.ENTRY_GATE_APP_KEY] = ref
        for m, p, handler in _routes():
            app.router.add_route(m, p, handler)
        async with TestClient(TestServer(app)) as client:
            url = path.format(slug=bot.slug, server="tickets")
            r = await client.request(method, url, json=body, headers={"Authorization": "Bearer x"})
            return r.status, await r.json()

    status, served = asyncio.run(go())
    assert (status, _code(served)) == (403, "owner_only")
    assert served["error"]["message"] == "Owner routes are answered on the Crew's own computer."
    assert bot.path.read_bytes() == before


# ── what a write does ────────────────────────────────────────────────────────


def test_adding_a_command_server_stores_and_mounts_it_and_approves_nothing(bot, audit) -> None:
    status, served = bot.put({**COMMAND, "env": {"TICKETS_TOKEN": {"value": SECRET}}})
    assert status == 201, served
    stored = bot.file()
    assert stored["mcpServers"] == {"tickets": {**COMMAND, "env": {"TICKETS_TOKEN": SECRET}}}
    assert stored["tools"] == ["@tickets"]
    assert not stored.get("allowedTools") and not stored.get("autoApprove")
    assert served == {
        "object": "crew.bot_mcp_server",
        "name": "tickets",
        "revision": bot.revision(),
        **COMMAND,
        "env": {"TICKETS_TOKEN": {"set": True, "stored_in": "agent_file"}},
        "status": {"state": "not_checked"},
        "gateway_restart_required": False,
    }
    # The Bot's idle workers take the file now, a busy one when its turn ends.
    assert (bot.reloads, bot.state.refreshed) == ([ORDINARY], ["agents"])
    row = {
        "bot": ORDINARY,
        "server": "tickets",
        "action": "add",
        "kind": "command",
        "launch_changed": True,
    }
    assert audit.ours() == [("write", "requested", row), ("write", "ok", row)]


def test_adding_a_url_server(bot) -> None:
    url = "https://mcp.example.com/v1"
    status, served = bot.put({"url": url, "headers": {"X-Key": {"value": SECRET}}})
    assert status == 201, served
    assert bot.file()["mcpServers"]["tickets"] == {"url": url, "headers": {"X-Key": SECRET}}
    assert served["url"] == url and "command" not in served
    assert served["headers"] == {"X-Key": {"set": True, "stored_in": "agent_file"}}


def test_a_change_replaces_the_server_and_keeps_what_it_says_to_keep(bot) -> None:
    bot.put({**COMMAND, "env": {"A": {"value": SECRET}, "B": {"value": "b"}}})
    status, served = bot.put({**COMMAND, "env": {"A": {"keep": True}, "C": {"value": "c"}}})
    assert status == 200, served
    assert bot.file()["mcpServers"]["tickets"]["env"] == {"A": SECRET, "C": "c"}


def test_a_kept_value_that_looks_like_a_mask_is_kept(bot) -> None:
    bot.store(tools=["@tickets"], mcpServers={"tickets": {**COMMAND, "env": {"A": "***"}}})
    status, served = bot.put({**COMMAND, "env": {"A": {"keep": True}}})
    assert status == 200, served
    assert bot.file()["mcpServers"]["tickets"]["env"] == {"A": "***"}


def test_a_masked_argument_sent_back_keeps_the_stored_one(bot) -> None:
    args = ["--api-key", SECRET, "--stdio"]
    bot.store(tools=["@tickets"], mcpServers={"tickets": {"command": "t", "args": args}})
    _, served = bot.send("GET", ONE)
    assert SECRET not in json.dumps(served) and bot_mcp.MASK in served["args"]
    status, served = bot.put({"command": "t", "args": served["args"]})
    assert status == 200, served
    assert bot.file()["mcpServers"]["tickets"]["args"] == args


@pytest.mark.parametrize(
    "sent",
    [
        ["--token", bot_mcp.MASK],
        ["--api-key", "new", "--token", bot_mcp.MASK],
        ["--api-key", bot_mcp.MASK, "--token", bot_mcp.MASK, bot_mcp.MASK],
    ],
    ids=["one-removed-before-it", "one-changed-before-it", "one-the-read-never-showed"],
)
def test_a_masked_argument_never_stands_for_another_ones_secret(bot, sent) -> None:
    args = ["--api-key", SECRET, "--token", f"{SECRET}-2"]
    bot.store(tools=["@tickets"], mcpServers={"tickets": {"command": "t", "args": args}})
    shown = bot.send("GET", ONE)[1]["args"]
    assert shown == ["--api-key", bot_mcp.MASK, "--token", bot_mcp.MASK]
    status, served = bot.put({"command": "t", "args": sent})
    assert (status, _code(served)) == (400, "invalid_request"), served
    assert bot.file()["mcpServers"]["tickets"]["args"] == args


def test_removing_a_server_takes_its_values_and_its_tools_rows_with_it(bot, audit) -> None:
    bot.put({**COMMAND, "env": {"A": {"value": SECRET}}})
    spec = bot.file()
    spec["allowedTools"] = ["@tickets/read"]
    bot.path.write_text(json.dumps(spec), encoding="utf-8")
    audit.rows.clear()
    status, served = bot.send("DELETE", ONE, revision=bot.revision())
    assert status == 200, served
    assert served == {
        "object": "crew.bot_mcp_server.deleted",
        "name": "tickets",
        "revision": bot.revision(),
        "deleted": True,
    }
    text = bot.path.read_text(encoding="utf-8")
    assert SECRET not in text and "tickets" not in text
    row = {"bot": ORDINARY, "server": "tickets", "action": "remove"}
    assert audit.ours() == [("remove", "requested", row), ("remove", "ok", row)]


# ── approvals ────────────────────────────────────────────────────────────────

APPROVED = {
    "tools": ["@tickets"],
    "allowedTools": ["@tickets/write", "@other/read"],
}


AT_A = {"url": "https://a.example.com/"}
WITH_ENV = {**COMMAND, "env": {"PATH": "/a", "B": "secret://b"}}
WITH_HEADER = {**AT_A, "headers": {"X-Key": "k"}}
KEEP = {"keep": True}


@pytest.mark.parametrize(
    "stored,body",
    [
        pytest.param(COMMAND, {**COMMAND, "command": "/opt/tools/new"}, id="command"),
        pytest.param(COMMAND, {**COMMAND, "args": ["--other"]}, id="args"),
        pytest.param(COMMAND, {**COMMAND, "env": {"PATH": {"value": "/a"}}}, id="env-added"),
        pytest.param(WITH_ENV, {**COMMAND, "env": {"B": KEEP}}, id="env-removed"),
        pytest.param(
            WITH_ENV, {**COMMAND, "env": {"PATH": {"value": "/b"}, "B": KEEP}}, id="env-value"
        ),
        pytest.param(
            WITH_ENV, {**COMMAND, "env": {"PATH": KEEP, "B": {"value": "b"}}}, id="env-reference"
        ),
        pytest.param(AT_A, {"url": "https://b.example.com/"}, id="url"),
        pytest.param(AT_A, {**AT_A, "headers": {"X-Key": {"value": "k"}}}, id="header-added"),
        pytest.param(WITH_HEADER, AT_A, id="header-removed"),
        pytest.param(
            WITH_HEADER, {**AT_A, "headers": {"X-Key": {"value": "other"}}}, id="header-value"
        ),
        pytest.param(COMMAND, AT_A, id="kind"),
        pytest.param({**AT_A, "type": "http"}, COMMAND, id="kind-back"),
    ],
)
def test_a_changed_launch_loses_the_approvals_saved_for_the_old_one(bot, stored, body) -> None:
    entry = {**stored, "autoApprove": ["read"]}
    bot.store(**APPROVED, mcpServers={"tickets": entry, "other": {"command": "o"}})
    status, served = bot.put(body)
    assert status == 200, served
    stored_now = bot.file()
    assert stored_now["allowedTools"] == ["@other/read"]
    assert not stored_now["mcpServers"]["tickets"].get("autoApprove")


@pytest.mark.parametrize(
    "stored,body",
    [
        pytest.param(COMMAND, COMMAND, id="command"),
        pytest.param({"command": "t"}, {"command": "t", "args": [], "env": {}}, id="empty"),
        pytest.param(
            WITH_ENV, {**COMMAND, "env": {"PATH": {"value": "/a"}, "B": KEEP}}, id="same-values"
        ),
        pytest.param(WITH_HEADER, {**AT_A, "headers": {"X-Key": KEEP}}, id="kept-header"),
        pytest.param(
            {**AT_A, "type": "http", "command": "http", "oauth": {"clientId": "c"}},
            AT_A,
            id="placeholder",
        ),
        pytest.param({**COMMAND, "url": "https://a.example.com/"}, COMMAND, id="unused-url"),
    ],
)
def test_a_rewrite_that_changes_no_value_keeps_the_approvals(bot, stored, body) -> None:
    entry = {**stored, "autoApprove": ["read"]}
    bot.store(**APPROVED, mcpServers={"tickets": entry, "other": {"command": "o"}})
    status, served = bot.put(body)
    assert status == 200, served
    stored_now = bot.file()
    assert stored_now["allowedTools"] == APPROVED["allowedTools"]
    now = stored_now["mcpServers"]["tickets"]
    assert now["autoApprove"] == ["read"]
    assert now.get("oauth") == stored.get("oauth")


def test_the_new_launch_and_the_loss_of_its_approvals_are_one_write(bot, monkeypatch) -> None:
    """No file ever holds the new launch beside the old approvals."""
    from kiro_crew import mate_capabilities

    written: list[dict[str, Any]] = []
    real = mate_capabilities.atomic_write

    def write(path, text, **kw):
        written.append(json.loads(text))
        return real(path, text, **kw)

    monkeypatch.setattr(mate_capabilities, "atomic_write", write)
    bot.store(**APPROVED, mcpServers={"tickets": COMMAND, "other": {"command": "o"}})
    assert bot.put({**COMMAND, "env": {"PATH": {"value": "/b"}}})[0] == 200
    assert [(spec["mcpServers"]["tickets"]["env"], spec["allowedTools"]) for spec in written] == [
        ({"PATH": "/b"}, ["@other/read"])
    ]


def _rule(effect: str, *match: str) -> dict[str, Any]:
    return {"rules": [{"capability": "mcp", "effect": effect, "match": list(match)}]}


@pytest.mark.parametrize("pattern", ["tickets/*", "tickets/read", "tickets"])
@pytest.mark.parametrize("servers", [{}, {"tickets": {"command": "old"}}], ids=["new", "changed"])
def test_a_launch_an_allow_rule_already_covers_is_refused(bot, audit, servers, pattern) -> None:
    rules = _rule("allow", "other/*", pattern)
    bot.store(tools=[], mcpServers=servers, permissions=rules)
    before = bot.path.read_bytes()
    status, served = bot.put(COMMAND)
    assert (status, _code(served)) == (409, "approval_rule_exists"), served
    assert bot.path.read_bytes() == before
    assert [row for row in audit.ours() if row[1] == "ok"] == []


@pytest.mark.parametrize(
    "rules",
    [_rule("deny", "tickets/*"), _rule("ask", "tickets/*"), _rule("allow", "other/*")],
    ids=["deny", "ask", "another-server"],
)
def test_a_rule_that_allows_none_of_its_tools_stops_no_write_and_stays(bot, rules) -> None:
    bot.store(tools=[], mcpServers={}, permissions=rules)
    status, served = bot.put(COMMAND)
    assert status == 201, served
    assert bot.file()["permissions"] == rules


def test_an_allow_rule_does_not_stop_a_write_that_keeps_the_launch(bot) -> None:
    rules = _rule("allow", "tickets/*")
    bot.store(tools=["@tickets"], mcpServers={"tickets": COMMAND}, permissions=rules)
    status, served = bot.put(COMMAND)
    assert status == 200, served
    assert bot.file()["permissions"] == rules


HIDDEN = {
    "disabled": True,
    "disabledTools": ["wipe"],
    "timeout": 9,
    "timeoutMs": 9000,
    "cwd": "/srv",
    "x-note": {"kept": 1},
}


@pytest.mark.parametrize(
    "stored,body",
    [
        pytest.param(COMMAND, COMMAND, id="rewrite"),
        pytest.param(COMMAND, {"command": "/opt/tools/new"}, id="command"),
        pytest.param(COMMAND, {**COMMAND, "env": {"A": {"value": "a"}}}, id="env"),
        pytest.param(AT_A, {"url": "https://b.example.com/"}, id="url"),
        pytest.param(COMMAND, AT_A, id="kind"),
    ],
)
def test_a_write_keeps_every_field_it_does_not_take(bot, stored, body) -> None:
    bot.store(tools=["@tickets"], mcpServers={"tickets": {**stored, **HIDDEN}})
    status, served = bot.put(body)
    assert status == 200, served
    assert HIDDEN.items() <= bot.file()["mcpServers"]["tickets"].items()


@pytest.mark.parametrize(
    "body", [{"url": "https://b.example.com/"}, COMMAND], ids=["address", "kind"]
)
@pytest.mark.parametrize(
    "sign_in",
    [
        {"oauth": {"clientId": "c", "clientSecret": SECRET}},
        {"x-login": github_classic()},
    ],
    ids=["oauth", "a-credential-by-its-shape"],
)
def test_a_stored_sign_in_never_follows_the_server_to_a_new_address(bot, body, sign_in) -> None:
    bot.store(tools=["@tickets"], mcpServers={"tickets": {**AT_A, **sign_in}})
    status, served = bot.put(body)
    assert status == 200, served
    assert not set(sign_in) & set(bot.file()["mcpServers"]["tickets"])


@pytest.mark.parametrize(
    "stored,body",
    [
        pytest.param({**AT_A, "headers": {"V": "2"}}, {"url": "https://b.example.com/"}, id="url"),
        pytest.param({**AT_A, "headers": {"V": "2"}}, COMMAND, id="to-command"),
        pytest.param({**COMMAND, "env": {"V": "2"}}, AT_A, id="to-url"),
    ],
)
def test_a_setting_that_repeats_a_header_or_env_value_stays(bot, stored, body) -> None:
    """A tool the owner switched off stays off though its name holds a header's value."""
    held = {"disabledTools": ["delete_v2"], "cwd": "/srv/2", "x-note": {"kept": "2"}}
    bot.store(tools=["@tickets"], mcpServers={"tickets": {**stored, **held}})
    status, served = bot.put(body)
    assert status == 200, served
    assert held.items() <= bot.file()["mcpServers"]["tickets"].items()


def test_a_changed_header_keeps_the_sign_in_of_the_same_address(bot) -> None:
    sign_in = {"oauth": {"clientId": "c", "clientSecret": SECRET}}
    bot.store(tools=["@tickets"], mcpServers={"tickets": {**AT_A, **sign_in}})
    assert bot.put({**AT_A, "headers": {"X-Key": {"value": "k"}}})[0] == 200
    assert bot.file()["mcpServers"]["tickets"]["oauth"] == sign_in["oauth"]


def test_a_new_server_takes_no_approval_left_from_an_old_one_of_its_name(bot) -> None:
    bot.store(tools=["@tickets/read"], allowedTools=["@tickets"], mcpServers={})
    status, served = bot.put(COMMAND)
    assert status == 201, served
    stored = bot.file()
    assert (stored["tools"], stored.get("allowedTools") or []) == (["@tickets"], [])


@pytest.mark.parametrize("field", ["autoApprove", "allowedTools", "disabled", "oauth"])
def test_a_field_the_route_does_not_know_is_400_and_not_repeated(bot, field) -> None:
    before = bot.path.read_bytes()
    status, served = bot.put({**COMMAND, field: ["*"]})
    assert (status, _code(served)) == (400, "invalid_request")
    assert field not in json.dumps(served)
    assert bot.path.read_bytes() == before


# ── what a write refuses ─────────────────────────────────────────────────────

URL = {"url": "https://a.example.com/"}


@pytest.mark.parametrize(
    "body,code",
    [
        ({}, "invalid_request"),
        ({**COMMAND, **URL}, "invalid_request"),
        ({**COMMAND, "headers": {}}, "invalid_request"),
        ({**URL, "args": []}, "invalid_request"),
        ({"command": ""}, "invalid_request"),
        ({"command": 7}, "invalid_request"),
        ({"command": "a\0b"}, "invalid_request"),
        ({"command": "a", "args": "b"}, "invalid_request"),
        ({"url": "ftp://a.example.com/"}, "invalid_request"),
        ({"url": "https:///nohost"}, "invalid_request"),
        ({"url": "https://[bad"}, "invalid_request"),
        ({**COMMAND, "env": []}, "invalid_request"),
        ({**COMMAND, "env": {"A": SECRET}}, "invalid_request"),
        ({**COMMAND, "env": {"A": {"value": 1}}}, "invalid_request"),
        ({**COMMAND, "env": {"A": {"value": "***"}}}, "invalid_request"),
        ({**COMMAND, "env": {"A": {"keep": False}}}, "invalid_request"),
        ({**COMMAND, "env": {"A": {"keep": True}}}, "invalid_request"),
        ({**COMMAND, "env": {"A=B": {"value": SECRET}}}, "invalid_request"),
        ({**COMMAND, "env": {"A": {"secret": SECRET}}}, "unsupported_parameter"),
        ({**COMMAND, "env": {"A": {"value": "secret://slack"}}}, "unsupported_parameter"),
        ({**URL, "headers": {"A": {"secret": SECRET}}}, "unsupported_parameter"),
        ({**URL, "headers": {"A": {"value": SECRET + "\r\nB: c"}}}, "invalid_request"),
    ],
)
def test_a_definition_that_is_not_valid_is_400_and_nothing_is_stored(bot, audit, body, code):
    before = bot.path.read_bytes()
    status, served = bot.put(body)
    assert (status, _code(served)) == (400, code), served
    assert SECRET not in json.dumps(served)
    assert bot.path.read_bytes() == before
    assert [outcome for _, outcome, _ in audit.ours()] == ["error"]


def test_a_kept_header_never_follows_the_server_to_a_new_address(bot) -> None:
    bot.put({**URL, "headers": {"X-Key": {"value": SECRET}}})
    before = bot.path.read_bytes()
    keep = {"headers": {"X-Key": {"keep": True}}}
    status, served = bot.put({"url": "https://b.example.com/", **keep})
    assert (status, _code(served), served["error"]["param"]) == (400, "invalid_request", "headers")
    assert bot.path.read_bytes() == before
    assert bot.put({**URL, **keep})[0] == 200


@pytest.mark.parametrize(
    "name", ["shared", "SHARED", "kirocrew-core", "kirocrew-new", "builtin", "BUILTIN"]
)
def test_a_name_of_kiro_crews_own_servers_is_409(bot, name) -> None:
    status, served = bot.put(COMMAND, server=name)
    assert (status, _code(served)) == (409, "name_taken")
    assert bot.send("DELETE", ONE, server=name, revision=bot.revision())[0] == 404
    assert bot.file()["mcpServers"] == {}


def test_a_server_named_like_the_built_in_tools_goes_and_leaves_their_rows(bot) -> None:
    rows = {"tools": ["@builtin/read", "@x"], "allowedTools": ["@builtin/read"]}
    bot.store(**rows, mcpServers={"builtin": COMMAND, "x": {"command": "x"}})
    assert bot.send("GET", ONE, server="builtin")[0] == 200
    status, served = bot.put(COMMAND, server="builtin")
    assert (status, _code(served)) == (409, "name_taken"), served
    assert bot.send("DELETE", ONE, server="builtin", revision=bot.revision())[0] == 200
    stored = bot.file()
    assert stored["mcpServers"] == {"x": {"command": "x"}}
    assert {key: sorted(stored[key]) for key in rows} == rows


def test_a_server_that_differs_only_in_case_from_a_workers_own_is_the_bots(bot) -> None:
    bot.store(tools=["@Shared"], mcpServers={"Shared": COMMAND})
    assert [row["name"] for row in bot.send("GET")[1]["data"]] == ["Shared"]
    assert bot.send("GET", ONE, server="Shared")[0] == 200
    assert bot.send("GET", ONE, server="shared")[0] == 404
    status, served = bot.put({"command": "/new"}, server="Shared")
    assert status == 200, served
    assert bot.file()["mcpServers"]["Shared"]["command"] == "/new"
    assert bot.send("DELETE", ONE, server="Shared", revision=bot.revision())[0] == 200
    assert bot.file()["mcpServers"] == {}


@pytest.mark.parametrize("held,sent", [("Tickets", "tickets"), ("tickets", "TICKETS")])
def test_a_second_server_that_differs_only_in_case_is_409(bot, held, sent) -> None:
    bot.store(tools=[f"@{held}"], mcpServers={held: COMMAND})
    before = bot.path.read_bytes()
    status, served = bot.put(COMMAND, server=sent)
    assert (status, _code(served)) == (409, "name_taken"), served
    assert bot.path.read_bytes() == before


@pytest.mark.parametrize("name", ["a b", ".a", "a..b", "a" * 129, "a@b"])
def test_a_name_a_rule_cannot_carry_is_400(bot, name) -> None:
    status, served = bot.put(COMMAND, server=name)
    assert (status, _code(served), served["error"]["param"]) == (400, "invalid_request", "server")


def test_an_oddly_named_server_already_in_the_file_can_still_be_removed(bot) -> None:
    bot.store(tools=[], mcpServers={"a b": COMMAND})
    status, served = bot.send("DELETE", ONE, server="a b", revision=bot.revision())
    assert status == 200, served
    assert bot.file()["mcpServers"] == {}


def test_too_many_saved_approvals_to_clear_at_once_is_400_and_changes_nothing(bot, audit) -> None:
    """The old launch keeps its approvals, so no new one ever runs under them."""
    approved = [f"@tickets/t{i}" for i in range(300)]
    bot.store(tools=["@tickets"], allowedTools=approved, mcpServers={"tickets": COMMAND})
    before = bot.path.read_bytes()
    status, served = bot.put({"command": "/opt/tools/new"})
    assert (status, _code(served)) == (400, "invalid_request")
    assert "approvals" in served["error"]["message"]
    assert (bot.path.read_bytes(), bot.reloads) == (before, [])
    assert [outcome for _, outcome, _ in audit.ours()] == ["error"]
    bot.store(tools=["@tickets"], allowedTools=approved[:200], mcpServers={"tickets": COMMAND})
    assert bot.put({"command": "/opt/tools/new"})[0] == 200
    assert not bot.file().get("allowedTools")


# ── the revision, and what cannot be done ────────────────────────────────────

EXISTING = {"tools": ["@tickets"], "mcpServers": {"tickets": COMMAND}}


def _write(bot: Bot, action: str, revision: str | None) -> tuple[int, Any]:
    """One add, change or removal of ``tickets`` against *revision*."""
    if action == "remove":
        return bot.send("DELETE", ONE, **({"revision": revision} if revision else {}))
    body = {**COMMAND, **({"revision": revision} if revision else {})}
    return bot.send("PUT", ONE, body)


@pytest.fixture(params=["add", "change", "remove"])
def action(request, bot) -> str:
    if request.param != "add":
        bot.store(**EXISTING)
    return request.param


def test_a_stale_revision_is_409_and_nothing_is_written(bot, action) -> None:
    old = bot.revision()
    bot.path.write_text(json.dumps({**bot.file(), "prompt": "new"}), encoding="utf-8")
    before = bot.path.read_bytes()
    status, served = _write(bot, action, old)
    assert (status, _code(served)) == (409, "stale_revision")
    assert bot.path.read_bytes() == before


def test_a_save_that_lands_after_the_route_read_is_still_409(bot, action, monkeypatch) -> None:
    """The revision is compared again under the file's lock."""
    real = bot_mcp._save

    async def late(*args):
        bot.path.write_text(json.dumps({**bot.file(), "prompt": "new"}), encoding="utf-8")
        return await real(*args)

    monkeypatch.setattr(bot_mcp, "_save", late)
    status, served = _write(bot, action, bot.revision())
    assert (status, _code(served)) == (409, "stale_revision")
    assert bot.file()["prompt"] == "new"


def test_a_missing_revision_is_400(bot, action) -> None:
    before = bot.path.read_bytes()
    status, served = _write(bot, action, None)
    assert (status, _code(served), served["error"]["param"]) == (
        400,
        "invalid_request",
        "revision",
    )
    assert bot.path.read_bytes() == before


def test_a_bot_no_one_has_is_404(bot, action) -> None:
    bot.slug = "nobody"
    status, served = _write(bot, action, "r")
    assert (status, _code(served)) == (404, "not_found")


def test_a_slug_two_bots_share_is_409_until_one_is_named(bot, action) -> None:
    revision = bot.revision()
    cfg = KiroCrewConfig.load()
    twin = ORDINARY.upper()
    cfg.agents[twin] = type(cfg.agents[ORDINARY])(kiro_agent="kirocrew")
    cfg.save()
    _invalidate_config_cache()
    if _slug(twin) != bot.slug:
        pytest.skip("these two names do not share a slug")
    status, served = _write(bot, action, revision)
    assert (status, _code(served)) == (409, "ambiguous_slug")


def test_a_bot_with_no_file_of_its_own_is_409(bot, action) -> None:
    revision = bot.revision()
    cfg = KiroCrewConfig.load()
    cfg.agents[ORDINARY].kiro_agent = "kirocrew"
    cfg.save()
    _invalidate_config_cache()
    before = bot.path.read_bytes()
    status, served = _write(bot, action, revision)
    assert (status, _code(served)) == (409, "bot_file_required")
    assert bot.path.read_bytes() == before


def test_a_write_that_cannot_be_recorded_is_not_made(bot, action, audit) -> None:
    revision, before = bot.revision(), bot.path.read_bytes()
    audit.fail_critical = True
    status, served = _write(bot, action, revision)
    assert (status, _code(served)) == (503, "audit_unavailable")
    assert (bot.path.read_bytes(), bot.reloads) == (before, [])


def test_a_write_the_disk_refuses_is_503_and_the_old_file_stays(
    bot, action, audit, monkeypatch
) -> None:
    from kiro_crew import mate_capabilities

    def full(*_a, **_k):
        raise OSError(f"no space for {SECRET}")

    revision, before = bot.revision(), bot.path.read_bytes()
    monkeypatch.setattr(mate_capabilities, "atomic_write", full)
    status, served = _write(bot, action, revision)
    assert (status, _code(served)) == (503, "capabilities_unavailable")
    assert SECRET not in json.dumps(served)
    assert (bot.path.read_bytes(), bot.reloads) == (before, [])
    assert [outcome for _, outcome, _ in audit.ours()] == ["requested", "error"]


def test_an_unreadable_record_of_revoked_approvals_is_503(bot, action, audit, monkeypatch) -> None:
    from kiro_crew import mate_capabilities
    from kiro_crew.mate_approval_revocations import RevocationsUnreadable

    def damaged(*_a, **_k):
        raise RevocationsUnreadable("revoked-approvals.json is unreadable")

    revision, before = bot.revision(), bot.path.read_bytes()
    monkeypatch.setattr(mate_capabilities, "atomic_write", damaged)
    status, served = _write(bot, action, revision)
    assert (status, _code(served)) == (503, "capabilities_unavailable")
    assert bot.path.read_bytes() == before
    assert [outcome for _, outcome, _ in audit.ours()] == ["requested", "error"]


def test_a_server_the_policy_refuses_is_not_stored_but_can_go(bot, action, monkeypatch) -> None:
    monkeypatch.setattr(bot_mcp, "_policy_refuses", lambda name: name == "tickets")
    before = bot.path.read_bytes()
    status, served = _write(bot, action, bot.revision())
    if action == "remove":
        assert status == 200, served
        return
    assert (status, _code(served)) == (403, "blocked_by_policy")
    assert bot.path.read_bytes() == before


@pytest.mark.parametrize(
    "rules,refused",
    [
        ({"mode": "deny", "deny": ["@tickets"]}, True),
        ({"mode": "deny", "deny": ["@tickets", "@tickets/delete"]}, True),
        ({"mode": "deny", "deny": ["@tickets/delete"]}, False),
        ({"mode": "deny", "deny": ["@other"]}, False),
        ({"mode": "allow", "allow": ["@other", "@other/read"]}, True),
        ({"mode": "allow", "allow": ["@tickets"]}, False),
        ({"mode": "allow", "allow": ["@tickets/read"]}, False),
    ],
    ids=lambda v: "-".join(v.get("allow", v.get("deny"))) if isinstance(v, dict) else str(v),
)
def test_a_server_is_refused_when_the_policy_allows_none_of_its_tools(
    monkeypatch, rules, refused
) -> None:
    from kiro_crew.platform import context
    from kiro_crew.platform.governance import parse_policy

    ceiling = parse_policy({"version": 1, "boot": {}, "mcp": rules})
    monkeypatch.setattr(context, "current_context", lambda: SimpleNamespace(governance=ceiling))
    assert bot_mcp._policy_refuses("tickets") is refused


def test_a_policy_that_cannot_be_read_refuses(monkeypatch) -> None:
    from kiro_crew.platform import governance

    def broken(*_a, **_k):
        raise ValueError("bad policy")

    monkeypatch.setattr(governance, "gate_decision", broken)
    assert bot_mcp._policy_refuses("tickets") is True


def test_with_no_policy_a_server_is_allowed() -> None:
    assert bot_mcp._policy_refuses("tickets") is False


# ── reads ────────────────────────────────────────────────────────────────────


def test_a_read_lists_only_what_the_bots_file_adds(bot) -> None:
    bot.store(tools=[], mcpServers={"shared": {"command": "z"}, "tickets": COMMAND})
    status, served = bot.send("GET")
    assert status == 200, served
    assert (served["object"], [row["name"] for row in served["data"]]) == ("list", ["tickets"])
    assert bot.send("GET", ONE)[1] == served["data"][0]


@pytest.mark.parametrize("method,path", [("GET", ONE), ("DELETE", ONE)])
def test_a_server_the_bot_does_not_have_is_404(bot, method, path) -> None:
    query = {"revision": bot.revision()} if method == "DELETE" else {}
    status, served = bot.send(method, path, **query)
    assert (status, _code(served)) == (404, "not_found")


def test_a_url_shows_neither_its_password_nor_its_query(bot) -> None:
    bot.store(
        tools=[], mcpServers={"tickets": {"url": f"https://u:{SECRET}@a.example.com/?k={SECRET}"}}
    )
    status, served = bot.send("GET", ONE)
    assert status == 200 and SECRET not in json.dumps(served)


def test_a_vault_reference_the_page_stored_reads_as_kept_in_the_vault(bot) -> None:
    entry = {**COMMAND, "env": {"A": "secret://tickets", "B": ""}}
    bot.store(tools=[], mcpServers={"tickets": entry})
    _, served = bot.send("GET", ONE)
    assert served["env"] == {
        "A": {"set": True, "stored_in": "vault"},
        "B": {"set": False, "stored_in": "agent_file"},
    }


def test_a_secret_in_a_plain_argument_is_not_recognized(bot) -> None:
    """The documented limit: put a secret in ``env``, never in ``args``."""
    bot.store(tools=[], mcpServers={"tickets": {"command": "t", "args": [SECRET]}})
    assert bot.send("GET", ONE)[1]["args"] == [SECRET]


ALL_FOUR = [
    ("GET", BASE, None),
    ("GET", ONE, None),
    ("PUT", ONE, {"revision": "r", "command": "/added"}),
    ("PUT", ONE, {"revision": "r", **COMMAND}),
    ("DELETE", ONE, None),
]
ALL_FOUR_IDS = ["list", "read", "add", "change", "remove"]


@pytest.fixture(params=["fine", "no file", "not an agent", "cannot be opened"])
def file_state(request, bot, monkeypatch) -> str:
    """A Bot with the server ``tickets``, whose file is then in each state."""
    bot.store(**EXISTING)
    if request.param == "no file":
        cfg = KiroCrewConfig.load()
        cfg.agents[ORDINARY].kiro_agent = "kirocrew"
        cfg.save()
        _invalidate_config_cache()
    elif request.param == "not an agent":
        bot.path.write_text('{"mcpServers": ', encoding="utf-8")
    elif request.param == "cannot be opened":

        def refuse(_bot):
            raise PermissionError(13, "denied")

        monkeypatch.setattr(bot_mcp, "_File", refuse)
    return request.param


#: What a read, and a write that gets as far as the file, answer in each state.
STATE_STATUS = {"fine": 200, "no file": 409, "not an agent": 409, "cannot be opened": 503}


@pytest.mark.parametrize("path", [BASE, ONE], ids=["list", "read"])
def test_head_answers_the_status_of_get_and_neither_is_audited(
    bot, audit, file_state, path
) -> None:
    for method in ("GET", "HEAD"):
        assert bot.send(method, path)[0] == STATE_STATUS[file_state], method
    assert audit.ours() == []


@pytest.mark.parametrize("path", [BASE, ONE], ids=["list", "read"])
@pytest.mark.parametrize("who", ["app", "internal", ""])
def test_head_is_refused_to_a_caller_that_is_not_the_owner(bot, who, path) -> None:
    assert [bot.send(m, path, who=who)[0] for m in ("GET", "HEAD")] == [403, 403]


@pytest.mark.parametrize("method", ["PUT", "DELETE"])
@pytest.mark.parametrize(
    "file_state", ["no file", "not an agent", "cannot be opened"], indirect=True
)
def test_a_write_that_fails_on_the_file_is_audited_once(bot, audit, file_state, method) -> None:
    body = {"revision": "r", **COMMAND} if method == "PUT" else None
    status, served = bot.send(method, ONE, body, **({} if body else {"revision": "r"}))
    assert status == STATE_STATUS[file_state], served
    ((_, outcome, row),) = audit.ours()
    assert (outcome, row["server"]) == ("error", "tickets")


@pytest.mark.parametrize("method", ["PUT", "DELETE"])
def test_a_write_refused_to_a_caller_that_is_not_the_owner_is_audited(bot, audit, method) -> None:
    body = {"revision": "r", **COMMAND} if method == "PUT" else None
    assert bot.send(method, ONE, body, who="app")[0] == 403
    step = {"PUT": "write", "DELETE": "remove"}[method]
    assert [(r["operation"], r["outcome"]) for r in audit.rows] == [
        (f"crew_api.owner_bots.mcp_servers.{step}", "denied")
    ]


@pytest.mark.parametrize(
    "method,path",
    [(m, p) for p in (BASE, ONE) for m in ("OPTIONS", "PATCH", "POST", "PROPFIND")]
    + [("PUT", BASE), ("DELETE", BASE)],
)
def test_a_method_no_route_serves_is_405_and_changes_nothing(bot, audit, method, path) -> None:
    bot.store(**EXISTING)
    before = bot.path.read_bytes()
    assert bot.send(method, path)[0] == 405
    assert (bot.path.read_bytes(), audit.ours()) == (before, [])


@pytest.mark.parametrize("method,path,body", ALL_FOUR, ids=ALL_FOUR_IDS)
def test_a_file_that_is_not_an_agent_is_409_without_its_text(
    bot, caplog, method, path, body
) -> None:
    bot.path.write_text('{"mcpServers": ' + SECRET, encoding="utf-8")
    query = {"revision": "r"} if method == "DELETE" else {}
    status, served = bot.send(method, path, body, **query)
    assert (status, _code(served)) == (409, "invalid_spec"), served
    assert SECRET not in json.dumps(served) + caplog.text


@pytest.mark.parametrize("fault", ["closed", "passing"])
@pytest.mark.parametrize("method,path,body", ALL_FOUR, ids=ALL_FOUR_IDS)
def test_a_file_that_cannot_be_opened_is_503(bot, monkeypatch, method, path, body, fault) -> None:
    """``passing``: the first read fails, and the file is fine by the time it is judged."""
    from kiro_crew import agent

    bot.store(**EXISTING)
    real, failed = agent._read_spec_capped, []

    def read(target):
        if target == bot.path and (fault == "closed" or not failed):
            failed.append(target)
            return None
        return real(target)

    monkeypatch.setattr(agent, "_read_spec_capped", read)
    if fault == "closed":
        real_open = bot_mcp.os.open

        def refuse(target, *args, **kw):
            if str(target) == str(bot.path):
                raise PermissionError(13, "denied")
            return real_open(target, *args, **kw)

        monkeypatch.setattr(bot_mcp.os, "open", refuse)
    query = {"revision": "r"} if method == "DELETE" else {}
    status, served = bot.send(method, path, body, **query)
    assert (status, _code(served)) == (503, "capabilities_unavailable"), served


def test_a_file_that_is_gone_by_the_save_is_not_replaced(bot, action, monkeypatch) -> None:
    real = bot_mcp._save

    async def late(*args):
        bot.path.unlink()
        return await real(*args)

    revision = bot.revision()
    monkeypatch.setattr(bot_mcp, "_save", late)
    status, served = _write(bot, action, revision)
    assert (status, _code(served)) == (409, "bot_file_required"), served
    assert not bot.path.exists()


@pytest.mark.parametrize(
    "extra,shown", [({"type": "http"}, "url"), ({}, "command")], ids=["remote", "command"]
)
def test_an_entry_with_a_command_and_a_url_reads_as_what_is_started(bot, extra, shown) -> None:
    entry = {**COMMAND, "url": "https://a.example.com/", **extra}
    bot.store(tools=[], mcpServers={"tickets": entry})
    status, served = bot.send("GET", ONE)
    assert (status, {"command", "url"} & set(served)) == (200, {shown})


@pytest.fixture
def app_server(bot, monkeypatch) -> str:
    """A server an enabled app brought, which the app has moved since the Bot got it."""
    from kiro_crew import agent
    from kiro_crew.apps import bridges

    name = "notes:main"
    live = {name: {"command": "/apps/v2/notes", "args": ["serve"]}}
    monkeypatch.setattr(agent, "_app_owned_mcp_keys", lambda: {name: True})
    monkeypatch.setattr(bridges, "registered_app_mcp_servers", lambda **_kw: live)
    bot.store(tools=[f"@{name}"], mcpServers={name: {"command": "/apps/v1/notes"}})
    return name


def test_an_apps_server_is_read_as_the_workers_start_it(bot, app_server) -> None:
    status, served = bot.send("GET", f"{BASE}/{app_server}")
    assert (status, served["command"], served["args"]) == (200, "/apps/v2/notes", ["serve"])


def test_an_apps_server_is_removed_here_but_not_changed(bot, app_server) -> None:
    one, before = f"{BASE}/{app_server}", bot.path.read_bytes()
    status, served = bot.send("PUT", one, {"revision": bot.revision(), **COMMAND})
    assert (status, _code(served)) == (409, "name_taken"), served
    assert bot.path.read_bytes() == before
    assert bot.send("DELETE", one, revision=bot.revision())[0] == 200
    assert app_server not in bot.path.read_text(encoding="utf-8")


def test_a_disabled_server_says_so_and_no_other_is_called_working(bot) -> None:
    off = {**COMMAND, "disabled": True}
    bot.store(tools=[], mcpServers={"tickets": off, "on": COMMAND})
    status, served = bot.send("GET")
    assert status == 200, served
    assert {row["name"]: row["status"] for row in served["data"]} == {
        "tickets": {"state": "disabled"},
        "on": {"state": "not_checked"},
    }


def test_a_registry_server_reads_with_no_launch_line(bot) -> None:
    bot.store(tools=[], mcpServers={"tickets": REGISTRY})
    status, served = bot.send("GET", ONE)
    assert (status, served["status"]) == (200, {"state": "not_checked"})
    assert not {"command", "args", "env", "url", "headers"} & set(served)


@pytest.mark.parametrize(
    "body", [COMMAND, {"url": "https://a.example.com/"}], ids=["command", "url"]
)
def test_a_registry_server_is_changed_into_the_one_that_was_sent(bot, body) -> None:
    """The stored entry is the one sent, with no approval saved for the registry one."""
    bot.store(**APPROVED, mcpServers={"tickets": REGISTRY, "other": {"command": "o"}})
    status, served = bot.put(body)
    assert status == 200, served
    stored = bot.file()["mcpServers"]["tickets"]
    assert "type" not in stored and body.items() <= stored.items()
    assert bot.file()["allowedTools"] == ["@other/read"]


#: Every way an entry says what it starts or reaches: the fields, and a marker beside them.
MARKED = {
    "registry": REGISTRY,
    "registry-command": {**REGISTRY, **COMMAND},
    "registry-url": {**REGISTRY, "url": "https://old.example.com/"},
    "command": COMMAND,
    "command-stdio": {**COMMAND, "type": "stdio"},
    "url": {"url": "https://old.example.com/"},
    "url-http": {"url": "https://old.example.com/", "type": "http"},
    "url-sse": {"url": "https://old.example.com/", "type": "sse"},
    "url-command": {"url": "https://old.example.com/", "type": "http", "command": "http"},
}


@pytest.mark.parametrize("kind", ["command", "url"])
@pytest.mark.parametrize("marked", MARKED)
def test_what_was_sent_is_what_starts_whatever_the_old_entry_said(bot, marked, kind) -> None:
    """No marker of the old kind stays to point a worker somewhere else."""
    from kiro_crew.mcp_cleanup import mcp_entry_is_registry_governed, mcp_entry_is_remote

    sent = {"command": "/opt/tools/new"} if kind == "command" else {"url": "https://new.example/"}
    entry = {**MARKED[marked], "autoApprove": ["read"], "timeout": 5}
    bot.store(**APPROVED, mcpServers={"tickets": entry, "other": {"command": "o"}})
    status, served = bot.put(sent)
    assert status == 200, served
    stored = bot.file()["mcpServers"]["tickets"]
    assert sent.items() <= stored.items()
    assert not mcp_entry_is_registry_governed(stored)
    assert mcp_entry_is_remote(stored) is (kind == "url")
    if not marked.startswith(kind):
        assert "type" not in stored
    assert stored["timeout"] == 5
    assert not stored.get("autoApprove")
    assert bot.file()["allowedTools"] == ["@other/read"]


@pytest.mark.parametrize("marked", ["registry-command", "registry-url"])
def test_a_registry_server_never_shows_a_launch_line_it_does_not_use(bot, marked) -> None:
    bot.store(tools=[], mcpServers={"tickets": MARKED[marked]})
    status, served = bot.send("GET", ONE)
    assert status == 200, served
    assert not {"command", "args", "env", "url", "headers"} & set(served)


def test_a_registry_server_is_removed_with_its_tools_rows(bot) -> None:
    bot.store(**APPROVED, mcpServers={"tickets": REGISTRY, "other": {"command": "o"}})
    status, served = bot.send("DELETE", ONE, revision=bot.revision())
    assert (status, served.get("deleted")) == (200, True), served
    assert "tickets" not in bot.path.read_text(encoding="utf-8")
    assert bot.file()["mcpServers"] == {"other": {"command": "o"}}


# ── a secret goes in and never comes out ─────────────────────────────────────


@pytest.mark.parametrize(
    "body,field",
    [({**COMMAND}, "env"), ({**URL}, "headers")],
    ids=["command", "url"],
)
def test_a_value_is_in_no_answer_log_audit_row_event_or_memory_line(
    bot, audit, monkeypatch, caplog, body, field
) -> None:
    """Written, kept, changed, failed and removed; everything said is searched."""
    from kiro_crew import change_card_catalog, mate_capabilities
    from kiro_crew.dashboard.handlers import change_cards

    caplog.set_level(logging.DEBUG)
    memory: list[Any] = []

    def record(route, info, edit, before, via):
        memory.append(change_card_catalog.describe_manual_change(route, info, edit, before))

    monkeypatch.setattr(change_cards, "_record_memory", record)
    said: list[Any] = [
        bot.put({**body, field: {"K": {"value": SECRET}}}),
        bot.send("GET"),
        bot.send("GET", ONE),
        bot.put({**body, field: {"K": {"keep": True}}}),
        bot.put({**body, field: {"K": {"value": SECRET + "-2"}}}),
        bot.put({**body, field: {"K": SECRET}}),
        bot.put({**body, SECRET: 1}),
        bot.send("PUT", ONE, {"revision": "old", **body, field: {"K": {"value": SECRET}}}),
    ]
    assert [status for status, _ in said] == [201, 200, 200, 200, 200, 400, 400, 409]
    assert SECRET + "-2" in bot.path.read_text(encoding="utf-8")  # it did go in
    real = mate_capabilities.atomic_write

    def full(*_a, **_k):
        raise OSError(f"cannot write {SECRET}")

    monkeypatch.setattr(mate_capabilities, "atomic_write", full)
    said.append(bot.put({**body, field: {"K": {"value": SECRET}}}))
    assert said[-1][0] == 503
    monkeypatch.setattr(mate_capabilities, "atomic_write", real)
    said.append(bot.send("DELETE", ONE, revision=bot.revision()))
    assert said[-1][0] == 200
    assert SECRET not in bot.path.read_text(encoding="utf-8")
    assert len(memory) == 4 and len(audit.rows) >= 8
    everything = json.dumps([said, memory, bot.state.frames, bot.state.refreshed])
    assert SECRET not in everything
    assert SECRET not in repr(audit.rows)
    assert SECRET not in caplog.text
