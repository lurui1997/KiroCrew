"""The gateway's ``print()`` output, written off the event loop.

A write to a terminal or pipe blocks for as long as its reader stops reading (output
paused with Ctrl-S, a stalled terminal app, an undrained pipe). On the event loop that
silence makes the loop-stall watchdog end the process. So while the gateway's loop runs,
``sys.stdout`` and ``sys.stderr`` only queue text, and a daemon thread per stream writes it.
"""

from __future__ import annotations

import contextlib
import os
import queue
import stat
import sys
import threading
import time
from collections.abc import Iterable
from typing import Any, TextIO

#: Characters each stream may hold unwritten; text past it is dropped and counted.
_QUEUE_CHARS = 1_000_000
_STREAM_NAMES = ("stdout", "stderr")


def open_own_copy(stream: TextIO) -> TextIO:
    """Open a private text stream on a duplicate of *stream*'s descriptor.

    A write stuck on it leaves the original's buffer lock free for interpreter finalization.
    """
    return open(
        os.dup(stream.fileno()),
        "w",
        buffering=1,
        encoding=stream.encoding or "utf-8",
        errors="backslashreplace",
    )


class _QueuedStream:
    """Stands in for a console stream: writes are queued, the rest is the stream's own."""

    def __init__(self, stream: TextIO) -> None:
        self.stream = stream
        # SimpleQueue: its put never blocks and is safe from a signal handler.
        self._items: queue.SimpleQueue[str | threading.Event | None] = queue.SimpleQueue()
        self._lock = threading.RLock()  # re-entrant for the same reason; no I/O under it
        self._pending = self._dropped = 0  # characters
        self._closed = self._unflushed = False
        self._thread: threading.Thread | None = None

    def __getattr__(self, name: str) -> Any:
        return getattr(self.stream, name)

    def write(self, text: str) -> int:
        if self._closed:  # a holder that outlived the loop
            return self.stream.write(text)
        with self._lock:
            # Once text is lost, the rest is too until the gap is reported: one gap, one line.
            kept = "" if self._dropped else text[: max(0, _QUEUE_CHARS - self._pending)]
            self._pending += len(kept)
            self._dropped += len(text) - len(kept)
            if kept:
                self._items.put(kept)
                self._unflushed = True
            if self._thread is None:  # on first use, so boot opens and starts nothing
                self._start_writer()
        return len(text)

    def _start_writer(self) -> None:
        """Start the thread. With no descriptor or thread to spare, the next write tries again."""
        own = None
        try:
            own = self._own = open_own_copy(self.stream)
            thread = threading.Thread(target=self._run, name="kc-console-writer", daemon=True)
            thread.start()
            self._thread = thread
        except (OSError, RuntimeError, ValueError):  # the text stays queued
            if own is not None:
                own.close()

    def writelines(self, lines: Iterable[str]) -> None:
        self.write("".join(lines))

    def flush(self) -> None:
        """Queue a flush without waiting; at most one per queued text, so the limit bounds both."""
        if self._unflushed:
            self._unflushed = False
            self._items.put("")

    def drain(self, timeout: float) -> None:
        """Wait up to *timeout* seconds for the text queued so far to be written."""
        if self._thread is not None:
            written = threading.Event()
            self._items.put(written)
            written.wait(timeout)

    def close_within(self, timeout: float) -> None:
        """Write the queued text and end the thread; past *timeout*, leave it behind."""
        self._closed = True
        if self._thread is not None:
            self._items.put(None)
            self._thread.join(timeout)

    def _run(self) -> None:
        item: str | threading.Event | None = ""
        while item is not None:
            item = self._items.get()
            text = item if isinstance(item, str) else ""
            self._emit(text)
            with self._lock:
                self._pending -= len(text)
                lost = self._dropped if self._items.empty() else 0
                self._dropped -= lost
            if lost:
                self._emit(f"\n[{lost} characters dropped: nobody was reading this output]\n")
            if isinstance(item, threading.Event):
                item.set()
        with contextlib.suppress(OSError, ValueError):
            self._own.close()

    def _emit(self, text: str) -> None:
        with contextlib.suppress(OSError, ValueError):  # the reader left
            self._own.write(text)  # line-buffered: a line goes out whole, at its newline
            if not text:  # a flush, a drain or the end
                self._own.flush()


def move_console_off_loop() -> None:
    """Queue what is printed from here on. Call it right before the event loop starts.

    On the boot path: it starts no thread. A regular file, with no reader to pause, is left alone.
    """
    for name in _STREAM_NAMES:
        stream = getattr(sys, name)
        with contextlib.suppress(AttributeError, OSError, ValueError):  # no stream or descriptor
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                setattr(sys, name, _QueuedStream(stream))


def restore_console(timeout: float = 2.0) -> None:
    """Undo :func:`move_console_off_loop`, writing the queued text for at most *timeout* s."""
    end = time.monotonic() + timeout  # one budget for both streams
    for name in _STREAM_NAMES:
        queued = getattr(sys, name)
        if isinstance(queued, _QueuedStream):
            setattr(sys, name, queued.stream)
            queued.close_within(max(0.0, end - time.monotonic()))


def drain_console(timeout: float) -> None:
    """Write the queued text before an exit or exec. Blocks up to *timeout* s: call it off-loop."""
    end = time.monotonic() + timeout
    for name in _STREAM_NAMES:
        queued = getattr(sys, name)
        if isinstance(queued, _QueuedStream):
            queued.drain(max(0.0, end - time.monotonic()))
