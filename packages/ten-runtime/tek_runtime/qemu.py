"""QEMU lifecycle — generic, OS-agnostic VM manager.

Design:
  - Accepts explicit vcpu/ram/firmware/machine/boot_order/extra_args.
  - No hard-coded OS assumptions.
  - Supports BIOS (default) and UEFI (requires OVMF).
  - VNC discovery: uses `:0,to=10` so QEMU auto-selects a free port in 5900-5910.
  - Stop escalation: system_powerdown → SIGTERM → SIGKILL.
  - Log file: stdout/stderr → _QEMU_LOG (never to notebook output).
  - VNC password: set via monitor, never logged.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import tempfile
import time
from typing import IO

from .procs import pids_by_name
from .secret_store import sanitized_child_env
from . import tpm as _tpm

# QMP (JSON) control socket. start() puts it inside a private 0700 directory so
# other local users cannot connect to it.
_MON_SOCK = "/tmp/tek-qemu-qmp.sock"
_MON_DIR: str | None = None
_QEMU_LOG  = os.path.join(tempfile.gettempdir(), "tek-qemu.log")
_VNC_BASE  = 5900          # VNC display :0 = port 5900

_proc:   subprocess.Popen | None = None
_log_fd: IO[str]           | None = None
_acceleration: str | None = None


def has_kvm() -> bool:
    """True only when the KVM device exists and this process can use it."""
    return os.path.exists("/dev/kvm") and os.access("/dev/kvm", os.R_OK | os.W_OK)


def network_argv(network: str = "restricted", gateway=None) -> list[str]:
    """Explicit guest network boundary; no implicit QEMU default networking.

    SENTRY uses a TAP only while its isolation is verified. Otherwise it fails
    closed to restricted slirp, never to unrestricted ``user`` networking.
    """
    if network == "restricted":
        return ["-nic", "user,model=virtio,restrict=on"]
    if network == "user":
        return ["-nic", "user,model=virtio"]
    if network == "sentry":
        if gateway is not None and gateway.active:
            return gateway.qemu_argv()
        return ["-nic", "user,model=virtio,restrict=on"]
    if network == "none":
        return ["-nic", "none"]
    raise ValueError("network must be 'restricted', 'user', 'sentry', or 'none'")


def acceleration_argv(
    acceleration: str = "auto",
    *,
    kvm_available=None,
) -> list[str]:
    """Return accel/cpu arguments after checking the actual KVM device."""
    if acceleration not in ("auto", "kvm", "tcg"):
        raise ValueError("acceleration must be 'auto', 'kvm', or 'tcg'")
    available = bool(kvm_available()) if kvm_available is not None else has_kvm()
    selected = "kvm" if acceleration == "auto" and available else acceleration
    if selected == "auto":
        selected = "tcg"
    if selected == "kvm":
        if not available:
            raise RuntimeError("KVM was requested but /dev/kvm is unavailable; use 'auto' or 'tcg'.")
        return ["-accel", "kvm", "-cpu", "host"]
    return ["-accel", "tcg,thread=multi", "-cpu", "max"]


def tpm_argv(socket_path: str) -> list[str]:
    """QEMU's TPM 2.0 emulator device attached to a managed swtpm socket."""
    return [
        "-chardev", f"socket,id=chrtpm,path={socket_path}",
        "-tpmdev", "emulator,id=tpm0,chardev=chrtpm",
        "-device", "tpm-tis,tpmdev=tpm0",
    ]


# ======================================================================
# UEFI firmware discovery
# ======================================================================

_OVMF_PATHS = [
    "/usr/share/OVMF/OVMF_CODE.fd",
    "/usr/share/OVMF/OVMF_CODE_4M.fd",
    "/usr/share/ovmf/OVMF.fd",
    "/usr/share/edk2/ovmf/OVMF_CODE.fd",
    "/usr/share/edk2/ovmf/OVMF_CODE_4M.fd",
    "/usr/share/OVMF/x64/OVMF_CODE.fd",
]
_OVMF_SECURE_PATHS = [
    "/usr/share/OVMF/OVMF_CODE.secboot.fd",
    "/usr/share/OVMF/OVMF_CODE_4M.secboot.fd",
    "/usr/share/OVMF/OVMF_CODE.ms.fd",
    "/usr/share/edk2/ovmf/OVMF_CODE.secboot.fd",
    "/usr/share/edk2/x64/OVMF_CODE.secboot.fd",
]


def _find_ovmf(secure: bool = False) -> str | None:
    for p in _OVMF_SECURE_PATHS if secure else _OVMF_PATHS:
        if os.path.isfile(p):
            return p
    return None


class SecureBootUnavailable(RuntimeError):
    """The host has no Secure Boot OVMF build; plain UEFI may still work."""


def ensure_uefi_firmware(secure_boot: bool = False) -> str:
    """Return path to OVMF firmware, installing it if needed.

    Raises SecureBootUnavailable when Secure Boot firmware is missing (the
    caller may retry without Secure Boot) and RuntimeError when no UEFI
    firmware exists at all.
    """
    path = _find_ovmf(secure_boot)
    if path:
        return path
    # Try to install
    result = subprocess.run(
        ["apt-get", "-qq", "install", "-y", "ovmf"],
        capture_output=True, env={**os.environ, "DEBIAN_FRONTEND": "noninteractive"},
    )
    if result.returncode != 0:
        if secure_boot:
            raise SecureBootUnavailable(
                "Secure Boot OVMF firmware could not be installed. "
                "Install OVMF with Secure Boot support manually (apt-get install ovmf)."
            )
        raise RuntimeError(
            "UEFI firmware (OVMF) could not be installed. "
            "Install it manually: apt-get install ovmf"
        )
    path = _find_ovmf(secure_boot)
    if not path:
        if secure_boot:
            raise SecureBootUnavailable(
                "Secure Boot OVMF firmware was not found after installation. "
                f"Searched: {_OVMF_SECURE_PATHS}"
            )
        raise RuntimeError(
            "OVMF installed but firmware file not found. "
            f"Searched: {_OVMF_PATHS}"
        )
    return path


# ======================================================================
# Monitor helpers
# ======================================================================

class QmpError(RuntimeError):
    """A QMP command failed, timed out, or the socket is unusable."""


def _qmp(execute: str, arguments: dict | None = None, timeout: float = 5.0):
    """Run one QMP command on a fresh connection and return its `return` value."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(_MON_SOCK)
        f = s.makefile("rw", encoding="utf-8", newline="\n")

        def send(cmd: dict) -> None:
            f.write(json.dumps(cmd) + "\n")
            f.flush()

        def reply():
            while True:
                line = f.readline()
                if not line:
                    raise QmpError(f"QMP connection closed during {execute!r}")
                msg = json.loads(line)
                if "return" in msg:
                    return msg["return"]
                if "error" in msg:
                    raise QmpError(str(msg["error"].get("desc", "QMP error")))
                # otherwise: an asynchronous event, ignore it

        if "QMP" not in json.loads(f.readline() or "{}"):
            raise QmpError("unexpected QMP greeting")
        send({"execute": "qmp_capabilities"})
        reply()
        cmd: dict = {"execute": execute}
        if arguments:
            cmd["arguments"] = arguments
        send(cmd)
        return reply()
    except socket.timeout as exc:
        raise QmpError(f"QMP timeout during {execute!r}") from exc
    except (OSError, ValueError) as exc:
        raise QmpError(f"QMP communication error during {execute!r}: {exc}") from exc
    finally:
        s.close()


def _set_vnc_password(password: str) -> None:
    """Set the VNC password. The password never appears in any error message."""
    try:
        _qmp("set_password", {"protocol": "vnc", "password": password})
    except QmpError as exc:
        raise RuntimeError(
            "QEMU did not accept the VNC password: " + str(exc).replace(password, "<redacted>")
        ) from None


def get_vnc_port() -> int | None:
    """The VNC port QEMU actually bound (query-vnc). None if it cannot be determined."""
    try:
        info = _qmp("query-vnc")
    except QmpError:
        return None
    service = str(info.get("service", ""))
    return int(service) if info.get("enabled") and service.isdigit() else None


def wait_vnc_ready(port: int, timeout: float = 15.0) -> None:
    """Block until a real VNC server answers on `port` (RFB banner), else raise."""
    deadline = time.time() + timeout
    last = "no connection"
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1.0) as s:
                s.settimeout(1.0)
                banner = s.recv(12)
                if banner.startswith(b"RFB "):
                    return
                last = f"unexpected banner {banner[:12]!r}"
        except OSError as exc:
            last = str(exc)
        time.sleep(0.3)
    raise RuntimeError(f"No VNC server answered on 127.0.0.1:{port} ({last}).")


def foreign_qemu_pids() -> list[int]:
    """PIDs of qemu-system-x86_64 processes that this module did not start."""
    mine = _proc.pid if _proc is not None else None
    return [p for p in pids_by_name("qemu-system-x86_64") if p != mine]


def _read_log_tail(n: int = 20) -> str:
    try:
        return "".join(open(_QEMU_LOG).readlines()[-n:])
    except OSError:
        return ""


# ======================================================================
# Start
# ======================================================================

def start(
    iso_path:   str,
    vcpu:       int,
    ram_mb:     int,
    vnc_password: str,
    *,
    disk_path:    str | None = None,
    machine:      str        = "pc",
    boot_order:   str        = "d",
    firmware:     str        = "bios",
    extra_args:   list[str] | None = None,
    acceleration: str        = "auto",
    tpm:          bool       = False,
    secure_boot:  bool       = False,
    network:      str        = "restricted",
    gateway=None,
    sandbox:      bool       = True,
    tuning=None,
    gpu_args:     list[str] | None = None,
) -> None:
    """Start QEMU as a tracked child process.

    Parameters
    ----------
    iso_path      Path to the CD-ROM ISO.
    vcpu          Virtual CPU count.
    ram_mb        Guest RAM in MB.
    vnc_password  Derived from session secret — never logged.
    disk_path     Optional QCOW2 persistent disk.
    machine       "pc" (i440FX) or "q35" (ICH9/Windows).
    boot_order    QEMU -boot argument ("d", "c", "dc", ...).
    firmware      "bios" or "uefi".
    extra_args    Additional raw QEMU arguments.
    tuning        Optional ``tuning.QemuTuning`` autotune profile. When omitted
                  the legacy argument layout is used unchanged.
    gpu_args      Managed GPU arguments produced by ``gpu.resolve_gpu``. These
                  are the only way host PCI devices enter the command line;
                  ``extra_args`` rejects vfio devices by design.
    """
    global _proc, _log_fd, _acceleration

    if _proc is not None and _proc.poll() is None:
        raise RuntimeError("QEMU is already running. Call stop() first.")

    foreign = foreign_qemu_pids()
    if foreign:
        raise RuntimeError(
            f"Another qemu-system-x86_64 process is already running (PID {foreign[0]}) "
            "and was not started by this session (orphan from an earlier run?). "
            "TEN will not kill processes it does not own. "
            "Stop it yourself (e.g. !pkill -x qemu-system-x86_64) and retry."
        )

    global _MON_SOCK, _MON_DIR
    _cleanup_socket()
    _MON_DIR = tempfile.mkdtemp(prefix="tek-qmp-")          # mode 0700
    _MON_SOCK = os.path.join(_MON_DIR, "qmp.sock")

    accel_args = tuning.accel_args() if tuning is not None else acceleration_argv(acceleration)
    _acceleration = accel_args[1].split(",", 1)[0]
    net_args = network_argv(network, gateway)
    if tuning is not None and network in ("restricted", "user"):
        net_args[-1] += tuning.net_suffix()
    # A managed GPU profile may replace the emulated VGA (primary passthrough or
    # virgl); otherwise the standard adapter stays for VNC.
    vga_args = [] if (gpu_args and "-vga" in gpu_args) else ["-vga", "std"]
    cmd = [
        "qemu-system-x86_64",
        *accel_args,
        "-machine", machine,
        "-smp",     tuning.smp_args(vcpu) if tuning is not None else str(vcpu),
        "-m",       str(ram_mb),
        *vga_args,
        "-vnc",     "127.0.0.1:0,to=10,password=on",
        "-qmp",     f"unix:{_MON_SOCK},server=on,wait=off",
        *net_args,
    ]
    if tuning is not None:
        cmd += tuning.common_args()
    if sandbox and (tuning is None or tuning.sandbox):
        cmd += [
            "-sandbox",
            "on,obsolete=deny,elevateprivileges=deny,spawn=deny,resourcecontrol=deny",
        ]

    if secure_boot and firmware != "uefi":
        raise ValueError("Secure Boot requires firmware='uefi'.")

    # Firmware
    if firmware == "uefi":
        ovmf = ensure_uefi_firmware(secure_boot=secure_boot)
        cmd += ["-drive", f"if=pflash,format=raw,unit=0,readonly=on,file={ovmf}"]

    if tpm:
        cmd += tpm_argv(_tpm.start())

    # CD-ROM + boot
    if iso_path:
        cmd += ["-cdrom", iso_path, "-boot", boot_order]

    # Persistent disk
    if disk_path:
        if tuning is not None:
            cmd += ["-drive", tuning.disk_drive_args(disk_path)]
        else:
            cmd += ["-drive", f"file={disk_path},format=qcow2,if=virtio"]

    # Managed GPU configuration (vfio passthrough or virgl), never from raw args.
    if gpu_args:
        cmd += gpu_args

    # Extra OS-specific args
    if extra_args:
        cmd += extra_args

    _log_fd = open(_QEMU_LOG, "w")
    try:
        _proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=_log_fd,
            stderr=_log_fd,
            env=sanitized_child_env(),
        )
    except Exception:
        _log_fd.close()
        _log_fd = None
        _tpm.stop()
        raise

    # Wait for monitor socket
    for _ in range(40):
        if os.path.exists(_MON_SOCK):
            break
        if _proc.poll() is not None:
            tail = _read_log_tail()
            _cleanup_all()
            raise RuntimeError(
                f"QEMU exited (code {_proc.returncode}).\n{tail}"
            )
        time.sleep(0.5)
    else:
        _force_kill("monitor socket never appeared")
        raise RuntimeError("QEMU monitor socket did not appear within 20 s.")

    try:
        _set_vnc_password(vnc_password)
    except Exception:
        _force_kill("VNC password setup failed")
        raise


# ======================================================================
# Status helpers
# ======================================================================

def pid() -> int | None:
    return _proc.pid if _proc else None


def status() -> str | None:
    """QEMU run state ("running", "paused", ...) or None if QMP is unreachable."""
    try:
        return str(_qmp("query-status").get("status"))
    except QmpError:
        return None


def is_alive() -> bool:
    if _proc is None or _proc.poll() is not None:
        return False
    return status() is not None


def process_alive() -> bool:
    """True while the QEMU process this module started exists, regardless
    of QMP responsiveness.

    Used as an extra safety guard: QMP can time out under heavy TCG load
    while the VM is very much alive, and operations that must never touch
    a running disk (export) need the process-level answer.
    """
    return _proc is not None and _proc.poll() is None


def screenshot(path: str) -> bool:
    try:
        _qmp("screendump", {"filename": path})
        return os.path.exists(path)
    except QmpError:
        return False


def current_acceleration() -> str | None:
    """The selected QEMU acceleration mode for this process's current VM."""
    return _acceleration


def reset() -> None:
    """Reset the running guest without destroying its QEMU process or disk."""
    try:
        _qmp("system_reset")
    except QmpError as exc:
        raise RuntimeError(f"Could not reset the guest VM: {exc}") from exc


# ======================================================================
# Stop with escalation
# ======================================================================

_POWERDOWN_WAIT_S = 15
_SIGTERM_WAIT_S   = 8
_SIGKILL_WAIT_S   = 5


def stop() -> None:
    global _proc
    if _proc is None:
        _cleanup_all()
        return
    try:
        _qmp("system_powerdown")
    except QmpError:
        pass
    if _wait_for_exit(_POWERDOWN_WAIT_S):
        _cleanup_all()
        return
    _safe_signal(_proc, signal.SIGTERM)
    if _wait_for_exit(_SIGTERM_WAIT_S):
        _cleanup_all()
        return
    _safe_signal(_proc, getattr(signal, "SIGKILL", signal.SIGTERM))
    if _wait_for_exit(_SIGKILL_WAIT_S):
        _cleanup_all()
        return
    # Never erase a still-live process or let callers report a clean stop.
    # Keeping _proc tracked allows an honest status and an explicit retry.
    raise RuntimeError(
        f"QEMU (PID {_proc.pid}) did not exit after SIGTERM/SIGKILL escalation. "
        "The guest may still be running; manual intervention is required."
    )


# ======================================================================
# Internal helpers
# ======================================================================

def _force_kill(reason: str) -> None:
    global _proc
    if _proc is None:
        return
    _safe_signal(_proc, getattr(signal, "SIGKILL", signal.SIGTERM))
    try:
        _proc.wait(timeout=5)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"QEMU could not be force-killed: {reason}") from exc
    print(f"WARNING: QEMU force-killed: {reason}")
    _cleanup_all()


def _wait_for_exit(seconds: float) -> bool:
    if _proc is None:
        return True
    try:
        _proc.wait(timeout=seconds)
        return True
    except subprocess.TimeoutExpired:
        return False


def _safe_signal(proc: subprocess.Popen, sig: signal.Signals) -> None:
    try:
        if proc.poll() is None:
            os.kill(proc.pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def _cleanup_all() -> None:
    global _proc, _log_fd
    if _log_fd is not None:
        try:
            _log_fd.close()
        except Exception:
            pass
        _log_fd = None
    _proc = None
    _cleanup_socket()
    _tpm.stop()


def _cleanup_socket() -> None:
    global _MON_DIR
    try:
        if os.path.exists(_MON_SOCK):
            os.remove(_MON_SOCK)
    except OSError:
        pass
    if _MON_DIR:
        shutil.rmtree(_MON_DIR, ignore_errors=True)
        _MON_DIR = None
