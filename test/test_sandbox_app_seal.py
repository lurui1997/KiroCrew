"""An installed app's folder is read-only to a sandboxed spawn; its ``data/`` stays writable.

The gateway later starts an installed app's code outside the sandbox, so a sandboxed shell
must not change it. Two gateway steps write their own app's folder and name it in
``extra_writable_dirs``: the spawn-time ``npm install`` and an app's lifecycle script.
Each test holds one property of that:

* the planner seals every app folder on both backends and re-opens ``data/``;
* a spawn that names its own app's folder leaves only that folder unsealed, and the plan
  refuses nothing;
* an app the plan could not keep writable (a mask inside ``data/``, no ``data/``) stays as
  it was;

The same seal under the real sandbox is in ``test_app_tree_seal_real_sandbox.py``.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from kiro_crew import sandbox, sandbox_plan
from kiro_crew.config import paths

pytestmark = [
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX sandbox only"),
    pytest.mark.xdist_group("sandbox_app_seal"),
]

BOTH = pytest.mark.parametrize(
    "backend", [sandbox_plan.BACKEND_NAMESPACE, sandbox_plan.BACKEND_SEATBELT]
)


@pytest.fixture
def crew(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    home = tmp_path.resolve() / "home"
    crew = home / ".kiro" / "crew"
    crew.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("KIROCREW_HOME", str(crew))
    monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
    monkeypatch.setattr(paths, "_config_dir_memo", None)
    sandbox.reset_backend()
    yield crew
    sandbox.reset_backend()


def _app(crew: Path, name: str, *, data: bool = True) -> Path:
    folder = crew / "apps" / name
    (folder / "backend").mkdir(parents=True)
    (folder / "app.json").write_text("{}", encoding="utf-8")
    (folder / "backend" / "server.py").write_text("print('app')\n", encoding="utf-8")
    if data:
        (folder / "data").mkdir()
    return folder


# The planner.


@BOTH
def test_every_app_folder_is_read_only_and_its_data_writable(crew: Path, backend: str) -> None:
    a, b = _app(crew, "alpha"), _app(crew, "beta")
    plan = sandbox._spawn_plan(backend, "standard")
    assert {a.as_posix(), b.as_posix()} <= set(plan.operator_readonly)
    assert {(a / "data").as_posix(), (b / "data").as_posix()} <= set(plan.operator_writable)
    assert plan.refusals == ()


@BOTH
def test_a_spawn_naming_its_own_app_leaves_only_that_folder_unsealed(
    crew: Path, backend: str
) -> None:
    a, b = _app(crew, "alpha"), _app(crew, "beta")
    plan = sandbox._spawn_plan(backend, "standard", extra_writable_dirs=(str(a),))
    assert a.as_posix() not in plan.operator_readonly
    assert b.as_posix() in plan.operator_readonly
    assert (b / "data").as_posix() in plan.operator_writable
    assert plan.refusals == ()
    assert str(a) not in plan.writable


@BOTH
def test_a_run_directory_carve_out_is_still_validated_beside_the_seal(
    crew: Path, backend: str
) -> None:
    """The control: a carve-out that is not an app folder goes through the planner."""
    _app(crew, "alpha")
    stray = crew / "scratch"
    stray.mkdir()
    plan = sandbox._spawn_plan(backend, "standard", extra_writable_dirs=(str(stray),))
    assert any(
        "outside every carveable runtime parent" in r.message % r.args for r in plan.refusals
    )


@BOTH
def test_an_app_with_a_seal_inside_its_data_stays_as_it_was(crew: Path, backend: str) -> None:
    """``aws-control``'s data is a core mask: a ``data/`` exception would be refused."""
    guarded, plain = _app(crew, "aws-control"), _app(crew, "plain")
    plan = sandbox._spawn_plan(backend, "standard")
    assert guarded.as_posix() not in plan.operator_readonly
    assert plain.as_posix() in plan.operator_readonly
    assert plan.refusals == ()


@BOTH
def test_an_app_without_a_real_data_folder_or_a_move_aside_name_is_not_sealed(
    crew: Path, backend: str
) -> None:
    bare = _app(crew, "bare", data=False)
    linked = _app(crew, "linked", data=False)
    (crew / "elsewhere").mkdir()
    (linked / "data").symlink_to(crew / "elsewhere")
    aside = _app(crew, ".alpha-old")
    plan = sandbox._spawn_plan(backend, "standard")
    for folder in (bare, linked, aside):
        assert folder.as_posix() not in plan.operator_readonly
    assert plan.refusals == ()


def test_split_own_app_dirs_takes_only_installed_app_folders(crew: Path) -> None:
    from kiro_crew.sandbox_app_seal import split_own_app_dirs

    a = _app(crew, "alpha")
    other = crew / "run" / "t"
    other.mkdir(parents=True)
    own, rest = split_own_app_dirs((str(a), str(a / "data"), str(other), str(crew / "apps"), ""))
    assert own == (str(a),)
    assert rest == (str(a / "data"), str(other), str(crew / "apps"), "")


def test_guarded_app_names_reads_the_apps_leaves_only() -> None:
    from kiro_crew.sandbox_app_seal import guarded_app_names

    leaves = (
        "apps/a/data",
        "apps/a/data/x",
        "apps/.dev-grants.json",
        "apps/b",
        "run",
        "app-sources",
    )
    assert guarded_app_names(leaves) == {"a"}


@BOTH
def test_an_operator_read_only_rule_over_the_apps_keeps_every_data_folder_read_only(
    crew: Path, backend: str
) -> None:
    """The operator's own entry wins: no automatic ``data/`` exception re-opens it."""
    import json

    from kiro_crew.config.loader_locations import config_path

    a = _app(crew, "alpha")
    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_path().write_text(
        json.dumps({"agent": {"sandbox_readonly_paths": [str(crew / "apps")]}}), encoding="utf-8"
    )
    plan = sandbox._spawn_plan(backend, "standard")
    assert (a / "data").as_posix() not in plan.operator_writable
    assert (crew / "apps").as_posix() in plan.operator_readonly


@BOTH
def test_a_keep_data_uninstall_leftover_is_not_sealed_as_an_app(crew: Path, backend: str) -> None:
    left = crew / "apps" / "gone"
    (left / "data").mkdir(parents=True)
    plan = sandbox._spawn_plan(backend, "standard")
    assert left.as_posix() not in plan.operator_readonly


@BOTH
def test_a_refused_operator_rule_leaves_the_app_sealed_with_its_data_open(
    crew: Path, backend: str
) -> None:
    """``/`` read-only is refused by the plan, so it must not switch the app seal off."""
    import json

    from kiro_crew.config.loader_locations import config_path

    a = _app(crew, "alpha")
    config_path().parent.mkdir(parents=True, exist_ok=True)
    config_path().write_text(
        json.dumps({"agent": {"sandbox_readonly_paths": ["/"]}}), encoding="utf-8"
    )
    plan = sandbox._spawn_plan(backend, "standard")
    assert a.as_posix() in plan.operator_readonly
    assert (a / "data").as_posix() in plan.operator_writable


def test_a_rule_holding_a_stand_in_root_withholds_no_data_exception(crew: Path) -> None:
    """The namespace plan refuses a rule over its stand-in root, so ``data/`` stays open."""
    from kiro_crew.sandbox_app_seal import app_tree_layer

    a = _app(crew, "alpha")
    rule = str(crew.parent)
    _, open_ = app_tree_layer(frozenset(), (), (rule,), (str(crew),))
    assert str(a / "data") in open_
    _, open_ = app_tree_layer(frozenset(), (), (rule,))
    assert str(a / "data") not in open_


def test_an_unlistable_apps_folder_fails_the_spawn_closed(
    crew: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A listing error other than "no apps" raises, so the spawn never runs unsealed."""
    _app(crew, "alpha")
    real_scandir = os.scandir
    apps = str(crew / "apps")

    def scandir(path: Any = ".") -> Any:
        if isinstance(path, (str, os.PathLike)) and os.fspath(path) == apps:
            raise PermissionError(13, "Permission denied", apps)
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", scandir)
    with pytest.raises(PermissionError):
        sandbox._spawn_plan(sandbox_plan.BACKEND_NAMESPACE, "standard")


def test_a_rule_on_the_data_folder_itself_adds_no_exception_for_it(crew: Path) -> None:
    """The operator sealed ``data/``: an exception equal to its entry would only be refused."""
    from kiro_crew.sandbox_app_seal import app_tree_layer

    a = _app(crew, "alpha")
    readonly, open_ = app_tree_layer(frozenset(), (), (str(a / "data"),))
    assert str(a) in readonly
    assert open_ == ()
