"""Session guard for the Controller's cross-thread Tk contract.

``_tkinter`` raises ``RuntimeError: main thread is not in main loop`` when a
worker thread calls any Tk API while the main thread is not inside
``mainloop()``: ``Tkapp_Call`` marshals cross-thread calls through
``WaitForMainloop()`` (``Modules/_tkinter.c``), which polls for the
``dispatching`` flag — set only inside ``mainloop()`` — for up to one second
and then fails.

Before the ``UiMarshaler`` fix this surfaced in CI run 50830020768 as an
unattributed stderr warning: the worker died, ``threading`` printed the
traceback, and pytest still reported a pass. This conftest makes the failure
loud and attributable:

* every such exception is recorded with the test that was running, and that
  test fails;
* exceptions that land between tests fail the whole session;
* the original traceback is still printed — the hook chains to the default
  ``threading.excepthook`` and never suppresses output.
"""
from __future__ import annotations

import sys
import threading

import pytest

_MESSAGE = "main thread is not in main loop"

_records: list[tuple[str | None, BaseException]] = []
_current: list[str | None] = [None]
_original_hook = threading.excepthook


def _hook(args: threading.ExceptHookArgs) -> None:
    exc = args.exc_value
    if isinstance(exc, RuntimeError) and _MESSAGE in str(exc):
        thread_name = getattr(getattr(args, "thread", None), "name", "?")
        _records.append((_current[0], RuntimeError(f"[thread {thread_name}] {exc}")))
    _original_hook(args)  # record AND print: never suppress the evidence


def pytest_configure(config: pytest.Config) -> None:
    threading.excepthook = _hook


@pytest.fixture(autouse=True)
def _fail_on_cross_thread_tk_error(request: pytest.FixtureRequest):
    before = len(_records)
    _current[0] = request.node.nodeid
    try:
        yield
    finally:
        _current[0] = None
    new_records = _records[before:]
    if new_records:
        details = "; ".join(
            f"{where or 'between tests'} -> {exc}" for where, exc in new_records
        )
        raise AssertionError(
            "A worker thread called a Tk API while the main thread was not in "
            "mainloop() (RuntimeError: main thread is not in main loop). Use "
            "TekControllerApp.post()/UiMarshaler for cross-thread callbacks. "
            f"Raised during: {details}"
        )


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    stragglers = [exc for where, exc in _records if where is None]
    if stragglers and session.exitstatus == 0:
        details = "; ".join(str(exc) for exc in stragglers)
        print(
            "\nERROR: cross-thread Tk RuntimeError(s) raised between tests: "
            f"{details}",
            file=sys.stderr,
        )
        session.exitstatus = 1
