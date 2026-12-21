from __future__ import annotations

import pytest

from tek_runtime import display


def test_immediate_display_exit_reports_its_return_code(monkeypatch):
    class Exited:
        returncode = 7
        def poll(self):
            return self.returncode

    monkeypatch.setattr(display, "_proc", None)
    monkeypatch.setattr(display, "_port_open", lambda port=6081: False)
    monkeypatch.setattr(display.subprocess, "Popen", lambda *a, **k: Exited())
    monkeypatch.setattr(display.time, "sleep", lambda seconds: None)

    with pytest.raises(RuntimeError, match="code 7"):
        display.start(5900)
    assert display._proc is None


def test_failed_display_start_does_not_leave_a_live_untracked_child(monkeypatch):
    class AliveButNoListener:
        def __init__(self):
            self.terminated = False
            self.killed = False
            self.returncode = None
        def poll(self):
            return self.returncode
        def terminate(self):
            self.terminated = True
            self.returncode = 0
        def kill(self):
            self.killed = True
            self.returncode = -9
        def wait(self, timeout=None):
            return self.returncode

    proc = AliveButNoListener()
    monkeypatch.setattr(display, "_proc", None)
    monkeypatch.setattr(display, "_port_open", lambda port=6081: False)
    monkeypatch.setattr(display.subprocess, "Popen", lambda *a, **k: proc)
    monkeypatch.setattr(display.time, "sleep", lambda seconds: None)

    with pytest.raises(RuntimeError, match="did not open"):
        display.start(5900)
    assert proc.terminated or proc.killed
    assert display._proc is None
