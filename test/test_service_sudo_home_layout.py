"""``sudo -H kirocrew service install`` writes the unit and the AppArmor profile the
account's own install would.

Under ``sudo -H`` the process has root's ``HOME`` and no ``KIROCREW_HOME``, so its own
managed-venv layout is one beside root's data home. The unit then named one version's
tree, which no service start ever moved off and a later prune deleted.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest
from service_helpers import (  # noqa: F401 -- fixtures are found by name
    _clear_sudo_user,
    _no_host_env_file,
    _no_host_unit_files,
    durable_dir_fixture,
)

from kiro_crew.config import paths
from kiro_crew.platform import tree_liveness, wheel_engine
from kiro_crew.platform.wheel_engine import ManagedVenvLayout
from kiro_crew.service import apparmor, common, linux, linux_systemctl

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="the systemd unit is Linux-only"
)

_LOADED = linux_systemctl._UnitState(
    scope="system", load="loaded", active="active", sub="running", unit_id="kirocrew.service"
)


@pytest.fixture
def account(monkeypatch, durable_dir) -> Path:
    """A ``sudo -H`` process for ``alice``: her home, while ``HOME`` is root's."""
    alice, root = durable_dir / "home" / "alice", durable_dir / "root"
    alice.mkdir(parents=True)
    root.mkdir()
    for name in ("KIROCREW_HOME", "KIROCREW_VENV", "KIROCREW_SERVICE_BIN", "KIROCREW_POD"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SUDO_USER", "alice")
    monkeypatch.setenv("USER", "root")
    monkeypatch.setenv("HOME", str(root))
    monkeypatch.setattr(linux, "_home_for_user", lambda _user: str(alice))
    monkeypatch.setattr(linux, "_current_uid", lambda _user: os.getuid())
    # The service PATH drops entries under root's home, where a root run may keep its temp dir.
    monkeypatch.setattr(common, "_root_home", lambda: str(root))
    # Nor does the resolver persist a launcher in a linked worktree or an AppImage mount.
    monkeypatch.setattr(paths, "_in_linked_git_worktree", lambda _path: False)
    monkeypatch.setattr(paths, "_in_ephemeral_tree", lambda _path: False)
    own = _layout(root)
    monkeypatch.setattr(wheel_engine, "managed_venv_layout", lambda: own)
    monkeypatch.setattr(apparmor, "should_install", lambda: (True, "restricted"))
    return alice


def _layout(home: Path) -> ManagedVenvLayout:
    legacy = home / ".kiro" / "crew-venv"
    return ManagedVenvLayout(legacy=legacy, stable_link=legacy.with_name(f"{legacy.name}-current"))


def _tree(layout: ManagedVenvLayout, version: str | None) -> Path:
    """The installer's venv, or with *version* a completed tree an update built."""
    tree = layout.legacy if version is None else layout.versioned_tree(version)
    (tree / "bin").mkdir(parents=True)
    (tree / "bin" / "kirocrew").write_text("#!/bin/sh\n", encoding="utf-8")
    (tree / "bin" / "kirocrew").chmod(0o755)
    # As in a real venv, the interpreter is a symlink that leads out of the tree.
    (tree / "bin" / "python3").symlink_to(os.path.realpath(sys.executable))
    if version is not None:
        (tree / tree_liveness.TREE_MARKER).write_text(f"{layout.legacy}\n", encoding="utf-8")
        (tree / tree_liveness.LIVENESS_LOCK).touch()
        package = tree / "lib" / "python3.12" / "site-packages" / "kiro_crew" / "platform"
        package.mkdir(parents=True)
        (package / "tree_liveness.py").touch()
    return tree


def _run_from(monkeypatch, tree: Path) -> None:
    monkeypatch.setattr(common.sys, "executable", str(tree / "bin" / "python3"))


def _exec_start() -> str:
    unit = linux.render_unit()
    return next(line for line in unit.splitlines() if line.startswith("ExecStart="))


def _attachment() -> str:
    launcher = common.service_attach_path(common.kirocrew_bin())
    resolved, problem = apparmor.validate_exec_path(launcher, expected_uid=os.getuid())
    assert resolved is not None, problem
    return apparmor.service_attachment(resolved, os.getuid())


@pytest.mark.parametrize("version", ["0.18.0", None], ids=["update-tree", "installer-venv"])
def test_the_unit_names_the_stable_link_and_the_profile_covers_the_next_tree(
    account, monkeypatch, version
):
    layout = _layout(account)
    tree = _tree(layout, version)
    layout.stable_link.symlink_to(tree)
    _run_from(monkeypatch, tree)

    program = layout.stable_link / "bin" / "kirocrew"
    assert _exec_start() == f'ExecStart="{program}" gateway --no-open'

    attached = _attachment()
    promoted = _tree(layout, "0.18.1")
    assert apparmor.attachment_covers(attached, os.path.realpath(tree / "bin" / "kirocrew"))
    assert apparmor.attachment_covers(attached, os.path.realpath(promoted / "bin" / "kirocrew"))
    names = "crew-venv-*" if version else "crew-venv{,-*}"
    assert attached == f"{Path(os.path.realpath(account))}/.kiro/{names}/bin/kirocrew"


def test_a_parent_another_account_can_write_keeps_the_exact_attachment(account, monkeypatch):
    layout = _layout(account)
    tree = _tree(layout, "0.18.0")
    layout.stable_link.symlink_to(tree)
    _run_from(monkeypatch, tree)
    parent = Path(os.path.realpath(layout.legacy.parent))
    monkeypatch.setattr(
        apparmor,
        "_substitutable_by_others",
        lambda path, expected_uid=None, candidate=None: "writable" if path == parent else None,
    )

    assert _attachment() == os.path.realpath(tree / "bin" / "kirocrew")


@pytest.mark.parametrize("case", ["no-sudo", "crew-venv", "own-tree"])
def test_this_process_own_layout_wins_where_it_is_the_right_one(account, monkeypatch, case):
    own = wheel_engine.managed_venv_layout()
    if case == "no-sudo":
        monkeypatch.delenv("SUDO_USER")
    elif case == "crew-venv":
        monkeypatch.setenv("KIROCREW_VENV", str(account / "elsewhere"))
    else:
        _run_from(monkeypatch, _tree(own, "0.18.0"))

    assert common.service_venv_layout() == own


def test_a_prune_after_later_updates_keeps_the_program_the_unit_names(account, monkeypatch):
    layout = _layout(account)
    first = _tree(layout, "0.18.0")
    layout.stable_link.symlink_to(first)
    _run_from(monkeypatch, first)
    program = Path(_exec_start().split('"')[1])

    now = time.time()
    for n, version in enumerate(("0.18.1", "0.18.2"), start=1):
        newest = _tree(layout, version)
        os.utime(newest / "bin" / "kirocrew", (now + n, now + n))
    os.utime(first / "bin" / "kirocrew", (now, now))
    layout.stable_link.unlink()
    layout.stable_link.symlink_to(newest)
    monkeypatch.setattr(sys, "prefix", str(account / "elsewhere"))
    wheel_engine._prune_superseded_trees(layout)

    assert not first.exists()
    assert program.resolve() == (newest / "bin" / "kirocrew").resolve()


def test_the_service_path_names_the_stable_link(account, monkeypatch):
    layout = _layout(account)
    tree = _tree(layout, "0.18.0")
    layout.stable_link.symlink_to(tree)
    _run_from(monkeypatch, tree)
    monkeypatch.setenv("PATH", f"{tree / 'bin'}{os.pathsep}/usr/bin")

    entries = common.service_path(str(account)).split(":")

    assert str(layout.stable_link / "bin") in entries
    assert str(tree / "bin") not in entries


def test_a_home_relative_crew_home_is_read_from_the_accounts_home(account, monkeypatch):
    """The service expands the baked ``~`` against its own HOME, not root's."""
    monkeypatch.setenv("KIROCREW_HOME", "~/crew-data")
    legacy = Path(os.path.realpath(account)) / "crew-data-venv"
    layout = ManagedVenvLayout(legacy, legacy.with_name("crew-data-venv-current"))
    tree = _tree(layout, "0.18.0")
    layout.stable_link.symlink_to(tree)
    _run_from(monkeypatch, tree)

    assert common.service_venv_layout() == layout
    assert f'"{layout.stable_link}/bin/kirocrew"' in _exec_start()
    assert _attachment() == f"{legacy}-*/bin/kirocrew"

    monkeypatch.setenv("KIROCREW_VENV", str(account / "elsewhere"))
    assert common.service_venv_layout() == wheel_engine.managed_venv_layout()


@pytest.mark.parametrize("sudo", [True, False], ids=["sudo-H", "own-account"])
@pytest.mark.parametrize("marker", ["another-spelling", "unreadable"])
def test_the_link_is_followed_whatever_the_updates_marker_holds(account, monkeypatch, marker, sudo):
    """An update run with another spelling of the data home records that spelling."""
    layout = _layout(account)
    if not sudo:
        monkeypatch.delenv("SUDO_USER")
        monkeypatch.setattr(wheel_engine, "managed_venv_layout", lambda: layout)
    tree = _tree(layout, None)
    update = _tree(layout, "0.18.1")
    layout.stable_link.symlink_to(update)
    recorded = update / tree_liveness.TREE_MARKER
    if marker == "unreadable":
        recorded.unlink()
        recorded.mkdir()
    else:
        recorded.write_text(f"{account}/elsewhere/crew-venv\n", encoding="utf-8")
    _run_from(monkeypatch, tree)

    assert f'"{layout.stable_link}/bin/kirocrew"' in _exec_start()
    monkeypatch.setattr(linux_systemctl, "_loaded_program", lambda _s: f"{tree}/bin/kirocrew")
    assert linux_systemctl._exec_start_line(_LOADED) is not None

    # The same holds for an install run from the update itself, once it has a marker file.
    if marker == "another-spelling":
        _run_from(monkeypatch, update)
        assert f'"{layout.stable_link}/bin/kirocrew"' in _exec_start()


@pytest.mark.parametrize("start", ["update-tree", "installer-venv"])
@pytest.mark.parametrize(
    "kind", ["unrelated", "sibling-install", "tombstone", "unfinished", "cycle", "dir"]
)
def test_a_stable_name_that_leads_outside_the_layout_is_not_started(
    account, monkeypatch, kind, start
):
    """Another install beside this one shares the name prefix and ships a launcher; a
    tree queued for deletion or left unfinished may still hold one."""
    layout = _layout(account)
    legacy = _tree(layout, None)
    tree = _tree(layout, "0.18.0") if start == "update-tree" else legacy
    if kind == "cycle":
        layout.stable_link.symlink_to(layout.stable_link.name)
    elif kind == "dir":
        (layout.stable_link / "bin").mkdir(parents=True)
        (layout.stable_link / "bin" / "kirocrew").write_text("#!/bin/sh\n", encoding="utf-8")
    elif kind == "tombstone":
        built = _tree(layout, "0.19.0")
        layout.stable_link.symlink_to(built.rename(f"{built.parent}/.{built.name}.deleting-4242"))
    elif kind == "unfinished":
        built = _tree(layout, "0.19.0")
        (built / tree_liveness.TREE_MARKER).unlink()
        (built / wheel_engine._SHADOW_SENTINEL).touch()
        layout.stable_link.symlink_to(built)
    else:
        name = "other-venv" if kind == "unrelated" else "crew-venv-beta"
        other = legacy.with_name(name)
        _tree(ManagedVenvLayout(legacy=other, stable_link=other), None)
        layout.stable_link.symlink_to(other)
    _run_from(monkeypatch, tree)

    assert f'"{tree}/bin/kirocrew"' in _exec_start()
    monkeypatch.setattr(linux_systemctl, "_loaded_program", lambda _s: f"{legacy}/bin/kirocrew")
    assert linux_systemctl._exec_start_line(_LOADED) is None


@pytest.mark.parametrize(
    "crew_home",
    ["{}/elsewhere", "elsewhere", "{}/to-elsewhere"],
    ids=["absolute", "relative", "symlink"],
)
def test_an_accepted_crew_home_gives_the_layout_beside_it(account, monkeypatch, crew_home):
    """The same one this process's own data home gives for that override."""
    monkeypatch.chdir(account)
    (account / "to-elsewhere").symlink_to("elsewhere")
    (account / "elsewhere").mkdir()
    monkeypatch.setenv("KIROCREW_HOME", crew_home.format(account))

    expected = Path(f"{os.path.realpath(account)}/elsewhere-venv")
    assert common.service_venv_layout().legacy == expected == Path(f"{paths.data_home()}-venv")


@pytest.mark.parametrize(
    "crew_home",
    ["", "/", "/etc/kirocrew", "relative-etc", "to-etc", "~/to-etc", "~/to-root"],
)
def test_a_crew_home_the_service_rejects_falls_back_to_the_default(account, monkeypatch, crew_home):
    """``config_dir()`` ignores an override that resolves to a system directory."""
    (account / "to-etc").symlink_to("/etc/kirocrew")
    (account / "to-root").symlink_to("/")
    monkeypatch.chdir(account)
    if crew_home == "relative-etc":
        crew_home = os.path.relpath("/etc/kirocrew", os.path.realpath(account))
    monkeypatch.setenv("KIROCREW_HOME", crew_home)
    layout = _layout(account)
    tree = _tree(layout, "0.18.0")
    layout.stable_link.symlink_to(tree)
    _run_from(monkeypatch, tree)

    assert common.service_venv_layout() == layout
    assert f'"{layout.stable_link}/bin/kirocrew"' in _exec_start()


@pytest.mark.parametrize("where", ["crew-home", "root-venv"])
def test_a_symlink_loop_in_either_home_does_not_stop_the_install(account, monkeypatch, where):
    tree = _tree(_layout(account), "0.18.0")
    if where == "crew-home":
        (account / "crew-data").symlink_to("crew-data")
        monkeypatch.setenv("KIROCREW_HOME", "~/crew-data")
    else:
        own = wheel_engine.managed_venv_layout().legacy
        own.parent.mkdir()
        own.symlink_to(own.name)
    _run_from(monkeypatch, tree)

    assert f'"{tree}/bin/kirocrew"' in _exec_start()


def test_status_reads_the_service_accounts_layout(account, monkeypatch):
    """The loaded unit is compared with the same layout the install rendered it from."""
    layout = _layout(account)
    program = _tree(layout, None) / "bin" / "kirocrew"
    layout.stable_link.symlink_to(_tree(layout, "0.18.1"))
    monkeypatch.setattr(linux_systemctl, "_loaded_program", lambda _state: str(program))

    line = linux_systemctl._exec_start_line(_LOADED)

    assert line is not None
    assert f"run `{layout.stable_link}/bin/kirocrew service install`" in line
