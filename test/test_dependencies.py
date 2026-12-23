"""Tests for kiro_crew.apps.dependencies — dependency resolution."""
from __future__ import annotations

import asyncio
import sys
import threading

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from kiro_crew.apps.dependencies import (
    DependencyResult,
    _get_dep_id,
    _get_managed_by,
    clean_dependencies,
    resolve_dependencies,
)
from kiro_crew.apps.manifest import CapabilityDependencies, Dependencies
from kiro_crew.platform.interfaces import CapabilityResult


@pytest.fixture(autouse=True)
def _dep_home(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "kirocrew-home"))


class TestHelpers:
    def test_get_dep_id_string(self):
        assert _get_dep_id("aws-docs") == "aws-docs"

    def test_get_dep_id_dict(self):
        assert _get_dep_id({"id": "custom", "managedBy": "app"}) == "custom"

    def test_get_managed_by_string(self):
        assert _get_managed_by("x", "gateway") == "gateway"

    def test_get_managed_by_dict_override(self):
        assert _get_managed_by({"id": "x", "managedBy": "app"}, "gateway") == "app"

    def test_get_managed_by_dict_default(self):
        assert _get_managed_by({"id": "x"}, "gateway") == "gateway"


class TestDependencyResult:
    def test_to_dict_empty(self):
        assert DependencyResult().to_dict() == {}

    def test_to_dict_populated(self):
        r = DependencyResult(installed=["a"], failed=["b"], missing=["node"])
        d = r.to_dict()
        assert d["installed"] == ["a"]
        assert d["failed"] == ["b"]
        assert d["missing"] == ["node"]


@pytest.mark.asyncio
class TestResolveDependencies:
    async def test_commands_check(self):
        """Commands that exist are skipped, missing ones go to missing list."""
        deps = Dependencies(commands=[sys.executable, "nonexistent-cmd-xyz"])
        result = await resolve_dependencies("test-app", deps)
        assert f"command:{sys.executable}" in result.skipped
        assert "nonexistent-cmd-xyz" in result.missing

    async def test_app_managed_deps_skipped(self):
        """managedBy=app deps are skipped without touching the capability seam."""
        deps = Dependencies(
            managedBy="app",
            capabilities=CapabilityDependencies(mcp=["some-mcp"]),
        )
        result = await resolve_dependencies("test-app", deps)
        assert "capability/mcp/some-mcp" in result.skipped
        assert result.installed == []

    async def test_empty_deps(self):
        deps = Dependencies()
        result = await resolve_dependencies("test-app", deps)
        assert result.to_dict() == {}


# Property tests

# An absolute path works with ``shutil.which`` and is guaranteed to exist on the
# host running pytest, without assuming a Unix command set.
_EXISTING_CMDS = [sys.executable]
_NONEXISTENT_CMDS = ["zzz-no-such-cmd-1", "zzz-no-such-cmd-2", "zzz-no-such-cmd-3"]


class TestDependencyProperties:
    # Feature: app-classification-redesign, Property 5: 缺失命令检测
    @given(
        existing=st.lists(st.sampled_from(_EXISTING_CMDS), max_size=4, unique=True),
        missing=st.lists(st.sampled_from(_NONEXISTENT_CMDS), max_size=3, unique=True),
    )
    @settings(max_examples=100)
    def test_missing_command_detection(self, existing, missing):
        """**Validates: Requirements 5.7**"""
        import asyncio
        deps = Dependencies(commands=existing + missing)
        result = asyncio.run(
            resolve_dependencies("test-app", deps)
        )
        for cmd in existing:
            assert cmd not in result.missing
            assert f"command:{cmd}" in result.skipped
        for cmd in missing:
            assert cmd in result.missing


# Capability-seam resolution (replaces the former external-CLI shell-out)


class _FakeManager:
    """CapabilityManager stand-in recording the ops it received.

    Implements the FULL Protocol (not just the ops this module calls) and returns
    the REAL ``CapabilityResult`` — a fake that drifts from
    ``platform/interfaces.py`` can keep these tests green while production breaks,
    and the Protocol is not ``runtime_checkable`` so nothing else would notice.
    """

    def __init__(
        self, *, available: bool = True, ok: bool = True, mcp=(), skills=()
    ) -> None:
        self._available = available
        self._ok = ok
        self.calls: list[tuple[str, str]] = []
        self.mcp: set[str] = set(mcp)
        self.skills: set[str] = set(skills)

    def _result(self) -> CapabilityResult:
        return CapabilityResult(ok=self._ok, message="" if self._ok else "boom")

    def available(self) -> bool:
        return self._available

    async def list_mcp(self) -> list[dict]:
        return [{"name": s, "server_id": s} for s in sorted(self.mcp)]

    async def registry(self) -> list[dict]:
        return []

    async def list_skills(self) -> list[dict]:
        return [{"name": s, "package": s} for s in sorted(self.skills)]

    async def list_agents(self) -> list[dict]:
        return []

    async def install_mcp(self, server_id: str):
        self.calls.append(("install_mcp", server_id))
        if self._ok:
            self.mcp.add(server_id)
        return self._result()

    async def install_skill(self, package: str):
        self.calls.append(("install_skill", package))
        if self._ok:
            self.skills.add(package)
        return self._result()

    async def uninstall_mcp(self, server_id: str):
        self.calls.append(("uninstall_mcp", server_id))
        if self._ok:
            self.mcp.discard(server_id)
        return self._result()

    async def uninstall_skill(self, package: str):
        self.calls.append(("uninstall_skill", package))
        if self._ok:
            self.skills.discard(package)
        return self._result()


@pytest.fixture
def fake_manager(monkeypatch):
    """Install a fake capability manager into the resolver's seam lookup."""
    def _install(**kwargs):
        mgr = _FakeManager(**kwargs)
        monkeypatch.setattr(
            "kiro_crew.apps.dependencies._capability_manager",
            lambda: mgr if mgr.available() else None,
        )
        return mgr
    return _install


@pytest.mark.asyncio
class TestCapabilitySeamResolution:
    async def test_installs_mcp_and_skills_through_seam(self, fake_manager):
        mgr = fake_manager()
        deps = Dependencies(
            capabilities=CapabilityDependencies(mcp=["some-mcp"], skills=["SomeSkill"]),
        )
        result = await resolve_dependencies("test-app", deps)
        assert mgr.calls == [("install_mcp", "some-mcp"), ("install_skill", "SomeSkill")]
        assert result.installed == ["capability/mcp/some-mcp", "capability/skills/SomeSkill"]
        assert result.failed == []

    async def test_unreadable_ledger_reports_dependency_failed(self, fake_manager, monkeypatch):
        from pathlib import Path

        from kiro_crew.apps.dependency_ledger import _ledger_path

        mgr = fake_manager()
        deps = Dependencies(capabilities=CapabilityDependencies(mcp=["some-mcp"]))
        initial = await resolve_dependencies("app-a", deps)
        assert initial.installed == ["capability/mcp/some-mcp"]
        path = _ledger_path()
        before = path.read_bytes()
        real_read_text = Path.read_text

        def read_text(self, *args, **kwargs):
            if self == path:
                raise PermissionError("Permission denied")
            return real_read_text(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", read_text)
        mgr.mcp.clear()  # absent again, so app-b's resolve takes the install path
        result = await resolve_dependencies("app-b", deps)

        assert mgr.calls == [("install_mcp", "some-mcp"), ("install_mcp", "some-mcp")]
        assert result.failed == ["capability/mcp/some-mcp"]
        assert result.installed == []
        assert path.read_bytes() == before

    async def test_unavailable_manager_records_failure_not_crash(self, fake_manager):
        """The public edition has no capability manager: the app still installs,
        but the unmet dep must be reported rather than silently 'succeeding'."""
        fake_manager(available=False)
        deps = Dependencies(capabilities=CapabilityDependencies(mcp=["some-mcp"]))
        result = await resolve_dependencies("test-app", deps)
        assert result.failed == ["capability/mcp/some-mcp"]
        assert result.installed == []

    async def test_failed_op_is_recorded(self, fake_manager):
        fake_manager(ok=False)
        deps = Dependencies(capabilities=CapabilityDependencies(mcp=["some-mcp"]))
        result = await resolve_dependencies("test-app", deps)
        assert result.failed == ["capability/mcp/some-mcp"]

    async def test_agents_have_no_install_op(self, fake_manager):
        """``agents`` is declarable but the seam exposes no install op — it must
        report as unresolved instead of being dropped on the floor."""
        mgr = fake_manager()
        deps = Dependencies(capabilities=CapabilityDependencies(agents=["SomePkg"]))
        result = await resolve_dependencies("test-app", deps)
        assert result.failed == ["capability/agents/SomePkg"]
        assert mgr.calls == []

    async def test_no_seam_probe_when_nothing_to_install(self, monkeypatch):
        """Commands-only manifests must not touch the capability seam at all."""
        probed = []
        monkeypatch.setattr(
            "kiro_crew.apps.dependencies._capability_manager",
            lambda: probed.append(1) or None,
        )
        await resolve_dependencies("test-app", Dependencies(commands=["sh"]))
        assert probed == []

    async def test_clean_dependencies_uninstalls_through_seam(self, fake_manager):
        mgr = fake_manager()
        cleaned = await clean_dependencies(
            "test-app",
            [{"id": "capability/mcp/some-mcp", "type": "capability.mcp"}],
        )
        assert mgr.calls == [("uninstall_mcp", "some-mcp")]
        assert cleaned == ["capability/mcp/some-mcp"]

    async def test_clean_dependencies_accepts_legacy_type(self, fake_manager):
        """A ledger row written before the rename still carries ``aim.mcp``; its
        cleanup must still dispatch, or the dep leaks forever."""
        mgr = fake_manager()
        cleaned = await clean_dependencies(
            "test-app", [{"id": "capability/mcp/old", "type": "aim.mcp"}],
        )
        assert mgr.calls == [("uninstall_mcp", "old")]
        assert cleaned == ["capability/mcp/old"]

    async def test_clean_skips_unknown_type(self, fake_manager):
        mgr = fake_manager()
        cleaned = await clean_dependencies(
            "test-app", [{"id": "capability/bogus/x", "type": "capability.bogus"}],
        )
        assert mgr.calls == []
        assert cleaned == []


class TestDeprecatedManifestAlias:
    def test_aim_alias_still_loads(self):
        """Manifests authored against the pre-rename schema must keep working."""
        deps = Dependencies.from_dict({"aim": {"mcp": ["legacy-mcp"]}})
        assert deps.capabilities.mcp == ["legacy-mcp"]

    def test_alias_is_not_re_emitted(self):
        """Round-tripping migrates the manifest to the canonical key."""
        d = Dependencies.from_dict({"aim": {"mcp": ["legacy-mcp"]}}).to_dict()
        assert "aim" not in d
        assert d["capabilities"] == {"mcp": ["legacy-mcp"]}

    def test_canonical_key_wins_over_alias(self):
        deps = Dependencies.from_dict({
            "capabilities": {"mcp": ["new"]}, "aim": {"mcp": ["old"]},
        })
        assert deps.capabilities.mcp == ["new"]


class TestCapabilityManagerAccessor:
    """Covers the REAL ``_capability_manager()`` body (the seam read itself).

    The seam-resolution tests above replace this accessor wholesale, so without
    these the ``current_context()`` read, the ``available()`` gate, and both
    fail-closed handlers would have no coverage at all — dropping the
    ``available()`` gate entirely would still leave that suite green.
    """

    def test_reads_context_and_preserves_bound(self, monkeypatch):
        """Returns the context-provided manager as-is, so the
        ``BoundedCapabilityManager`` timeout wrapper applied at context
        composition is inherited rather than stripped."""
        from kiro_crew.apps import dependencies as deps_mod
        from kiro_crew.platform import context as platform_context
        from kiro_crew.platform.capability_bound import BoundedCapabilityManager

        class _Inner:
            def available(self) -> bool:
                return True

        sentinel = BoundedCapabilityManager(_Inner())

        class _Ctx:
            capability_manager = sentinel

        monkeypatch.setattr(platform_context, "current_context", lambda: _Ctx())
        assert deps_mod._capability_manager() is sentinel

    def test_unavailable_manager_yields_none(self, monkeypatch):
        from kiro_crew.apps import dependencies as deps_mod
        from kiro_crew.platform import context as platform_context

        class _Unavailable:
            def available(self) -> bool:
                return False

        class _Ctx:
            capability_manager = _Unavailable()

        monkeypatch.setattr(platform_context, "current_context", lambda: _Ctx())
        assert deps_mod._capability_manager() is None

    def test_context_lookup_failure_fails_closed(self, monkeypatch):
        """A broken context must degrade to "unavailable", never propagate."""
        from kiro_crew.apps import dependencies as deps_mod
        from kiro_crew.platform import context as platform_context

        def _boom():
            raise RuntimeError("no context")

        monkeypatch.setattr(platform_context, "current_context", _boom)
        assert deps_mod._capability_manager() is None

    def test_available_probe_raising_fails_closed(self, monkeypatch):
        from kiro_crew.apps import dependencies as deps_mod
        from kiro_crew.platform import context as platform_context

        class _Raising:
            def available(self) -> bool:
                raise RuntimeError("probe exploded")

        class _Ctx:
            capability_manager = _Raising()

        monkeypatch.setattr(platform_context, "current_context", lambda: _Ctx())
        assert deps_mod._capability_manager() is None


@pytest.mark.asyncio
class TestCleanDependenciesFailurePaths:
    """``clean_dependencies``' failure branches — the resolve side has these
    covered, the cleanup side had none."""

    async def test_unavailable_manager_cleans_nothing(self, monkeypatch):
        monkeypatch.setattr("kiro_crew.apps.dependencies._capability_manager", lambda: None)
        cleaned = await clean_dependencies(
            "test-app", [{"id": "capability/mcp/x", "type": "capability.mcp"}],
        )
        assert cleaned == []

    async def test_failed_uninstall_is_not_reported_clean(self, fake_manager):
        fake_manager(ok=False)
        cleaned = await clean_dependencies(
            "test-app", [{"id": "capability/mcp/x", "type": "capability.mcp"}],
        )
        assert cleaned == []

    async def test_raising_op_is_swallowed(self, monkeypatch):
        class _Exploding(_FakeManager):
            async def uninstall_mcp(self, server_id: str):
                raise RuntimeError("boom")

        mgr = _Exploding()
        monkeypatch.setattr("kiro_crew.apps.dependencies._capability_manager", lambda: mgr)
        cleaned = await clean_dependencies(
            "test-app", [{"id": "capability/mcp/x", "type": "capability.mcp"}],
        )
        assert cleaned == []

    async def test_skill_uninstall_dispatches(self, fake_manager):
        mgr = fake_manager()
        cleaned = await clean_dependencies(
            "test-app", [{"id": "capability/skills/Pkg", "type": "capability.skills"}],
        )
        assert mgr.calls == [("uninstall_skill", "Pkg")]
        assert cleaned == ["capability/skills/Pkg"]

    async def test_blank_id_is_skipped(self, fake_manager):
        mgr = fake_manager()
        assert await clean_dependencies("test-app", [{"id": "", "type": "capability.mcp"}]) == []
        assert mgr.calls == []


@pytest.mark.asyncio
class TestLedgerWritesOffLoop:
    """The ledger write takes a blocking file lock and rewrites the file, so it
    must not run on the event loop thread, the same as the uninstall preview's
    ledger read in ``routes_uninstall.py``."""

    @staticmethod
    def _record_thread(monkeypatch, name: str) -> list[int]:
        """Wrap the real ledger writer so the call still lands in the ledger."""
        from kiro_crew.apps import dependencies as deps_mod

        real = getattr(deps_mod, name)
        threads: list[int] = []

        def _spy(*args, **kwargs):
            threads.append(threading.get_ident())
            return real(*args, **kwargs)

        monkeypatch.setattr(deps_mod, name, _spy)
        return threads

    async def test_install_records_ledger_off_loop(self, fake_manager, monkeypatch):
        from kiro_crew.apps.dependency_ledger import get_entry

        fake_manager()
        threads = self._record_thread(monkeypatch, "record_install")
        deps = Dependencies(capabilities=CapabilityDependencies(mcp=["m"]))
        result = await resolve_dependencies("test-app", deps)
        assert result.installed == ["capability/mcp/m"]
        assert get_entry("capability/mcp/m") is not None
        assert len(threads) == 1
        assert threads[0] != threading.get_ident()

    async def test_uninstall_records_ledger_off_loop(self, fake_manager, monkeypatch):
        from kiro_crew.apps.dependency_ledger import get_entry

        fake_manager()
        deps = Dependencies(capabilities=CapabilityDependencies(mcp=["m"]))
        await resolve_dependencies("test-app", deps)
        threads = self._record_thread(monkeypatch, "record_uninstall")
        cleaned = await clean_dependencies(
            "test-app", [{"id": "capability/mcp/m", "type": "capability.mcp"}],
        )
        assert cleaned == ["capability/mcp/m"]
        assert get_entry("capability/mcp/m") is None
        assert len(threads) == 1
        assert threads[0] != threading.get_ident()


@pytest.mark.asyncio
class TestLedgerTypeRecorded:
    async def test_install_records_canonical_type(self, fake_manager):
        """Pins the ledger ``type`` string written on install — nothing else
        asserted it, so a wrong type could be written undetected."""
        from kiro_crew.apps.dependency_ledger import get_entry

        fake_manager()
        deps = Dependencies(capabilities=CapabilityDependencies(mcp=["m"], skills=["s"]))
        await resolve_dependencies("test-app", deps)
        mcp_entry = get_entry("capability/mcp/m")
        skill_entry = get_entry("capability/skills/s")
        assert mcp_entry is not None and mcp_entry.type == "capability.mcp"
        assert skill_entry is not None and skill_entry.type == "capability.skills"


async def _install_then_uninstall(app: str, deps: Dependencies) -> list[str]:
    """Run resolve, then the uninstall's classify-and-clean, as ``_run_uninstall`` does."""
    from kiro_crew.apps.dependency_ledger import (
        classify_and_clean_for_uninstall,
        declared_capability_keys,
    )

    await resolve_dependencies(app, deps)
    declared = declared_capability_keys(deps.to_dict())
    classified = await asyncio.to_thread(classify_and_clean_for_uninstall, app, declared)
    return await clean_dependencies(app, classified["removable"])


async def _never_removed_by(app: str, dep_key: str) -> bool:
    """The app's uninstall preview never lists *dep_key* as removable."""
    from kiro_crew.apps.dependency_ledger import classify_for_uninstall

    classified = await asyncio.to_thread(classify_for_uninstall, app, [dep_key])
    return dep_key not in [d["id"] for d in classified["removable"]]


def _installed_apps(monkeypatch, **apps: Dependencies) -> None:
    """The installed apps' manifests, as ``list_apps`` reads them at uninstall."""
    rows = [{"name": n, "manifest": {"dependencies": d.to_dict()}} for n, d in apps.items()]
    monkeypatch.setattr("kiro_crew.apps.manager.list_apps", lambda **_: rows)


def _break_apps_folder() -> None:  # the path exists but is no readable folder
    from kiro_crew.apps.manager import apps_dir

    apps_dir().parent.mkdir(parents=True, exist_ok=True)
    apps_dir().write_text("not a folder", encoding="utf-8")


def test_unlisted_apps_keep_an_uncleanable_row_ownerless():
    from kiro_crew.apps import dependency_ledger as ledger

    _break_apps_folder()
    ledger.record_install("capability/agents/helper", "app-a", "capability.agents")
    ledger.classify_and_clean_for_uninstall("app-a", ["capability/agents/helper"])
    assert ledger.get_entry("capability/agents/helper").installedBy == []


@pytest.mark.asyncio
class TestUninstallRemovesWhatTheAppInstalled:
    """An uninstall hands the manager the id install received, scope included."""

    @pytest.mark.parametrize("dep_id", ["acme/tools", "@acme/tools"])
    async def test_scoped_mcp_id_is_uninstalled_whole(self, fake_manager, dep_id):
        mgr = fake_manager(mcp=("tools",))
        deps = Dependencies(capabilities=CapabilityDependencies(mcp=[dep_id]))
        cleaned = await _install_then_uninstall("demo-app", deps)
        assert cleaned == [f"capability/mcp/{dep_id}"]
        assert mgr.calls[-1] == ("uninstall_mcp", dep_id)
        assert mgr.mcp == {"tools"}

    async def test_scoped_skill_id_is_uninstalled_whole(self, fake_manager):
        mgr = fake_manager(skills=("pack",))
        deps = Dependencies(capabilities=CapabilityDependencies(skills=["acme/pack"]))
        await _install_then_uninstall("demo-app", deps)
        assert mgr.calls[-1] == ("uninstall_skill", "acme/pack")
        assert mgr.skills == {"pack"}


@pytest.mark.asyncio
class TestInstallLeavesWhatThePersonHad:
    """A server or skill present before the app's install is never the app's."""

    @pytest.mark.parametrize(("dep_type", "dep_id"), [("mcp", "user-srv"), ("skills", "UserSkill")])
    async def test_present_dep_is_kept_on_uninstall(self, fake_manager, dep_type, dep_id):
        mgr = fake_manager(**{dep_type: (dep_id,)})
        deps = Dependencies(capabilities=CapabilityDependencies(**{dep_type: [dep_id]}))
        assert await _install_then_uninstall("demo-app", deps) == []
        assert getattr(mgr, dep_type) == {dep_id}

    async def test_present_dep_differing_in_case_or_spacing_is_kept(self, fake_manager):
        mgr = fake_manager(mcp=(" User-Srv ",))
        deps = Dependencies(capabilities=CapabilityDependencies(mcp=["user-srv"]))
        cleaned = await _install_then_uninstall("demo-app", deps)
        assert cleaned == []
        assert " User-Srv " in mgr.mcp

    @pytest.mark.parametrize(
        ("dep_type", "row"),
        [
            ("mcp", {"id": "srv", "title": "srv"}),
            ("mcp", {"server_id": " "}),
            ("mcp", {"server_id": None, "name": "srv"}),
            ("mcp", {"server_id": [], "name": "srv"}),
            ("skills", {"name": "srv", "key": "x/srv"}),
        ],
    )
    async def test_row_without_a_documented_id_field_takes_no_ownership(
        self, fake_manager, dep_type, row
    ):
        mgr = fake_manager()

        async def _listing():
            return [row]

        setattr(mgr, "list_mcp" if dep_type == "mcp" else "list_skills", _listing)
        deps = Dependencies(capabilities=CapabilityDependencies(**{dep_type: ["srv"]}))
        result = await resolve_dependencies("demo-app", deps)
        assert result.skipped == [f"capability/{dep_type}/srv"]
        assert await _never_removed_by("demo-app", f"capability/{dep_type}/srv")

    async def test_concurrent_installs_leave_the_dependency_behind(
        self, fake_manager, monkeypatch
    ):
        """B lists the server after A's install landed but before A's row is written."""
        from kiro_crew.apps.dependency_ledger import classify_and_clean_for_uninstall
        from kiro_crew.testing.wait import async_wait_until

        mgr = fake_manager()
        landed, release = asyncio.Event(), asyncio.Event()
        real_install = mgr.install_mcp

        async def _install_mcp(server_id: str):
            res = await real_install(server_id)
            if not landed.is_set():
                landed.set()
                await async_wait_until(release.is_set)
            return res

        mgr.install_mcp = _install_mcp
        deps = Dependencies(capabilities=CapabilityDependencies(mcp=["srv"]))
        _installed_apps(monkeypatch, **{"app-a": deps, "app-b": deps})
        first = asyncio.create_task(resolve_dependencies("app-a", deps))
        try:
            await async_wait_until(landed.is_set)
            second = await resolve_dependencies("app-b", deps)
        finally:
            release.set()
        assert (await first).installed == ["capability/mcp/srv"]
        assert second.skipped == ["capability/mcp/srv"]
        for app in ("app-a", "app-b"):
            assert await _never_removed_by(app, "capability/mcp/srv")
            classified = await asyncio.to_thread(
                classify_and_clean_for_uninstall, app, ["capability/mcp/srv"]
            )
            assert await clean_dependencies(app, classified["removable"]) == []
        assert ("uninstall_mcp", "srv") not in mgr.calls
        assert mgr.mcp == {"srv"}

    async def test_another_apps_declaration_in_other_case_keeps_it(self, fake_manager, monkeypatch):
        mgr = fake_manager()
        deps = Dependencies(capabilities=CapabilityDependencies(mcp=["Tools"]))
        other = Dependencies(capabilities=CapabilityDependencies(mcp=["tools"]))
        _installed_apps(monkeypatch, **{"app-a": deps, "app-b": other})
        assert await _install_then_uninstall("app-a", deps) == []
        assert mgr.mcp == {"Tools"}

    async def test_unlisted_apps_keep_every_dependency(self, fake_manager):
        mgr = fake_manager()
        _break_apps_folder()
        deps = Dependencies(capabilities=CapabilityDependencies(mcp=["srv"]))
        assert await _install_then_uninstall("demo-app", deps) == []
        assert mgr.mcp == {"srv"}

    async def test_display_name_beside_the_id_is_not_presence(self, fake_manager):
        mgr = fake_manager()

        async def _list_mcp():
            return [{"server_id": "a", "name": "server-a"}]

        mgr.list_mcp = _list_mcp
        deps = Dependencies(capabilities=CapabilityDependencies(mcp=["server-a"]))
        result = await resolve_dependencies("demo-app", deps)
        assert mgr.calls == [("install_mcp", "server-a")]
        assert result.installed == ["capability/mcp/server-a"]

    async def test_duplicate_declaration_keeps_the_first_installs_owner(self, fake_manager):
        from kiro_crew.apps.dependency_ledger import get_entry

        mgr = fake_manager()
        deps = Dependencies(capabilities=CapabilityDependencies(mcp=["srv", "srv"]))
        result = await resolve_dependencies("demo-app", deps)
        assert mgr.calls == [("install_mcp", "srv"), ("install_mcp", "srv")]
        assert result.installed == ["capability/mcp/srv", "capability/mcp/srv"]
        assert (await asyncio.to_thread(get_entry, "capability/mcp/srv")).installedBy == ["demo-app"]

    async def test_unreadable_listing_still_joins_another_apps_row(self, fake_manager):
        from kiro_crew.apps.dependency_ledger import get_entry

        mgr = fake_manager()
        deps = Dependencies(capabilities=CapabilityDependencies(mcp=["srv"]))
        await resolve_dependencies("app-a", deps)

        async def _list_mcp():
            raise RuntimeError("listing exploded")

        mgr.list_mcp = _list_mcp
        result = await resolve_dependencies("app-b", deps)
        assert result.installed == ["capability/mcp/srv"]
        entry = await asyncio.to_thread(get_entry, "capability/mcp/srv")
        assert entry.installedBy == ["app-a", "app-b"]

    @pytest.mark.parametrize("failure", ["raises", "not-a-list"])
    async def test_unreadable_listing_takes_no_ownership(self, fake_manager, failure):
        mgr = fake_manager()

        async def _list_mcp():
            if failure == "raises":
                raise RuntimeError("listing exploded")
            return {"error": "unavailable"}

        mgr.list_mcp = _list_mcp
        deps = Dependencies(capabilities=CapabilityDependencies(mcp=["srv"]))
        result = await resolve_dependencies("demo-app", deps)
        assert ("install_mcp", "srv") in mgr.calls
        assert result.skipped == ["capability/mcp/srv"]
        assert await _never_removed_by("demo-app", "capability/mcp/srv")

    async def test_reenable_keeps_the_apps_own_dependency(self, fake_manager):
        from kiro_crew.apps.dependency_ledger import get_entry

        fake_manager()
        deps = Dependencies(capabilities=CapabilityDependencies(mcp=["srv"]))
        await resolve_dependencies("demo-app", deps)
        again = await resolve_dependencies("demo-app", deps)
        assert again.installed == ["capability/mcp/srv"]
        assert (await asyncio.to_thread(get_entry, "capability/mcp/srv")).installedBy == ["demo-app"]

    async def test_two_apps_share_one_dependency(self, fake_manager):
        from kiro_crew.apps.dependency_ledger import get_entry

        mgr = fake_manager()
        deps = Dependencies(capabilities=CapabilityDependencies(skills=["Pack"]))
        await resolve_dependencies("app-a", deps)
        await resolve_dependencies("app-b", deps)
        assert (await asyncio.to_thread(get_entry, "capability/skills/Pack")).installedBy == ["app-a", "app-b"]
        from kiro_crew.apps.dependency_ledger import classify_and_clean_for_uninstall

        first = await asyncio.to_thread(
            classify_and_clean_for_uninstall, "app-a", ["capability/skills/Pack"]
        )
        assert await clean_dependencies("app-a", first["removable"]) == []
        assert mgr.skills == {"Pack"}
        second = await asyncio.to_thread(
            classify_and_clean_for_uninstall, "app-b", ["capability/skills/Pack"]
        )
        assert await clean_dependencies("app-b", second["removable"]) == ["capability/skills/Pack"]
        assert mgr.skills == set()
