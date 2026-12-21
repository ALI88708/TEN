"""Read actual cgroup/kernel limits. No hardcoded constants (Invariant I2)."""
from __future__ import annotations

import math
import os
import platform
import shutil
from collections.abc import Callable

from tek_core.capabilities import CapabilityLevel, Feature, ProviderCapabilities
from .qemu import has_kvm as _usable_kvm


def _read(path: str, default: str | None = None) -> str | None:
    try:
        return open(path).read().strip()
    except OSError:
        return default


def cpu_count() -> int:
    """Effective vCPU count from affinity + cgroup quota."""
    try:
        affinity = len(os.sched_getaffinity(0))
    except AttributeError:
        affinity = os.cpu_count() or 1

    # cgroup v2
    v2 = _read("/sys/fs/cgroup/cpu.max")
    if v2 and not v2.startswith("max"):
        try:
            quota_s, period_s = v2.split()
            cgroup = math.ceil(int(quota_s) / int(period_s))
            return min(affinity, cgroup)
        except (ValueError, ZeroDivisionError):
            pass

    # cgroup v1
    quota = _read("/sys/fs/cgroup/cpu/cpu.cfs_quota_us")
    period = _read("/sys/fs/cgroup/cpu/cpu.cfs_period_us")
    if quota and period and quota != "-1":
        try:
            cgroup = math.ceil(int(quota) / int(period))
            return min(affinity, cgroup)
        except (ValueError, ZeroDivisionError):
            pass

    return affinity


def ram_bytes() -> int:
    """Available RAM in bytes from cgroup + /proc/meminfo."""
    cgroup_limit = 2**62  # effectively unlimited

    v2 = _read("/sys/fs/cgroup/memory.max")
    if v2 and v2 != "max":
        try:
            cgroup_limit = int(v2)
        except ValueError:
            pass
    else:
        v1 = _read("/sys/fs/cgroup/memory/memory.limit_in_bytes")
        if v1:
            try:
                cgroup_limit = int(v1)
            except ValueError:
                pass

    available = 0
    for line in (_read("/proc/meminfo") or "").splitlines():
        if line.startswith("MemAvailable:"):
            available = int(line.split()[1]) * 1024
            break

    return min(cgroup_limit, available) if available else cgroup_limit


def disk_free_bytes(path: str | None = None) -> int:
    """Free bytes on the writable scratch partition.

    Providers are probed, never assumed: an explicit path, then the generic
    scratch candidates (TEN_SCRATCH, TMPDIR, system temp) resolved by
    :mod:`tek_runtime.paths` — so any Jupyter host gets a truthful answer
    without provider-specific code.
    """
    from .paths import scratch_candidates

    candidates = [path, *scratch_candidates()]
    for p in candidates:
        if p and os.path.isdir(p):
            try:
                return shutil.disk_usage(p).free
            except OSError:
                continue
    return 0


def has_kvm() -> bool:
    return _usable_kvm()


def isolation_capabilities(*, system: str | None = None, exists: Callable[[str], bool] = os.path.exists) -> dict[str, str]:
    """Observe kernel isolation interfaces without assuming provider support."""
    system = system or platform.system()
    if system != "Linux":
        return {"namespaces": "unknown", "cgroups": "unknown", "seccomp": "unknown"}
    return {
        "namespaces": "available" if exists("/proc/self/ns") else "unavailable",
        "cgroups": "available" if exists("/sys/fs/cgroup") else "unavailable",
        "seccomp": "available" if exists("/proc/sys/kernel/seccomp/actions_avail") else "unavailable",
    }


def summary() -> dict:
    cpu = cpu_count()
    ram = ram_bytes()
    disk = disk_free_bytes()
    kvm = has_kvm()
    return {
        "cpu": cpu,
        "ram_bytes": ram,
        "disk_free_bytes": disk,
        "has_kvm": kvm,
    }


def _sentry_capabilities() -> dict:
    from .sentry.capabilities import detect_capabilities

    return detect_capabilities().as_dict()


def environment_capabilities(
    *,
    provider_id: str = "runtime",
    display_name: str = "Current runtime environment",
    facts: dict | None = None,
    which: Callable[[str], str | None] | None = None,
    kvm_check: Callable[[], bool] | None = None,
    root: bool | None = None,
    system: str | None = None,
    architecture: str | None = None,
    isolation: dict[str, str] | None = None,
    security_profile: dict | None = None,
    sentry: dict | None = None,
    port_probe: Callable[[], bool] | None = None,
) -> ProviderCapabilities:
    """Inspect this environment without inferring support from a provider name.

    Optional probes keep the function deterministic in tests. Network and
    persistence remain unknown until a real connectivity/storage check proves
    them; QEMU absence is a current limitation, not a promise that apt works.
    """
    facts = facts or summary()
    which = which or shutil.which
    system = system or platform.system() or "unknown"
    architecture = architecture or platform.machine() or "unknown"
    isolation = isolation if isolation is not None else isolation_capabilities(system=system)
    if root is None and hasattr(os, "geteuid"):
        root = os.geteuid() == 0
    kvm = bool(kvm_check()) if kvm_check is not None else bool(facts.get("has_kvm", False))
    tool_names = ("qemu-system-x86_64", "qemu-img", "websockify", "cloudflared", "ssh")
    tools = {name: path for name in tool_names if (path := which(name))}
    qemu_available = "qemu-system-x86_64" in tools
    qemu_level = CapabilityLevel.AVAILABLE if qemu_available else CapabilityLevel.UNAVAILABLE
    root_level = (
        CapabilityLevel.UNKNOWN if root is None
        else CapabilityLevel.AVAILABLE if root else CapabilityLevel.UNAVAILABLE
    )
    limitations = []
    if not qemu_available:
        limitations.append("qemu-system-x86_64 is not currently installed or on PATH.")
    if not kvm:
        limitations.append("KVM is unavailable; TCG can be used when QEMU is available.")

    # --- provider-neutral environment observations (never name-inferred) ---
    if port_probe is None:
        port_probe = _localhost_ports_available
    try:
        ports_ok = bool(port_probe())
    except Exception:
        ports_ok = False

    managers = {
        name: path
        for name in ("apt-get", "dnf", "yum", "apk", "pip", "pip3")
        if (path := which(name))
    }
    system_managers = [n for n in ("apt-get", "dnf", "yum", "apk") if n in managers]
    if system_managers and root:
        package_level = CapabilityLevel.AVAILABLE
    elif system_managers:
        package_level = CapabilityLevel.DEGRADED  # present, needs root
    elif managers:
        package_level = CapabilityLevel.MANUAL  # pip-only
    else:
        package_level = CapabilityLevel.UNKNOWN

    temp_level = (
        CapabilityLevel.AVAILABLE
        if int(facts.get("disk_free_bytes", 0) or 0) > 0
        else CapabilityLevel.UNAVAILABLE
    )
    ports_level = CapabilityLevel.AVAILABLE if ports_ok else CapabilityLevel.UNAVAILABLE
    background_level = (
        CapabilityLevel.AVAILABLE if os.name == "posix" else CapabilityLevel.UNKNOWN
    )
    return ProviderCapabilities(
        provider_id=provider_id,
        display_name=display_name,
        execution_method="current-process",
        resources={
            "cpu": int(facts["cpu"]),
            "ram_bytes": int(facts["ram_bytes"]),
            "disk_free_bytes": int(facts["disk_free_bytes"]),
        },
        features={
            Feature.QEMU: qemu_level,
            Feature.TCG: qemu_level,
            Feature.KVM: CapabilityLevel.AVAILABLE if kvm else CapabilityLevel.UNAVAILABLE,
            Feature.ROOT: root_level,
            # A tunnel binary is not evidence of a working tunnel or egress.
            Feature.TUNNEL: CapabilityLevel.UNKNOWN,
            Feature.OUTBOUND_NETWORK: CapabilityLevel.UNKNOWN,
            Feature.PERSISTENT_STORAGE: CapabilityLevel.UNKNOWN,
            Feature.TEMP_STORAGE: temp_level,
            Feature.PORTS: ports_level,
            Feature.PACKAGE_INSTALL: package_level,
            Feature.BACKGROUND_PROCESSES: background_level,
            # Only a provider adapter can assert these; unknown until it does.
            Feature.SESSION_PERSISTENCE: CapabilityLevel.UNKNOWN,
            Feature.SECRET_STORAGE: CapabilityLevel.UNKNOWN,
        },
        details={
            "tools": tools,
            "platform": {"os": system, "architecture": architecture},
            "isolation": isolation,
            "security_profile": security_profile or {
                "network": "unknown",
                "qemu_sandbox": {"requested": None, "accepted_by_qemu": None},
            },
            "sentry": sentry if sentry is not None else _sentry_capabilities(),
            "virtualization": {"mode": "kvm" if kvm else "tcg" if qemu_available else "unavailable"},
            "storage": {
                "persistent": None,
                "note": "Persistence is unverified; scratch files are temporary unless exported.",
            },
            "package_install": {
                "managers": managers,
                "system_managers": system_managers,
                "root": root,
            },
            "ports": {"localhost_bind": ports_ok},
            "session_persistence": {
                "value": None,
                "note": "Unknown until a provider adapter reports the host lifecycle.",
            },
            "secret_storage": {
                "value": None,
                "note": "Runtime store kind is reported by host_diagnostics()/secret_store.",
            },
        },
        limitations=tuple(limitations),
    )


def _localhost_ports_available() -> bool:
    """Can this process bind a localhost TCP port? (offline-safe probe)."""
    import socket

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
        return True
    except OSError:
        return False


def identify_host(env: dict | None = None) -> dict:
    """Identify well-known notebook hosts from environment markers only.

    Identification is informational: no TEN behaviour branches on the result.
    Unknown hosts report ``"jupyter"`` — the generic case TEN targets.
    """
    environ = os.environ if env is None else env
    markers = {
        "kaggle": bool(environ.get("KAGGLE_KERNEL_RUN_TYPE")),
        "colab": bool(environ.get("COLAB_RELEASE_TAG")),
        "binder": bool(environ.get("BINDER_REPO_DIR")),
        "sagemaker": bool(environ.get("SAGEMAKER_SECURITY_GROUP_IDS")),
    }
    known = [name for name, present in markers.items() if present]
    return {
        "host": known[0] if len(known) == 1 else ("mixed" if known else "jupyter"),
        "markers": {name: present for name, present in markers.items() if present},
        "note": "Marker-based identification only; capabilities are probed, not inferred.",
    }


def _cgroup_report() -> dict:
    """cgroup v1/v2 observation with fallbacks (never assumes a layout)."""
    version = "unknown"
    if os.path.exists("/sys/fs/cgroup/cgroup.controllers"):
        version = "v2"
    elif os.path.isdir("/sys/fs/cgroup/cpu") or os.path.isdir("/sys/fs/cgroup/memory"):
        version = "v1"
    elif not os.path.isdir("/sys/fs/cgroup"):
        version = "absent"

    cpu_max = _read("/sys/fs/cgroup/cpu.max")
    quota_v1 = _read("/sys/fs/cgroup/cpu/cpu.cfs_quota_us")
    period_v1 = _read("/sys/fs/cgroup/cpu/cpu.cfs_period_us")
    return {
        "version": version,
        "cpu_max_v2": cpu_max,
        "cpu_quota_v1": quota_v1,
        "cpu_period_v1": period_v1,
        "memory_max_v2": _read("/sys/fs/cgroup/memory.max"),
        "memory_limit_v1": _read("/sys/fs/cgroup/memory/memory.limit_in_bytes"),
    }


_QEMU_SYSTEM_BINARIES = (
    "qemu-system-x86_64",
    "qemu-system-aarch64",
    "qemu-system-arm",
    "qemu-system-riscv64",
    "qemu-system-ppc64",
    "qemu-system-s390x",
    "qemu-system-i386",
    "qemu-system-mips64el",
)


def _qemu_report(which=None) -> dict:
    which = which or shutil.which
    found = {name: path for name in _QEMU_SYSTEM_BINARIES if (path := which(name))}
    version = None
    primary = found.get("qemu-system-x86_64") or (next(iter(found.values())) if found else None)
    if primary:
        try:
            import subprocess

            out = subprocess.run(
                [primary, "--version"], capture_output=True, text=True, timeout=10
            )
            first = (out.stdout or out.stderr or "").splitlines()
            version = first[0] if first else None
        except (OSError, subprocess.TimeoutExpired, IndexError):
            version = None
    return {
        "installed": bool(found),
        "version": version,
        "system_binaries": sorted(found),
        "architectures": sorted(name.removeprefix("qemu-system-") for name in found),
    }


def _meminfo_bytes(field: str) -> int | None:
    raw = _read("/proc/meminfo") if platform.system() == "Linux" else None
    if not raw:
        return None
    for line in raw.splitlines():
        if line.startswith(field + ":"):
            try:
                return int(line.split()[1]) * 1024
            except (IndexError, ValueError):
                return None
    return None


def host_diagnostics(*, which=None, env: dict | None = None) -> dict:
    """Full provider-neutral host report for TEN HOST DIAGNOSTICS.

    Observation only: every value is probed on this host right now; unknowns
    stay ``unknown``. Offline-safe (no network probes) and provider-name-free
    (no provider paths). The notebook bootstrap cell runs this once TEN is
    installed and an equivalent stdlib-only probe before installation.
    """
    from .paths import export_dir, scratch_dir

    environ = os.environ if env is None else env
    system = platform.system()
    scratch = scratch_dir(environ)
    try:
        scratch_free = shutil.disk_usage(scratch).free if os.path.isdir(scratch) else 0
    except OSError:
        scratch_free = 0

    affinity = None
    try:
        affinity = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        affinity = os.cpu_count()

    model = None
    if system == "Linux":
        try:
            with open("/proc/cpuinfo") as handle:
                for line in handle:
                    if line.startswith("model name"):
                        model = line.split(":", 1)[1].strip()
                        break
        except OSError:
            model = None

    root = None
    if hasattr(os, "geteuid"):
        root = os.geteuid() == 0

    from .secret_store import discover_store

    try:
        store_kind = discover_store(env=environ).capabilities.kind
    except Exception:
        store_kind = "unknown"

    return {
        "title": "TEN HOST DIAGNOSTICS",
        "host": {
            "system": system,
            "release": platform.release(),
            "machine": platform.machine(),
            "python": platform.python_version(),
            "identification": identify_host(environ),
        },
        "cpu": {
            "count": cpu_count(),
            "affinity": affinity,
            "model": model,
            "cgroup": _cgroup_report(),
        },
        "ram": {
            "total_bytes": _meminfo_bytes("MemTotal"),
            "available_bytes": _meminfo_bytes("MemAvailable"),
            "effective_bytes": ram_bytes(),
            "cgroup": _cgroup_report(),
        },
        "disk": {
            "scratch": scratch,
            "scratch_free_bytes": scratch_free,
            "export_dir": export_dir(environ),
            "note": "Scratch is temporary; exports go to the user-retrievable directory.",
        },
        "kvm": has_kvm(),
        "qemu": _qemu_report(which),
        "virtualization": isolation_capabilities(system=system),
        "root": root,
        "package_install": {
            "managers": {
                name: path
                for name in ("apt-get", "dnf", "yum", "apk", "pip", "pip3")
                if (path := (which or shutil.which)(name))
            },
            "root": root,
        },
        "network": {
            "localhost_ports": _localhost_ports_available(),
            "outbound": "unknown (not probed — offline-safe diagnostics)",
            "inbound": "unknown (not probed — offline-safe diagnostics)",
        },
        "background_processes": "available" if os.name == "posix" else "unknown",
        "secret_storage": {"kind": store_kind},
        "note": (
            "Observations only. Provider adapters may add lifecycle, "
            "persistence and connectivity facts through ProviderCapabilities."
        ),
    }


def format_host_diagnostics(report: dict) -> str:
    """Render :func:`host_diagnostics` as aligned text for notebook output."""
    host = report["host"]
    ident = host["identification"]
    cpu = report["cpu"]
    ram = report["ram"]
    disk = report["disk"]
    qemu = report["qemu"]
    pkg = report["package_install"]
    lines = [
        "=" * 60,
        f'{report["title"]} ({ident.get("host", "jupyter")})',
        "=" * 60,
        f'Platform         : {host["system"]} {host["release"]} ({host["machine"]})',
        f'Python           : {host["python"]}',
        f'CPU count        : {cpu["count"]} (affinity {cpu["affinity"]})',
        f'CPU model        : {(cpu.get("model") or "unknown")[:60]}',
        f'cgroup           : {cpu["cgroup"].get("version")}',
        f'RAM total        : {ram.get("total_bytes")}',
        f'RAM available    : {ram.get("available_bytes")}',
        f'RAM effective    : {ram.get("effective_bytes")}',
        f'Scratch          : {disk["scratch"]} ({disk["scratch_free_bytes"]} free)',
        f'Export dir       : {disk["export_dir"]}',
        f'KVM              : {report["kvm"]}',
        f'QEMU             : {"yes — " + str(qemu.get("version")) if qemu.get("installed") else "NOT INSTALLED"}',
        f'QEMU arches      : {", ".join(qemu.get("architectures") or []) or "none"}',
        f'Isolation        : {report["virtualization"]}',
        f'Root             : {report["root"]}',
        f'Package install  : {sorted(pkg.get("managers") or []) or "none"}',
        f'Localhost ports  : {report["network"]["localhost_ports"]}',
        f'Background procs : {report["background_processes"]}',
        f'Secret storage   : {report["secret_storage"]["kind"]}',
        "-" * 60,
        report["note"],
        "=" * 60,
    ]
    return "\n".join(lines)
