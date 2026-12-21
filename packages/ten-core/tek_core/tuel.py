"""TEN Universal Execution Layer (TUEL).

A small, provider-neutral execution contract with real process diagnostics.
Local execution is implemented here; provider adapters translate their own
mechanisms into the same request/result types. No shell is used locally.
"""
from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import Callable, Mapping

# After a kill, give the pipes a short grace period to drain. Descendants
# that outlive the kill would otherwise keep the pipes open and make
# communicate() block far past the caller's timeout.
_KILL_DRAIN_S = 2.0


class ExecutionStatus(StrEnum):
    COMPLETED = "completed"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True, slots=True)
class ExecutionRequest:
    argv: tuple[str, ...]
    timeout_s: float = 30.0
    session_id: str = ""
    cwd: str | None = None
    env: Mapping[str, str] = field(default_factory=dict)
    input_text: str | None = None

    def __post_init__(self) -> None:
        if isinstance(self.argv, (str, bytes)):
            raise ValueError("argv must be a sequence of arguments, not a shell string")
        argv = tuple(str(part) for part in self.argv)
        if not argv or not argv[0]:
            raise ValueError("argv must contain an executable")
        if self.timeout_s <= 0:
            raise ValueError("timeout_s must be positive")
        object.__setattr__(self, "argv", argv)
        object.__setattr__(self, "env", MappingProxyType({str(k): str(v) for k, v in self.env.items()}))


@dataclass(frozen=True, slots=True)
class ExecutionResult:
    execution_id: str
    status: ExecutionStatus
    exit_code: int | None
    stdout: str
    stderr: str
    duration_s: float
    session_id: str = ""
    error: str = ""

    @property
    def ok(self) -> bool:
        return self.status is ExecutionStatus.COMPLETED and self.exit_code == 0


class Tuel:
    """Synchronous execution with cross-thread timeout and cancellation."""

    def __init__(
        self,
        *,
        popen_factory: Callable[..., subprocess.Popen] = subprocess.Popen,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._popen = popen_factory
        self._clock = clock
        self._running: dict[str, subprocess.Popen] = {}
        self._cancelled: set[str] = set()
        self._lock = threading.Lock()

    def running_ids(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._running)

    @staticmethod
    def _signal_process_group(proc: subprocess.Popen, sig: int) -> bool:
        """Signal the child's own process group, if it has one.

        Processes are started with ``start_new_session`` on POSIX, so the
        child is a group leader and its descendants share that group.
        Never signals a group the child does not lead — that could hit the
        caller's own process group. Returns True when the signal was sent.
        """
        if os.name != "posix":
            return False
        pid = getattr(proc, "pid", None)
        if not isinstance(pid, int) or pid <= 0:
            return False
        try:
            if os.getpgid(pid) != pid:
                return False
            os.killpg(pid, sig)
            return True
        except OSError:
            return False

    @staticmethod
    def _kill_process_tree(proc: subprocess.Popen) -> bool:
        """Force-kill the child and its descendants without POSIX-only assumptions."""
        if os.name == "posix":
            return Tuel._signal_process_group(proc, signal.SIGKILL)
        if os.name == "nt":
            pid = getattr(proc, "pid", None)
            if not isinstance(pid, int) or pid <= 0:
                return False
            succeeded = proc.poll() is not None
            if proc.poll() is None:
                try:
                    # Windows has no SIGKILL or killpg. taskkill /T covers the
                    # descendant tree; /F forces console processes to exit.
                    result = subprocess.run(
                        ["taskkill", "/PID", str(pid), "/T", "/F"],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=5,
                        check=False,
                    )
                    succeeded = result.returncode == 0
                except (OSError, subprocess.TimeoutExpired):
                    succeeded = False
            if not succeeded:
                try:
                    if proc.poll() is None:
                        proc.kill()
                    succeeded = True
                except OSError:
                    succeeded = False
            return succeeded
        return False

    @staticmethod
    def _close_pipes(proc: subprocess.Popen) -> None:
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass

    def execute(self, request: ExecutionRequest) -> ExecutionResult:
        execution_id = f"exec_{uuid.uuid4().hex}"
        started = self._clock()
        env = None
        if request.env:
            env = {**os.environ, **request.env}
        try:
            proc = self._popen(
                list(request.argv),
                stdin=subprocess.PIPE if request.input_text is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=request.cwd,
                env=env,
                text=True,
                encoding="utf-8",
                errors="replace",
                # Own session/process group on POSIX so timeout and cancel can
                # terminate descendants too; otherwise a surviving descendant
                # keeps the output pipes open and communicate() hangs past
                # the caller's timeout while leaking an orphan process.
                start_new_session=(os.name == "posix"),
            )
        except OSError as exc:
            return ExecutionResult(
                execution_id, ExecutionStatus.UNAVAILABLE, None, "", "",
                self._clock() - started, request.session_id, str(exc),
            )

        with self._lock:
            self._running[execution_id] = proc
        timed_out = False
        try:
            try:
                stdout, stderr = proc.communicate(
                    input=request.input_text, timeout=request.timeout_s,
                )
            except subprocess.TimeoutExpired:
                timed_out = True
                if not self._kill_process_tree(proc):
                    try:
                        proc.kill()
                    except OSError:
                        pass
                try:
                    stdout, stderr = proc.communicate(timeout=_KILL_DRAIN_S)
                except subprocess.TimeoutExpired:
                    # Survivors still hold the pipes open. Close our ends so
                    # the timeout contract can never be exceeded by them.
                    self._close_pipes(proc)
                    stdout, stderr = "", ""
                    try:
                        proc.wait(timeout=1.0)
                    except (subprocess.TimeoutExpired, OSError):
                        pass
        finally:
            with self._lock:
                self._running.pop(execution_id, None)
                cancelled = execution_id in self._cancelled
                self._cancelled.discard(execution_id)

        duration = self._clock() - started
        if cancelled:
            status, error = ExecutionStatus.CANCELLED, "Execution cancelled."
        elif timed_out:
            status = ExecutionStatus.TIMED_OUT
            error = f"Execution timed out after {request.timeout_s:g} s."
        elif proc.returncode == 0:
            status, error = ExecutionStatus.COMPLETED, ""
        else:
            status = ExecutionStatus.FAILED
            error = f"Process exited with code {proc.returncode}."
        return ExecutionResult(
            execution_id, status, proc.returncode, stdout or "", stderr or "",
            duration, request.session_id, error,
        )

    def cancel(self, execution_id: str) -> bool:
        with self._lock:
            proc = self._running.get(execution_id)
            if proc is None or proc.poll() is not None:
                return False
            self._cancelled.add(execution_id)
        try:
            # Signal the whole process tree/group when possible so descendants
            # do not survive the cancellation and hold the output pipes.
            if os.name == "nt":
                if not self._kill_process_tree(proc):
                    proc.terminate()
            elif not self._signal_process_group(proc, signal.SIGTERM):
                proc.terminate()
        except OSError:
            with self._lock:
                self._cancelled.discard(execution_id)
            return False
        return True
