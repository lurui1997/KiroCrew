"""The credential pass over text the gateway hands to an app's own code.

An app is never the owner alone, so what an app seam returns to it as text it did not
write itself (a ``gh`` command's output, an agent turn's reply, a pull request it reads
through ``ctx.source``) runs through the active credential policy in full, whatever the
owner's redaction setting. One pass, so every such seam masks the same way;
:func:`redacted_value_for_app` walks a structure with it, and :func:`masks_errors` puts the
error a failed agent turn raises through it.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
from collections.abc import Awaitable, Callable, Coroutine
from contextlib import suppress
from enum import Enum
from functools import wraps
from pathlib import PurePath
from types import GetSetDescriptorType, MemberDescriptorType
from typing import Any, ParamSpec, TypeVar

logger = logging.getLogger(__name__)

_P = ParamSpec("_P")
_T = TypeVar("_T")

#: The message of an error whose own text could not be masked.
_TEXT_WITHHELD = "The agent turn failed. The gateway log has the details."
#: The log line of an error whose own text and traceback could not be formatted.
_UNLOGGED = "An app's agent turn failed, and its error could not be logged"


def redacted_for_app(text: str) -> str:
    """*text*, on its way to an app's own code, with credentials masked. Blocking.

    The whole text runs through the active credential policy
    (``platform.redact_via_context``: exfiltration URLs and credentials, a loaded
    companion's patterns too) under ``always_scan``, so no owner view or output seam
    stands the pass down. A host that cannot compose its policy raises, so the caller
    fails rather than hand the text over unredacted.
    """
    if not text:
        return text
    from kiro_crew.platform import redact_via_context
    from kiro_crew.security.redaction_switch import always_scan

    # An app is never the owner alone, so no owner view may stand the pass down.
    with always_scan():
        return redact_via_context(text)


async def redacted_for_app_off_loop(text: str) -> str:
    """:func:`redacted_for_app` in a worker thread, for text of unbounded length.

    A reply can be long and the pass reads all of it, so a caller on the event loop
    awaits this rather than scanning there.
    """
    return await asyncio.to_thread(redacted_for_app, text)


def redacted_value_for_app(value: Any) -> Any:
    """*value*, a JSON-shaped structure, with every string through :func:`redacted_for_app`.

    Dicts, lists and tuples are rebuilt with each member walked, so the caller gets a new
    structure and changing it changes nothing the gateway holds (a shared cache entry, for
    one). Keys are kept as written: the gateway's own code writes them, the same rule
    ``source_providers.sanitize._redact_provider_data`` follows. Other scalars pass
    through. Blocking, and raises as :func:`redacted_for_app` does, so a caller hands over
    nothing when the pass cannot run.
    """
    if isinstance(value, str):
        return redacted_for_app(value)
    if isinstance(value, dict):
        return {key: redacted_value_for_app(item) for key, item in value.items()}
    if isinstance(value, list):
        return [redacted_value_for_app(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redacted_value_for_app(item) for item in value)
    return value


async def redacted_value_for_app_off_loop(value: Any) -> Any:
    """:func:`redacted_value_for_app` in a worker thread, for a structure of any size.

    A pull request with its comments can be megabytes of text, so a caller on the event
    loop awaits this rather than walking it there.
    """
    return await asyncio.to_thread(redacted_value_for_app, value)


def masks_errors(turn: Callable[_P, Awaitable[_T]]) -> Callable[_P, Coroutine[Any, Any, _T]]:
    """*turn*, an app's door to an agent turn, raising the app a clean error when it fails.

    The app gets a new exception of the same type (:func:`_clean_error`), with no cause,
    context or traceback of the original: each frame of a traceback holds its locals, the
    text the model had written among them. The original goes to the gateway log alone.
    """

    @wraps(turn)
    async def _run(*args: _P.args, **kwargs: _P.kwargs) -> _T:
        try:
            return await turn(*args, **kwargs)
        except (Exception, asyncio.CancelledError) as error:
            cleaning = _start_cleaning(error)
        # Outside the ``except``: an error raised in it, a cancel of this await included,
        # would carry the original as its context.
        clean = await cleaning
        try:
            raise clean
        finally:
            # The frame this traceback holds would hold the error in turn.
            del clean, cleaning

    return _run


def _start_cleaning(error: BaseException) -> asyncio.Future[BaseException]:
    """Start :func:`_logged_and_cleaned` on *error* in a worker thread. Never raises.

    The log formats the whole traceback, so it runs off the event loop as well.
    """
    loop = asyncio.get_running_loop()
    context = contextvars.copy_context()
    try:
        return loop.run_in_executor(None, context.run, _logged_and_cleaned, error)
    except Exception:  # noqa: BLE001 - no worker thread is left: the gateway is stopping
        done: asyncio.Future[BaseException] = loop.create_future()
        done.set_result(_logged_and_cleaned(error))
        return done


def _logged_and_cleaned(error: BaseException) -> BaseException:
    """Log *error*, then :func:`_clean_error` it. Blocking, never raises."""
    level = logging.DEBUG if isinstance(error, asyncio.CancelledError) else logging.WARNING
    _log_error(level, "An app's agent turn failed", error)
    return _clean_error(error)


def _log_error(level: int, message: str, error: BaseException) -> None:
    """Log *message* with *error* and its traceback, or alone when they cannot be formatted.

    Never raises: an error of the logging would reach the app with *error* behind it.
    """
    try:
        logger.log(level, message, exc_info=error)
    except Exception:  # noqa: BLE001 - the turn's own error goes on
        with suppress(Exception):
            logger.log(level, _UNLOGGED)


def _clean_error(error: BaseException) -> BaseException:
    """A new exception of *error*'s type with its text masked. Blocking, never raises.

    Its message (``args``) and attributes keep their plain values, every string through
    :func:`redacted_for_app`; a path becomes its text, bytes come back empty, a dict, list,
    tuple or set is ``None``, and another object is ``None`` as an attribute and its masked
    text in ``args``: masking keys and values apart would miss a secret that only its key
    names. When a step of that fails, ``args`` is a fixed message and the copy has no other text; a type that prints its own fields prints them empty or as
    ``None``.
    """
    for copy in (_masked_copy, _textless_copy):
        try:
            return copy(error)
        except Exception as failed:  # noqa: BLE001 - the next copy holds less of the error
            _log_error(logging.WARNING, "Could not mask the error of an app's agent turn", failed)
    return _rebuilt(error, (_TEXT_WITHHELD,), {})


def _masked_copy(error: BaseException) -> BaseException:
    args = tuple(_masked(arg, other=str) for arg in error.args)
    fields = {n: _masked(value) for n, value in {**_slot_values(error), **vars(error)}.items()}
    return _rebuilt(error, args, fields)


def _textless_copy(error: BaseException) -> BaseException:
    # A slot with text stays unset, never ``None``: ``str()`` of a ``UnicodeDecodeError``
    # reads its ``object`` as bytes without looking at the type.
    bare = {name: value for name, value in _slot_values(error).items() if _is_constant(value)}
    for name, value in vars(error).items():
        bare[name] = value if _is_constant(value) else "" if isinstance(value, str) else None
    return _rebuilt(error, (_TEXT_WITHHELD,), bare)


def _slot_values(error: BaseException) -> dict[str, Any]:
    """What *error* keeps outside ``args`` and ``__dict__``: ``OSError.errno`` for one.

    Text, bytes, numbers and paths only. Another object is left out (``AttributeError.obj``
    is whatever the gateway's code held), and so is ``None``: a type that prints such a
    field prints one set to ``None`` too.
    """
    names = {
        name
        for kind in type(error).__mro__
        for name, slot in vars(kind).items()
        if isinstance(slot, (GetSetDescriptorType, MemberDescriptorType))
    }
    values: dict[str, Any] = {}
    for name in names - {"args"}:
        if name.startswith("_"):
            continue
        # A type's own ``__getattr__`` can raise anything for a slot that was never set.
        with suppress(Exception):
            values[name] = getattr(error, name)
    return {n: v for n, v in values.items() if isinstance(v, (str, bytes, int, float, PurePath))}


def _is_constant(value: Any) -> bool:
    return value is None or isinstance(value, (bool, int, float, Enum))


def _masked(value: Any, other: Callable[[Any], str] | None = None) -> Any:
    """*value* masked: text through the pass, a container ``None``, another object as *other* words it."""
    if _is_constant(value):
        return value
    if isinstance(value, (str, PurePath)):
        return redacted_for_app(str(value))
    if isinstance(value, bytes):
        return b""
    if isinstance(value, (dict, list, tuple, set, frozenset)):
        return None
    return redacted_for_app(other(value)) if other is not None else None


def _rebuilt(error: BaseException, args: tuple[Any, ...], fields: dict[str, Any]) -> BaseException:
    """An exception of *error*'s type holding *args* and *fields*, its ``__init__`` not run.

    A type that cannot be made or printed this way gives its nearest base that can.
    """
    for kind in type(error).__mro__:
        if not issubclass(kind, BaseException):
            continue
        try:
            clean = kind.__new__(kind)
            clean.args = args
            for name, value in fields.items():
                setattr(clean, name, value)
            str(clean), repr(clean)
        except Exception:  # noqa: BLE001 - the next base is tried
            continue
        return clean
    return Exception(*args)
