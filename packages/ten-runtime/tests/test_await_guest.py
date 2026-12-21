"""await_guest: control plane first, QEMU only after one signed provisioning."""
from __future__ import annotations

import json
import threading
import time

import pytest

from tek_runtime import session as module
from tek_runtime.gpu import GpuInventory
from tek_runtime.provision import ProvisionError
from tests.test_session_status import FakeBackend, _fast_session
from tests.test_session_tuning import _capture_qemu, _forward_capabilities, _patch_tuning


def _awaiting_session(monkeypatch, *, timeout=10.0):
    session = _fast_session(monkeypatch, FakeBackend())
    _forward_capabilities(monkeypatch)
    _patch_tuning(monkeypatch)
    session._await_guest = True
    session._provision_timeout_s = timeout
    return session


def _start_async(session):
    error: list[BaseException] = []

    def run():
        try:
            session.start()
        except BaseException as exc:  # noqa: BLE001 - surfaced to the test
            error.append(exc)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, error


def _wait_for(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def test_no_qemu_until_the_controller_provisions(monkeypatch):
    session = _awaiting_session(monkeypatch)
    calls = _capture_qemu(monkeypatch)
    thread, errors = _start_async(session)
    try:
        assert _wait_for(lambda: bool(session.descriptor_json)), errors
        assert session._guest_state == "awaiting_config"
        descriptor = json.loads(session.descriptor_json)
        assert descriptor["guest"]["state"] == "awaiting_config"
        assert calls["start"] == [], "QEMU must not start before provisioning"
        assert session._proxy.provision_handler is not None
        assert session.status()["awaiting_provision"] is True

        result = session._handle_provision({"alpine": True, "name": "Alpine test"})
        assert result["state"] == "provisioning"
        thread.join(timeout=10)
        assert not thread.is_alive(), "session.start() should finish after provisioning"
        assert errors == []
        assert len(calls["start"]) == 1
        final = json.loads(session.descriptor_json)
        assert final["guest"]["state"] == "booting"
        assert final["guest"]["os"] == "Alpine test"
        assert session._proxy.operations is session._operations
        assert session.status()["awaiting_provision"] is False
    finally:
        session.stop()
        thread.join(timeout=5)


def test_gpu_modes_are_advertised_before_the_guest_exists(monkeypatch):
    session = _awaiting_session(monkeypatch)
    _capture_qemu(monkeypatch)
    thread, errors = _start_async(session)
    try:
        # Wait for both signals: the state flips immediately before the
        # descriptor is published, so state alone can be observed first.
        assert _wait_for(
            lambda: session._guest_state == "awaiting_config" and session.descriptor_json
        ), errors
        security = json.loads(session.descriptor_json)["environment"]["details"]["security_profile"]
        assert security["gpu"]["resolved"] == "pending"
        assert security["gpu"]["available_modes"] == ["off"]
        assert security["qemu_sandbox"]["accepted_by_qemu"] is None
    finally:
        session.stop()
        thread.join(timeout=5)


def test_provisioning_is_accepted_exactly_once(monkeypatch):
    session = _awaiting_session(monkeypatch)
    _capture_qemu(monkeypatch)
    thread, _ = _start_async(session)
    try:
        assert _wait_for(lambda: session._guest_state == "awaiting_config")
        session._handle_provision({"alpine": True})
        with pytest.raises(ProvisionError) as exc:
            session._handle_provision({"alpine": True})
        assert exc.value.code == "ALREADY_PROVISIONED"
        thread.join(timeout=10)
    finally:
        session.stop()
        thread.join(timeout=5)


def test_invalid_payload_does_not_consume_the_provisioning_slot(monkeypatch):
    session = _awaiting_session(monkeypatch)
    _capture_qemu(monkeypatch)
    thread, errors = _start_async(session)
    try:
        assert _wait_for(lambda: session._guest_state == "awaiting_config")
        with pytest.raises(ProvisionError) as exc:
            session._handle_provision({"iso_url": "https://e.com/a.iso", "pci_id": "0000:01:00.0"})
        assert exc.value.code == "UNKNOWN_FIELD"
        assert session.status()["awaiting_provision"] is True
        session._handle_provision({"alpine": True})
        thread.join(timeout=10)
        assert errors == []
    finally:
        session.stop()
        thread.join(timeout=5)


def test_disk_that_does_not_fit_is_rejected_before_acceptance(monkeypatch):
    session = _awaiting_session(monkeypatch)
    _capture_qemu(monkeypatch)
    thread, errors = _start_async(session)
    try:
        assert _wait_for(lambda: session._guest_state == "awaiting_config"), errors
        # 10 GiB free => 8.0 GiB is the largest guest disk after headroom.
        with pytest.raises(ProvisionError) as exc:
            session._handle_provision({"alpine": True, "disk_gb": 9.0})
        assert exc.value.code == "DISK_EXCEEDED"
        assert "8.0 GB" in exc.value.message
        assert session.status()["awaiting_provision"] is True
        assert session._provisioned_guest is None, "a rejected plan must not consume the slot"

        # The slot survived: a feasible retry boots without restarting the session.
        session._handle_provision({"alpine": True})
        thread.join(timeout=10)
        assert errors == []
    finally:
        session.stop()
        thread.join(timeout=5)


def test_ram_that_does_not_fit_is_rejected_before_acceptance(monkeypatch):
    session = _awaiting_session(monkeypatch)
    _capture_qemu(monkeypatch)
    thread, errors = _start_async(session)
    try:
        assert _wait_for(lambda: session._guest_state == "awaiting_config"), errors
        with pytest.raises(ProvisionError) as exc:
            session._handle_provision({"alpine": True, "ram_mb": 4096})
        assert exc.value.code == "RAM_EXCEEDED"
        assert session._provisioned_guest is None
        session._handle_provision({"alpine": True})
        thread.join(timeout=10)
        assert errors == []
    finally:
        session.stop()
        thread.join(timeout=5)


def test_provisioning_from_an_uploaded_disk_uses_the_server_path(monkeypatch):
    session = _awaiting_session(monkeypatch)
    _capture_qemu(monkeypatch)
    thread, errors = _start_async(session)
    try:
        assert _wait_for(lambda: session._guest_state == "awaiting_config"), errors
        store = session._disk_store
        assert store is not None, "await_guest must expose the disk store"
        disk_id = "d_testdisk1"
        path = store.disks_dir / f"{disk_id}.qcow2"
        path.write_bytes(b"QFI\xfb-fake")
        store.completed[disk_id] = {
            "path": path, "sha256": "x" * 64, "name": "d.qcow2", "info": {},
        }
        session._handle_provision({"disk_id": disk_id, "name": "Disk OS"})
        thread.join(timeout=10)
        assert errors == []
        assert session._guest.disk_path == str(path)
        assert session._iso_path == "", "a disk-only boot must not fetch an ISO"
        assert json.loads(session.descriptor_json)["guest"]["os"] == "Disk OS"
    finally:
        session.stop()
        thread.join(timeout=5)


def test_unknown_disk_id_is_rejected_without_consuming_the_slot(monkeypatch):
    session = _awaiting_session(monkeypatch)
    _capture_qemu(monkeypatch)
    thread, errors = _start_async(session)
    try:
        assert _wait_for(lambda: session._guest_state == "awaiting_config"), errors
        with pytest.raises(ProvisionError) as exc:
            session._handle_provision({"disk_id": "d_missing1"})
        assert exc.value.code == "UNKNOWN_DISK"
        assert session._provisioned_guest is None
        session._handle_provision({"alpine": True})
        thread.join(timeout=10)
        assert errors == []
    finally:
        session.stop()
        thread.join(timeout=5)


def test_provisioning_a_fixed_guest_session_is_rejected(monkeypatch):
    session = _fast_session(monkeypatch, FakeBackend())
    with pytest.raises(ProvisionError) as exc:
        session._handle_provision({"alpine": True})
    assert exc.value.code == "PROVISION_DISABLED"


def test_timeout_fails_clearly_instead_of_hanging(monkeypatch):
    session = _awaiting_session(monkeypatch, timeout=0.2)
    _capture_qemu(monkeypatch)
    with pytest.raises(RuntimeError, match="No guest configuration arrived"):
        session.start()
    assert session.state is module.RuntimeSessionState.FAILED


def test_stop_while_waiting_aborts_the_wait(monkeypatch):
    session = _awaiting_session(monkeypatch, timeout=60)
    _capture_qemu(monkeypatch)
    thread, errors = _start_async(session)
    assert _wait_for(lambda: session._guest_state == "awaiting_config")
    # The documented way to stop from another notebook cell must abort the wait.
    session.stop()
    thread.join(timeout=10)
    assert not thread.is_alive()
    assert errors and "stopped" in str(errors[0])
