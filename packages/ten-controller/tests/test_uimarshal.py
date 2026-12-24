"""Headless contract tests for UiMarshaler — no Tk required.

``FakeRoot`` reproduces the exact ``_tkinter`` cross-thread rule the fix is
built around: ``after()`` from a non-main thread raises
``RuntimeError: main thread is not in main loop`` (``WaitForMainloop`` in
``Modules/_tkinter.c``), while the main thread may always schedule work even
though no ``mainloop()`` is running.
"""
from __future__ import annotations

import threading

import pytest

from tek_controller.uimarshal import TICK_MS, UiMarshaler


class FakeRoot:
    """Duck-typed Tk root implementing the rules UiMarshaler relies on."""

    def __init__(self) -> None:
        self._jobs: dict[str, tuple[int, object]] = {}
        self._next = 0
        self.scheduled: list[tuple[int, object, int]] = []  # (ms, cb, thread id)
        self.cancelled: list[str] = []
        self.reported: list[tuple] = []
        self.destroyed = False

    def after(self, ms, callback):
        if threading.current_thread() is not threading.main_thread():
            raise RuntimeError("main thread is not in main loop")
        if self.destroyed:
            raise RuntimeError("application has been destroyed")
        self._next += 1
        job = f"after#{self._next}"
        self._jobs[job] = (ms, callback)
        self.scheduled.append((ms, callback, threading.get_ident()))
        return job

    def after_cancel(self, job):
        if threading.current_thread() is not threading.main_thread():
            raise RuntimeError("main thread is not in main loop")
        self.cancelled.append(job)
        self._jobs.pop(job, None)

    def report_callback_exception(self, *exc_info):
        self.reported.append(exc_info)

    # -- test helpers (main thread only) ----------------------------------
    def pump_once(self) -> int:
        """Run every currently scheduled callback once; returns how many ran."""
        jobs = list(self._jobs.items())
        self._jobs.clear()
        for _job, (_ms, callback) in jobs:
            callback()
        return len(jobs)

    def pump_until(self, predicate, iterations: int = 50) -> bool:
        for _ in range(iterations):
            if predicate():
                return True
            self.pump_once()
        return predicate()


@pytest.fixture
def root() -> FakeRoot:
    return FakeRoot()


@pytest.fixture
def marshaler(root: FakeRoot) -> UiMarshaler:
    return UiMarshaler(root)


def test_construction_schedules_the_ticker_from_the_main_thread(
    root: FakeRoot, marshaler: UiMarshaler
) -> None:
    assert len(root.scheduled) == 1
    ms, _callback, thread_id = root.scheduled[0]
    assert ms == TICK_MS
    assert thread_id == threading.get_ident()
    assert not marshaler.closed


def test_worker_post_never_touches_tk_from_the_worker(
    root: FakeRoot, marshaler: UiMarshaler
) -> None:
    ran: list[str] = []
    worker = threading.Thread(
        target=lambda: marshaler.post(ran.append, "from-worker"), daemon=True
    )
    before = len(root.scheduled)
    worker.start()
    worker.join(5)
    assert not worker.is_alive()
    # The worker must not have scheduled or run anything through Tk...
    assert len(root.scheduled) == before
    assert ran == []
    # ...and the main thread's ticker delivers the callback.
    assert root.pump_until(lambda: ran == ["from-worker"])
    assert ran == ["from-worker"]


def test_posts_execute_in_fifo_order(root: FakeRoot, marshaler: UiMarshaler) -> None:
    order: list[int] = []
    for value in range(5):
        marshaler.post(order.append, value)
    assert root.pump_until(lambda: len(order) == 5)
    assert order == [0, 1, 2, 3, 4]


def test_post_passes_positional_and_keyword_arguments(
    root: FakeRoot, marshaler: UiMarshaler
) -> None:
    seen: list[tuple] = []
    marshaler.post(lambda a, b=0: seen.append((a, b)), 1, b=2)
    assert root.pump_until(lambda: seen)
    assert seen == [(1, 2)]


def test_post_requires_a_callable(marshaler: UiMarshaler) -> None:
    with pytest.raises(TypeError):
        marshaler.post("not callable")  # type: ignore[arg-type]


def test_callback_failure_is_reported_and_the_ticker_survives(
    root: FakeRoot, marshaler: UiMarshaler
) -> None:
    def boom() -> None:
        raise ValueError("callback exploded")

    marshaler.post(boom)
    ran: list[str] = []
    marshaler.post(ran.append, "after-failure")
    assert root.pump_until(lambda: ran)
    # The failure went through Tk's normal callback reporting...
    assert len(root.reported) == 1
    assert root.reported[0][0] is ValueError
    # ...and the ticker was rescheduled for the next round.
    assert not marshaler.closed
    assert any(callback == marshaler._tick for _ms, callback, _tid in root.scheduled[1:])


def test_close_cancels_the_ticker_and_drops_pending_posts(
    root: FakeRoot, marshaler: UiMarshaler
) -> None:
    ran: list[str] = []
    marshaler.post(ran.append, "never")
    marshaler.close()
    assert marshaler.closed
    assert root.cancelled, "the ticker job must be cancelled on close"
    # A worker finishing after close is dropped silently, never raised.
    worker = threading.Thread(target=lambda: marshaler.post(ran.append, "late"), daemon=True)
    worker.start()
    worker.join(5)
    root.pump_once()
    assert ran == []
    marshaler.close()  # idempotent


def test_ticker_stops_quietly_when_the_interpreter_is_destroyed(
    root: FakeRoot, marshaler: UiMarshaler
) -> None:
    root.destroyed = True
    root.pump_once()  # the tick's reschedule now fails like a dead Tk root
    assert marshaler.closed
    ran: list[str] = []
    marshaler.post(ran.append, "dropped")
    for _ in range(3):  # nothing is scheduled any more, so nothing runs
        root.pump_once()
    assert ran == []


def test_main_thread_posts_are_queued_too_for_consistent_ordering(
    root: FakeRoot, marshaler: UiMarshaler
) -> None:
    ran: list[str] = []
    marshaler.post(ran.append, "main")
    # Not run synchronously: main-thread callers get the same deferred,
    # FIFO semantics as workers (mirrors the old after(0, ...) behaviour).
    assert ran == []
    assert root.pump_until(lambda: ran)
    assert ran == ["main"]
