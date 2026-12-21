"""Turn raw resource facts into a ResourcePlan with headroom."""
from __future__ import annotations

import math
from dataclasses import dataclass, field

_GiB = 1024 ** 3
_MiB = 1024 ** 2

_MIN_GUEST_RAM_MB = 512
_MIN_GUEST_DISK_GB = 2.0


class PlanError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class ResourcePlan:
    vcpu: int
    ram_mb: int
    disk_gb: float
    host_reserve_vcpu: int
    host_reserve_mb: int
    guest_disk_gb: float | None = None
    warnings: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        # disk_gb is safe scratch capacity; guest_disk_gb is the actual request.
        if self.guest_disk_gb is None:
            self.guest_disk_gb = self.disk_gb

    def as_dict(self) -> dict:
        return {"vcpu": self.vcpu, "ram_mb": self.ram_mb, "disk_gb": self.disk_gb}


def make_plan(
    cpu_count: int,
    ram_bytes: int,
    disk_free_bytes: int,
    *,
    vcpu: int | None = None,
    ram_mb: int | None = None,
    disk_gb: float | None = None,
) -> ResourcePlan:
    warnings: list[str] = []

    # --- CPU ---
    reserve_vcpu = max(1, math.ceil(cpu_count * 0.25))
    guest_vcpu = max(1, cpu_count - reserve_vcpu)
    if vcpu is not None:
        if vcpu < 1:
            raise PlanError("INVALID_VCPU", "Guest vCPU must be at least 1.")
        if vcpu > cpu_count:
            raise PlanError(
                "VCPU_EXCEEDED",
                f"Requested {vcpu} vCPU but this host only has {cpu_count}.",
            )
        guest_vcpu = vcpu
    if guest_vcpu >= cpu_count:
        warnings.append("Guest receives 100 % of vCPUs; host may starve.")

    # --- RAM ---
    reserve_bytes = max(2 * _GiB, int(ram_bytes * 0.10))
    guest_ram_bytes = max(0, ram_bytes - reserve_bytes)
    guest_ram_mb = guest_ram_bytes // _MiB
    if guest_ram_mb < _MIN_GUEST_RAM_MB:
        raise PlanError(
            "RESOURCE_PLAN_UNSATISFIABLE",
            f"Only {guest_ram_mb} MB available for guest after host reserve; "
            f"minimum is {_MIN_GUEST_RAM_MB} MB.",
        )
    if ram_mb is not None:
        if ram_mb < 256:
            raise PlanError("INVALID_RAM", "Guest RAM must be at least 256 MB.")
        if ram_mb > guest_ram_mb:
            raise PlanError(
                "RAM_EXCEEDED",
                f"Requested {ram_mb} MB RAM but only {guest_ram_mb} MB is available "
                "to the guest after the host reserve.",
            )
        guest_ram_mb = ram_mb

    # --- Disk ---
    # Keep 20 % headroom for the OS overlay and export workspace.
    guest_disk_gb = round(disk_free_bytes / _GiB * 0.80, 1)
    if guest_disk_gb < _MIN_GUEST_DISK_GB:
        raise PlanError(
            "DISK_FULL",
            f"Only {guest_disk_gb:.1f} GB free after headroom; "
            f"minimum is {_MIN_GUEST_DISK_GB} GB.",
        )
    allocated_disk_gb = guest_disk_gb
    if disk_gb is not None:
        if disk_gb < 0:
            raise PlanError("INVALID_DISK", "Guest disk size cannot be negative.")
        if disk_gb > guest_disk_gb:
            raise PlanError(
                "DISK_EXCEEDED",
                f"Requested {disk_gb:g} GB virtual disk but only {guest_disk_gb:.1f} GB "
                "of scratch space is available after headroom (the ISO also needs space).",
            )
        allocated_disk_gb = float(disk_gb)

    return ResourcePlan(
        vcpu=guest_vcpu,
        ram_mb=int(guest_ram_mb),
        disk_gb=guest_disk_gb,
        host_reserve_vcpu=reserve_vcpu,
        host_reserve_mb=int(reserve_bytes // _MiB),
        guest_disk_gb=allocated_disk_gb,
        warnings=warnings,
    )
