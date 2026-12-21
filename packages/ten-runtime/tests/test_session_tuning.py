"""Session wiring: autotune profile, GPU tiers, and honest fallback behavior."""
from __future__ import annotations

import json

import pytest

from tek_runtime import session as module
from tek_runtime.gpu import GpuDevice, GpuInventory, GpuResolution
from tek_runtime.tuning import HostFacts
from tests.test_session_status import FakeBackend, _fast_session


GPU = GpuDevice(
    pci_id="0000:01:00.0", vendor="nvidia", device_id="0x2684", driver="nvidia",
    kind="vga", boot_vga=False, iommu_group=7,
    functions=("0000:01:00.0", "0000:01:00.1"), group_isolated=True,
)


def _patch_tuning(monkeypatch, *, resolution=None, inventory=None):
    """Patch host probing. Call BEFORE session.start(), AFTER _fast_session."""
    monkeypatch.setattr(module, "probe_host", lambda: HostFacts(kvm=True, io_uring=True))
    monkeypatch.setattr(module, "detect_gpus", lambda: inventory or GpuInventory(mode="none"))
    monkeypatch.setattr(
        module, "resolve_gpu",
        lambda *a, **k: resolution or GpuResolution(mode="none"),
    )


def _capture_qemu(monkeypatch, *, fail_times: int = 0, error: str = "boom"):
    """Record qemu.start kwargs, optionally failing the first N attempts."""
    calls = {"start": []}

    def fake(*a, **k):
        calls["start"].append(k)
        if len(calls["start"]) <= fail_times:
            raise RuntimeError(error)
        return None

    monkeypatch.setattr(module.qemu, "start", fake)
    return calls


def _forward_capabilities(monkeypatch):
    """_fast_session stubs capabilities away; forward the security profile."""
    from tek_core.capabilities import ProviderCapabilities

    monkeypatch.setattr(
        module, "environment_capabilities",
        lambda **kwargs: ProviderCapabilities(
            "test", "Test",
            details={"security_profile": kwargs.get("security_profile", {})},
        ),
    )


def _binding(events):
    class FakeBinding:
        def __init__(self, device):
            self.device = device

        def bind(self):
            events.append("bind")

        def release(self):
            events.append("release")

    return FakeBinding


def test_session_passes_tuning_and_advertises_isolation(monkeypatch):
    session = _fast_session(monkeypatch, FakeBackend())
    _forward_capabilities(monkeypatch)
    _patch_tuning(monkeypatch)
    calls = _capture_qemu(monkeypatch)
    try:
        session.start()
        kwargs = calls["start"][0]
        assert kwargs["tuning"].accel == "kvm"
        assert kwargs["gpu_args"] == []
        security = json.loads(session.descriptor_json)["environment"]["details"]["security_profile"]
        assert security["network_isolation"]["guest_internet"] is False
        assert security["network_isolation"]["host_forwarding"] is False
        assert security["host_device_passthrough"] is False
        assert security["qemu_profile"]["accel"] == "kvm"
        assert session.status()["tuning"]["disk"]["aio"] == "io_uring"
    finally:
        session.stop()


def test_passthrough_binds_and_restores_host_driver(monkeypatch):
    resolution = GpuResolution(
        mode="passthrough-compute",
        args=["-device", "vfio-pci,host=0000:01:00.0"],
        device=GPU,
    )
    events: list[str] = []
    session = _fast_session(monkeypatch, FakeBackend())
    _forward_capabilities(monkeypatch)
    _patch_tuning(monkeypatch, resolution=resolution)
    calls = _capture_qemu(monkeypatch)
    monkeypatch.setattr(module, "VfioBinding", _binding(events))
    session.start()
    try:
        assert events == ["bind"]
        assert calls["start"][0]["gpu_args"] == ["-device", "vfio-pci,host=0000:01:00.0"]
        security = json.loads(session.descriptor_json)["environment"]["details"]["security_profile"]
        assert security["host_device_passthrough"] is True
        assert security["gpu"]["resolved"] == "passthrough-compute"
        assert session.status()["gpu"]["bound_to_vfio"] is True
    finally:
        session.stop()
    assert events == ["bind", "release"]


def test_failed_start_still_restores_the_gpu(monkeypatch):
    resolution = GpuResolution(mode="passthrough-compute", args=["-device", "x"], device=GPU)
    events: list[str] = []
    session = _fast_session(monkeypatch, FakeBackend())
    _patch_tuning(monkeypatch, resolution=resolution)
    _capture_qemu(monkeypatch, fail_times=99, error="qemu died")
    monkeypatch.setattr(module, "VfioBinding", _binding(events))
    with pytest.raises(RuntimeError, match="qemu died"):
        session.start()
    assert events == ["bind", "release"]
    assert session.state is module.RuntimeSessionState.FAILED


def test_io_uring_rejection_retries_with_thread_pool(monkeypatch):
    session = _fast_session(monkeypatch, FakeBackend())
    _patch_tuning(monkeypatch)
    calls = _capture_qemu(monkeypatch, fail_times=1, error="aio=io_uring is not supported")
    try:
        session.start()
        assert len(calls["start"]) == 2
        assert calls["start"][0]["tuning"].disk_aio == "io_uring"
        assert calls["start"][1]["tuning"].disk_aio == "threads"
        assert session.status()["tuning"]["disk"]["aio"] == "threads"
    finally:
        session.stop()


def test_virgl_failure_degrades_display_not_security(monkeypatch):
    resolution = GpuResolution(
        mode="virgl", args=["-vga", "none", "-device", "virtio-vga-gl"],
    )
    session = _fast_session(monkeypatch, FakeBackend())
    _patch_tuning(monkeypatch, resolution=resolution)
    calls = _capture_qemu(monkeypatch, fail_times=1, error="egl-headless is not available")
    try:
        session.start()
        assert len(calls["start"]) == 2
        assert calls["start"][1]["gpu_args"] == []
        assert calls["start"][1]["tuning"].sandbox is True
        assert session.status()["gpu"]["resolved"] == "none"
    finally:
        session.stop()


def test_missing_secure_boot_firmware_degrades_to_plain_uefi(monkeypatch, capsys):
    """Ubuntu must still boot when the host has no Secure Boot OVMF build."""

    class SecureBootUnavailable(RuntimeError):
        pass

    calls = []

    def fake(*a, **k):
        calls.append(k)
        if k.get("secure_boot"):
            raise SecureBootUnavailable(
                "Secure Boot OVMF firmware was not found after installation."
            )
        return None

    session = _fast_session(monkeypatch, FakeBackend())
    _patch_tuning(monkeypatch)
    _forward_capabilities(monkeypatch)
    session._guest = module.GuestConfig(
        display_name="Ubuntu", firmware="uefi", machine="q35", secure_boot=True,
    )
    monkeypatch.setattr(module.qemu, "SecureBootUnavailable", SecureBootUnavailable)
    monkeypatch.setattr(module.qemu, "start", fake)
    try:
        session.start()
        assert len(calls) == 2, "the session must retry instead of failing"
        assert calls[0]["secure_boot"] is True
        assert calls[1]["secure_boot"] is False, "retry must drop Secure Boot only"
        assert calls[1]["firmware"] == "uefi", "UEFI itself must be kept"
        assert "without Secure Boot" in capsys.readouterr().out
        security = json.loads(session.descriptor_json)["environment"]["details"]["security_profile"]
        assert security["secure_boot"] == {"requested": True, "active": False}
    finally:
        session.stop()


def test_secure_boot_stays_active_when_the_firmware_exists(monkeypatch):
    session = _fast_session(monkeypatch, FakeBackend())
    _patch_tuning(monkeypatch)
    _forward_capabilities(monkeypatch)
    session._guest = module.GuestConfig(
        display_name="Windows 11", firmware="uefi", machine="q35", secure_boot=True,
    )
    calls = _capture_qemu(monkeypatch)
    try:
        session.start()
        assert [k["secure_boot"] for k in calls["start"]] == [True]
        security = json.loads(session.descriptor_json)["environment"]["details"]["security_profile"]
        assert security["secure_boot"] == {"requested": True, "active": True}
    finally:
        session.stop()


def test_passthrough_failure_is_not_silently_downgraded(monkeypatch):
    resolution = GpuResolution(mode="passthrough-compute", args=["-device", "x"], device=GPU)
    session = _fast_session(monkeypatch, FakeBackend())
    _patch_tuning(monkeypatch, resolution=resolution)
    calls = _capture_qemu(monkeypatch, fail_times=99, error="vfio: group not viable")
    monkeypatch.setattr(module, "VfioBinding", _binding([]))
    with pytest.raises(RuntimeError, match="vfio"):
        session.start()
    # Every attempt kept the physical GPU request; none degraded it away.
    assert len(calls["start"]) == 2
    assert all(k["gpu_args"] == ["-device", "x"] for k in calls["start"])
