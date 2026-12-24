"""Regression: worker threads completing outside mainloop() must not raise.

CI run 50830020768 (Dec 21 2026, baseline 9d9ac6e) passed all four platform
jobs, but the Controller tests emitted::

    RuntimeError: main thread is not in main loop

Mechanism (CPython ``Modules/_tkinter.c``): a cross-thread Tk call is
marshalled through ``WaitForMainloop()``, which polls up to one second for
the ``dispatching`` flag — set only while ``mainloop()`` runs — and then
raises. Any worker finishing after its test's mainloop had exited, or before
the first mainloop of the session, hit this: the worker died, ``threading``
printed the traceback, and pytest still reported a pass.

These tests reproduce that lifecycle exactly and never enter ``mainloop()``.
On the pre-fix code the worker's ``root.after(0, ...)`` raises, the posted
callback never runs, and the error is recorded — so both assertions fail.
"""
from __future__ import annotations

import threading
import time

import pytest

tk = pytest.importorskip("tkinter")

from tek_controller.app import TekControllerApp
from tek_controller.crypto import generate_secret, secret_to_str

_NO_MAINLOOP_ERROR = "main thread is not in main loop"


class _ThreadErrors:
    """Record uncaught thread exceptions while chaining to the real hook."""

    def __enter__(self) -> "_ThreadErrors":
        self.errors: list[BaseException] = []
        self._original = threading.excepthook

        def hook(args: threading.ExceptHookArgs) -> None:
            self.errors.append(args.exc_value)
            self._original(args)

        threading.excepthook = hook
        return self

    def __exit__(self, *exc_info) -> None:
        threading.excepthook = self._original

    @property
    def mainloop_errors(self) -> list[BaseException]:
        return [
            exc for exc in self.errors
            if isinstance(exc, RuntimeError) and _NO_MAINLOOP_ERROR in str(exc)
        ]


def _make_app(tmp_path):
    try:
        root = tk.Tk()
    except tk.TclError as exc:  # pragma: no cover - headless environments
        pytest.skip(f"no display: {exc}")
    root.withdraw()
    # Far-future create delay: nothing but our own workers may touch Tk.
    app = TekControllerApp(
        root, settings_path=tmp_path / "s.json", create_delay_ms=60_000,
    )
    return root, app


def _destroy(root) -> None:
    try:
        root.destroy()
    except tk.TclError:
        pass  # the test already closed the app


def test_worker_post_executes_without_ever_running_mainloop(tmp_path) -> None:
    root, app = _make_app(tmp_path)
    try:
        with _ThreadErrors() as errors:
            done = threading.Event()
            worker_errors: list[BaseException] = []

            def target() -> None:
                try:
                    app.post(done.set)
                except BaseException as exc:  # noqa: BLE001 - asserted below
                    worker_errors.append(exc)

            worker = threading.Thread(target=target, name="ui-post-test", daemon=True)
            worker.start()
            worker.join(5)
            assert not worker.is_alive()
            assert worker_errors == [], f"post() raised in the worker: {worker_errors}"

            # Drive Tk with update() only — mainloop() is never entered, the
            # exact condition under which root.after() from a worker raises.
            deadline = time.monotonic() + 5
            while not done.is_set() and time.monotonic() < deadline:
                app.root.update()
                time.sleep(0.01)
            assert done.is_set(), "the posted callback never ran on the main thread"
            time.sleep(0.1)  # let a wrongly-raised worker reach the excepthook
        assert errors.mainloop_errors == [], (
            "a worker thread hit Tk while no mainloop was running: "
            f"{errors.mainloop_errors}"
        )
    finally:
        _destroy(root)


def test_api_key_rotation_worker_completes_with_no_mainloop(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real CI failure path: a production worker finishing outside mainloop()."""
    root, app = _make_app(tmp_path)
    try:
        secret = generate_secret()
        new_secret = generate_secret()
        app._live_secret = secret
        app._live_host = "thread-test.example"
        app._live_descriptor_dict = {"api_key": {"runtime_id": "rt_thread"}}
        monkeypatch.setattr(app, "_session_cookie_value", lambda: "cookie")

        calls: list[bytes] = []

        def rotate(_secret, _host, _cookie, **kwargs):
            calls.append(_secret)
            return {
                "runtime_id": "rt_thread", "secret": secret_to_str(new_secret),
                "created_at": 1000.0, "expires_at": 1000.0 + 7 * 24 * 3600,
                "key_version": 2, "status": "active",
            }

        monkeypatch.setattr("tek_controller.apikey_client.rotate_api_key", rotate)

        with _ThreadErrors() as errors:
            app._rotate_api_key(automatic=True)
            # update() only: on the old code the worker blocks in
            # WaitForMainloop for ~1s, raises, and the flag never clears.
            deadline = time.monotonic() + 5
            while app._rotation_in_progress and time.monotonic() < deadline:
                app.root.update()
                time.sleep(0.01)
            assert not app._rotation_in_progress, (
                "the rotation worker never completed: root.after() raised in "
                "the worker thread while no mainloop was running"
            )
            time.sleep(0.1)
        assert errors.mainloop_errors == [], (
            "rotation worker hit Tk outside mainloop(): "
            f"{errors.mainloop_errors}"
        )
        assert calls, "rotate_api_key was never invoked"
        entry = app.apikey_vault.get("rt_thread")
        assert entry is not None and entry["key_version"] == 2
    finally:
        _destroy(root)


def test_worker_post_after_close_is_dropped_not_raised(tmp_path) -> None:
    root, app = _make_app(tmp_path)
    app.close()  # destroys the root, stopping the marshaler
    with _ThreadErrors() as errors:
        worker_errors: list[BaseException] = []

        def target() -> None:
            try:
                app.post(lambda: None)
            except BaseException as exc:  # noqa: BLE001 - asserted below
                worker_errors.append(exc)

        worker = threading.Thread(target=target, name="ui-post-close", daemon=True)
        worker.start()
        worker.join(5)
        assert not worker.is_alive()
        assert worker_errors == [], f"post() after close raised: {worker_errors}"
        time.sleep(0.1)
    assert errors.mainloop_errors == [], (
        f"posting after close raised in the worker: {errors.mainloop_errors}"
    )
