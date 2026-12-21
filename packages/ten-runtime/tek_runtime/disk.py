"""Virtual Disk Management — QCOW2 lifecycle.

Creates and manages QCOW2 virtual disk images for guest VMs.

Persistence note:
  Notebook-host sessions are TEMPORARY. A disk created here exists only as long
  as the kernel is running. When the session ends, the disk is lost unless
  the user has exported it to a persistent location (host dataset, cloud
  drive, etc.). TEN does not currently implement automatic disk persistence.
  This is documented here and in the UI — never claimed as a solved problem.

Usage:
    spec = DiskSpec(path="/tmp/my-vm.qcow2", size_gb=10)
    path = create(spec)   # → "/tmp/my-vm.qcow2" (via tek_runtime.paths)
    # pass path to QEMU via -drive
"""
from __future__ import annotations

import os
import subprocess
import tempfile
from dataclasses import dataclass


class DiskError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code    = code
        self.message = message


@dataclass
class DiskSpec:
    """Specification for a virtual disk image."""
    path:      str           # absolute path for the disk file
    size_gb:   float         # disk size in GB
    fmt:       str   = "qcow2"   # always qcow2 for now
    base_image: str | None = None  # optional backing image for an overlay

    def __post_init__(self) -> None:
        if self.size_gb <= 0:
            raise ValueError(f"DiskSpec.size_gb must be > 0; got {self.size_gb}")
        if not self.path:
            raise ValueError("DiskSpec.path must not be empty.")
        if self.base_image and not os.path.isfile(self.base_image):
            raise DiskError(
                "DISK_BASE_NOT_FOUND", f"Backing image not found: {self.base_image}"
            )


def _temporary_path(destination: str) -> str:
    """Return an unused temporary name beside ``destination`` (same filesystem)."""
    directory = os.path.dirname(os.path.abspath(destination))
    os.makedirs(directory, exist_ok=True)
    handle, path = tempfile.mkstemp(dir=directory, prefix=".ten-", suffix=".tmp")
    os.close(handle)
    os.remove(path)
    return path


def _remove_temp(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def _publish_temp(temp_path: str, destination: str, *, overwrite: bool, exists_code: str) -> None:
    """Atomically publish a completed temp file without destroying good data."""
    try:
        if overwrite:
            os.replace(temp_path, destination)
        else:
            # Hard-link publication is atomic and fails if another creator won
            # the destination race; os.replace could overwrite their file.
            os.link(temp_path, destination)
            os.remove(temp_path)
    except FileExistsError:
        raise DiskError(exists_code, f"Destination already exists: {destination}") from None
    except BaseException:
        _remove_temp(temp_path)
        raise


def create(spec: DiskSpec, *, overwrite: bool = False) -> str:
    """Create a new QCOW2 disk image.

    Returns the path to the created disk.
    Raises DiskError if creation fails.

    If the file already exists and `overwrite=False`, the existing file is
    reused (idempotent for notebook cell re-runs).
    """
    if os.path.exists(spec.path) and not overwrite:
        # Existence alone is not a cache-integrity check: an interrupted or
        # corrupted QCOW2 must not be attached as a reusable disk.
        validate(spec.path)
        size_mb = os.path.getsize(spec.path) // (1024 * 1024)
        print(f"  Disk exists ({size_mb} MB), reusing: {spec.path}")
        return spec.path

    temp_path = _temporary_path(spec.path)
    command = ["qemu-img", "create", "-f", spec.fmt]
    if spec.base_image:
        command += ["-F", spec.fmt, "-b", spec.base_image]
    command += [temp_path, f"{spec.size_gb:.0f}G"]
    r = subprocess.run(command, capture_output=True, text=True)
    if r.returncode != 0:
        _remove_temp(temp_path)
        raise DiskError(
            "DISK_CREATE_FAILED",
            f"qemu-img create failed:\n{r.stderr[:500]}",
        )
    if not os.path.isfile(temp_path):
        _remove_temp(temp_path)
        raise DiskError("DISK_CREATE_FAILED", "qemu-img did not produce a disk image.")
    _publish_temp(temp_path, spec.path, overwrite=overwrite, exists_code="DISK_CREATE_EXISTS")
    print(f"  Disk created: {spec.path}  ({spec.size_gb:.0f} GB QCOW2)")
    return spec.path


def validate(path: str) -> dict:
    """Run qemu-img check on a disk and return info dict.

    Returns {"ok": True, "format": ..., "virtual_size": ...} on success.
    Raises DiskError if the disk is corrupt.
    """
    if not os.path.exists(path):
        raise DiskError("DISK_NOT_FOUND", f"Disk file not found: {path}")

    r = subprocess.run(
        ["qemu-img", "check", "-q", path],
        capture_output=True, text=True,
    )
    # qemu-img check returns 0 for clean, non-zero for errors
    if r.returncode not in (0, 1):   # 1 = leaks only (non-critical)
        raise DiskError(
            "DISK_CORRUPT",
            f"qemu-img check found errors in {path}:\n{r.stderr[:300]}",
        )

    info_r = subprocess.run(
        ["qemu-img", "info", "--output=json", path],
        capture_output=True, text=True,
    )
    if info_r.returncode == 0:
        import json
        try:
            data = json.loads(getattr(info_r, "stdout", ""))
            return {
                "ok":          True,
                "format":      data.get("format", "?"),
                "virtual_size": data.get("virtual-size", 0),
                "actual_size":  data.get("actual-size", 0),
                "path":        path,
            }
        except (json.JSONDecodeError, KeyError):
            pass
    return {"ok": True, "path": path}


def default_path(session_id: str, cache_dir: str | None = None) -> str:
    """Generate a default disk path for a session."""
    from .paths import scratch_dir

    base = cache_dir or scratch_dir()
    return os.path.join(base, f"tek-disk-{session_id}.qcow2")


def export_qcow2(
    source: str,
    destination: str,
    *,
    compress: bool = True,
    overwrite: bool = False,
) -> dict:
    """Export a stopped VM's disk with ``qemu-img convert``.

    The caller is responsible for proving QEMU is stopped. This function never
    deletes the source and removes only a partial destination it created.
    """
    if not os.path.isfile(source):
        raise DiskError("DISK_NOT_FOUND", f"Disk file not found: {source}")
    if os.path.abspath(source) == os.path.abspath(destination):
        raise DiskError("INVALID_EXPORT_PATH", "Source and export paths must differ.")
    if os.path.exists(destination) and not overwrite:
        raise DiskError("EXPORT_EXISTS", f"Export already exists: {destination}")
    os.makedirs(os.path.dirname(os.path.abspath(destination)), exist_ok=True)
    temp_path = _temporary_path(destination)
    command = ["qemu-img", "convert", "-f", "qcow2", "-O", "qcow2"]
    if compress:
        command.append("-c")
    command += [source, temp_path]
    try:
        result = subprocess.run(command, capture_output=True, text=True)
    except FileNotFoundError as exc:
        _remove_temp(temp_path)
        raise DiskError(
            "QEMU_IMG_UNAVAILABLE", "qemu-img is required for disk export but was not found on PATH."
        ) from exc
    if result.returncode != 0:
        _remove_temp(temp_path)
        raise DiskError(
            "DISK_EXPORT_FAILED", f"qemu-img convert failed:\n{result.stderr[:500]}"
        )
    try:
        validate(temp_path)
    except DiskError as exc:
        _remove_temp(temp_path)
        raise DiskError(
            "DISK_EXPORT_INVALID",
            f"Exported QCOW2 failed validation; the destination was not replaced: {exc.message}",
        ) from exc
    _publish_temp(temp_path, destination, overwrite=overwrite, exists_code="EXPORT_EXISTS")
    return {
        "path": destination,
        "format": "qcow2",
        "bytes": os.path.getsize(destination),
    }
