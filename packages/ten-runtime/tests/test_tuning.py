"""Host autotune profile: pure decision logic, no real hardware required."""
from __future__ import annotations

import pytest

from tek_runtime.tuning import (
    Decision,
    HostFacts,
    QemuTuning,
    build_tuning,
    format_report,
)


def facts(**overrides) -> HostFacts:
    base = dict(
        arch="x86_64",
        kvm=True,
        cpu_model="Test CPU",
        cores=8,
        ram_mb=16384,
        io_uring=True,
        seccomp=True,
        render_nodes=(),
        container=False,
    )
    base.update(overrides)
    return HostFacts(**base)


class TestAcceleration:
    def test_kvm_uses_host_cpu(self):
        t = build_tuning(facts(kvm=True))
        assert t.accel == "kvm"
        assert t.cpu == "host"

    def test_no_kvm_falls_back_to_tcg(self):
        t = build_tuning(facts(kvm=False))
        assert t.accel == "tcg"
        assert t.cpu == "max"
        assert any(d.setting == "accel" and "TCG" in d.reason for d in t.notes)


class TestDisk:
    def test_io_uring_when_available(self):
        t = build_tuning(facts(io_uring=True))
        assert t.disk_aio == "io_uring"
        assert t.disk_cache == "none"

    def test_threads_when_io_uring_missing(self):
        t = build_tuning(facts(io_uring=False))
        assert t.disk_aio == "threads"
        assert any(d.setting == "disk.aio" for d in t.notes)

    def test_stability_preset_never_uses_io_uring(self):
        t = build_tuning(facts(io_uring=True), preset="stability")
        assert t.disk_aio == "threads"

    def test_discard_enabled_for_thin_disk(self):
        t = build_tuning(facts())
        assert t.disk_discard is True


class TestIsolation:
    def test_seccomp_disabled_when_host_cannot(self):
        t = build_tuning(facts(seccomp=False))
        assert t.sandbox is False
        assert any(d.setting == "sandbox" and "unavailable" in d.reason for d in t.notes)

    def test_ipv6_disabled_in_guest_network(self):
        t = build_tuning(facts())
        assert t.net_ipv6 is False

    def test_reproducible_and_stable_devices(self):
        t = build_tuning(facts())
        assert t.no_user_config is True
        assert t.rng is True
        assert t.rtc_utc is True

    def test_smp_topology_is_explicit(self):
        t = build_tuning(facts())
        assert t.smp_topology is True


class TestPresetsAndFallback:
    def test_unknown_preset_rejected(self):
        with pytest.raises(ValueError, match="preset"):
            build_tuning(facts(), preset="ludicrous")

    def test_degraded_drops_io_uring(self):
        t = build_tuning(facts(io_uring=True)).degraded()
        assert t.disk_aio == "threads"
        assert any("degraded" in d.reason for d in t.notes)

    def test_degraded_drops_virgl_but_not_passthrough(self):
        t = build_tuning(facts(), gpu_mode="virgl").degraded()
        assert t.gpu_mode == "off"
        t2 = build_tuning(facts(), gpu_mode="passthrough-compute").degraded()
        assert t2.gpu_mode == "passthrough-compute"

    def test_degraded_is_idempotent(self):
        t = build_tuning(facts(io_uring=False)).degraded()
        assert t.degraded().disk_aio == "threads"


class TestReport:
    def test_report_lists_choices_and_reasons(self):
        text = format_report(build_tuning(facts(io_uring=False)))
        assert "accel" in text
        assert "disk.aio" in text
        assert "threads" in text

    def test_report_is_deterministic(self):
        a = format_report(build_tuning(facts()))
        b = format_report(build_tuning(facts()))
        assert a == b


class TestQemuArgv:
    def test_disk_args_include_cache_aio_discard(self):
        t = build_tuning(facts(io_uring=True))
        args = t.disk_drive_args("/tmp/d.qcow2")
        assert "cache=none" in args
        assert "aio=io_uring" in args
        assert "discard=unmap" in args

    def test_smp_args_topology(self):
        t = build_tuning(facts())
        assert t.smp_args(4) == "cpus=4,sockets=1,cores=4,threads=1"

    def test_extra_args_have_no_user_config_rng_rtc(self):
        t = build_tuning(facts())
        args = t.common_args()
        assert "-no-user-config" in args
        assert "virtio-rng-pci" in args
        assert "base=utc,driftfix=slew" in args
