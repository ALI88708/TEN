from __future__ import annotations

import pytest

import tek_runtime.qemu as qemu


def test_auto_acceleration_uses_kvm_only_when_available():
    assert qemu.acceleration_argv("auto", kvm_available=lambda: True) == [
        "-accel", "kvm", "-cpu", "host",
    ]
    assert qemu.acceleration_argv("auto", kvm_available=lambda: False) == [
        "-accel", "tcg,thread=multi", "-cpu", "max",
    ]


def test_explicit_tcg_does_not_require_kvm():
    assert qemu.acceleration_argv("tcg", kvm_available=lambda: True) == [
        "-accel", "tcg,thread=multi", "-cpu", "max",
    ]


def test_explicit_kvm_fails_cleanly_when_unavailable():
    with pytest.raises(RuntimeError, match="KVM"):
        qemu.acceleration_argv("kvm", kvm_available=lambda: False)


def test_unknown_acceleration_is_rejected():
    with pytest.raises(ValueError, match="acceleration"):
        qemu.acceleration_argv("hyper-v", kvm_available=lambda: True)


def test_vnc_password_failure_cleans_up_the_started_process(monkeypatch, tmp_path):
    killed = []
    monkeypatch.setattr(qemu, "_proc", None)
    monkeypatch.setattr(qemu, "_log_fd", None)
    monkeypatch.setattr(qemu, "foreign_qemu_pids", lambda: [])
    monkeypatch.setattr(qemu.os.path, "exists", lambda path: True)
    monkeypatch.setattr(qemu.subprocess, "Popen", lambda *a, **k: type("P", (), {"pid": 1, "poll": lambda self: None})())
    monkeypatch.setattr(qemu, "_set_vnc_password", lambda password: (_ for _ in ()).throw(RuntimeError("bad password")))
    monkeypatch.setattr(qemu, "_force_kill", lambda reason: killed.append(reason))
    with pytest.raises(RuntimeError, match="bad password"):
        qemu.start("/tmp/os.iso", 1, 512, "pw")
    assert killed, "a failed VNC password setup must not leave QEMU/swtpm running"


def test_kvm_probe_requires_device_access_not_mere_existence(monkeypatch):
    monkeypatch.setattr(qemu.os.path, "exists", lambda path: True)
    monkeypatch.setattr(qemu.os, "access", lambda path, mode: False)
    assert qemu.has_kvm() is False
    monkeypatch.setattr(qemu.os, "access", lambda path, mode: True)
    assert qemu.has_kvm() is True


def test_network_profiles_are_explicit(monkeypatch):
    assert qemu.network_argv("restricted") == [
        "-nic", "user,model=virtio,restrict=on",
    ]
    assert qemu.network_argv("user") == ["-nic", "user,model=virtio"]
    assert qemu.network_argv("none") == ["-nic", "none"]
    with pytest.raises(ValueError, match="network"):
        qemu.network_argv("bridge")


def test_metrics_distinguish_qmp_failure_from_process_death(monkeypatch):
    from tek_runtime import metrics

    monkeypatch.setattr(qemu, "is_alive", lambda: False)
    monkeypatch.setattr(qemu, "process_alive", lambda: True)
    monkeypatch.setattr(qemu, "pid", lambda: 1234)
    assert metrics.qemu_status() == {
        "running": True,
        "qmp_responsive": False,
        "pid": 1234,
    }


def test_reset_uses_qmp_system_reset(monkeypatch):
    seen = {}
    monkeypatch.setattr(qemu, "_qmp", lambda cmd, args=None, timeout=5.0: seen.update(cmd=cmd) or {})
    qemu.reset()
    assert seen["cmd"] == "system_reset"


def test_reset_failure_is_actionable(monkeypatch):
    def fail(*args, **kwargs):
        raise qemu.QmpError("not connected")
    monkeypatch.setattr(qemu, "_qmp", fail)
    with pytest.raises(RuntimeError, match="reset"):
        qemu.reset()
