"""Window VNC (V9): the controller-side native viewer process manager.

The viewer is a separate Windows window hosted in a child process. These tests
cover the security and lifecycle invariants without opening a real window:

  * the single-use kickoff URL travels over stdin, never argv or a log line;
  * one viewer at a time; a fresh URL per launch;
  * closing the viewer only ends the viewer process — never the VM session.
"""
from __future__ import annotations

import io
import json
import sys

import pytest

from tek_controller.viewer import ViewerError, ViewerLauncher


class FakeStdin(io.StringIO):
    """StringIO whose close() is observable but does not discard the buffer."""

    def close(self):
        self.was_closed = True


class FakeProc:
    def __init__(self, argv, **kwargs):
        self.argv = argv
        self.kwargs = kwargs
        self.returncode = None
        self.stdin = FakeStdin()
        self.terminated = False
        self.killed = False
        self.waits = []

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = 0

    def kill(self):
        self.killed = True
        self.returncode = -9

    def wait(self, timeout=None):
        self.waits.append(timeout)
        return self.returncode


class Factory:
    def __init__(self):
        self.procs = []
        self.fail_with = None

    def __call__(self, argv, **kwargs):
        if self.fail_with is not None:
            raise self.fail_with
        proc = FakeProc(argv, **kwargs)
        self.procs.append(proc)
        return proc


@pytest.fixture
def factory():
    return Factory()


@pytest.fixture
def launcher(factory, tmp_path):
    return ViewerLauncher(popen_factory=factory, log_dir=tmp_path)


def test_url_is_passed_over_stdin_never_on_the_command_line(launcher, factory):
    url = "https://host.trycloudflare.com/tek/kickoff?ts=1&n=abc&k=SECRETTOKEN"
    launcher.launch(url, host="host.trycloudflare.com")
    proc = factory.procs[0]
    assert proc.argv[-2:] == ["-m", "tek_controller.viewer_host"]
    assert proc.argv[0] == sys.executable
    assert all("SECRETTOKEN" not in arg for arg in proc.argv), "no credential in argv"
    assert proc.stdin.getvalue().strip() == url
    assert launcher.is_running()
    assert launcher.host == "host.trycloudflare.com"


def test_export_bridge_travels_in_the_environment_not_the_command_line(
    launcher, factory
):
    bridge = {"url": "http://127.0.0.1:51234", "token": "BRIDGETOKEN"}
    launcher.launch("https://h/tek/kickoff?a", host="h", export_bridge=bridge)
    proc = factory.procs[0]
    assert all("BRIDGETOKEN" not in arg for arg in proc.argv)
    assert json.loads(proc.kwargs["env"]["TEN_EXPORT_BRIDGE"]) == bridge
    assert "BRIDGETOKEN" not in proc.stdin.getvalue()


def test_no_bridge_means_no_bridge_environment(launcher, factory):
    launcher.launch("https://h/tek/kickoff?a", host="h")
    proc = factory.procs[0]
    assert "TEN_EXPORT_BRIDGE" not in proc.kwargs.get("env", {})


def test_only_one_viewer_at_a_time(launcher, factory):
    launcher.launch("https://h/tek/kickoff?a", host="h")
    with pytest.raises(ViewerError):
        launcher.launch("https://h/tek/kickoff?b", host="h")
    assert len(factory.procs) == 1


def test_relaunch_after_exit_is_possible(launcher, factory):
    launcher.launch("https://h/tek/kickoff?a", host="h")
    factory.procs[0].returncode = 0
    exited = launcher.poll()
    assert exited is not None and exited.returncode == 0
    assert not launcher.is_running()
    launcher.launch("https://h/tek/kickoff?b", host="h")
    assert len(factory.procs) == 2


def test_unexpected_exit_reports_code_and_log_tail(launcher, factory):
    launcher.launch("https://h/tek/kickoff?a", host="h")
    proc = factory.procs[0]
    proc.kwargs["stderr"].write("WebView2 runtime not found\n")
    proc.kwargs["stderr"].flush()
    proc.returncode = 3
    exited = launcher.poll()
    assert exited.returncode == 3
    assert "WebView2" in exited.log_tail
    assert launcher.last_exit is exited


def test_close_terminates_only_the_viewer_process(launcher, factory):
    launcher.launch("https://h/tek/kickoff?a", host="h")
    launcher.close()
    proc = factory.procs[0]
    assert proc.terminated and not proc.killed
    assert proc.waits, "close() must reap the child"
    assert not launcher.is_running()
    assert launcher.poll() is None


def test_close_kills_a_stubborn_viewer(launcher, factory):
    launcher.launch("https://h/tek/kickoff?a", host="h")
    proc = factory.procs[0]
    proc.terminate = lambda: None          # ignores WM_CLOSE
    launcher.close()
    assert proc.killed


def test_close_without_a_viewer_is_a_noop(launcher):
    launcher.close()
    launcher.close()


def test_spawn_failure_is_a_viewer_error_not_a_session_change(factory, tmp_path):
    factory.fail_with = OSError("python not found")
    launcher = ViewerLauncher(popen_factory=factory, log_dir=tmp_path)
    with pytest.raises(ViewerError) as exc:
        launcher.launch("https://h/tek/kickoff?a", host="h")
    assert "viewer" in str(exc).lower()
    assert not launcher.is_running()
    assert launcher.poll() is None
