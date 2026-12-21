"""QEMU command construction with an autotune profile and managed GPU args."""
from __future__ import annotations

import os
import subprocess

import pytest

import tek_runtime.qemu as q
from tek_runtime.tuning import HostFacts, build_tuning


def _capture(monkeypatch, **kwargs):
    captured: list[str] = []

    class FakeProc:
        pid = 99999

        def poll(self):
            return None

        def wait(self, timeout=None):
            return 0

    def fake_popen(cmd, **kw):
        captured.extend(cmd)
        return FakeProc()

    monkeypatch.setattr(q, "_proc", None)
    monkeypatch.setattr(q, "_log_fd", None)
    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    monkeypatch.setattr(q, "_set_vnc_password", lambda pw: None)
    monkeypatch.setattr(os.path, "exists", lambda p: p == q._MON_SOCK)
    monkeypatch.setattr(os, "remove", lambda p: None)

    defaults = dict(iso_path="/fake.iso", vcpu=2, ram_mb=2048, vnc_password="pw")
    defaults.update(kwargs)
    q.start(**defaults)
    monkeypatch.setattr(q, "_proc", None)
    monkeypatch.setattr(q, "_log_fd", None)
    return captured


def _tuning(**fact_overrides):
    base = dict(kvm=True, io_uring=True, seccomp=True)
    base.update(fact_overrides)
    return build_tuning(HostFacts(**base))


class TestTunedProfile:
    def test_kvm_host_cpu_and_topology(self, monkeypatch):
        args = _capture(monkeypatch, tuning=_tuning())
        assert args[args.index("-accel") + 1] == "kvm"
        assert args[args.index("-cpu") + 1] == "host"
        assert args[args.index("-smp") + 1] == "cpus=2,sockets=1,cores=2,threads=1"

    def test_tcg_profile(self, monkeypatch):
        t = build_tuning(HostFacts(kvm=False, io_uring=False))
        args = _capture(monkeypatch, tuning=t)
        assert args[args.index("-accel") + 1].startswith("tcg")
        assert args[args.index("-cpu") + 1] == "max"

    def test_disk_performance_and_trim(self, monkeypatch):
        args = _capture(monkeypatch, tuning=_tuning(), disk_path="/tmp/d.qcow2")
        drive = args[args.index("-drive") + 1]
        assert "cache=none" in drive
        assert "aio=io_uring" in drive
        assert "discard=unmap" in drive
        assert "detect-zeroes=unmap" in drive

    def test_common_hardening_args(self, monkeypatch):
        args = _capture(monkeypatch, tuning=_tuning())
        assert "-no-user-config" in args
        assert "virtio-rng-pci" in args
        assert args[args.index("-rtc") + 1] == "base=utc,driftfix=slew"

    def test_network_restricted_and_ipv6_off(self, monkeypatch):
        args = _capture(monkeypatch, tuning=_tuning())
        nic = args[args.index("-nic") + 1]
        assert "restrict=on" in nic
        assert "ipv6=off" in nic

    def test_no_host_forwarding_anywhere(self, monkeypatch):
        args = _capture(monkeypatch, tuning=_tuning())
        joined = " ".join(args)
        for forbidden in ("hostfwd", "guestfwd", "smb=", "tftp=", "netdev bridge",
                          "netdev tap", "-net "):
            assert forbidden not in joined

    def test_network_none_untouched(self, monkeypatch):
        args = _capture(monkeypatch, tuning=_tuning(), network="none")
        assert args[args.index("-nic") + 1] == "none"

    def test_sandbox_follows_host_seccomp(self, monkeypatch):
        args = _capture(monkeypatch, tuning=_tuning(seccomp=False))
        assert "-sandbox" not in args
        args = _capture(monkeypatch, tuning=_tuning(seccomp=True))
        assert "-sandbox" in args

    def test_legacy_call_is_unchanged(self, monkeypatch):
        args = _capture(monkeypatch)
        assert args[args.index("-smp") + 1] == "2"
        assert "-no-user-config" not in args
        assert "ipv6=off" not in " ".join(args)


class TestManagedGpuArgs:
    def test_compute_passthrough_keeps_virtual_display(self, monkeypatch):
        gpu_args = ["-device", "vfio-pci,host=0000:01:00.0,multifunction=on"]
        args = _capture(monkeypatch, tuning=_tuning(), gpu_args=gpu_args)
        assert args[args.index("-vga") + 1] == "std"
        assert "vfio-pci,host=0000:01:00.0,multifunction=on" in args

    def test_display_passthrough_replaces_vga(self, monkeypatch):
        gpu_args = ["-vga", "none", "-device", "vfio-pci,host=0000:01:00.0,x-vga=on"]
        args = _capture(monkeypatch, tuning=_tuning(), gpu_args=gpu_args)
        assert "std" not in [args[i + 1] for i, a in enumerate(args) if a == "-vga"]
        assert args[args.index("-vga") + 1] == "none"

    def test_virgl_args_passed_through(self, monkeypatch):
        gpu_args = ["-vga", "none", "-device", "virtio-vga-gl",
                    "-display", "egl-headless,rendernode=/dev/dri/renderD128"]
        args = _capture(monkeypatch, tuning=_tuning(), gpu_args=gpu_args)
        assert "virtio-vga-gl" in args
        assert any(a.startswith("egl-headless") for a in args)
