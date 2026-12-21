from __future__ import annotations

import threading

import pytest

from tek_runtime.operations import OperationError, VMOperations


class FakeQemu:
    def __init__(self, alive=True):
        self.alive = alive
        self.resets = 0
        self.stops = 0
        self.started = threading.Event()
        self.release = threading.Event()

    def is_alive(self):
        return self.alive

    def reset(self):
        self.resets += 1
        self.started.set()
        self.release.wait(2)

    def stop(self):
        self.stops += 1
        self.alive = False


def test_reset_reports_completion_and_does_not_stop_the_vm(tmp_path):
    qemu = FakeQemu()
    ops = VMOperations(qemu_module=qemu, threaded=False)
    result = ops.start("reset")
    assert result["status"] == "completed"
    assert qemu.resets == 1 and qemu.stops == 0
    assert ops.status()["status"] == "completed"


def test_shutdown_marks_expected_stop_and_reports_stopped(tmp_path):
    qemu = FakeQemu()
    states, expected = [], []
    ops = VMOperations(
        qemu_module=qemu, threaded=False,
        on_state=states.append, expect_stop=lambda: expected.append(1),
    )
    result = ops.start("shutdown")
    assert result["status"] == "completed"
    assert qemu.stops == 1
    assert expected == [1]
    assert states[-1] == "stopped"


def test_failed_shutdown_restores_running_state_instead_of_latching_expected_stop():
    class StopFails(FakeQemu):
        def stop(self):
            raise RuntimeError("stop failed")

    states = []
    ops = VMOperations(qemu_module=StopFails(), on_state=states.append, threaded=False)
    with pytest.raises(OperationError, match="stop failed"):
        ops.start("shutdown")
    assert states == ["stopping", "running"]
    assert ops.status()["status"] == "failed"


def test_export_requires_a_stopped_vm_and_a_real_disk(tmp_path):
    qemu = FakeQemu(alive=True)
    ops = VMOperations(qemu_module=qemu, disk_path=str(tmp_path / "disk.qcow2"), threaded=False)
    with pytest.raises(OperationError) as exc:
        ops.start("export")
    assert exc.value.code == "VM_MUST_BE_STOPPED"

    qemu.alive = False
    with pytest.raises(OperationError) as exc:
        ops.start("export")
    assert exc.value.code == "DISK_NOT_FOUND"


def test_export_waits_for_a_guest_that_is_still_powering_off(tmp_path, monkeypatch):
    source = tmp_path / "session.qcow2"
    source.write_bytes(b"disk")
    qemu = FakeQemu(alive=True)
    ticks = {"n": 0}

    def fake_sleep(_seconds):
        ticks["n"] += 1
        if ticks["n"] >= 2:
            qemu.alive = False   # guest poweroff finishes during the wait

    ops = VMOperations(
        qemu_module=qemu, disk_path=str(source),
        export_dir=str(tmp_path / "exports"), threaded=False,
        export_stop_wait_s=5.0, sleep=fake_sleep,
    )
    monkeypatch.setattr("tek_runtime.disk.subprocess.run", lambda cmd, **kwargs: _convert(cmd))
    result = ops.start("export")
    assert result["status"] == "completed"
    assert ticks["n"] >= 2


def test_export_error_explains_that_qemu_is_still_alive(tmp_path):
    qemu = FakeQemu(alive=True)
    ops = VMOperations(
        qemu_module=qemu, disk_path=str(tmp_path / "disk.qcow2"), threaded=False,
        export_stop_wait_s=0.0, sleep=lambda _s: None,
    )
    with pytest.raises(OperationError) as exc:
        ops.start("export")
    assert exc.value.code == "VM_MUST_BE_STOPPED"
    assert "still running" in exc.value.message
    assert "Shutdown" in exc.value.message


def test_export_uses_the_session_disk_and_server_side_export_directory(tmp_path, monkeypatch):
    source = tmp_path / "session.qcow2"
    source.write_bytes(b"disk")
    export_dir = tmp_path / "exports"
    qemu = FakeQemu(alive=False)
    ops = VMOperations(
        qemu_module=qemu, disk_path=str(source), export_dir=str(export_dir), threaded=False,
    )
    monkeypatch.setattr("tek_runtime.disk.subprocess.run", lambda cmd, **kwargs: _convert(cmd))
    result = ops.start("export")
    assert result["status"] == "completed"
    assert result["details"]["path"].startswith(str(export_dir))
    assert result["details"]["format"] == "qcow2"


def _convert(cmd):
    class Result:
        returncode = 0
        stderr = ""
    with open(cmd[-1], "wb") as stream:
        stream.write(b"exported")
    return Result()


def test_concurrent_operations_are_rejected(tmp_path):
    qemu = FakeQemu()
    ops = VMOperations(qemu_module=qemu, threaded=True)
    first = ops.start("reset")
    assert qemu.started.wait(1)
    with pytest.raises(OperationError) as exc:
        ops.start("reset")
    assert exc.value.code == "OPERATION_IN_PROGRESS"
    qemu.release.set()
    assert ops.wait(first["operation_id"], timeout=2)["status"] == "completed"


def test_wait_returns_the_requested_operation_not_a_newer_current_one():
    ops = VMOperations(qemu_module=FakeQemu(), threaded=False)
    first = ops.start("reset")
    second = ops.start("reset")
    result = ops.wait(first["operation_id"], timeout=0)
    assert result["operation_id"] == first["operation_id"]
    assert result["operation_id"] != second["operation_id"]
    assert result["status"] == "completed"


def test_unknown_action_is_rejected(tmp_path):
    ops = VMOperations(qemu_module=FakeQemu(), threaded=False)
    with pytest.raises(OperationError) as exc:
        ops.start("destroy")
    assert exc.value.code == "UNKNOWN_ACTION"


def test_export_blocked_when_qmp_down_but_process_alive(tmp_path):
    """REGRESSION (V9 audit): a QMP timeout is not proof of a stopped VM.

    is_alive() depends on QMP responding; QMP can time out while QEMU is
    still running the guest.  Exporting then would convert a LIVE disk.
    The export guard must also consult process-level liveness.
    """
    class QmpDownProcessUp(FakeQemu):
        def is_alive(self):
            return False           # QMP unreachable / timed out

        def process_alive(self):
            return True            # ...but the QEMU process is running

    qemu = QmpDownProcessUp()
    ops = VMOperations(
        qemu_module=qemu, disk_path=str(tmp_path / "disk.qcow2"), threaded=False,
    )
    with pytest.raises(OperationError) as exc:
        ops.start("export")
    assert exc.value.code == "VM_MUST_BE_STOPPED"
