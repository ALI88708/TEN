"""Serialized, authenticated VM operations used by the Auth Proxy control route.

Reset never destroys the VM. Shutdown is an expected stop (not a watchdog
failure) and leaves the Runtime alive long enough to inspect results or export.
Export is allowed only after QEMU is stopped and always writes beneath a
server-side export directory; the Controller cannot choose an arbitrary path.
"""
from __future__ import annotations

import os
import threading
import time
import uuid
from copy import deepcopy

from . import disk as disk_module
from . import qemu as qemu_module
from .disk_export import default_export_dir


class OperationError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class VMOperations:
    def __init__(
        self,
        *,
        disk_path: str | None = None,
        export_dir: str | None = None,
        qemu_module=qemu_module,
        on_state=None,
        expect_stop=None,
        threaded: bool = True,
        export_stop_wait_s: float = 15.0,
        sleep=time.sleep,
    ) -> None:
        self._qemu = qemu_module
        self._disk_path = disk_path
        self._export_dir = export_dir or default_export_dir()
        self._on_state = on_state or (lambda state: None)
        self._expect_stop = expect_stop or (lambda: None)
        self._threaded = threaded
        self._export_stop_wait_s = export_stop_wait_s
        self._sleep = sleep
        self._lock = threading.Lock()
        self._current: dict = {"operation_id": "", "action": "", "status": "idle", "details": {}}
        self._events: dict[str, threading.Event] = {}
        self._results: dict[str, dict] = {}

    def status(self) -> dict:
        with self._lock:
            return deepcopy(self._current)

    def start(self, action: str) -> dict:
        if action not in ("reset", "shutdown", "export"):
            raise OperationError("UNKNOWN_ACTION", f"Unsupported VM action: {action}")
        with self._lock:
            if self._current["status"] in ("accepted", "running"):
                raise OperationError(
                    "OPERATION_IN_PROGRESS",
                    f"{self._current['action']} is already in progress.",
                )
            operation_id = f"op_{uuid.uuid4().hex}"
            self._current = {
                "operation_id": operation_id,
                "action": action,
                "status": "accepted",
                "details": {},
            }
            self._events[operation_id] = threading.Event()
        if self._threaded:
            threading.Thread(
                target=self._run, args=(operation_id, action),
                daemon=True, name=f"TEN-{action}",
            ).start()
        else:
            self._run(operation_id, action)
        return self.status()

    def wait(self, operation_id: str, timeout: float = 30.0) -> dict:
        try:
            event = self._events[operation_id]
        except KeyError:
            raise OperationError("OPERATION_NOT_FOUND", "Unknown operation ID.") from None
        event.wait(timeout)
        with self._lock:
            if self._current["operation_id"] == operation_id:
                return deepcopy(self._current)
            try:
                return deepcopy(self._results[operation_id])
            except KeyError:
                raise OperationError("OPERATION_NOT_FOUND", "Unknown operation ID.") from None

    def _run(self, operation_id: str, action: str) -> None:
        with self._lock:
            self._current["status"] = "running"
        try:
            if action == "reset":
                details = self._reset()
            elif action == "shutdown":
                details = self._shutdown()
            else:
                details = self._export(operation_id)
            self._finish("completed", details)
        except OperationError as exc:
            self._finish("failed", {"code": exc.code, "message": exc.message})
            if not self._threaded:
                raise
        except Exception as exc:  # noqa: BLE001 - operation status must not kill the proxy
            self._finish("failed", {"code": "OPERATION_FAILED", "message": str(exc)})
            if not self._threaded:
                raise OperationError("OPERATION_FAILED", str(exc)) from exc

    def _finish(self, status: str, details: dict) -> None:
        with self._lock:
            operation_id = self._current["operation_id"]
            self._current["status"] = status
            self._current["details"] = deepcopy(details)
            self._results[operation_id] = deepcopy(self._current)
        if operation_id in self._events:
            self._events[operation_id].set()

    def _require_running(self) -> None:
        if not self._qemu.is_alive():
            raise OperationError("VM_NOT_RUNNING", "The guest VM is not running.")

    def _reset(self) -> dict:
        self._require_running()
        self._qemu.reset()
        return {"vm_state": "running"}

    def _shutdown(self) -> dict:
        self._require_running()
        self._expect_stop()
        self._on_state("stopping")
        try:
            self._qemu.stop()
        except Exception:
            # A failed stop must not remain latched as expected. If the process
            # exits unexpectedly later, that is a real failure, not authorization.
            self._on_state("running")
            raise
        self._on_state("stopped")
        return {"vm_state": "stopped"}

    def _qemu_running(self) -> bool:
        # QMP responsiveness alone is not proof of a stopped VM (QMP can time
        # out while QEMU still runs), so also consult process-level liveness.
        return bool(
            self._qemu.is_alive()
            or getattr(self._qemu, "process_alive", lambda: False)()
        )

    def _export(self, operation_id: str) -> dict:
        # Export requires a STOPPED VM. A guest that was just powered off from
        # inside needs a moment for the QEMU process to exit, so wait briefly
        # instead of failing with a confusing "shut it down" message.
        deadline = time.monotonic() + self._export_stop_wait_s
        while self._qemu_running() and time.monotonic() < deadline:
            self._sleep(0.25)
        if self._qemu_running():
            pid = getattr(self._qemu, "pid", lambda: None)()
            state = None
            try:
                state = self._qemu.status()
            except Exception:  # noqa: BLE001 - diagnostics must never break export
                state = None
            detail = f"QEMU is still running (pid {pid}, state {state or 'unknown'})."
            raise OperationError(
                "VM_MUST_BE_STOPPED",
                f"{detail} Power the guest off and wait for QEMU to exit, or use "
                "Shutdown in the Controller, then export again.",
            )
        if not self._disk_path or not os.path.isfile(self._disk_path):
            raise OperationError("DISK_NOT_FOUND", "This session has no exportable VM disk.")
        destination = os.path.join(self._export_dir, f"ten-export-{operation_id}.qcow2")
        result = disk_module.export_qcow2(self._disk_path, destination)
        result["persistence"] = "exported-file"
        return result
