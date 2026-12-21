from __future__ import annotations

from pathlib import Path

import pytest

tk = pytest.importorskip("tkinter")
from tek_controller.views.control_panel import ControlPanelView


def _view():
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"no display available: {exc}")
    root.withdraw()
    view = ControlPanelView(root, on_refresh=lambda: None)
    view.after = lambda milliseconds, callback: "scheduled"
    return root, view


def test_refresh_does_not_overlap_an_inflight_request(monkeypatch):
    root, view = _view()
    started = []

    class FakeThread:
        def __init__(self, *, target, daemon):
            self.target = target
        def start(self):
            started.append(self.target)

    monkeypatch.setattr("tek_controller.views.control_panel.threading.Thread", FakeThread)
    try:
        view._do_refresh()
        view._do_refresh()
        assert len(started) == 1
    finally:
        root.destroy()


def test_failed_refresh_clears_stale_host_values():
    root, view = _view()
    try:
        view._update({
            "cpu": {"percent": 50.0, "count": 4},
            "ram": {"used_mb": 1024, "percent": 25.0},
            "disk": {"free_gb": 20.0, "percent": 50.0},
            "gpu": None,
            "qemu": {"running": True, "qmp_responsive": True},
            "procs": [],
        })
        view._update(None)
        for card in view._cards[:7]:
            assert "Unavailable" in card._v.cget("text")
        assert "Stopped" not in view._cards[7]._v.cget("text")
        assert "Unavailable" in view._cards[7]._v.cget("text")
        assert view._cards[8]._v.cget("text") == "Disconnected"
    finally:
        root.destroy()


def test_qmp_freeze_is_not_displayed_as_a_stopped_vm():
    root, view = _view()
    try:
        view._update({
            "cpu": {}, "ram": {}, "disk": {}, "gpu": None,
            "qemu": {"running": True, "qmp_responsive": False},
            "procs": [],
        })
        assert "QMP unresponsive" in view._cards[7]._v.cget("text")
        assert "Stopped" not in view._cards[7]._v.cget("text")
    finally:
        root.destroy()


def test_terminal_heading_is_provider_neutral():
    source = (Path(__file__).parents[1] / "tek_controller" / "views" / "terminal_window.py").read_text(encoding="utf-8")
    assert "KAGGLE RUNTIME" not in source
    assert "REMOTE RUNTIME" in source
