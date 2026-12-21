from __future__ import annotations

import sys
import threading
import time

from tek_core.tuel import ExecutionRequest, ExecutionStatus, Tuel


def request(code: str, **kwargs) -> ExecutionRequest:
    return ExecutionRequest(argv=(sys.executable, "-c", code), **kwargs)


def test_executes_a_real_process_without_a_shell():
    result = Tuel().execute(request("print('out'); import sys; print('err', file=sys.stderr)", session_id="s1"))
    assert result.status is ExecutionStatus.COMPLETED
    assert result.ok
    assert result.exit_code == 0
    assert result.stdout.strip() == "out"
    assert result.stderr.strip() == "err"
    assert result.session_id == "s1"
    assert result.execution_id.startswith("exec_")
    assert result.duration_s >= 0


def test_nonzero_exit_is_failed_not_raised():
    result = Tuel().execute(request("raise SystemExit(7)"))
    assert result.status is ExecutionStatus.FAILED
    assert result.exit_code == 7
    assert not result.ok


def test_timeout_kills_the_process_and_returns_diagnostics():
    result = Tuel().execute(request("import time; time.sleep(30)", timeout_s=0.1))
    assert result.status is ExecutionStatus.TIMED_OUT
    assert result.exit_code is not None
    assert "timed out" in result.error.lower()


def test_timeout_is_honored_when_descendants_hold_the_output_pipes():
    """REGRESSION: a grandchild inheriting stdout must not outlive the timeout.

    Before the fix, kill() only reaped the direct child; the grandchild kept
    the pipe open and communicate() blocked far past timeout_s (reproduced at
    12 s for a 1 s timeout).
    """
    import os
    import subprocess as sp

    if os.name != "posix":
        import pytest
        pytest.skip("process-group semantics are POSIX-only")

    result = Tuel().execute(
        request(
            "import subprocess, sys, time; "
            "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
            "time.sleep(30)",
            timeout_s=1.0,
        )
    )
    assert result.status is ExecutionStatus.TIMED_OUT
    assert result.duration_s < 6.0, (
        f"timeout was exceeded: {result.duration_s:.1f}s "
        "(descendant kept the pipes open)"
    )


def test_timeout_leaves_no_surviving_descendants():
    """REGRESSION: the process group must die with the timed-out child."""
    import os
    import tempfile

    if os.name != "posix":
        import pytest
        pytest.skip("process-group semantics are POSIX-only")

    with tempfile.TemporaryDirectory() as tmp:
        pidfile = os.path.join(tmp, "grandchild.pid")
        result = Tuel().execute(
            request(
                "import subprocess, sys, time; "
                f"p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
                f"open({pidfile!r}, 'w').write(str(p.pid)); "
                "time.sleep(30)",
                timeout_s=1.0,
            )
        )
        assert result.status is ExecutionStatus.TIMED_OUT
        with open(pidfile, encoding="utf-8") as stream:
            grandchild = int(stream.read().strip())

        deadline = time.monotonic() + 3.0
        alive = True
        while alive and time.monotonic() < deadline:
            try:
                os.kill(grandchild, 0)
            except ProcessLookupError:
                alive = False
            else:
                time.sleep(0.05)
        assert not alive, f"grandchild {grandchild} survived the timeout kill"


def test_windows_timeout_kills_descendants_and_returns_promptly():
    import os
    import subprocess
    import tempfile

    if os.name != "nt":
        import pytest
        pytest.skip("Windows process-tree semantics")

    with tempfile.TemporaryDirectory() as tmp:
        pidfile = os.path.join(tmp, "grandchild.pid")
        result = Tuel().execute(
            request(
                "import subprocess, sys, time; "
                f"p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
                f"open({pidfile!r}, 'w').write(str(p.pid)); "
                "time.sleep(30)",
                timeout_s=0.5,
            )
        )
        assert result.status is ExecutionStatus.TIMED_OUT
        assert result.duration_s < 8.0
        with open(pidfile, encoding="utf-8") as stream:
            grandchild = int(stream.read().strip())
        deadline = time.monotonic() + 3
        alive = True
        while alive and time.monotonic() < deadline:
            probe = subprocess.run(
                ["tasklist", "/FI", f"PID eq {grandchild}"],
                capture_output=True, text=True,
            )
            alive = str(grandchild) in probe.stdout
            if alive:
                time.sleep(0.05)
        assert not alive, f"grandchild {grandchild} survived Windows process-tree kill"


def test_cancellation_from_another_thread_terminates_the_process():
    tuel = Tuel()
    box = {}

    def run():
        box["result"] = tuel.execute(request("import time; time.sleep(30)", timeout_s=20))

    thread = threading.Thread(target=run)
    thread.start()
    deadline = time.monotonic() + 5
    while not tuel.running_ids() and time.monotonic() < deadline:
        time.sleep(0.01)
    execution_id = next(iter(tuel.running_ids()))
    assert tuel.cancel(execution_id)
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert box["result"].status is ExecutionStatus.CANCELLED
    assert not tuel.cancel(execution_id), "finished executions cannot be cancelled twice"


def test_windows_cancellation_uses_the_process_tree(monkeypatch):
    import os

    if os.name != "nt":
        import pytest
        pytest.skip("Windows process-tree semantics")

    tuel = Tuel()
    original = Tuel._kill_process_tree
    calls = []
    monkeypatch.setattr(
        Tuel, "_kill_process_tree",
        staticmethod(lambda proc: calls.append(proc.pid) or original(proc)),
    )
    box = {}
    thread = threading.Thread(
        target=lambda: box.setdefault("result", tuel.execute(request("import time; time.sleep(30)", timeout_s=20)))
    )
    thread.start()
    deadline = time.monotonic() + 5
    while not tuel.running_ids() and time.monotonic() < deadline:
        time.sleep(0.01)
    execution_id = next(iter(tuel.running_ids()))
    assert tuel.cancel(execution_id)
    thread.join(timeout=8)
    assert not thread.is_alive()
    assert box["result"].status is ExecutionStatus.CANCELLED
    assert calls, "Windows cancellation must terminate descendants as well as the direct child"


def test_windows_process_tree_kill_reports_failure_when_all_methods_fail(monkeypatch):
    import os
    import subprocess

    if os.name != "nt":
        import pytest
        pytest.skip("Windows process-tree semantics")

    class Result:
        returncode = 1
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: Result())

    class Alive:
        pid = 4321
        def poll(self):
            return None
        def kill(self):
            raise OSError("cannot kill")

    assert Tuel._kill_process_tree(Alive()) is False


def test_failed_terminate_is_not_misreported_as_cancelled():
    release = threading.Event()

    class Proc:
        returncode = 0
        def poll(self):
            return None
        def terminate(self):
            raise OSError("cannot terminate")
        def communicate(self, input=None, timeout=None):
            release.wait(1)
            return "done", ""

    tuel = Tuel(popen_factory=lambda *a, **k: Proc())
    box = {}
    thread = threading.Thread(target=lambda: box.setdefault("result", tuel.execute(request("ignored"))))
    thread.start()
    deadline = time.monotonic() + 2
    while not tuel.running_ids() and time.monotonic() < deadline:
        time.sleep(0.005)
    execution_id = next(iter(tuel.running_ids()))
    assert not tuel.cancel(execution_id)
    release.set()
    thread.join(timeout=2)
    assert box["result"].status is ExecutionStatus.COMPLETED
    assert box["result"].stdout == "done"


def test_missing_executable_is_an_unavailable_result():
    result = Tuel().execute(ExecutionRequest(argv=("definitely-not-a-real-ten-binary",)))
    assert result.status is ExecutionStatus.UNAVAILABLE
    assert result.exit_code is None
    assert result.error


def test_empty_argv_is_rejected_before_process_creation():
    try:
        ExecutionRequest(argv=())
    except ValueError as exc:
        assert "argv" in str(exc)
    else:
        raise AssertionError("empty argv accepted")
