"""Thread-safe marshaling of callbacks onto the Tk main thread.

Tkinter may only be touched from the thread that created the interpreter,
and a *cross-thread* call additionally requires ``mainloop()`` to be running:
``_tkinter.c`` marshals the call via ``WaitForMainloop()``, which polls for the
``dispatching`` flag (set only inside ``mainloop()``) for up to one second and
then raises ``RuntimeError: main thread is not in main loop``. Worker threads
in the Controller must therefore never call ``root.after()`` (or any other Tk
API) directly.

``UiMarshaler`` fixes the lifecycle issue at the root: workers enqueue the
callback, and a ticker scheduled from the main thread at construction drains
the queue. The ticker keeps running even when no ``mainloop()`` is active
(``root.update()`` and the test suite both process it), so callbacks posted
before the first ``mainloop()``, between pumps, or after a ``quit()`` are
executed on the main thread instead of raising inside the worker.

This module deliberately does not import ``tkinter`` so its queue semantics
can be unit-tested headlessly; it only uses the duck-typed ``after`` /
``after_cancel`` / ``report_callback_exception`` surface of a root widget.
"""
from __future__ import annotations

import sys
import threading
from collections import deque
from typing import Any, Callable

# How often the main thread drains posted callbacks. Small enough that status
# updates feel immediate; large enough that an idle Controller wakes only ~50x/s.
TICK_MS = 20


class UiMarshaler:
    """Queue callbacks for the main thread; safe to ``post()`` from any thread."""

    def __init__(self, root: Any) -> None:
        self._root = root
        self._pending: deque[tuple[Callable, tuple, dict]] = deque()
        self._lock = threading.Lock()
        self._closed = False
        self._tick_job: Any = None
        # Scheduled from the main thread (construction), so this is legal even
        # though the mainloop is not running yet.
        self._tick_job = root.after(TICK_MS, self._tick)

    @property
    def closed(self) -> bool:
        return self._closed

    def post(self, callback: Callable, /, *args: Any, **kwargs: Any) -> None:
        """Queue ``callback(*args, **kwargs)`` for the main thread.

        Never raises into the calling (worker) thread and never touches Tcl.
        Callbacks posted after :meth:`close` are dropped silently — the window
        they would have updated no longer exists.
        """
        if not callable(callback):
            raise TypeError("UiMarshaler.post() requires a callable")
        with self._lock:
            if self._closed:
                return
            self._pending.append((callback, args, kwargs))

    def close(self) -> None:
        """Stop the ticker and drop pending work. Idempotent; main thread only."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._pending.clear()
            job, self._tick_job = self._tick_job, None
        if job is not None:
            try:
                self._root.after_cancel(job)
            except Exception:  # noqa: BLE001 - the interpreter may already be gone
                pass

    def _tick(self) -> None:
        # Runs on the main thread: either from mainloop() or from update().
        self._tick_job = None
        try:
            self._drain()
        finally:
            # A posted callback may have closed the app (root.destroy()); do
            # not reschedule in that case, and stop quietly if the root died.
            if not self._closed:
                try:
                    self._tick_job = self._root.after(TICK_MS, self._tick)
                except Exception:  # noqa: BLE001 - destroyed interpreter
                    self._closed = True

    def _drain(self) -> None:
        while True:
            with self._lock:
                if self._closed or not self._pending:
                    return
                callback, args, kwargs = self._pending.popleft()
            try:
                callback(*args, **kwargs)
            except Exception:  # noqa: BLE001 - mirror Tk's callback reporting
                self._report()

    def _report(self) -> None:
        """Report a callback failure exactly like Tk's after() callbacks do."""
        reporter = getattr(self._root, "report_callback_exception", None)
        info = sys.exc_info()
        if reporter is not None:
            try:
                reporter(*info)
                return
            except Exception:  # noqa: BLE001 - root may be half-destroyed
                pass
        try:
            sys.excepthook(*info)
        except Exception:  # noqa: BLE001 - never let reporting kill the ticker
            pass
