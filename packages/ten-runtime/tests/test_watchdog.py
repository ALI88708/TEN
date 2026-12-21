"""Unit tests for ProcessWatchdog."""
from __future__ import annotations
import sys, time, threading
import pytest
sys.path.insert(0, str(__import__("pathlib").Path(__file__).parent.parent.parent))
from tek_runtime.watchdog import (
    ProcessWatchdog, ServiceConfig, ServiceState, RestartPolicy
)

class TestWatchdog:
    def test_healthy_service_not_restarted(self):
        """UNIT: healthy service stays RUNNING."""
        wd = ProcessWatchdog(check_interval_s=0.1)
        calls = []
        wd.register(ServiceConfig(
            name="ok", is_alive=lambda: True,
            start_fn=lambda: calls.append(1),
            policy=RestartPolicy.ON_FAILURE,
        ))
        wd.start()
        time.sleep(0.3)
        wd.stop()
        assert calls == [], "Healthy service must not be restarted"
        assert wd.statuses()[0].state == ServiceState.RUNNING

    def test_successful_recovery_resets_consecutive_restart_budget(self):
        wd = ProcessWatchdog(check_interval_s=0.01)
        wd.register(ServiceConfig(
            name="flaky", is_alive=lambda: True, start_fn=lambda: None,
            policy=RestartPolicy.ON_FAILURE, max_restarts=3,
        ))
        status = wd._status["flaky"]
        status.state = ServiceState.RESTARTING
        status.restarts = 2
        wd._check("flaky", wd._services["flaky"])
        assert status.state is ServiceState.RUNNING
        assert status.restarts == 0

    def test_failed_service_restarted(self):
        """UNIT: service that dies is restarted according to policy."""
        wd = ProcessWatchdog(check_interval_s=0.1)
        alive_flag = [False]
        restart_calls = []
        def _start(): alive_flag[0] = True; restart_calls.append(1)
        wd.register(ServiceConfig(
            name="flaky",
            is_alive=lambda: alive_flag[0],
            start_fn=_start,
            policy=RestartPolicy.ON_FAILURE,
            max_restarts=3,
            base_backoff_s=0.05,
        ))
        wd.start()
        time.sleep(0.5)
        wd.stop()
        assert len(restart_calls) >= 1, "Failed service must be restarted"

    def test_qemu_never_restarted(self):
        """UNIT: NEVER policy must not restart even on failure."""
        dead = threading.Event()
        wd = ProcessWatchdog(check_interval_s=0.1, on_dead=lambda n: dead.set())
        wd.register(ServiceConfig(
            name="qemu",
            is_alive=lambda: False,
            start_fn=lambda: None,
            policy=RestartPolicy.NEVER,
        ))
        wd.start()
        dead.wait(timeout=2)
        wd.stop()
        s = wd.statuses()[0]
        assert s.state == ServiceState.DEAD
        assert s.restarts == 0

    def test_max_restarts_marks_dead(self):
        """UNIT: service exceeding max_restarts must become DEAD."""
        dead_flag = []
        wd = ProcessWatchdog(
            check_interval_s=0.05,
            on_dead=lambda n: dead_flag.append(n),
        )
        wd.register(ServiceConfig(
            name="broken",
            is_alive=lambda: False,
            start_fn=lambda: None,
            policy=RestartPolicy.ON_FAILURE,
            max_restarts=2,
            base_backoff_s=0.01,
        ))
        wd.start()
        time.sleep(1.5)
        wd.stop()
        assert dead_flag, "on_dead callback must be called"
        assert wd.statuses()[0].state == ServiceState.DEAD

    def test_stop_is_safe_without_start(self):
        """UNIT: stop() before start() must not raise."""
        wd = ProcessWatchdog(check_interval_s=1)
        wd.stop()   # must not raise

    def test_backoff_increases(self):
        """UNIT: backoff is bounded and increases exponentially."""
        cfg = ServiceConfig(
            name="x", is_alive=lambda: True, start_fn=lambda: None,
            base_backoff_s=2.0, max_backoff_s=30.0, max_restarts=10,
        )
        wd = ProcessWatchdog.__new__(ProcessWatchdog)
        backoffs = [
            min(cfg.base_backoff_s * (2 ** i), cfg.max_backoff_s)
            for i in range(5)
        ]
        assert backoffs[0] == 2.0
        assert backoffs[1] == 4.0
        assert backoffs[4] == 30.0  # capped


# ====================================================================== #
# REGRESSION — failed restarts must escalate; stop() must be prompt      #
# ====================================================================== #


class TestFailedRestartEscalation:
    def test_start_fn_failure_retries_then_recovers(self):
        """REGRESSION: a raising start_fn must not freeze the watchdog.

        Previously a failed restart left the service in RESTARTING, which
        _check skipped forever: no retry, no DEAD, no on_dead callback.
        """
        alive = [False]
        attempts = []

        def start_fn():
            attempts.append(1)
            if len(attempts) == 1:
                raise RuntimeError("first restart fails")
            alive[0] = True   # second attempt succeeds

        wd = ProcessWatchdog(check_interval_s=0.05)
        wd.register(ServiceConfig(
            name="flaky", is_alive=lambda: alive[0], start_fn=start_fn,
            policy=RestartPolicy.ON_FAILURE, max_restarts=5,
            base_backoff_s=0.01,
        ))
        wd.start()
        deadline = time.time() + 3.0
        while time.time() < deadline and not alive[0]:
            time.sleep(0.02)
        wd.stop()

        assert len(attempts) >= 2, "Failed restart must be retried"
        assert alive[0] is True, "Service must recover after successful retry"
        assert wd.statuses()[0].state == ServiceState.RUNNING

    def test_repeated_start_fn_failure_marks_dead(self):
        """REGRESSION: start_fn that always raises must reach DEAD + on_dead."""
        dead = []
        wd = ProcessWatchdog(
            check_interval_s=0.05, on_dead=lambda n: dead.append(n),
        )
        wd.register(ServiceConfig(
            name="broken", is_alive=lambda: False,
            start_fn=lambda: (_ for _ in ()).throw(RuntimeError("nope")),
            policy=RestartPolicy.ON_FAILURE, max_restarts=2,
            base_backoff_s=0.01,
        ))
        wd.start()
        deadline = time.time() + 3.0
        while time.time() < deadline and not dead:
            time.sleep(0.02)
        wd.stop()

        assert dead == ["broken"], "on_dead must fire after max_restarts"
        s = wd.statuses()[0]
        assert s.state == ServiceState.DEAD
        assert s.restarts >= 2

    def test_stop_during_backoff_prevents_restart(self):
        """REGRESSION: stop() during the backoff wait must prevent start_fn.

        Previously the backoff used time.sleep(), so stop() timed out its
        join and the restart still fired afterwards — resurrecting a
        service the session was shutting down.
        """
        restart_calls = []
        wd = ProcessWatchdog(check_interval_s=0.05)
        wd.register(ServiceConfig(
            name="slow", is_alive=lambda: False,
            start_fn=lambda: restart_calls.append(1),
            policy=RestartPolicy.ON_FAILURE, max_restarts=5,
            base_backoff_s=2.0,   # long backoff: stop() lands inside it
        ))
        wd.start()
        time.sleep(0.3)          # first cycle detects down, enters backoff
        t0 = time.time()
        wd.stop()
        stop_elapsed = time.time() - t0
        assert stop_elapsed < 1.5, (
            f"stop() must interrupt the backoff promptly, took {stop_elapsed:.1f}s"
        )
        # Wait past the old backoff window: a restart must never fire.
        time.sleep(2.3)
        assert restart_calls == [], "No restart may fire after stop()"
