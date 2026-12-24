"""A test helper that writes config or agent files refuses the account's real home.

The conftest floor holds only in a run that loads it. ``_seed()`` is driven here from a
folder outside the checkout, in a child process with no conftest, whose account home is a
folder under ``tmp_path``. The scan below then holds every helper to the same call.
"""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from source_corpus import repo_files, repo_root

from kiro_crew.subprocess_utf8 import UTF8_TEXT
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.xdist_group(name="tree_scan_real_data_home")

_GUARD = "refuse_real_home"

#: Runs outside pytest: the stand-in replaces the password entry, which ``HOME`` cannot move.
_CHILD = """
import os, sys, types
if os.name != "nt":
    import pwd
    account = types.SimpleNamespace(pw_dir=sys.argv[1])
    pwd.getpwuid = lambda uid: account
import member_goals_helpers
assert not [name for name in sys.modules if name.split(".")[-1].startswith("conftest")]
member_goals_helpers._seed()
"""


def _run_seed(tmp_path: Path, account: Path, **env: Path) -> subprocess.CompletedProcess[str]:
    outside = tmp_path / "outside"
    outside.mkdir()
    probe = outside / "probe.py"
    probe.write_text(_CHILD, encoding="utf-8")
    keep = {k: v for k, v in os.environ.items() if k in ("PATH", "SYSTEMROOT", "LANG")}
    root = repo_root()
    return subprocess.run(
        [sys.executable, str(probe), str(account)],
        capture_output=True,
        **UTF8_TEXT,
        cwd=outside,
        env={
            **keep,
            "PYTHONPATH": os.pathsep.join((str(root / "src"), str(root / "test"))),
            "PYTHONDONTWRITEBYTECODE": "1",
            "TMPDIR": str(outside),
            **{name: str(value) for name, value in env.items()},
        },
        timeout=FALLBACK_TIMEOUT_SECS,
    )


def _tree(root: Path) -> dict[str, bytes | None]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes() if p.is_file() else None
        for p in root.rglob("*")
    }


@pytest.fixture
def account(tmp_path: Path) -> Path:
    """A stand-in for the account's home folder, with a config someone relies on."""
    home = tmp_path / "account"
    (home / ".kiro" / "crew").mkdir(parents=True)
    (home / ".kiro" / "crew" / "config.json").write_text('{"agents": {"mine": {}}}\n')
    return home


@pytest.mark.parametrize("named", [False, True], ids=["default home", "KIROCREW_HOME names it"])
def test_seed_refuses_the_real_home_before_any_write(tmp_path, account, named) -> None:
    # Importing the product may refresh its own pointer file beside ``.kiro``; no helper does.
    before = _tree(account / ".kiro")
    env = {"HOME": account, "USERPROFILE": account}
    if named:
        env["KIROCREW_HOME"] = account / ".kiro" / "crew"
    result = _run_seed(tmp_path, account, **env)
    assert _tree(account / ".kiro") == before
    assert result.returncode != 0
    assert "real Kiro Crew data" in result.stderr, result.stderr


@pytest.mark.parametrize(
    ("moved", "data_home"),
    [
        pytest.param(
            {"HOME": "home"},
            "home/.kiro/crew",
            marks=pytest.mark.skipif(os.name == "nt", reason="Windows has no password database"),
            id="HOME",
        ),
        pytest.param(
            {"KIROCREW_HOME": "crew", "KIRO_HOME": "kiro"}, "crew", id="KIROCREW_HOME and KIRO_HOME"
        ),
    ],
)
def test_seed_writes_to_an_isolated_home(tmp_path, account, moved, data_home) -> None:
    before = _tree(account / ".kiro")
    isolated = tmp_path / "isolated"
    env = {name: isolated / folder for name, folder in moved.items()}
    for folder in env.values():
        folder.mkdir(parents=True)
    result = _run_seed(tmp_path, account, **{"HOME": account, "USERPROFILE": account, **env})
    assert result.returncode == 0, result.stderr
    assert (isolated / data_home / "config.json").is_file()
    assert _tree(account / ".kiro") == before


@pytest.mark.parametrize(
    ("target", "refused"),
    [
        (".kiro/crew", True),
        (".kiro/crew/workspace", True),
        (".kirocrew", True),
        (".kiro/crew/scratch/tree/home", False),
        ("elsewhere", False),
    ],
)
def test_which_data_homes_are_refused(monkeypatch, account, target, refused) -> None:
    import real_data_home

    monkeypatch.setattr(real_data_home, "account_home", lambda: account)
    monkeypatch.setenv("KIROCREW_HOME", str(account / target))
    if refused:
        with pytest.raises(RuntimeError, match="real Kiro Crew data"):
            real_data_home.refuse_real_home()
    else:
        real_data_home.refuse_real_home()


@pytest.mark.parametrize("folder", ["agents", "mates/agents"])
def test_the_real_agent_folders_are_refused(monkeypatch, tmp_path, account, folder) -> None:
    import real_data_home

    from kiro_crew.config import paths

    override = "_agents_dir_override" if folder == "agents" else "_mate_agents_dir_override"
    monkeypatch.setattr(real_data_home, "account_home", lambda: account)
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "elsewhere"))
    real_data_home.refuse_real_home()
    monkeypatch.setattr(paths, override, lambda: account / ".kiro" / folder)
    with pytest.raises(RuntimeError, match="real Kiro Crew data"):
        real_data_home.refuse_real_home()


# ── every writing helper makes the call ──────────────────────────────────────

#: The product's own answers to "where is the live config / agent folder".
_RESOLVERS = frozenset(
    {
        "config_dir",
        "config_path",
        "config_local_path",
        "data_home",
        "kiro_agents_dir",
        "kiro_agents_dir_path",
        "mate_agents_dir",
    }
)
_WRITES = frozenset({"write_text", "write_bytes", "atomic_write", "dump", "copyfile", "copy2"})
#: Writes the live config whatever its arguments are.
_CONFIG_WRITERS = frozenset({"update_config_locked", "run_config_write"})


def _called(node: ast.Call) -> str:
    return getattr(node.func, "attr", None) or getattr(node.func, "id", "")


def _unguarded(source: str) -> Iterator[str]:
    """The top-level functions and methods of *source* that write before the guard, or without it.

    shortcut: one function at a time and the calls named above, so a helper handed a live
    path by its caller, or one that writes through ``open``, is not seen; follow the argument
    when a helper is written that way.
    """
    tree = ast.parse(source)
    saves_config = "KiroCrewConfig" in source
    functions = [
        node
        for top in tree.body
        for node in (top.body if isinstance(top, ast.ClassDef) else [top])
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    for function in functions:
        calls = [node for node in ast.walk(function) if isinstance(node, ast.Call)]
        resolves = any(_called(call) in _RESOLVERS for call in calls)
        writes = [
            call.lineno
            for call in calls
            if _called(call) in _CONFIG_WRITERS
            or (resolves and _called(call) in _WRITES)
            or (saves_config and _called(call) == "save" and not (call.args or call.keywords))
        ]
        guards = [call.lineno for call in calls if _called(call) == _GUARD]
        if writes and not (guards and min(guards) < min(writes)):
            yield function.name


def _helper_files() -> list[Path]:
    root = repo_root()
    return [
        path
        for path in repo_files()
        if path.suffix == ".py"
        and not path.name.startswith("test_")
        and (
            path.is_relative_to(root / "test")
            or path.is_relative_to(root / "src" / "kiro_crew" / "testing")
            or (path.is_relative_to(root / "src") and "tests" in path.parts)
        )
    ]


def test_every_helper_that_writes_config_or_agent_files_calls_the_guard() -> None:
    root = repo_root()
    files = _helper_files()
    assert root / "test" / "member_goals_helpers.py" in files
    missing = [
        f"{path.relative_to(root).as_posix()}::{name}"
        for path in files
        for name in _unguarded(path.read_text(encoding="utf-8"))
    ]
    assert not missing, (
        "these helpers can write this account's real config or agent files; call "
        f"real_data_home.{_GUARD}() before the first write: {missing}"
    )


@pytest.mark.parametrize(
    "body",
    [
        "cfg = KiroCrewConfig()\n    cfg.save()",
        "config_path().write_text('{}')",
        "(mate_agents_dir() / 'a.json').write_text('{}')",
        "path = paths.kiro_agents_dir() / 'a.json'\n    path.write_bytes(b'{}')",
        "update_config_locked(change)",
    ],
)
def test_the_scan_sees_each_kind_of_write(body: str) -> None:
    assert list(_unguarded(f"def helper():\n    {body}\n")) == ["helper"]
    assert list(_unguarded(f"def helper():\n    {_GUARD}()\n    {body}\n")) == []
    assert list(_unguarded(f"def helper():\n    {body}\n    {_GUARD}()\n")) == ["helper"]


def test_the_scan_leaves_a_read_and_a_given_folder_alone() -> None:
    assert not list(_unguarded("def read():\n    return config_path().read_text()\n"))
    assert not list(_unguarded("def given(home):\n    (home / 'a').write_text('{}')\n"))
