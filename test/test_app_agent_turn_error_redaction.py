"""``ctx.turns`` and ``ctx.members.run``: a turn that fails hands the app a clean error.

What the model wrote and what an engine answered can be in the error's message, in its
attributes, in the errors behind it and in the locals of its traceback's frames. The app's
own code gets none of that unmasked: ``apps.app_redaction.masks_errors`` wraps each door
whole and raises a new exception of the same type.

The turns here run through the real ``stream_and_collect`` on a scripted harness.
"""

from __future__ import annotations

import asyncio
import logging
import traceback
from enum import Enum
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import test_app_agent_turn_sdk as app_turns
import test_app_members_sdk as bots
from test_app_agent_turn_sdk import (  # noqa: F401 -- fixtures register by import
    _every_agent_is_the_apps_own,
    _every_key_is_a_new_conversation,
    _host_default,
)
from test_app_members_sdk import (  # noqa: F401 -- fixtures register by import
    granted_fixture,
    isolated_home_fixture,
    rows_fixture,
    turning,
)

import kiro_crew.platform as crew_platform
from kiro_crew import llm_helpers, redaction_seams, security
from kiro_crew.acp.client import AcpError, AcpModelUnavailable, AcpProcessDied, AcpTimeoutError
from kiro_crew.acp.runtime_reader_loop import _runtime_rpc_exception
from kiro_crew.acp.session_handle_runtime_contract import AcpRuntimeError
from kiro_crew.acp.types import STOP_REASON_TIMEOUT
from kiro_crew.apps import app_redaction
from kiro_crew.apps.agent_turn_sdk import AgentTurnRefused
from kiro_crew.apps.app_members_sdk import AppMemberRefused
from kiro_crew.apps.app_redaction import redacted_for_app
from kiro_crew.llm_helpers import stream_and_collect
from kiro_crew.platform.context import PlatformCompositionError
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
from kiro_crew.testing.synthetic_credentials import github_classic

TOKEN = github_classic()
SAID = f"The config sets GITHUB_TOKEN={TOKEN} for the deploy job."

pytestmark = pytest.mark.usefixtures("granted", "turning")


def _member(**options: Any) -> Any:
    return bots._sdk().run(bots._create().member_id, "go", **options)


def _turn(**options: Any) -> Any:
    sdk = app_turns._sdk(app_turns._Manager())
    return sdk.run(f"{app_turns.APP}-r-1", "go", agent="a1", **options)


def _oneshot(**options: Any) -> Any:
    return app_turns._sdk(app_turns._Manager()).run_oneshot("go", label="sum", **options)


def _pooled(**options: Any) -> Any:
    return app_turns._sdk(app_turns._Manager()).pool().run("go", agent="a1", **options)


DOORS = [_turn, _pooled, _member, _oneshot]
_EVERY_DOOR = pytest.mark.parametrize("door", DOORS, ids=lambda door: door.__name__.strip("_"))


def _streams(monkeypatch: pytest.MonkeyPatch, stream: Any) -> None:
    for provider in (bots._Provider, app_turns._Provider):
        monkeypatch.setattr(provider, "stream", stream, raising=False)
    monkeypatch.setattr(llm_helpers, "stream_and_collect", stream_and_collect)


def _prompt_ends(monkeypatch: pytest.MonkeyPatch, ends: Any) -> None:
    """Each prompt streams ``SAID``, its token cut across two chunks, then *ends*."""
    cut = SAID.index(TOKEN) + len(TOKEN) // 2

    async def _stream(self: Any, _message: str, **_kwargs: Any) -> Any:
        self.last_prompt_stats = SimpleNamespace(credits=1.0)
        for text in (SAID[:cut], SAID[cut:]):
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=text)
        if isinstance(ends, Exception):
            raise ends
        yield ends

    _streams(monkeypatch, _stream)


def _open_fails(monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    async def _refuses(_self: Any, _key: str, **_kwargs: Any) -> Any:
        said = str(error)  # a local of the engine's text, as the real one holds
        assert said
        raise error

    for manager in (bots._Manager, app_turns._Manager):
        monkeypatch.setattr(manager, "get_or_create", _refuses)


def _timed_out(monkeypatch: pytest.MonkeyPatch) -> type[Exception]:
    _prompt_ends(monkeypatch, LLMEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_TIMEOUT))
    return AcpTimeoutError


def _chain() -> AcpError:
    """An engine's error with its text in the message, attributes, cause and context."""
    first, cause = ValueError(f"first {SAID}"), RuntimeError(f"cause {SAID}")
    setattr(cause, "rpc_error", {"code": -32000, "data": {"lines": [SAID]}})
    error = AcpError(f"engine {SAID}", transient=False, code=-32000)
    cause.__context__ = first
    error.__cause__ = cause
    error.raw_detail = SAID
    return error


def _engine_error(monkeypatch: pytest.MonkeyPatch) -> type[Exception]:
    _prompt_ends(monkeypatch, _chain())
    return AcpError


def _engine_exits(monkeypatch: pytest.MonkeyPatch) -> type[Exception]:
    _prompt_ends(monkeypatch, AcpProcessDied(f"exited: {SAID}", ambiguous_delivery=True))
    return AcpProcessDied


def _session_refused(monkeypatch: pytest.MonkeyPatch) -> type[Exception]:
    frame = {"code": -32603, "message": "Internal error", "data": SAID}
    _open_fails(monkeypatch, _runtime_rpc_exception(frame))
    return AcpRuntimeError


def _exits_at_start(monkeypatch: pytest.MonkeyPatch) -> type[Exception]:
    _open_fails(monkeypatch, AcpProcessDied(f"exited: {SAID}"))
    return AcpProcessDied


def _model_refused(monkeypatch: pytest.MonkeyPatch) -> type[Exception]:
    _open_fails(monkeypatch, AcpModelUnavailable(SAID, [SAID], backend="kiro"))
    return AcpModelUnavailable


SOURCES = [
    _timed_out,
    _engine_error,
    _engine_exits,
    _session_refused,
    _exits_at_start,
    _model_refused,
]
_EVERY_SOURCE = pytest.mark.parametrize(
    "source", SOURCES, ids=lambda source: source.__name__.strip("_")
)


def _behind(exc: BaseException) -> list[BaseException]:
    """*exc* and every error behind it."""
    found: list[BaseException] = []
    todo: list[BaseException | None] = [exc]
    while todo:
        one = todo.pop()
        if one is not None and not any(one is other for other in found):
            found.append(one)
            todo += [one.__cause__, one.__context__]
    return found


def _by_message(exc: BaseException) -> str:
    lines = traceback.format_exception_only(type(exc), exc)
    return "\n".join([str(exc), repr(exc), repr(exc.args), *lines])


def _by_attributes(exc: BaseException) -> str:
    return repr({name: getattr(exc, name, None) for name in {*vars(exc), "strerror", "filename"}})


def _by_chain(exc: BaseException) -> str:
    printed = "".join(traceback.format_exception(exc))
    return "\n".join([printed, *(_by_message(one) + _by_attributes(one) for one in _behind(exc))])


def _by_frames(exc: BaseException) -> str:
    """The locals of every frame of every traceback, this file's own functions left out."""
    said = []
    for one in _behind(exc):
        for frame, _line in traceback.walk_tb(one.__traceback__):
            if frame.f_code.co_name not in ("_raised", "_caught"):
                said.append(repr(dict(frame.f_locals)))
                said += [
                    _by_message(value) + _by_attributes(value)
                    for value in frame.f_locals.values()
                    if isinstance(value, BaseException)
                ]
    return "\n".join(said)


WAYS = [_by_message, _by_attributes, _by_chain, _by_frames]
_EVERY_WAY = pytest.mark.parametrize("way", WAYS, ids=lambda way: way.__name__.strip("_"))


async def _caught(work: Any) -> BaseException:
    try:
        await work
    except BaseException as exc:  # noqa: B036 - the error is what the test reads
        return exc
    raise AssertionError("the turn did not fail")


def _raised(door: Any) -> BaseException:
    return bots._run(_caught(door()))


@_EVERY_WAY
@_EVERY_SOURCE
@_EVERY_DOOR
def test_the_app_reads_no_credential_off_a_failed_turn(monkeypatch, door, source, way) -> None:
    kind = source(monkeypatch)
    exc = _raised(door)
    assert type(exc) is kind
    assert TOKEN not in way(exc)


@_EVERY_WAY
def test_each_way_of_reading_finds_the_credential_on_the_engines_own_error(way) -> None:
    """The control: every way reads a token that is there."""

    def _fails() -> None:
        said = SAID
        raise _chain() from RuntimeError(said)

    try:
        _fails()
    except AcpError as exc:
        assert TOKEN in way(exc)


@_EVERY_DOOR
def test_the_clean_error_stands_alone(monkeypatch, door) -> None:
    """No error behind it, and its traceback starts at the door."""
    _engine_error(monkeypatch)
    exc = _raised(door)
    assert (exc.__cause__, exc.__context__) == (None, None)
    names = [frame.f_code.co_name for frame, _line in traceback.walk_tb(exc.__traceback__)]
    assert names == ["_caught", "_run"]


@_EVERY_DOOR
def test_the_text_so_far_comes_masked_and_the_plain_facts_stay(monkeypatch, door) -> None:
    _timed_out(monkeypatch)
    exc = _raised(door)
    assert isinstance(exc, AcpTimeoutError)
    assert exc.partial_output == redacted_for_app(SAID)
    assert exc.transient is False


@_EVERY_DOOR
def test_an_engines_frame_is_not_handed_over(monkeypatch, door) -> None:
    _session_refused(monkeypatch)
    exc = _raised(door)
    assert isinstance(exc, AcpRuntimeError) and exc.rpc_error is None
    assert str(exc) == redacted_for_app(str(exc))


def test_a_plain_error_reads_as_the_engine_worded_it(monkeypatch) -> None:
    error = AcpError("The model is not available.", transient=False, code=-32000)
    _prompt_ends(monkeypatch, error)
    exc = _raised(_turn)
    assert isinstance(exc, AcpError) and exc is not error
    assert (str(exc), exc.code, exc.transient) == ("The model is not available.", -32000, False)


def test_a_refusal_keeps_its_type_code_and_words() -> None:
    refused = _raised(lambda: bots._sdk().run("not-a-bot", "go"))
    assert type(refused) is AppMemberRefused and refused.code
    unlabelled = _raised(
        lambda: app_turns._sdk(app_turns._Manager()).run_oneshot("go", label="No Such Label")
    )
    assert type(unlabelled) is ValueError and "No Such Label" in str(unlabelled)


@_EVERY_WAY
@pytest.mark.parametrize(
    "door, ends",
    # A one-shot takes no time budget.
    [(door, ends) for door in DOORS for ends in ("budget", "cancel")][:-2] + [(_oneshot, "cancel")],
    ids=lambda value: value if isinstance(value, str) else value.__name__.strip("_"),
)
def test_a_turn_stopped_while_it_runs_carries_none_of_its_text(
    monkeypatch, door, ends, way
) -> None:
    """Past the app's own time budget, or cancelled by the app."""
    budget = {"timeout_secs": 1.0}  # flake-ok: its expiry is the case, before or after the text
    work = door(**(budget if ends == "budget" else {}))

    async def _go() -> BaseException:
        writing = asyncio.Event()

        async def _stream(self: Any, _message: str, **_kwargs: Any) -> Any:
            self.last_prompt_stats = SimpleNamespace(credits=1.0)
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=SAID)
            writing.set()
            await asyncio.Event().wait()

        _streams(monkeypatch, _stream)
        turn = asyncio.ensure_future(work)
        if ends == "cancel":
            await writing.wait()
            turn.cancel()
        exc = await _caught(turn)
        assert turn.cancelled() is (ends == "cancel")
        return exc

    exc = bots._run(_go())
    assert type(exc) is (TimeoutError if ends == "budget" else asyncio.CancelledError)
    assert TOKEN not in way(exc)


@_EVERY_WAY
def test_a_cancel_while_the_error_is_masked_carries_no_text(monkeypatch, way) -> None:
    async def _go() -> BaseException:
        loop, masking = asyncio.get_running_loop(), asyncio.Event()
        never: asyncio.Future[Any] = loop.create_future()

        def _start(_executor: Any, _func: Any, *_args: Any) -> Any:
            masking.set()
            return never

        async def _fails() -> None:
            said = SAID
            monkeypatch.setattr(loop, "run_in_executor", _start)
            raise AcpError(said)

        turn = asyncio.ensure_future(app_redaction.masks_errors(_fails)())
        await masking.wait()
        turn.cancel()
        return await _caught(turn)

    exc = bots._run(_go())
    assert type(exc) is asyncio.CancelledError
    assert TOKEN not in way(exc)


@_EVERY_WAY
@_EVERY_DOOR
def test_a_redactor_that_cannot_run_leaves_no_text_on_the_error(monkeypatch, door, way) -> None:
    def _uncomposed(_text: str) -> str:
        raise PlatformCompositionError("the host's credential policy did not compose")

    _timed_out(monkeypatch)
    monkeypatch.setattr(crew_platform, "redact_via_context", _uncomposed)
    exc = _raised(door)
    assert isinstance(exc, AcpTimeoutError)
    assert str(exc) == app_redaction._TEXT_WITHHELD and exc.partial_output == ""
    assert TOKEN not in way(exc)


def _step_fails(monkeypatch: pytest.MonkeyPatch, step: str) -> list[str]:
    """Make *step* of the cleaning fail; the lines the log took are returned.

    The log refuses every error it is given, as it does one whose traceback it cannot format,
    so the failure of another step cannot be logged with its error either.
    """
    lines: list[str] = []

    def _log(_level: int, message: str, _args: Any, exc_info: Any = None, **_kwargs: Any) -> None:
        said = SAID
        if exc_info or step == "log at all":
            raise TypeError(said)
        lines.append(message)

    monkeypatch.setattr(app_redaction.logger, "_log", _log)
    name = {"mask": "_slot_values", "copy": "_rebuilt"}.get(step)
    if name:
        real, failed = getattr(app_redaction, name), []

        def _fails_once(*args: Any) -> Any:
            if not failed:
                failed.append(step)
                raise RuntimeError(SAID)
            return real(*args)

        monkeypatch.setattr(app_redaction, name, _fails_once)
    return lines


_EVERY_STEP = pytest.mark.parametrize("step", ["log", "log at all", "mask", "copy"])


@_EVERY_STEP
@_EVERY_DOOR
def test_a_step_of_the_cleaning_that_fails_shows_the_app_nothing(monkeypatch, door, step) -> None:
    _timed_out(monkeypatch)
    lines = _step_fails(monkeypatch, step)
    exc = _raised(door)
    assert type(exc) is AcpTimeoutError
    assert (exc.__cause__, exc.__context__) == (None, None)
    for way in WAYS:
        assert TOKEN not in way(exc)
    withheld = step in ("mask", "copy")
    assert (str(exc) == app_redaction._TEXT_WITHHELD) is withheld
    assert exc.partial_output == ("" if withheld else redacted_for_app(SAID))
    wrote = 0 if step == "log at all" else 1 + withheld
    assert lines == [app_redaction._UNLOGGED] * wrote


@_EVERY_STEP
def test_a_cancel_goes_on_when_a_step_of_the_cleaning_fails(monkeypatch, step) -> None:
    monkeypatch.setattr(app_redaction.logger, "isEnabledFor", lambda _level: True)
    _step_fails(monkeypatch, step)

    async def _go() -> BaseException:
        running = asyncio.Event()

        async def _waits() -> None:
            running.set()
            await asyncio.Event().wait()

        turn = asyncio.ensure_future(app_redaction.masks_errors(_waits)())
        await running.wait()
        turn.cancel(SAID)
        exc = await _caught(turn)
        assert turn.cancelled()
        return exc

    exc = bots._run(_go())
    assert type(exc) is asyncio.CancelledError and TOKEN not in _by_frames(exc)


def test_the_error_is_masked_inside_a_seam_the_owner_turned_off(monkeypatch) -> None:
    """The reply's own switch: the owner's off setting never stands the pass down."""
    _timed_out(monkeypatch)
    monkeypatch.setattr(redaction_seams, "_redaction_off", True)
    with redaction_seams.output_seam(redaction_seams.CHAT):
        assert security.redact_credentials(SAID)[0] == SAID
        exc = _raised(_turn)
    assert TOKEN not in _by_chain(exc) + _by_frames(exc)


@_EVERY_DOOR
def test_the_gateway_log_keeps_the_original_with_its_traceback(monkeypatch, caplog, door) -> None:
    _engine_error(monkeypatch)
    with caplog.at_level(logging.WARNING, logger=app_redaction.logger.name):
        _raised(door)
    records = [r for r in caplog.records if r.name == app_redaction.logger.name]
    assert len(records) == 1 and records[0].exc_info
    original = records[0].exc_info[1]
    assert isinstance(original, AcpError) and original.raw_detail == SAID
    assert isinstance(original.__cause__, RuntimeError)


class _Reason(str, Enum):
    FULL = "full"


class _NeedsMore(AcpError):
    """Cannot be made without its argument, and prints another object."""

    def __new__(cls, holder: Any) -> "_NeedsMore":
        return super().__new__(cls, holder)

    def __init__(self, holder: Any) -> None:
        super().__init__("needs more")
        self.holder = holder


def test_the_copy_keeps_plain_values_and_drops_containers_and_other_objects() -> None:
    error = AcpError(ValueError(SAID), 7)
    vars(error).update(reason=_Reason.FULL, provider=SimpleNamespace(text=SAID), seen={SAID: (1,)})
    clean = app_redaction._clean_error(error)
    masked = redacted_for_app(SAID)
    assert clean.args == (masked, 7)
    assert vars(clean)["reason"] is _Reason.FULL
    assert vars(clean)["provider"] is None
    assert vars(clean)["seen"] is None


def test_an_os_error_keeps_its_number_and_prints_masked() -> None:
    clean = app_redaction._clean_error(PermissionError(13, "Permission denied", f"/x/{TOKEN}"))
    assert isinstance(clean, PermissionError) and clean.errno == 13
    assert "Permission denied" in str(clean) and TOKEN not in str(clean) + repr(clean)
    refused = app_redaction._clean_error(AgentTurnRefused("not this app's agent"))
    assert type(refused) is AgentTurnRefused and str(refused) == "not this app's agent"
    where = app_redaction._clean_error(OSError(2, "No such file", str(Path("/x") / "y")))
    assert str(where) == "[Errno 2] No such file: '/x/y'"


def test_the_fields_of_other_built_in_errors_are_kept_and_masked() -> None:
    encode = app_redaction._clean_error(UnicodeEncodeError("ascii", SAID, 0, 1, "not in range"))
    assert isinstance(encode, UnicodeEncodeError) and encode.object == redacted_for_app(SAID)
    assert "'ascii' codec can't encode" in str(encode) and "not in range" in str(encode)
    raw = UnicodeDecodeError("utf-8", SAID.encode() + b"\xff", 3, 4, "invalid start byte")
    decode = app_redaction._clean_error(raw)
    assert isinstance(decode, UnicodeDecodeError) and decode.object == b""
    assert "invalid start byte" in str(decode)
    lost = app_redaction._clean_error(ModuleNotFoundError("No module named 'x'", name="x"))
    assert isinstance(lost, ModuleNotFoundError)
    assert (lost.name, str(lost)) == ("x", "No module named 'x'")
    for clean in (encode, decode):
        assert TOKEN not in _by_message(clean) + _by_attributes(clean)


def test_an_object_the_gateways_code_held_is_not_handed_over() -> None:
    clean = app_redaction._clean_error(AttributeError("no such name", name="x", obj={"a": [1]}))
    assert isinstance(clean, AttributeError)
    assert (str(clean), clean.name, clean.obj) == ("no such name", "x", None)


def test_built_in_errors_are_safe_to_print_when_the_redactor_cannot_run(monkeypatch) -> None:
    def _uncomposed(_text: str) -> str:
        raise PlatformCompositionError("the host's credential policy did not compose")

    monkeypatch.setattr(crew_platform, "redact_via_context", _uncomposed)
    raw = UnicodeDecodeError("utf-8", SAID.encode() + b"\xff", 3, 4, "invalid start byte")
    decode = app_redaction._clean_error(raw)
    # Its text is unset, not ``None``, which ``str()`` would read as bytes.
    assert type(decode) is UnicodeDecodeError and str(decode) == ""
    assert decode.args == (app_redaction._TEXT_WITHHELD,)
    denied = app_redaction._clean_error(PermissionError(13, "Permission denied", f"/x/{TOKEN}"))
    assert isinstance(denied, PermissionError) and denied.errno == 13
    lost = app_redaction._clean_error(ModuleNotFoundError(SAID, name=TOKEN))
    assert [str(denied), str(lost)] == [app_redaction._TEXT_WITHHELD] * 2


class _Unreadable(Exception):
    __slots__ = ("never_set",)

    def __getattr__(self, name: str) -> Any:
        raise RuntimeError(f"no {name}: {TOKEN}")


def test_a_field_that_cannot_be_read_is_left_out() -> None:
    clean = app_redaction._clean_error(_Unreadable(SAID))
    assert type(clean) is _Unreadable and str(clean) == redacted_for_app(SAID)


def test_a_type_that_cannot_be_copied_gives_its_nearest_base() -> None:
    clean = app_redaction._clean_error(_NeedsMore(SimpleNamespace(text=SAID)))
    assert type(clean) is AcpError and str(clean) == "needs more"


def test_an_error_is_masked_when_no_worker_thread_is_left(monkeypatch) -> None:
    async def _go() -> BaseException:
        def _stopped(*_args: Any) -> Any:
            raise RuntimeError("cannot schedule new futures after shutdown")

        monkeypatch.setattr(asyncio.get_running_loop(), "run_in_executor", _stopped)

        async def _fails() -> None:
            raise AcpError(SAID)

        return await _caught(app_redaction.masks_errors(_fails)())

    exc = bots._run(_go())
    assert type(exc) is AcpError and str(exc) == redacted_for_app(SAID)
    assert exc.__context__ is None and TOKEN not in _by_frames(exc)


#: A password the credential pass knows only by the key that names it.
_KEYED = "Qx7mN2pLk9vT4wZ8"


def _keyed() -> dict[str, Any]:
    return {"password": _KEYED}


#: Every place on an error that reaches the app, each holding a keyed password.
FIELDS = {
    "message dict": lambda: AcpError(_keyed()),
    "message list": lambda: AcpError([_keyed()]),
    "message tuple": lambda: AcpError(("x", _keyed())),
    "attribute dict": lambda: _with(data=_keyed()),
    "attribute list": lambda: _with(data=[_keyed()]),
    "attribute tuple": lambda: _with(data=(_keyed(),)),
    "attribute set": lambda: _with(data=frozenset(_keyed().items())),
    "nested": lambda: _with(data={"lines": [{"env": _keyed()}]}),
    "engine frame": lambda: _runtime_rpc_exception(
        {"code": -32603, "message": "x", "data": _keyed()}
    ),
}


def _with(**fields: Any) -> AcpError:
    error = AcpError("the engine failed")
    vars(error).update(fields)
    return error


def test_the_pass_finds_the_keyed_password_only_beside_its_key() -> None:
    """The control: masked apart from its key, the password is not found."""
    assert redacted_for_app(_KEYED) == _KEYED
    assert _KEYED not in redacted_for_app(str(_keyed()))


@pytest.mark.parametrize("field", FIELDS)
def test_no_field_of_the_error_hands_over_a_password_known_by_its_key(field) -> None:
    error = FIELDS[field]()
    assert _KEYED in _by_message(error) + _by_attributes(error) + repr(vars(error))
    clean = app_redaction._clean_error(error)
    assert type(clean) is type(error)
    assert _KEYED not in _by_message(clean) + _by_attributes(clean) + repr(vars(clean))


@_EVERY_DOOR
def test_a_keyed_password_on_an_engines_error_does_not_reach_the_app(monkeypatch, door) -> None:
    _open_fails(monkeypatch, FIELDS["engine frame"]())
    exc = _raised(door)
    assert type(exc) is AcpRuntimeError
    for way in WAYS:
        assert _KEYED not in way(exc)


@_EVERY_DOOR
def test_the_error_is_logged_off_the_event_loop(monkeypatch, door) -> None:
    _engine_error(monkeypatch)
    loops: list[bool] = []

    def _log(_level: int, _message: str, _args: Any, **_kwargs: Any) -> None:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            loops.append(False)
        else:
            loops.append(True)

    monkeypatch.setattr(app_redaction.logger, "_log", _log)
    monkeypatch.setattr(app_redaction.logger, "isEnabledFor", lambda _level: True)
    _raised(door)
    assert loops == [False]
