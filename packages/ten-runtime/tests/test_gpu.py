"""GPU detection tiers and VFIO lifecycle, against fake sysfs/dev trees."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from tek_runtime import gpu as gpu_mod
from tek_runtime.gpu import (
    SysfsDriverIO,
    VfioBinding,
    detect,
    qemu_display_args,
    qemu_passthrough_args,
    resolve_gpu,
    select_passthrough,
)


# Real PCI addresses use ':'. Windows cannot create directories containing
# ':', so the fake sysfs tree uses '!' there; parsing logic is separator-agnostic.
_SEP = ":" if os.name != "nt" else "!"
GPU_ID = f"0000{_SEP}01{_SEP}00.0"
AUDIO_ID = f"0000{_SEP}01{_SEP}00.1"
OTHER_ID = f"0000{_SEP}00{_SEP}1c.0"


def _device(
    root: Path,
    pci_id: str,
    *,
    cls: str = "0x030000",
    vendor: str = "0x10de",
    driver: str = "nvidia",
    group: int | None = 7,
    boot_vga: bool = False,
) -> Path:
    dev = root / "sys" / "bus" / "pci" / "devices" / pci_id
    dev.mkdir(parents=True, exist_ok=True)
    (dev / "class").write_text(cls + "\n")
    (dev / "vendor").write_text(vendor + "\n")
    (dev / "device").write_text("0x2684\n")
    if boot_vga:
        (dev / "boot_vga").write_text("1\n")
    if driver:
        (dev / "driver").mkdir(exist_ok=True)
        (dev / "driver_name").write_text(driver + "\n")
        (root / "sys" / "bus" / "pci" / "drivers" / driver).mkdir(parents=True, exist_ok=True)
    if group is not None:
        (dev / "iommu_group_number").write_text(str(group) + "\n")
    (dev / "iommu_group" / "devices").mkdir(parents=True, exist_ok=True)
    return dev


def _group_add(root: Path, pci_id: str, member: str) -> None:
    dev = root / "sys" / "bus" / "pci" / "devices" / pci_id
    (dev / "iommu_group" / "devices" / member).mkdir(parents=True, exist_ok=True)


def _tree(root: Path, *, with_vfio: bool = True, nvidia_container: bool = False) -> Path:
    (root / "sys" / "kernel" / "iommu_groups").mkdir(parents=True, exist_ok=True)
    (root / "dev").mkdir(exist_ok=True)
    if with_vfio:
        (root / "dev" / "vfio").mkdir(parents=True, exist_ok=True)
        (root / "dev" / "vfio" / "vfio").write_text("")
    if nvidia_container:
        (root / "dev" / "nvidia0").write_text("")
    return root


@pytest.fixture()
def vfio_tree(tmp_path: Path) -> Path:
    root = _tree(tmp_path)
    _device(root, GPU_ID)
    _device(root, AUDIO_ID, cls="0x040300", driver="snd_hda_intel")
    for owner in (GPU_ID, AUDIO_ID):
        _group_add(root, owner, GPU_ID)
        _group_add(root, owner, AUDIO_ID)
    return root


class TestDetect:
    def test_vfio_capable_host(self, vfio_tree: Path):
        inv = detect(root=vfio_tree, euid=0)
        assert inv.mode == "vfio"
        assert len(inv.devices) == 1
        dev = inv.devices[0]
        assert dev.pci_id == GPU_ID
        assert dev.vendor == "nvidia"
        assert dev.functions == (GPU_ID, AUDIO_ID)
        assert dev.driver == "nvidia"
        assert inv.iommu and inv.vfio and inv.root

    def test_container_only_when_no_vfio(self, tmp_path: Path):
        root = _tree(tmp_path, with_vfio=False, nvidia_container=True)
        inv = detect(root=root, euid=0)
        assert inv.mode == "container-only"
        assert inv.devices == ()
        assert "container" in " ".join(inv.blockers)

    def test_no_gpu_at_all(self, tmp_path: Path):
        root = _tree(tmp_path)
        inv = detect(root=root, euid=0)
        assert inv.mode == "none"
        assert inv.devices == ()

    def test_render_nodes_collected(self, vfio_tree: Path):
        dri = vfio_tree / "dev" / "dri"
        dri.mkdir(parents=True)
        (dri / "renderD128").write_text("")
        inv = detect(root=vfio_tree, euid=0)
        assert inv.render_nodes == ("/dev/dri/renderD128",)

    def test_non_pci_platform_is_safe(self, tmp_path: Path):
        inv = detect(root=tmp_path, euid=1000)
        assert inv.mode == "none"
        assert inv.devices == ()


class TestSelection:
    def test_secondary_gpu_selected(self, vfio_tree: Path):
        inv = detect(root=vfio_tree, euid=0)
        dev = select_passthrough(inv)
        assert dev is not None and dev.pci_id == GPU_ID

    def test_non_root_is_a_blocker(self, vfio_tree: Path):
        inv = detect(root=vfio_tree, euid=1000)
        assert select_passthrough(inv) is None
        assert "not-root" in inv.blockers

    def test_primary_gpu_refused_by_default(self, vfio_tree: Path):
        boot = vfio_tree / "sys" / "bus" / "pci" / "devices" / GPU_ID / "boot_vga"
        boot.write_text("1\n")
        inv = detect(root=vfio_tree, euid=0)
        assert select_passthrough(inv) is None
        assert select_passthrough(inv, allow_primary=True) is not None

    def test_shared_iommu_group_refused(self, vfio_tree: Path):
        _group_add(vfio_tree, GPU_ID, OTHER_ID)
        inv = detect(root=vfio_tree, euid=0)
        assert select_passthrough(inv) is None

    def test_no_iommu_means_no_passthrough(self, tmp_path: Path):
        root = _tree(tmp_path)
        _device(root, GPU_ID, group=None)
        inv = detect(root=root, euid=0)
        assert inv.iommu is False
        assert select_passthrough(inv) is None


class TestQemuArgs:
    def test_compute_mode_keeps_display(self, vfio_tree: Path):
        dev = detect(root=vfio_tree, euid=0).devices[0]
        args = qemu_passthrough_args(dev, display=False)
        assert "-vga" not in args
        joined = " ".join(args)
        assert f"vfio-pci,host={GPU_ID}" in joined
        assert f"vfio-pci,host={AUDIO_ID}" in joined
        assert "multifunction=on" in joined
        assert "x-vga=on" not in joined

    def test_display_mode_replaces_vga(self, vfio_tree: Path):
        dev = detect(root=vfio_tree, euid=0).devices[0]
        args = qemu_passthrough_args(dev, display=True)
        assert args[args.index("-vga") + 1] == "none"
        assert "x-vga=on" in " ".join(args)

    def test_display_args_helper(self, vfio_tree: Path):
        dev = detect(root=vfio_tree, euid=0).devices[0]
        assert qemu_display_args(dev, display=False) == []
        assert qemu_display_args(dev, display=True) == ["-vga", "none"]


class TestResolve:
    def test_off_disables_everything(self, vfio_tree: Path):
        inv = detect(root=vfio_tree, euid=0)
        res = resolve_gpu("off", inv)
        assert res.args == [] and res.mode == "off"

    def test_auto_on_container_reports_host_only(self, tmp_path: Path):
        root = _tree(tmp_path, with_vfio=False, nvidia_container=True)
        inv = detect(root=root, euid=0)
        res = resolve_gpu("auto", inv)
        assert res.mode == "none"
        assert res.args == []
        assert any("host-only" in n or "container" in n for n in res.notes)

    def test_auto_uses_passthrough_when_possible(self, vfio_tree: Path):
        inv = detect(root=vfio_tree, euid=0)
        res = resolve_gpu("auto", inv)
        assert res.mode == "passthrough-compute"
        assert any("vfio-pci" in a for a in res.args)

    def test_explicit_passthrough_fails_loudly_when_unavailable(self, tmp_path: Path):
        root = _tree(tmp_path, with_vfio=False, nvidia_container=True)
        inv = detect(root=root, euid=0)
        with pytest.raises(gpu_mod.GpuError):
            resolve_gpu("passthrough-compute", inv)

    def test_virgl_requires_render_node(self, vfio_tree: Path):
        inv = detect(root=vfio_tree, euid=0)
        with pytest.raises(gpu_mod.GpuError):
            resolve_gpu("virgl", inv)

    def test_virgl_args_when_render_node_exists(self, vfio_tree: Path):
        dri = vfio_tree / "dev" / "dri"
        dri.mkdir(parents=True)
        (dri / "renderD128").write_text("")
        inv = detect(root=vfio_tree, euid=0)
        res = resolve_gpu("virgl", inv)
        joined = " ".join(res.args)
        assert "virtio-vga-gl" in joined
        assert "egl-headless" in joined
        assert "rendernode=/dev/dri/renderD128" in joined

    def test_unknown_mode_rejected(self, vfio_tree: Path):
        inv = detect(root=vfio_tree, euid=0)
        with pytest.raises(ValueError):
            resolve_gpu("quantum", inv)


class FakeDriverIO:
    """Simulates the kernel driver model: unbind/bind change current_driver."""

    def __init__(self, drivers: dict[str, str], fail_at: int | None = None):
        self.drivers = dict(drivers)
        self.overrides: dict[str, str] = {}
        self.calls: list[tuple] = []
        self._fail_at = fail_at

    def _step(self, call: tuple) -> None:
        self.calls.append(call)
        if self._fail_at is not None and len(self.calls) == self._fail_at:
            raise OSError("simulated sysfs failure")

    def current_driver(self, pci_id: str) -> str:
        return self.drivers.get(pci_id, "")

    def set_driver_override(self, pci_id: str, value: str) -> None:
        self._step(("override", pci_id, value))
        self.overrides[pci_id] = value

    def unbind(self, pci_id: str, driver: str) -> None:
        self._step(("unbind", pci_id, driver))
        self.drivers[pci_id] = ""

    def bind(self, pci_id: str, driver: str) -> None:
        self._step(("bind", pci_id, driver))
        self.drivers[pci_id] = driver


class TestVfioBinding:
    def _io(self, fail_at: int | None = None) -> FakeDriverIO:
        return FakeDriverIO({GPU_ID: "nvidia", AUDIO_ID: "snd_hda_intel"}, fail_at)

    def _device(self, vfio_tree: Path):
        return detect(root=vfio_tree, euid=0).devices[0]

    def test_bind_and_restore(self, vfio_tree: Path):
        io = self._io()
        binding = VfioBinding(self._device(vfio_tree), io=io)
        binding.bind()
        assert io.overrides[GPU_ID] == "vfio-pci"
        assert io.drivers[GPU_ID] == "vfio-pci"
        assert io.drivers[AUDIO_ID] == "vfio-pci"
        assert binding.previous == {GPU_ID: "nvidia", AUDIO_ID: "snd_hda_intel"}
        binding.release()
        assert io.drivers[GPU_ID] == "nvidia"
        assert io.drivers[AUDIO_ID] == "snd_hda_intel"
        assert io.overrides[GPU_ID] == ""

    def test_release_is_idempotent(self, vfio_tree: Path):
        io = self._io()
        binding = VfioBinding(self._device(vfio_tree), io=io)
        binding.bind()
        binding.release()
        calls = len(io.calls)
        binding.release()
        assert len(io.calls) == calls

    def test_bind_failure_rolls_back(self, vfio_tree: Path):
        io = self._io(fail_at=2)
        binding = VfioBinding(self._device(vfio_tree), io=io)
        with pytest.raises(gpu_mod.GpuError):
            binding.bind()
        assert io.drivers[GPU_ID] == "nvidia"
        assert io.overrides[GPU_ID] == ""

    def test_release_without_bind_is_noop(self, vfio_tree: Path):
        io = self._io()
        VfioBinding(self._device(vfio_tree), io=io).release()
        assert io.calls == []


class TestSysfsDriverIOPaths:
    def test_real_sysfs_paths(self, vfio_tree: Path):
        io = SysfsDriverIO(root=vfio_tree)
        base = vfio_tree / "sys" / "bus" / "pci"
        (base / "drivers" / "vfio-pci").mkdir(parents=True, exist_ok=True)
        assert io.current_driver(GPU_ID) == "nvidia"
        io.set_driver_override(GPU_ID, "vfio-pci")
        io.unbind(GPU_ID, "nvidia")
        io.bind(GPU_ID, "vfio-pci")
        base = vfio_tree / "sys" / "bus" / "pci"
        assert (base / "devices" / GPU_ID / "driver_override").read_text().strip() == "vfio-pci"
        assert (base / "devices" / GPU_ID / "driver" / "unbind").read_text().strip() == GPU_ID
        assert (base / "drivers" / "vfio-pci" / "bind").read_text().strip() == GPU_ID
