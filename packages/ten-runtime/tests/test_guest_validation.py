from __future__ import annotations

import pytest

from tek_runtime.guest_config import GuestConfig
from tek_runtime.iso_manager import IsoSpec


def guest(**overrides):
    values = {"iso": IsoSpec.from_path("/tmp/os.iso")}
    values.update(overrides)
    return GuestConfig(**values)


def test_invalid_boot_order_is_rejected_before_qemu():
    with pytest.raises(ValueError, match="boot_order"):
        guest(boot_order="z")


def test_negative_disk_size_is_rejected():
    with pytest.raises(ValueError, match="disk_size_gb"):
        guest(disk_size_gb=-1)


def test_extra_qemu_arguments_must_be_an_argument_list_not_a_shell_string():
    with pytest.raises(ValueError, match="extra_qemu_args"):
        guest(extra_qemu_args="-device usb-tablet")


def test_valid_live_iso_configuration_needs_no_disk():
    config = guest(disk_size_gb=0, boot_order="d")
    assert not config.has_disk
    assert config.boot_order == "d"


@pytest.mark.parametrize(
    "argv",
    [
        ["-vnc", "0.0.0.0:0"],
        ["-qmp", "tcp:0.0.0.0:4444,server=on,wait=off"],
        ["-monitor", "tcp:0.0.0.0:4445,server=on,wait=off"],
        ["-nic", "user,hostfwd=tcp::2222-:22"],
        ["-virtfs", "local,path=/,mount_tag=host,security_model=none"],
        ["-device", "vfio-pci,host=0000:00:02.0"],
        ["-device", "usb-host,vendorid=0x1234,productid=0x5678"],
        ["-sandbox", "off"],
        ["-runas", "root"],
        # Attached-value and stem forms: an exact-string list is bypassable.
        ["-m8192"],
        ["-m=8192"],
        ["-m", "8192"],
        ["-incoming", "tcp::4444"],
        ["-kernel", "/tmp/evil"],
        ["-append", "init=/bin/sh"],
        ["-hda", "/dev/sda"],
        ["-s"],
        ["--netdev", "user"],
        ["-migrate", "tcp::127.0.0.1:4444"],
    ],
)
def test_security_critical_extra_qemu_arguments_are_rejected(argv):
    with pytest.raises(ValueError, match="not allowed"):
        guest(extra_qemu_args=argv)


def test_usb_tablet_extra_qemu_argument_remains_supported():
    config = guest(extra_qemu_args=["-device", "usb-tablet"])
    assert config.extra_qemu_args == ["-device", "usb-tablet"]


def test_value_tokens_looking_like_blocked_shorts_are_not_rejected():
    # "megasas-pci" starts with the blocked short "m" but is a device VALUE,
    # not an option token — the prefix rule must not fire on values.
    config = guest(extra_qemu_args=["-device", "megasas-pci"])
    assert config.extra_qemu_args == ["-device", "megasas-pci"]


def test_guest_network_is_secure_sentry_by_default():
    config = guest()
    assert config.network == "sentry"
    assert config.sandbox is True


def test_guest_network_can_be_explicitly_enabled_or_disabled():
    assert guest(network="user").network == "user"
    assert guest(network="none").network == "none"
    assert guest(sandbox=False).sandbox is False


def test_unknown_guest_network_is_rejected():
    with pytest.raises(ValueError, match="network"):
        guest(network="bridge")
