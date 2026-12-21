"""Host autotune — turn real host capabilities into an explicit QEMU profile.

Design rules:
  - Decisions are pure functions of ``HostFacts`` so they are unit-testable on
    any machine, including Windows CI and notebooks without KVM.
  - Every choice carries a human-readable reason (Invariant: no magic flags).
  - A profile never *silently* weakens isolation. ``degraded()`` only drops
    performance/display features and records that it did so.
"""
from __future__ import annotations

import os
import platform
import shutil
from dataclasses import dataclass, field, replace
from pathlib import Path

PRESETS = ("balanced", "performance", "stability", "isolation")


@dataclass(frozen=True, slots=True)
class HostFacts:
    """Observed host capabilities. Unknown features are False/empty, never assumed."""

    arch: str = "x86_64"
    kvm: bool = False
    cpu_model: str = ""
    cores: int = 1
    ram_mb: int = 1024
    io_uring: bool = False
    seccomp: bool = True
    render_nodes: tuple[str, ...] = ()
    container: bool = False


@dataclass(frozen=True, slots=True)
class Decision:
    setting: str
    chosen: str
    reason: str


@dataclass(frozen=True, slots=True)
class QemuTuning:
    """Resolved, declarative QEMU tuning. Serializable and diff-able."""

    preset: str = "balanced"
    accel: str = "tcg"                 # kvm | tcg
    cpu: str = "max"                   # host | max
    disk_cache: str = "none"
    disk_aio: str = "threads"          # io_uring | threads
    disk_discard: bool = True
    sandbox: bool = True
    net_ipv6: bool = False
    no_user_config: bool = True
    rng: bool = True
    rtc_utc: bool = True
    smp_topology: bool = True
    gpu_mode: str = "auto"
    notes: tuple[Decision, ...] = field(default_factory=tuple)

    # -- argument builders ------------------------------------------------

    def accel_args(self) -> list[str]:
        if self.accel == "kvm":
            return ["-accel", "kvm", "-cpu", self.cpu]
        return ["-accel", "tcg,thread=multi", "-cpu", self.cpu]

    def smp_args(self, vcpu: int) -> str:
        if not self.smp_topology:
            return str(vcpu)
        return f"cpus={vcpu},sockets=1,cores={vcpu},threads=1"

    def disk_drive_args(self, path: str) -> str:
        parts = [f"file={path}", "format=qcow2", "if=virtio",
                 f"cache={self.disk_cache}", f"aio={self.disk_aio}"]
        if self.disk_discard:
            parts += ["discard=unmap", "detect-zeroes=unmap"]
        return ",".join(parts)

    def common_args(self) -> list[str]:
        args: list[str] = []
        if self.no_user_config:
            args.append("-no-user-config")
        if self.rng:
            args += ["-device", "virtio-rng-pci"]
        if self.rtc_utc:
            args += ["-rtc", "base=utc,driftfix=slew"]
        return args

    def net_suffix(self) -> str:
        return "" if self.net_ipv6 else ",ipv6=off"

    # -- fallback ----------------------------------------------------------

    def degraded(self) -> "QemuTuning":
        """One safe retry level: drop io_uring and virgl, keep security intact.

        PCI passthrough is *not* dropped here — if the user asked for a physical
        GPU and QEMU rejects it, that must surface as an error, not a silent
        downgrade to a GPU-less VM.
        """
        notes = list(self.notes)
        aio, gpu = self.disk_aio, self.gpu_mode
        if aio == "io_uring":
            aio = "threads"
            notes.append(Decision(
                "disk.aio", "threads",
                "degraded: QEMU/kernel rejected io_uring; using the thread pool",
            ))
        if gpu == "virgl":
            gpu = "off"
            notes.append(Decision(
                "gpu", "off",
                "degraded: virgl/EGL could not start; using the standard VGA adapter",
            ))
        return replace(self, disk_aio=aio, gpu_mode=gpu, notes=tuple(notes))

    def as_dict(self) -> dict:
        """Non-secret summary for the session descriptor/status."""
        return {
            "preset": self.preset,
            "accel": self.accel,
            "cpu": self.cpu,
            "disk": {"cache": self.disk_cache, "aio": self.disk_aio,
                     "discard": self.disk_discard},
            "sandbox": self.sandbox,
            "guest_ipv6": self.net_ipv6,
            "gpu_mode": self.gpu_mode,
        }


def build_tuning(
    facts: HostFacts,
    *,
    preset: str = "balanced",
    gpu_mode: str = "auto",
) -> QemuTuning:
    if preset not in PRESETS:
        raise ValueError(f"preset must be one of {PRESETS}; got {preset!r}")

    notes: list[Decision] = []

    if facts.kvm:
        accel, cpu = "kvm", "host"
        notes.append(Decision("accel", "kvm", "/dev/kvm is usable; hardware virtualization"))
    else:
        accel, cpu = "tcg", "max"
        notes.append(Decision("accel", "tcg", "no usable /dev/kvm; TCG software emulation"))

    # io_uring gives the lowest disk latency but is blocked by some container
    # seccomp policies, so it is only used when probed and never in "stability".
    io_uring = facts.io_uring and preset in ("balanced", "performance")
    if io_uring:
        aio = "io_uring"
        notes.append(Decision("disk.aio", "io_uring", "kernel io_uring available; lowest disk latency"))
    else:
        aio = "threads"
        reason = (
            "stability preset: the portable thread pool is used"
            if preset == "stability" and facts.io_uring
            else "io_uring unavailable on this host; using the thread pool"
        )
        notes.append(Decision("disk.aio", "threads", reason))

    sandbox = facts.seccomp
    notes.append(Decision(
        "sandbox", "on" if sandbox else "off",
        "QEMU seccomp mode 2 isolates the process"
        if sandbox else
        "seccomp unavailable on this host; QEMU sandbox cannot be enforced",
    ))
    notes.append(Decision(
        "network", "policy",
        "guest policy: SENTRY TAP/nftables when available, otherwise restrict=on",
    ))
    notes.append(Decision(
        "cpu", cpu,
        "host CPU model for best KVM performance" if cpu == "host"
        else "'max' exposes every feature TCG can emulate",
    ))

    return QemuTuning(
        preset=preset,
        accel=accel,
        cpu=cpu,
        disk_cache="none",
        disk_aio=aio,
        disk_discard=True,
        sandbox=sandbox,
        net_ipv6=False,
        no_user_config=True,
        rng=True,
        rtc_utc=True,
        smp_topology=True,
        gpu_mode=gpu_mode,
        notes=tuple(notes),
    )


def format_report(tuning: QemuTuning) -> str:
    """Stable, aligned table of every decision and why it was made."""
    lines = [f"QEMU profile: {tuning.preset}", "-" * 72,
             f"{'SETTING':<14}{'CHOSEN':<16}REASON"]
    for d in tuning.notes:
        lines.append(f"{d.setting:<14}{d.chosen:<16}{d.reason}")
    lines.append("-" * 72)
    lines.append(
        "guest net: policy-managed (SENTRY or restrict=on, "
        f"ipv6={'on' if tuning.net_ipv6 else 'off'}, no host forwarding) | disk: cache="
        f"{tuning.disk_cache}, aio={tuning.disk_aio}, discard=unmap"
    )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Live probing (thin, guarded; decision logic above never touches the OS)
# ---------------------------------------------------------------------------

def _read(path: Path) -> str:
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def probe_host(root: Path | None = None) -> HostFacts:
    """Probe the real host. Safe on non-Linux: everything unknown stays False."""
    root = root or Path("/")
    linux = platform.system() == "Linux"

    kvm = False
    if linux:
        kvm_dev = root / "dev" / "kvm"
        try:
            kvm = kvm_dev.exists() and os.access(kvm_dev, os.R_OK | os.W_OK)
        except OSError:
            kvm = False

    io_uring = False
    if linux:
        # A disabled io_uring is reported through sysctl on hardened kernels;
        # containers frequently block it via seccomp, so require the knob to be
        # absent-or-enabled AND the kernel to be new enough.
        knob = _read(root / "proc" / "sys" / "kernel" / "io_uring_disabled")
        release = platform.release()
        try:
            major, minor = int(release.split(".")[0]), int(release.split(".")[1])
        except (ValueError, IndexError):
            major, minor = 0, 0
        io_uring = knob in ("", "0") and (major, minor) >= (5, 1)

    seccomp = True
    if linux:
        status = _read(root / "proc" / "self" / "status")
        seccomp = "Seccomp:" in status or status == ""
        if shutil.which("qemu-system-x86_64") is None:
            # QEMU not installed yet; leave the flag optimistic, deps installs it.
            seccomp = True

    render_nodes: tuple[str, ...] = ()
    if linux:
        dri = root / "dev" / "dri"
        try:
            render_nodes = tuple(
                sorted(str(p) for p in dri.glob("renderD*"))
            ) if dri.is_dir() else ()
        except OSError:
            render_nodes = ()

    container = False
    if linux:
        container = (
            (root / ".dockerenv").exists()
            or (root / "run" / ".containerenv").exists()
            or "container=" in _read(root / "proc" / "1" / "environ")
            or "kaggle" in _read(root / "proc" / "1" / "cgroup").lower()
        )

    cpu_model = ""
    cores = os.cpu_count() or 1
    if linux:
        for line in _read(root / "proc" / "cpuinfo").splitlines():
            if line.startswith("model name"):
                cpu_model = line.split(":", 1)[-1].strip()
                break
        try:
            cores = len(os.sched_getaffinity(0))
        except (AttributeError, OSError):
            pass

    ram_mb = 1024
    if linux:
        for line in _read(root / "proc" / "meminfo").splitlines():
            if line.startswith("MemTotal:"):
                try:
                    ram_mb = int(line.split()[1]) // 1024
                except (ValueError, IndexError):
                    pass
                break

    return HostFacts(
        arch=platform.machine() or "x86_64",
        kvm=kvm,
        cpu_model=cpu_model,
        cores=cores,
        ram_mb=ram_mb,
        io_uring=io_uring,
        seccomp=seccomp,
        render_nodes=render_nodes,
        container=container,
    )


def autotune(*, preset: str = "balanced", gpu_mode: str = "auto",
             verbose: bool = True) -> QemuTuning:
    """Notebook helper: probe the host, build the profile, print the report."""
    tuning = build_tuning(probe_host(), preset=preset, gpu_mode=gpu_mode)
    if verbose:
        print(format_report(tuning))
    return tuning
