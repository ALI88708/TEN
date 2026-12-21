from __future__ import annotations

import pytest

from tek_runtime.plan import PlanError, make_plan

GiB = 1024**3


def test_explicit_guest_requests_are_bounded_by_the_safe_plan():
    plan = make_plan(8, 16 * GiB, 100 * GiB, vcpu=2, ram_mb=4096, disk_gb=20)
    assert plan.vcpu == 2
    assert plan.ram_mb == 4096
    assert plan.guest_disk_gb == 20
    assert plan.disk_gb == 80.0, "scratch capacity must not shrink with the guest request"
    assert plan.host_reserve_vcpu >= 1
    assert plan.host_reserve_mb >= 2048


def test_cpu_request_above_actual_host_is_rejected():
    with pytest.raises(PlanError) as exc:
        make_plan(2, 8 * GiB, 50 * GiB, vcpu=3)
    assert exc.value.code == "VCPU_EXCEEDED"


def test_ram_request_above_post_reserve_allowance_is_rejected():
    with pytest.raises(PlanError) as exc:
        make_plan(4, 4 * GiB, 50 * GiB, ram_mb=4096)
    assert exc.value.code == "RAM_EXCEEDED"


def test_disk_request_above_post_headroom_allowance_is_rejected():
    with pytest.raises(PlanError) as exc:
        make_plan(4, 8 * GiB, 10 * GiB, disk_gb=9)
    assert exc.value.code == "DISK_EXCEEDED"


def test_zero_disk_request_keeps_live_iso_mode():
    plan = make_plan(4, 8 * GiB, 10 * GiB, disk_gb=0)
    assert plan.guest_disk_gb == 0
    assert plan.disk_gb > 0, "scratch capacity and guest allocation are different"
