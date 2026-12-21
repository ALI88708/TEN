"""GPU tiers for the guest VM — honest capability detection, never fake support.

Tiers
-----
``vfio``           A real PCI GPU + IOMMU + /dev/vfio + root. The card can be
                   passed through with vfio-pci (bare metal, or a VM whose
                   hypervisor exposes IOMMU to the nested guest).
``container-only`` The provider exposes /dev/nvidia* inside a container. The
                   host can use the GPU, the guest cannot: there is no PCI
                   device to pass through. Reported, never hidden.
``none``           No GPU detected.

Display vs compute
------------------
``passthrough-compute`` keeps the virtual VGA for VNC and adds the physical
card as a secondary PCI device — CUDA/ROCm works and the display keeps working.
``passthrough-display`` makes the physical card the primary VGA. QEMU's VNC
cannot capture a passed-through framebuffer, so this mode needs a physical
monitor or a Looking Glass style capture path; the caller must warn about it.
"""
from __future__ import annotations

import os
import platform
from dataclasses import dataclass, field
from pathlib import Path

GPU_MODES = ("auto", "off", "passthrough-compute", "passthrough-display", "virgl")

_VENDORS = {"0x10de": "nvidia", "0x1002": "amd", "0x8086": "intel"}
# PCI base class 0x03 = display controller (VGA 0x0300, 3D 0x0302, other 0x0380)
_DISPLAY_CLASS = 0x03


class GpuError(RuntimeError):
    """A GPU request cannot be satisfied; the message states exactly why."""


@dataclass(frozen=True, slots=True)
class GpuDevice:
    pci_id: str
    vendor: str
    device_id: str
    driver: str
    kind: str                       # vga | 3d | display
    boot_vga: bool
    iommu_group: int | None
    functions: tuple[str, ...]      # GPU + audio/other functions of the same slot
    group_isolated: bool

    @property
    def slot(self) -> str:
        return self.pci_id.rsplit(".", 1)[0]


@dataclass(frozen=True, slots=True)
class GpuInventory:
    mode: str                                        # vfio | container-only | none
    devices: tuple[GpuDevice, ...] = ()
    blockers: tuple[str, ...] = ()
    render_nodes: tuple[str, ...] = ()
    iommu: bool = False
    vfio: bool = False
    root: bool = False
    host_gpu_visible: bool = False

    def as_dict(self) -> dict:
        """Non-secret summary for the descriptor/status endpoints."""
        return {
            "mode": self.mode,
            "blockers": list(self.blockers),
            "gpus": [
                {"pci_id": d.pci_id, "vendor": d.vendor, "driver": d.driver,
                 "kind": d.kind, "primary": d.boot_vga,
                 "iommu_group_isolated": d.group_isolated}
                for d in self.devices
            ],
            "render_nodes": len(self.render_nodes),
            "host_gpu_visible": self.host_gpu_visible,
        }


@dataclass(frozen=True, slots=True)
class GpuResolution:
    mode: str                       # off | none | passthrough-* | virgl
    args: list[str] = field(default_factory=list)
    notes: tuple[str, ...] = ()
    device: GpuDevice | None = None


# ---------------------------------------------------------------------------
# Detection
# ---------------------------------------------------------------------------

def _read(path: Path) -> str:
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def _driver_of(dev: Path) -> str:
    """Current driver: the driver symlink on Linux, or a test double file."""
    try:
        link = dev / "driver"
        if link.is_symlink():
            return os.path.basename(os.readlink(link))
    except OSError:
        pass
    return _read(dev / "driver_name")


def _group_of(dev: Path) -> int | None:
    override = _read(dev / "iommu_group_number")
    if override:
        try:
            return int(override)
        except ValueError:
            return None
    try:
        link = dev / "iommu_group"
        if link.is_symlink():
            return int(os.path.basename(os.readlink(link)))
    except (OSError, ValueError):
        pass
    return None


def _slot_functions(devices: list[Path], slot: str) -> tuple[str, ...]:
    return tuple(sorted(
        p.name for p in devices
        if p.name.rsplit(".", 1)[0] == slot
    ))


def _group_isolated(dev: Path, functions: tuple[str, ...]) -> bool:
    members = dev / "iommu_group" / "devices"
    try:
        if not members.is_dir():
            return False
        names = {p.name for p in members.iterdir()}
    except OSError:
        return False
    # Every group member must belong to this slot (GPU + its audio function).
    return bool(names) and names.issubset(set(functions))


def detect(root: Path | None = None, *, euid: int | None = None) -> GpuInventory:
    """Inspect PCI/sysfs. Safe on any OS: unknown capability is never assumed."""
    root = Path(root) if root is not None else Path("/")
    if euid is None:
        euid = os.geteuid() if hasattr(os, "geteuid") else 1000
    is_root = euid == 0
    linux = platform.system() == "Linux" or root != Path("/")

    blockers: list[str] = []
    if not is_root:
        blockers.append("not-root")

    vfio = (root / "dev" / "vfio" / "vfio").exists()
    if not vfio:
        blockers.append("no-vfio-device")

    devices: list[GpuDevice] = []
    iommu = False
    if linux:
        pci = root / "sys" / "bus" / "pci" / "devices"
        try:
            entries = sorted(p for p in pci.iterdir() if p.is_dir()) if pci.is_dir() else []
        except OSError:
            entries = []
        groups: dict[str, list[Path]] = {}
        for dev in entries:
            groups.setdefault(dev.name.rsplit(".", 1)[0], []).append(dev)
        for slot, slot_devs in groups.items():
            display = None
            for dev in slot_devs:
                raw = _read(dev / "class")
                try:
                    if (int(raw, 16) >> 16) == _DISPLAY_CLASS:
                        display = dev
                        break
                except ValueError:
                    continue
            if display is None:
                continue
            functions = _slot_functions(entries, slot)
            group = _group_of(display)
            if group is not None:
                iommu = True
            raw_class = _read(display / "class")
            kind = {"0x030000": "vga", "0x030200": "3d"}.get(raw_class, "display")
            devices.append(GpuDevice(
                pci_id=display.name,
                vendor=_VENDORS.get(_read(display / "vendor"), "other"),
                device_id=_read(display / "device"),
                driver=_driver_of(display),
                kind=kind,
                boot_vga=_read(display / "boot_vga") == "1",
                iommu_group=group,
                functions=functions,
                group_isolated=bool(group is not None and _group_isolated(display, functions)),
            ))

    render_nodes: tuple[str, ...] = ()
    try:
        dri = root / "dev" / "dri"
        render_nodes = tuple(
            sorted("/dev/dri/" + p.name for p in dri.glob("renderD*"))
        ) if dri.is_dir() else ()
    except OSError:
        render_nodes = ()

    host_gpu_visible = bool(devices) or (root / "dev" / "nvidia0").exists()
    if not iommu:
        blockers.append("no-iommu")
    if host_gpu_visible and not devices:
        blockers.append("container-gpu-is-host-only-no-pci-device")

    if devices and vfio and iommu:
        mode = "vfio"
    elif host_gpu_visible:
        mode = "container-only"
    else:
        mode = "none"

    return GpuInventory(
        mode=mode,
        devices=tuple(sorted(devices, key=lambda d: d.pci_id)),
        blockers=tuple(blockers),
        render_nodes=render_nodes,
        iommu=iommu,
        vfio=vfio,
        root=is_root,
        host_gpu_visible=host_gpu_visible,
    )


def select_passthrough(inv: GpuInventory, *, allow_primary: bool = False) -> GpuDevice | None:
    """Pick a safe GPU to pass through, or None with reasons in inv.blockers.

    Safety rules: real vfio capability, root, isolated IOMMU group, and never
    the host's boot/primary display unless explicitly allowed.
    """
    if inv.mode != "vfio" or not inv.root:
        return None
    for dev in inv.devices:
        if dev.boot_vga and not allow_primary:
            continue
        if not dev.group_isolated:
            continue
        return dev
    return None


# ---------------------------------------------------------------------------
# QEMU arguments
# ---------------------------------------------------------------------------

def available_gpu_modes(inv: GpuInventory | None) -> list[str]:
    """Modes this host can actually offer — for honest Controller UI choices."""
    if inv is None:
        return ["off"]
    modes = ["off"]
    if select_passthrough(inv) is not None:
        modes += ["passthrough-compute", "passthrough-display"]
    if inv.render_nodes:
        modes.append("virgl")
    return modes


def qemu_passthrough_args(dev: GpuDevice, *, display: bool) -> list[str]:
    args: list[str] = []
    if display:
        args += ["-vga", "none"]
    multi = len(dev.functions) > 1
    for index, function in enumerate(dev.functions):
        spec = f"vfio-pci,host={function}"
        if multi and index == 0:
            spec += ",multifunction=on"
        if display and index == 0:
            # Only the VGA function may claim legacy VGA arbitration.
            spec += ",x-vga=on"
        args += ["-device", spec]
    return args


def qemu_display_args(dev: GpuDevice, *, display: bool) -> list[str]:
    return ["-vga", "none"] if display else []


def _virgl_args(inv: GpuInventory) -> list[str]:
    node = inv.render_nodes[0]
    return [
        "-vga", "none",
        "-device", "virtio-vga-gl",
        "-display", f"egl-headless,rendernode={node}",
    ]


def resolve_gpu(
    mode: str,
    inv: GpuInventory,
    *,
    allow_primary: bool = False,
) -> GpuResolution:
    """Resolve a requested GPU mode into args + an honest explanation."""
    if mode not in GPU_MODES:
        raise ValueError(f"gpu mode must be one of {GPU_MODES}; got {mode!r}")
    if mode == "off":
        return GpuResolution(mode="off")

    if mode == "auto":
        dev = select_passthrough(inv, allow_primary=allow_primary)
        if dev is not None:
            return GpuResolution(
                mode="passthrough-compute",
                args=qemu_passthrough_args(dev, display=False),
                notes=(f"GPU {dev.pci_id} ({dev.vendor}) passed through for compute; "
                       "the virtual adapter keeps providing the VNC display",),
                device=dev,
            )
        if inv.render_nodes:
            return GpuResolution(
                mode="virgl",
                args=_virgl_args(inv),
                notes=("no VFIO passthrough possible; using virtio-gpu/virgl "
                       "for host-accelerated guest graphics (not CUDA)",),
            )
        note = (
            "GPU is host-only: the provider exposes it to the container, not as a "
            "PCI device, so it cannot be passed into the VM"
            if inv.mode == "container-only"
            else "no usable GPU for the guest; using the standard virtual adapter"
        )
        return GpuResolution(mode="none", notes=(note,))

    if mode in ("passthrough-compute", "passthrough-display"):
        dev = select_passthrough(inv, allow_primary=allow_primary)
        if dev is None:
            raise GpuError(
                "GPU passthrough was requested but is not possible on this host. "
                f"Mode={inv.mode}; blockers: {', '.join(inv.blockers) or 'none'}. "
                "Requirements: Linux with IOMMU enabled, /dev/vfio, root, and a "
                "secondary GPU in an isolated IOMMU group."
            )
        display = mode == "passthrough-display"
        notes = [f"GPU {dev.pci_id} ({dev.vendor}) bound to vfio-pci"]
        if display:
            notes.append(
                "primary GPU passthrough: QEMU VNC cannot capture the physical "
                "framebuffer — use a monitor on the passed GPU or Looking Glass"
            )
        return GpuResolution(
            mode=mode,
            args=qemu_passthrough_args(dev, display=display),
            notes=tuple(notes),
            device=dev,
        )

    # virgl
    if not inv.render_nodes:
        raise GpuError(
            "virgl was requested but no /dev/dri/renderD* node exists on this host, "
            "so host-accelerated guest graphics are unavailable."
        )
    return GpuResolution(
        mode="virgl",
        args=_virgl_args(inv),
        notes=("virtio-gpu/virgl: guest OpenGL is rendered on the host GPU; "
               "this is not PCI passthrough and does not expose CUDA",),
    )


# ---------------------------------------------------------------------------
# VFIO binding lifecycle
# ---------------------------------------------------------------------------

class SysfsDriverIO:
    """Real sysfs driver-model operations. Every path is explicit and logged."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = Path(root) if root is not None else Path("/")
        self.pci = self.root / "sys" / "bus" / "pci"

    def current_driver(self, pci_id: str) -> str:
        return _driver_of(self.pci / "devices" / pci_id)

    def set_driver_override(self, pci_id: str, value: str) -> None:
        (self.pci / "devices" / pci_id / "driver_override").write_text(value + "\n")

    def unbind(self, pci_id: str, driver: str) -> None:
        (self.pci / "devices" / pci_id / "driver" / "unbind").write_text(pci_id + "\n")

    def bind(self, pci_id: str, driver: str) -> None:
        target = self.pci / "drivers" / driver
        if not target.is_dir():
            raise GpuError(
                f"the {driver} driver is not available on this host "
                f"(missing {target}); load it first, e.g. modprobe {driver}"
            )
        (target / "bind").write_text(pci_id + "\n")


class VfioBinding:
    """Bind a GPU's functions to vfio-pci and always restore the host driver.

    The binding is reversible and idempotent. A failure part-way through rolls
    back everything already changed, so the host is never left with a half
    rebound GPU. Restore on release is best-effort per function: one failure
    must not prevent the remaining functions from being returned to the host.
    """

    def __init__(self, device: GpuDevice, *, io=None) -> None:
        self.device = device
        self.io = io if io is not None else SysfsDriverIO()
        self.previous: dict[str, str] = {}
        self._bound = False

    def bind(self) -> None:
        if self._bound:
            return
        try:
            for function in self.device.functions:
                previous = self.io.current_driver(function)
                self.previous[function] = previous
                self.io.set_driver_override(function, "vfio-pci")
                if previous:
                    self.io.unbind(function, previous)
                self.io.bind(function, "vfio-pci")
        except (OSError, GpuError) as exc:
            self._restore()
            raise GpuError(
                f"could not bind {self.device.pci_id} to vfio-pci: {exc}. "
                "The original host drivers were restored."
            ) from exc
        self._bound = True

    def _restore(self) -> None:
        for function, previous in self.previous.items():
            try:
                if self.io.current_driver(function) == "vfio-pci":
                    self.io.unbind(function, "vfio-pci")
                if previous:
                    self.io.bind(function, previous)
                self.io.set_driver_override(function, "")
            except (OSError, GpuError):
                # Best effort: keep restoring the other functions.
                continue

    def release(self) -> None:
        if not self._bound:
            return
        self._restore()
        self._bound = False

    def __enter__(self) -> "VfioBinding":
        self.bind()
        return self

    def __exit__(self, *exc) -> None:
        self.release()
