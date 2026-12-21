"""Ordered OS catalog and declarative guest requirements.

Catalog order is the agreed test sequence, not a compatibility claim. Most
entries intentionally have no ISO source: users supply and verify their own ISO.
Only Alpine has a built-in test-image shorthand and partial boot evidence.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

from tek_core.guests import OS_IDS_IN_TEST_ORDER

from .iso_manager import IsoSpec

if TYPE_CHECKING:
    from .guest_config import GuestConfig


class SupportStatus(StrEnum):
    PARTIAL = "partial"
    UNTESTED = "untested"
    UNSUPPORTED = "unsupported"


@dataclass(frozen=True, slots=True)
class CatalogEntry:
    os_id: str
    display_name: str
    min_ram_mb: int
    min_disk_gb: float
    firmware: str = "bios"
    machine: str = "pc"
    requires_tpm: bool = False
    requires_secure_boot: bool = False
    status: SupportStatus = SupportStatus.UNTESTED
    iso: IsoSpec | None = None
    notes: str = ""


_ENTRIES = (
    CatalogEntry("alpine", "Alpine Linux", 256, 0, status=SupportStatus.PARTIAL, iso=IsoSpec.alpine()),
    CatalogEntry("ubuntu-server", "Ubuntu Server", 1024, 5),
    CatalogEntry("arch", "Arch Linux", 1024, 5),
    CatalogEntry("ubuntu-desktop", "Ubuntu Desktop", 2048, 10),
    CatalogEntry("linux-mint", "Linux Mint", 2048, 12),
    CatalogEntry("fedora", "Fedora", 2048, 12),
    CatalogEntry("windows-7", "Windows 7", 2048, 25),
    CatalogEntry("windows-8.1", "Windows 8.1", 2048, 32),
    CatalogEntry("windows-10", "Windows 10", 4096, 50, firmware="uefi", machine="q35"),
    CatalogEntry(
        "windows-11", "Windows 11", 4096, 64,
        firmware="uefi", machine="q35", requires_tpm=True,
        requires_secure_boot=True,
        notes="Requires UEFI Secure Boot firmware, TPM 2.0 (swtpm), and x86_64.",
    ),
)

_BY_ID = {entry.os_id: entry for entry in _ENTRIES}
assert tuple(_BY_ID) == OS_IDS_IN_TEST_ORDER, "catalog entries must follow the agreed test order"


def get_entry(os_id: str) -> CatalogEntry:
    try:
        return _BY_ID[os_id.strip().lower()]
    except KeyError:
        raise ValueError(f"UNKNOWN_OS: {os_id!r} is not in the TEN ISO catalog.") from None


def validate_guest_requirements(
    config: "GuestConfig", *, ram_mb: int | None = None, disk_gb: float | None = None,
) -> None:
    """Validate resolved allocations before downloads or process creation."""
    if not config.os_id:
        return
    entry = get_entry(config.os_id)
    if config.firmware != entry.firmware:
        raise ValueError(
            f"FIRMWARE_MISMATCH: {entry.display_name} requires {entry.firmware}, "
            f"not {config.firmware}."
        )
    if config.machine != entry.machine:
        raise ValueError(
            f"MACHINE_MISMATCH: {entry.display_name} requires machine {entry.machine}, "
            f"not {config.machine}."
        )
    resolved_ram = ram_mb if ram_mb is not None else config.ram_mb
    if resolved_ram is None:
        raise ValueError("GUEST_RAM_UNVERIFIED: resolve the guest RAM allocation first.")
    if resolved_ram < entry.min_ram_mb:
        raise ValueError(
            f"GUEST_RAM_TOO_SMALL: {entry.display_name} requires at least "
            f"{entry.min_ram_mb} MB, got {resolved_ram} MB."
        )
    resolved_disk = disk_gb if disk_gb is not None else config.disk_size_gb
    if resolved_disk < entry.min_disk_gb:
        raise ValueError(
            f"GUEST_DISK_TOO_SMALL: {entry.display_name} requires at least "
            f"{entry.min_disk_gb:g} GB, got {resolved_disk:g} GB."
        )
    if entry.requires_tpm and not config.tpm:
        raise ValueError(f"TPM_REQUIRED: {entry.display_name} requires TPM 2.0.")
    if entry.requires_secure_boot and not config.secure_boot:
        raise ValueError(
            f"SECURE_BOOT_REQUIRED: {entry.display_name} requires Secure Boot."
        )
