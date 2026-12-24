"""Installed apps' folders as read-only entries of the sandbox's read-only layer.

An agent's sandboxed shell must not change the code an installed app runs, which the
gateway later starts outside the sandbox. Every ``<data home>/apps/<name>/`` folder is
sealed read-only for a sandboxed spawn, and its ``data/`` folder stays writable. The seal
rides the layer ``agent.sandbox_readonly_paths`` and its exceptions already use, so the
planner and both renderers apply it as they apply an operator's own entries.

Three sandboxed gateway steps legitimately write their own app's folder: the spawn-time
``npm install`` of a Node backend, an app's lifecycle script and the dependency
provisioning that builds a local-path requirement. Each names that folder in
``extra_writable_dirs``, and :func:`split_own_app_dirs` turns the name into a seal left off
for that one folder and that one spawn. Every other app stays sealed. An app's long-running
backend names nothing, so it cannot write its own code.

Two kinds of app are left unsealed, so no existing app loses a write it has today:

* an app whose ``data/`` holds a mask or a read-only seal of its own (a built-in with
  declared credential files, or an app declaring ``credentialMasks`` or
  ``agentReadOnlyDirs``). The layer refuses a ``data/`` exception that holds a crew
  seal, which would leave the app's data unwritable;
* an app without a real ``data/`` folder. The layer needs the exception to exist, and the
  gateway creates the folder when it first runs the app.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path

from kiro_crew.config.paths import config_dir
from kiro_crew.sandbox_plan import path_within

_DATA = "data"


def _apps_dir() -> Path:
    """The data home's ``apps/``, read now."""
    return Path(config_dir()) / "apps"


def _app_names(root: Path) -> list[str]:
    """The real app folders directly under *root*: no link, no move-aside (``.``) name."""
    try:
        entries = list(os.scandir(root))
    except (FileNotFoundError, NotADirectoryError):
        return []
    # Any other failure (a mode the agent set on ``apps/``) is not "no apps": it raises,
    # so the spawn fails closed instead of running unsealed.
    # ``app.json`` marks an installed app: a keep-data uninstall leaves only ``data/``.
    return sorted(
        e.name
        for e in entries
        if not e.name.startswith(".")
        and e.is_dir(follow_symlinks=False)
        and os.path.isfile(os.path.join(e.path, "app.json"))
    )


def guarded_app_names(leaves: Iterable[str]) -> frozenset[str]:
    """The apps that have a crew mask or seal inside their folder, among crew-home *leaves*."""
    names: set[str] = set()
    for leaf in leaves:
        head, _, rest = leaf.partition("/")
        name, _, below = rest.partition("/")
        if head == "apps" and name and below:
            names.add(name)
    return frozenset(names)


def split_own_app_dirs(dirs: Iterable[str]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Split *dirs* into the installed app folders and every other directory.

    An app folder is a real directory directly under the data home's ``apps/``, spelled
    as the gateway spelled it. Only the gateway's own spawns name one, so it is not a
    carve-out the planner validates: :func:`app_tree_layer` leaves it unsealed instead.
    """
    root = os.path.realpath(_apps_dir())
    own: list[str] = []
    rest: list[str] = []
    for raw in dirs:
        real = os.path.realpath(raw) if raw and os.path.isabs(raw) else ""
        name = os.path.basename(real)
        if (
            real
            and os.path.dirname(real) == root
            and not name.startswith(".")
            and os.path.isdir(real)
        ):
            own.append(raw)
        else:
            rest.append(raw)
    return tuple(own), tuple(rest)


def app_tree_layer(
    guarded: frozenset[str],
    own: Iterable[str] = (),
    operator_readonly: Iterable[str] = (),
    protected_roots: Iterable[str] = (),
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The read-only entries and ``data/`` exceptions for the installed apps.

    *guarded* names the apps left unsealed (:func:`guarded_app_names`); *own* names the
    folders of the app a spawn is installing or running a lifecycle script for.
    An app inside one of the operator's own read-only entries (*operator_readonly*) gets no
    ``data/`` exception: that would re-open what the operator sealed. Its folder stays an
    entry, so a rule the plan refuses leaves the code sealed. An entry the plan refuses
    (``/``, or one holding a *protected_roots* stand-in root) withholds no exception.
    """
    root = _apps_dir()
    skip = {os.path.basename(os.path.realpath(p)) for p in own}
    ceilings = [os.path.realpath(p) for p in operator_readonly if os.path.isabs(p)]
    held = [os.path.normpath(r) for r in protected_roots]
    # The plan refuses these entries (``operator_readonly_layer``): they govern nothing.
    ceilings = [c for c in ceilings if c != os.sep and not any(path_within(r, c) for r in held)]
    readonly: list[str] = []
    writable: list[str] = []
    for name in _app_names(root):
        data = root / name / _DATA
        if name in guarded or name in skip or data.is_symlink() or not data.is_dir():
            continue
        readonly.append(str(root / name))
        real = os.path.realpath(data)  # a rule on ``data/`` itself already seals it
        if not any(real == c or real.startswith(c.rstrip(os.sep) + os.sep) for c in ceilings):
            writable.append(str(data))
    return tuple(readonly), tuple(writable)
