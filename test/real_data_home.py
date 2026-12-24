"""Where this account's live Kiro Crew data is, and the refusal every writing helper calls.

``conftest.py`` keeps a test off the developer's own data home, but only in a run that loads
it. A helper here can be imported by a file outside the checkout, a ``--noconftest`` run or
a plain script, and then ``config.json`` resolves to the live one. So a helper that saves
the config, or writes an agent file, calls :func:`refuse_real_home` first.

The rootdir ``conftest.py`` loads this module by path and takes its own list of live homes
from it. Module-level imports are stdlib only, and importing it changes nothing.
"""

from __future__ import annotations

import os
import pathlib

#: The data homes Kiro Crew has used, relative to a home folder.
_DATA_HOME_LEAVES = (pathlib.Path(".kiro", "crew"), pathlib.Path(".kirocrew"))


def account_home() -> pathlib.Path:
    """The account's home from the password database, ignoring ``HOME``.

    A harness that fakes ``HOME`` moves ``Path.home()`` with it, but the live data
    home stays where the account's real home is. Falls back to ``Path.home()`` where
    there is no password database (Windows) or no entry for this uid.
    So on Windows a moved ``USERPROFILE`` still counts as the account's home, and a script
    there isolates itself with ``KIROCREW_HOME`` and ``KIRO_HOME``.
    """
    if os.name != "nt":
        try:
            import pwd

            return pathlib.Path(pwd.getpwuid(os.getuid()).pw_dir)
        except (ImportError, KeyError, OSError):
            pass
    return pathlib.Path.home()


def data_homes_under(base: pathlib.Path) -> tuple[pathlib.Path, ...]:
    """Every data home an account whose home folder is *base* can have."""
    return tuple(base / leaf for leaf in _DATA_HOME_LEAVES)


def _is_inside(path: pathlib.Path, root: pathlib.Path) -> bool:
    """Whether *path* is *root* or below it, by name or by the folder on disk."""
    path, root = path.resolve(), root.resolve()
    for candidate in (path, *path.parents):
        if candidate == root:
            return True
        try:
            if os.path.samefile(candidate, root):  # another spelling of the same folder
                return True
        except OSError:  # one of the two does not exist
            continue
    return False


def refuse_real_home() -> None:
    """Raise when the config or an agent file would be written to this account's real home.

    Call it before the first write. It only reads: the product's own ``config_dir()``
    creates the home it resolves, so this asks ``peek_data_home()``. A redirected ``HOME``
    passes, and so do ``KIROCREW_HOME`` and ``KIRO_HOME`` moved together: the first alone
    leaves the agent folders live. A home under ``<data home>/scratch`` passes too, which is
    where an agent's own temp files live.
    """
    from kiro_crew.config import paths

    account = account_home()
    live_homes = data_homes_under(account)
    checks = [(paths.peek_data_home(), live) for live in live_homes]
    checks.append((paths.kiro_agents_dir(), account / ".kiro" / "agents"))
    checks.append((paths.mate_agents_dir(), account / ".kiro" / "mates" / "agents"))
    for target, live in checks:
        if _is_inside(target, live) and not any(
            _is_inside(target, home / "scratch") for home in live_homes
        ):
            raise RuntimeError(
                f"a test helper is about to write to {target}, which is this account's real "
                f"Kiro Crew data. Run it under the repository's conftest.py, or set HOME, "
                f"KIROCREW_HOME and KIRO_HOME to empty temporary folders first."
            )
