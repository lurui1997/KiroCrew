"""Owner-only capability editor; all disk work runs outside the event loop."""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import partial
from types import SimpleNamespace
from typing import cast

from aiohttp import web

from kiro_crew.agent_capabilities import CapabilityError, CapabilityService
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard import agent_folders
from kiro_crew.dashboard.agent_name_segment import agent_route_name, invalid_agent_name_response
from kiro_crew.dashboard.chat_utils import drained_to_thread
from kiro_crew.dashboard.handlers._bounded_read import TIMED_OUT, bounded_read
from kiro_crew.dashboard.handlers._shared import (
    enumerate_skill_catalog,
    require_owner_dashboard_request,
    skill_uri_for_key,
)
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.mcp_gateway.secret_uri import routed_for_secret_reference, secret_reference_keys

logger = logging.getLogger(__name__)

_SERVICE = web.AppKey("member_capability_service", CapabilityService)

#: The skill catalogs the change-card step running in this context has walked, by
#: project, in ``walked`` (:func:`one_catalog_walk`); ``None`` outside a step.
_STEP_WALKS: ContextVar[SimpleNamespace | None] = ContextVar("capability_step_walks", default=None)


def _catalog(project: str) -> dict[str, str]:
    step = _STEP_WALKS.get()
    walked = step.walked if step is not None else None
    if walked is not None and project in walked:
        return dict(walked[project])
    # The catalog's project is the member's cwd, not an unrelated open chat.
    view = cast(
        DashboardState, SimpleNamespace(_slots={"member": SimpleNamespace(project=project)})
    )
    catalog = enumerate_skill_catalog(view, "member")
    found = {key: uri for key in catalog if (uri := skill_uri_for_key(key, view, catalog))}
    if walked is not None:
        walked[project] = dict(found)
    return found


@contextmanager
def one_catalog_walk() -> Iterator[None]:
    """Walk each project's skill catalog at most once in this block: one change-card step.

    The card hook opens it around every step, and only a Bot tools card step
    reads the catalog. Its preview step reads the Bot's tools for the card's check
    and again in the route; its save step reads them in the route and, on Apply,
    again for the card's read after the write. The walk is most of what each read
    costs (thousands of file calls), and that step writes the Bot's own file,
    never a skill folder, so its reads share one walk. The rest of each read (the
    Bot's file, its rows, the revision) still runs every time. A step that writes
    a skill folder must not read the catalog in this block after its write, nor
    start a task that does. The block ends with the step, so the next step, each
    Undo step and every other request walk again, and so does a task started in
    the block once it has ended.
    """
    step = SimpleNamespace(walked={})
    token = _STEP_WALKS.set(step)
    try:
        yield
    finally:
        step.walked = None
        _STEP_WALKS.reset(token)


def _connections() -> dict[str, dict]:
    from kiro_crew.mcp_discovery import (
        _load_agent_config,
        _load_mcp_json_by_source,
        _scope_priority,
    )
    from kiro_crew.mcp_utils import kiro_oauth_wire_entry

    # Select one whole configured definition. Do not reconstruct a transport
    # from display metadata, which omits timeout and native OAuth options.
    sources = _load_mcp_json_by_source()
    result = dict(_load_agent_config().get("mcpServers", {}))
    for scope in _scope_priority(sources):
        for name, spec in sources.get(scope, {}).items():
            result.setdefault(name, spec)
    return {
        name: kiro_oauth_wire_entry(spec, store_entry=None, server=name)
        for name, spec in result.items()
        if isinstance(spec, dict)
    }


def _routes(name: str, entry: object, routed: Collection[str]) -> bool:
    """Whether the overlay rewriter wraps this spec server for *routed* (its own rule)."""
    env = entry.get("env") if isinstance(entry, dict) else None
    return name in routed or bool(
        secret_reference_keys(env) and routed_for_secret_reference(name, routed)
    )


def _put_routed(service: CapabilityService, name: str, body: object) -> tuple[dict, dict]:
    """Save, and name the servers it set whose stub in the Bot's overlay must change.

    Only a ``set`` of an ``mcpServers`` entry on a Bot that owns its file can need it
    (:func:`routed_entries`): a removed server is mounted by no worker, so its stub is
    not used, and the next server of its name finds it here. Blocking.
    """
    from kiro_crew.mate_capabilities import _load_spec

    result = service.put(name, body)
    if result.get("mode") != "mate" or not isinstance(body, dict):
        return result, {}
    ids: set[str] = {
        op["id"]
        for op in body.get("operations") or []
        if isinstance(op, dict)
        and isinstance(op.get("id"), str)
        and op.get("section") == "mcpServers"
        and op.get("action") == "set"
    }
    if not ids:
        return result, {}
    try:
        servers = _load_spec(name)[1].get("mcpServers") or {}
    except Exception:  # noqa: BLE001 - the save is done; the answer asks for a restart
        logger.warning("Could not read the routing after a Bot save", exc_info=True)
        return result, {i: {} for i in ids}
    return result, routed_entries(name, {i: servers.get(i) for i in ids})


def routed_entries(member: str, servers: dict[str, object]) -> dict[str, object]:
    """The *servers* just saved in *member*'s own file whose overlay stub must change.

    Each that the current ``mcp_gateway.stub_servers`` routes (``_routes``), with its
    entry, and, with ``None``, each it does not route whose stub from an earlier pass is
    still there: a new worker would start that stub's old target in place of the saved
    entry. When that cannot be read, every server counts as routed, so the answer asks
    for a restart unless the running gateway serves it. Blocking.
    """
    from kiro_crew.mcp_gateway.mate_overlays import stubbed_servers
    from kiro_crew.mcp_gateway.rewriter import resolve_overlay_dir

    if not servers:
        return {}
    try:
        gateway = KiroCrewConfig.load().mcp_gateway
        stubs = frozenset(gateway.stub_servers)
        left = stubbed_servers(resolve_overlay_dir(gateway.overlay_dir), member)
    except Exception:  # noqa: BLE001 - the save is done; the answer says what is not known
        logger.warning("Could not read the routing after a Bot save", exc_info=True)
        return dict(servers)
    routed = {i: entry for i, entry in servers.items() if _routes(i, entry, stubs)}
    return {**{i: None for i in servers if i in left}, **routed}


async def save_and_refresh_overlays(save: Callable[[], tuple[dict, dict]]) -> dict:
    """Run *save* under the overlay refresh, so the Bot's worker gets its new routed stub.

    *save* writes the Bot's file and answers ``(result, routed)``: what the
    route returns, and the servers whose stub must change
    (:func:`routed_entries`). It runs as the refresh's ``register`` step, under the
    broker's refresh lock: a write landing between the refresh's probe and its
    publish would publish a stub for a target the daemon does not hold. With no
    broker (or a refresh that failed before registering) it runs here instead.
    A routed server the refresh did not publish as a stub (it asked for a
    restart, raised, found no broker, or the running broker does not serve that
    server yet) is surfaced as ``gateway_restart_required`` on the result: the
    change card and **Add abilities** say so. So is a stub, left from an earlier
    pass, of a server the gateway does not route when no refresh took it away.
    """
    from kiro_crew.dashboard.handlers.agents import _get_config_lock
    from kiro_crew.mcp_gateway.overlay_refresh import refresh_after_agent_change

    box: list = []

    async def _register() -> bool:
        try:
            async with _get_config_lock():
                box.append(await drained_to_thread(save))
        except Exception as exc:  # noqa: BLE001 - re-raised below, after the refresh
            # A refused save wrote nothing, so there is nothing to rewrite.
            box.append(exc)
            return False
        except BaseException as exc:
            box.append(exc)
            raise
        return bool(box[0][1])

    refreshed = await refresh_after_agent_change(_register)
    if not box:  # no broker serves, or the refresh failed before registering
        async with _get_config_lock():
            box.append(await drained_to_thread(save))
    if isinstance(box[0], BaseException):
        raise box[0]
    result, routed = box[0]
    applied = isinstance(refreshed, dict) and refreshed.get("applied") is True
    served = refreshed.get("serving_stub_servers", ()) if applied else ()
    if routed and (
        not applied or any(e is not None and not _routes(i, e, served) for i, e in routed.items())
    ):
        result["gateway_restart_required"] = True
    return result


async def api_member_capabilities(request: web.Request) -> web.Response:
    operation = "member_capabilities." + request.method.lower()
    denied = await require_owner_dashboard_request(request, operation)
    if denied is not None:
        return denied
    service = request.app.get(_SERVICE)
    if service is None:
        service = CapabilityService(_catalog, _connections)
        request.app[_SERVICE] = service
    name = agent_route_name(request)
    if name is None:
        return invalid_agent_name_response()
    try:
        if request.method == "GET":
            # Not ``drained_to_thread``: a GET mutates nothing, so a read still
            # blocked at the deadline is left to its thread instead of holding
            # the request open until the mount answers.
            result = await bounded_read(service.get, name, what="Capabilities")
        else:
            try:
                body = await request.json()
            except ValueError:
                raise CapabilityError("invalid_json", 400) from None
            if request.method == "POST":
                result = await drained_to_thread(service.preview, name, body)
            else:
                result = await save_and_refresh_overlays(partial(_put_routed, service, name, body))
                await agent_folders.announce_written(request.app["state"])
                if result.get("mode") == "mate":
                    # A crewmate that owns its file: its running workers mount
                    # what it approves, so they are reloaded onto the new file
                    # (``crewmate_worker_reload``; a busy one at its turn end).
                    from kiro_crew.dashboard.crewmate_worker_reload import (
                        schedule_reload_workers,
                    )

                    schedule_reload_workers(request.app["state"], name)
                from kiro_crew.sel import sel

                sel().log_api_access(
                    caller="owner",
                    operation=operation,
                    outcome="success",
                    source="dashboard",
                    resources="member_capabilities",
                )
        # A preview is proposed state, not a runtime adoption receipt. Disk
        # validation failures must also survive a still-live older provider.
        manager = getattr(request.app.get("state"), "sessions", None)
        if (
            request.method != "POST"
            and manager is not None
            and result["mode"] == "inherited"
            and result["runtime"]["status"] != "failed"
        ):
            result["runtime"] = manager.capability_runtime_view(
                name, result["runtime"]["saved_revision"]
            )
        return web.json_response(result)
    except CapabilityError as exc:
        if exc.file:
            # A basename only, never a directory: the member's own agent file,
            # or the project file that shadows it. The pane points at the file
            # a refusal is about. Literal bodies keep `code` visible
            # to the error-code contract scan.
            return web.json_response(
                {"error": exc.code, "code": exc.code, "file": exc.file},
                status=exc.status,
            )
        if exc.ref:
            # The owner's own draft reference, never file bytes: the pane names
            # the entry instead of re-deriving the shape rule client-side.
            return web.json_response(
                {"error": exc.code, "code": exc.code, "ref": exc.ref}, status=exc.status
            )
        return web.json_response({"error": exc.code, "code": exc.code}, status=exc.status)
    except TimeoutError:
        # Before OSError, which TimeoutError is: the pane says why for this one.
        return web.json_response(
            {
                "error": "capabilities_unavailable",
                "code": "capabilities_unavailable",
                "reason": TIMED_OUT,
            },
            status=503,
        )
    except (OSError, ValueError) as exc:
        # Source/sidecar/parser errors may quote secret-bearing bytes or paths,
        # so the log names the error's type only.
        logger.warning("Capabilities %s for Bot %r failed: %s", operation, name, type(exc).__name__)
        return web.json_response(
            {"error": "capabilities_unavailable", "code": "capabilities_unavailable"}, status=503
        )


async def api_member_capabilities_detach(request: web.Request) -> web.Response:
    """Stop following the Parent; the member keeps its saved values as its own."""
    operation = "member_capabilities.detach"
    denied = await require_owner_dashboard_request(request, operation)
    if denied is not None:
        return denied
    service = request.app.get(_SERVICE)
    if service is None:
        service = CapabilityService(_catalog, _connections)
        request.app[_SERVICE] = service
    name = agent_route_name(request)
    if name is None:
        return invalid_agent_name_response()
    try:
        try:
            body = await request.json()
        except ValueError:
            raise CapabilityError("invalid_json", 400) from None
        from kiro_crew.dashboard.handlers.agents import _get_config_lock

        async with _get_config_lock():
            result = await drained_to_thread(service.detach, name, body)
        request.app["state"].push_refresh("agents")
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller="owner",
            operation=operation,
            outcome="success",
            source="dashboard",
            resources="member_capabilities",
        )
        return web.json_response(result)
    except CapabilityError as exc:
        return web.json_response({"error": exc.code, "code": exc.code}, status=exc.status)
    except (OSError, ValueError):
        return web.json_response(
            {"error": "capabilities_unavailable", "code": "capabilities_unavailable"}, status=503
        )


async def inherited_template_action(
    request: web.Request, member: str, action: str, publish_name: str = ""
) -> web.Response | None:
    """Adapt owner-authorized legacy buttons without discarding inheritance intent."""
    from kiro_crew import agent_state
    from kiro_crew.dashboard.handlers.agents import _get_config_lock

    target = request.match_info["name"]
    try:
        inherited = await drained_to_thread(agent_state.get_capabilities, target)
        publication = (
            await drained_to_thread(agent_state.get_publish_info, publish_name)
            if action == "publish"
            else None
        )
        if inherited is None and publication is None:
            return None
        service = request.app.get(_SERVICE)
        if service is None:
            service = CapabilityService(_catalog, _connections)
            request.app[_SERVICE] = service
        async with _get_config_lock():
            if action == "reset":
                await drained_to_thread(service.reset, member, target)
                prepared = await drained_to_thread(KiroCrewConfig.load)
                result = {"ok": True, "template": prepared.agents[member].kiro_agent}
            else:
                result = await drained_to_thread(service.publish, member, target, publish_name)
        await agent_folders.announce_written(request.app["state"])
        return web.json_response(result)
    except CapabilityError as exc:
        return web.json_response({"error": exc.code, "code": exc.code}, status=exc.status)
    except (OSError, ValueError):
        return web.json_response(
            {"error": "capabilities_unavailable", "code": "capabilities_unavailable"}, status=503
        )
