from __future__ import annotations

import pytest

from tek_runtime.guest_config import GuestConfig
from tek_runtime.iso_catalog import (
    OS_IDS_IN_TEST_ORDER,
    SupportStatus,
    get_entry,
    validate_guest_requirements,
)
from tek_runtime.iso_manager import IsoSpec


def test_catalog_uses_the_agreed_progressive_os_sequence():
    assert OS_IDS_IN_TEST_ORDER == (
        "alpine", "ubuntu-server", "arch", "ubuntu-desktop", "linux-mint",
        "fedora", "windows-7", "windows-8.1", "windows-10", "windows-11",
    )
    assert get_entry("alpine").status is SupportStatus.PARTIAL
    assert get_entry("windows-11").status is SupportStatus.UNTESTED


def test_iso_availability_does_not_imply_compatibility():
    entry = get_entry("windows-11")
    assert entry.iso is None, "no unverified Windows ISO is bundled or invented"
    assert entry.min_ram_mb == 4096
    assert entry.min_disk_gb == 64
    assert entry.firmware == "uefi"
    assert entry.requires_tpm
    assert entry.requires_secure_boot


def test_non_x86_iso_architecture_is_rejected():
    with pytest.raises(ValueError, match="x86_64"):
        IsoSpec.from_url("https://example.com/os.iso", architecture="arm64")


def test_windows_11_rejects_undersized_ram_disk_and_missing_security_features():
    base = dict(
        iso=IsoSpec.from_path("/tmp/win11.iso"), os_id="windows-11",
        ram_mb=4096, disk_size_gb=64, firmware="uefi", machine="q35",
        tpm=True, secure_boot=True,
    )
    valid = GuestConfig(**base)
    validate_guest_requirements(valid, ram_mb=4096, disk_gb=64)

    for changes, code in (
        ({"ram_mb": 2048}, "GUEST_RAM_TOO_SMALL"),
        ({"disk_size_gb": 32}, "GUEST_DISK_TOO_SMALL"),
        ({"tpm": False}, "TPM_REQUIRED"),
        ({"secure_boot": False}, "SECURE_BOOT_REQUIRED"),
        ({"firmware": "bios"}, "FIRMWARE_MISMATCH"),
        ({"machine": "pc"}, "MACHINE_MISMATCH"),
    ):
        values = dict(base)
        values.update(changes)
        config = GuestConfig(**values)
        with pytest.raises(ValueError) as exc:
            validate_guest_requirements(config, ram_mb=config.ram_mb, disk_gb=config.disk_size_gb)
        assert code in str(exc.value)


def test_generic_guests_do_not_inherit_windows_requirements():
    config = GuestConfig(iso=IsoSpec.from_path("/tmp/os.iso"), ram_mb=512)
    validate_guest_requirements(config, ram_mb=512, disk_gb=0)
