"""Guest OS configuration — generic, OS-agnostic.

GuestConfig holds everything that depends on the guest's setup:
  - ISO source (local path, URL, or the Alpine shorthand for testing)
  - Hardware: CPU cores, RAM, disk size
  - Firmware: BIOS or UEFI
  - QEMU machine type
  - Display and boot options

Design rule: GuestConfig has NO built-in OS presets.
  There are factory helpers for common setups, but they carry no special
  QEMU magic — they are convenience wrappers around the same fields.
  The old os_type="windows"/"bsd" preset system is removed; callers
  set machine/boot_order/extra_qemu_args directly.

Alpine is kept only as a named factory (`for_alpine`) and as the default
when no ISO is specified — it is NOT a required dependency of TEN.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

from .iso_manager import IsoSpec


@dataclass
class GuestConfig:
    """Full configuration for a guest VM session.

    Parameters
    ----------
    iso
        IsoSpec describing the boot ISO.  Use IsoSpec.alpine() for the
        default Alpine test image, or IsoSpec.from_url(...) / .from_path(...).
    display_name
        Human label shown in Controller and logs.
    vcpu
        Virtual CPU count.  None = auto-assign from ResourcePlan.
    ram_mb
        Guest RAM in MB.  None = auto-assign from ResourcePlan.
    disk_size_gb
        Size of QCOW2 virtual disk to create.  0 = no persistent disk
        (live ISO only).  Notebook sessions are temporary — disk is lost
        when the session ends unless explicitly exported.
    firmware
        "bios" (default, most compatible) or "uefi" (requires OVMF).
    machine
        QEMU -machine argument.  "pc" (i440FX) or "q35" (ICH9).
    boot_order
        QEMU boot order string.  "d" = CD-ROM first, "c" = HDD first,
        "dc" = CD-ROM then HDD.
    extra_qemu_args
        Raw QEMU arguments appended after all auto-generated ones.
    disk_path
        Pre-existing QCOW2 path.  If set, disk_size_gb is ignored and
        this disk is attached as-is.
    """
    iso:            IsoSpec | None = None   # None = boot from disk_path only
    display_name:   str              = ""
    vcpu:           int | None       = None   # None = ResourcePlan decides
    ram_mb:         int | None       = None   # None = ResourcePlan decides
    disk_size_gb:   float            = 0.0    # 0 = no disk, > 0 = create
    firmware:       str              = "bios" # "bios" | "uefi"
    machine:        str              = "pc"   # "pc" | "q35"
    boot_order:     str              = "d"    # QEMU boot order
    extra_qemu_args: list[str]       = field(default_factory=list)
    disk_path:      str | None       = None   # pre-existing disk path
    os_id:          str              = ""     # optional iso_catalog entry
    tpm:            bool             = False  # start swtpm and attach TPM 2.0
    secure_boot:    bool             = False  # require Secure Boot OVMF firmware
    network:        str              = "sentry"     # sentry | restricted | user | none
    sandbox:        bool             = True   # QEMU seccomp mode 2 on supported Linux hosts
    gpu:            str              = "auto" # auto | off | passthrough-compute | passthrough-display | virgl
    tuning:         str              = "balanced"  # balanced | performance | stability | isolation
    allow_primary_gpu: bool          = False  # pass the host's boot GPU (host loses its display)

    def __post_init__(self) -> None:
        if not self.display_name:
            self.display_name = self.iso.display_name if self.iso else "QCOW2 disk"
        if self.firmware not in ("bios", "uefi"):
            raise ValueError(
                f"firmware must be 'bios' or 'uefi'; got {self.firmware!r}"
            )
        if self.machine not in ("pc", "q35"):
            raise ValueError(
                f"machine must be 'pc' or 'q35'; got {self.machine!r}"
            )
        if self.boot_order not in ("c", "d", "dc", "cd"):
            raise ValueError(
                f"boot_order must be 'c', 'd', 'dc', or 'cd'; got {self.boot_order!r}"
            )
        if self.disk_size_gb < 0:
            raise ValueError(
                f"disk_size_gb cannot be negative; got {self.disk_size_gb}"
            )
        if self.network not in ("sentry", "restricted", "user", "none"):
            raise ValueError("network must be 'sentry', 'restricted', 'user', or 'none'")
        if not isinstance(self.sandbox, bool):
            raise ValueError("sandbox must be a boolean")
        from .gpu import GPU_MODES
        from .tuning import PRESETS
        if self.gpu not in GPU_MODES:
            raise ValueError(f"gpu must be one of {GPU_MODES}; got {self.gpu!r}")
        if self.tuning not in PRESETS:
            raise ValueError(f"tuning must be one of {PRESETS}; got {self.tuning!r}")
        if not isinstance(self.allow_primary_gpu, bool):
            raise ValueError("allow_primary_gpu must be a boolean")
        if isinstance(self.extra_qemu_args, (str, bytes)) or not isinstance(
            self.extra_qemu_args, (list, tuple)
        ):
            raise ValueError("extra_qemu_args must be a list of individual arguments")
        self.extra_qemu_args = list(self.extra_qemu_args)
        # TEN owns the security boundary. Raw guest-tuning arguments must not
        # replace the loopback display/QMP listeners, attach host resources, or
        # turn off process isolation. Normal devices such as usb-tablet remain
        # available for guest input compatibility.
        # Matched by option NAME (stem), not by exact token: QEMU accepts
        # attached values ("-m4096", "-m=8192") and single-dash long options,
        # so an exact-string list is bypassable.
        blocked_options = {
            "-vnc", "-qmp", "-monitor", "-serial", "-chardev",
            "-net", "-netdev", "-nic", "-drive", "-blockdev", "-cdrom",
            "-virtfs", "-fsdev", "-object", "-sandbox", "-runas",
            "-accel", "-enable-kvm", "-boot", "-m", "-smp", "-machine",
            # Host disk/floppy attach, inbound migration, arbitrary kernel
            # boot and the gdbstub: same boundary class as the originals.
            "-hda", "-hdb", "-hdc", "-hdd", "-fda", "-fdb",
            "-incoming", "-kernel", "-initrd", "-append", "-gdb", "-s",
        }
        # Short options whose attached-value forms must also be caught
        # ("-m4096" never equals "-m"). Every long name starting with these
        # letters is either already blocked or host-state touching, so the
        # prefix rule is deliberately conservative.
        blocked_short_prefixes = ("m",)
        blocked_devices = (
            "vfio-", "pci-assign", "kvm-pci-assign", "usb-host",
            "usb-redir", "vhost-user-",
        )
        for index, argument in enumerate(self.extra_qemu_args):
            if not isinstance(argument, str) or not argument or "\x00" in argument:
                raise ValueError("extra_qemu_args entries must be non-empty text without NUL")
            name = argument.lstrip("-")
            stem = name.split("=", 1)[0]
            # Attached-value forms apply only to option-shaped tokens, never to
            # values/positionals ("megasas" as a device id must not trip "-m").
            attached_short = argument.startswith("-") and name[:1] in blocked_short_prefixes
            if argument in blocked_options or f"-{stem}" in blocked_options or attached_short:
                raise ValueError(
                    f"QEMU option {argument!r} is not allowed through extra_qemu_args; "
                    "use TEN's managed security configuration."
                )
            if stem == "device" and index + 1 < len(self.extra_qemu_args):
                device = self.extra_qemu_args[index + 1]
                if device.startswith(blocked_devices):
                    raise ValueError(
                        f"QEMU host device {device.split(',', 1)[0]!r} is not allowed "
                        "through extra_qemu_args."
                    )
        if self.vcpu is not None and self.vcpu < 1:
            raise ValueError(f"vcpu must be >= 1; got {self.vcpu}")
        if self.ram_mb is not None and self.ram_mb < 256:
            raise ValueError(f"ram_mb must be >= 256; got {self.ram_mb}")

    # -- factories --------------------------------------------------------

    @classmethod
    def for_alpine(cls, iso_path: str | None = None) -> "GuestConfig":
        """Alpine Linux test image — downloads automatically if iso_path is None."""
        iso = IsoSpec.from_path(iso_path) if iso_path else IsoSpec.alpine()
        return cls(iso=iso, display_name="Alpine Linux", boot_order="d")

    @classmethod
    def from_url(
        cls,
        url: str,
        *,
        sha256: str = "",
        name: str = "",
        disk_size_gb: float = 0.0,
        firmware: str = "bios",
        machine: str = "pc",
        vcpu: int | None = None,
        ram_mb: int | None = None,
        boot_order: str = "d",
        extra_qemu_args: list[str] | None = None,
        gpu: str = "auto",
        tuning: str = "balanced",
    ) -> "GuestConfig":
        """Create from a direct ISO download URL."""
        iso = IsoSpec.from_url(url, sha256=sha256, name=name)
        return cls(
            iso=iso,
            display_name=name or iso.display_name,
            disk_size_gb=disk_size_gb,
            firmware=firmware,
            machine=machine,
            vcpu=vcpu,
            ram_mb=ram_mb,
            boot_order=boot_order,
            extra_qemu_args=list(extra_qemu_args or []),
            gpu=gpu,
            tuning=tuning,
        )

    @classmethod
    def from_local(
        cls,
        path: str,
        *,
        sha256: str = "",
        name: str = "",
        disk_size_gb: float = 0.0,
        firmware: str = "bios",
        machine: str = "pc",
        vcpu: int | None = None,
        ram_mb: int | None = None,
        boot_order: str = "d",
        extra_qemu_args: list[str] | None = None,
        gpu: str = "auto",
        tuning: str = "balanced",
    ) -> "GuestConfig":
        """Create from a local ISO file path."""
        iso = IsoSpec.from_path(path, sha256=sha256, name=name)
        return cls(
            iso=iso,
            display_name=name or iso.display_name,
            disk_size_gb=disk_size_gb,
            firmware=firmware,
            machine=machine,
            vcpu=vcpu,
            ram_mb=ram_mb,
            boot_order=boot_order,
            extra_qemu_args=list(extra_qemu_args or []),
            gpu=gpu,
            tuning=tuning,
        )

    @classmethod
    def for_windows(cls, iso_path: str, *, disk_size_gb: float = 40.0) -> "GuestConfig":
        """Windows ISO — q35 machine, UEFI recommended, USB tablet for mouse.

        NOT TESTED on notebook-host TCG. UEFI requires OVMF.
        """
        import warnings
        warnings.warn(
            "GuestConfig.for_windows: Windows on notebook-host TCG is NOT TESTED. "
            "UEFI requires OVMF. Mouse requires usb-tablet device.",
            stacklevel=2,
        )
        return cls(
            iso=IsoSpec.from_path(iso_path, name="Windows"),
            display_name="Windows",
            machine="q35",
            firmware="uefi",
            disk_size_gb=disk_size_gb,
            extra_qemu_args=["-device", "usb-tablet"],
        )

    # -- helpers ----------------------------------------------------------

    @property
    def needs_disk(self) -> bool:
        return self.disk_size_gb > 0 and self.disk_path is None

    @property
    def has_disk(self) -> bool:
        return bool(self.disk_path) or self.disk_size_gb > 0

    def preset_notes(self) -> str:
        """Human-readable notes about this config."""
        iso_name = self.iso.display_name if self.iso else "none (disk-only boot)"
        notes = [f"ISO: {iso_name}"]
        if self.firmware == "uefi":
            notes.append("Firmware: UEFI (requires OVMF on host)")
        if self.disk_size_gb > 0:
            notes.append(
                f"Disk: {self.disk_size_gb:.0f} GB QCOW2 "
                "(NOTE: notebook sessions are temporary — disk lost on session end)"
            )
        return "  ".join(notes)
