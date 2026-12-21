"""The guest picker (ISO manager) must reappear on Fetch & Connect
after the user closed it — reported bug:

    press Fetch & Connect → dialog opens → close it →
    press Fetch & Connect again → dialog never reopens.

These tests exercise the real decision methods on TekControllerApp
without building the Tk window (headless sandbox), using a duck-typed
stub that carries only the two pieces of state involved.
"""

from __future__ import annotations

import pytest

tk = pytest.importorskip("tkinter")

from tek_controller.app import TekControllerApp


class _App:
    """Bare state carrier for the prompt decision (no Tk window)."""

    def __init__(self, *, prompted: bool, alive: bool) -> None:
        self._provision_prompted = prompted
        self._alive = alive

    def _provision_dialog_alive(self) -> bool:  # stand-in for the real helper
        return self._alive


def _needs(app: _App, *, was_awaiting: bool, awaiting: bool) -> bool:
    return TekControllerApp._needs_provision_prompt(
        app, was_awaiting=was_awaiting, awaiting=awaiting
    )


# -- the reported bug ----------------------------------------------------


def test_closed_picker_reopens_on_next_fetch():
    """User closed the dialog while still awaiting → next fetch reopens."""
    app = _App(prompted=True, alive=False)   # one-shot consumed, window gone
    assert _needs(app, was_awaiting=True, awaiting=True) is True


def test_open_picker_is_not_yanked_during_fetch():
    """Dialog still open → fetch must NOT refresh/lift it mid-typing."""
    app = _App(prompted=True, alive=True)
    assert _needs(app, was_awaiting=True, awaiting=True) is False


def test_first_awaiting_fetch_prompts():
    app = _App(prompted=False, alive=False)
    assert _needs(app, was_awaiting=False, awaiting=True) is True


def test_new_awaiting_episode_reprompts_even_if_flag_stale():
    """Runtime restarted (new episode) → the one-shot re-arms."""
    app = _App(prompted=True, alive=False)
    assert _needs(app, was_awaiting=False, awaiting=True) is True


def test_not_awaiting_never_prompts():
    app = _App(prompted=False, alive=False)
    assert _needs(app, was_awaiting=True, awaiting=False) is False


# -- dialog liveness probe ----------------------------------------------


def test_alive_probe_no_dialog():
    app = _App(prompted=False, alive=False)
    app._provision_dialog = None
    assert TekControllerApp._provision_dialog_alive(app) is False


def test_alive_probe_existing_window():
    app = _App(prompted=False, alive=False)

    class _Win:
        def winfo_exists(self) -> bool:
            return True

    app._provision_dialog = _Win()
    assert TekControllerApp._provision_dialog_alive(app) is True


def test_alive_probe_dead_window():
    app = _App(prompted=False, alive=False)

    class _Win:
        def winfo_exists(self):
            raise tk.TclError("bad window path name")

    app._provision_dialog = _Win()
    assert TekControllerApp._provision_dialog_alive(app) is False
