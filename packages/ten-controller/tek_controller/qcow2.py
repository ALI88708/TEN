"""QCOW2 library on the Windows Controller.

The Controller and the Runtime are different machines: this module manages the
**local** library in ``Documents/TEN QCOW2 FILES`` (validation, discovery and
safe import). Booting still happens remotely; a local disk only reaches a guest
through the signed upload channel (see ``tek_controller.qcow2_upload``).

Validation never depends solely on qemu-img: Windows Controllers usually do not
have QEMU installed, so the QCOW2 header is parsed directly (big-endian, v2/v3).
When qemu-img IS available, ``qemu-img check`` + ``info`` add a deeper verdict.
A partial download is never a valid disk: truncated headers are rejected, and
an imported copy must match the source SHA-256 before it is published.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

MAGIC = 0x514649FB
SUPPORTED_VERSIONS = (2, 3)
HEADER_MIN_BYTES = 72
HEADER_V3_BYTES = 104
LIBRARY_NAME = "TEN QCOW2 FILES"


class Qcow2Error(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class Qcow2Info:
    path: Path
    file_size_bytes: int
    virtual_size_bytes: int
    version: int
    cluster_bits: int
    backing_file: str | None
    method: str
    warnings: tuple[str, ...] = ()

    @property
    def virtual_size_gb(self) -> float:
        return self.virtual_size_bytes / 1024**3

    @property
    def file_size_mb(self) -> float:
        return self.file_size_bytes / 1024**2


# --------------------------------------------------------------------------- #
# Locations
# --------------------------------------------------------------------------- #

def documents_dir() -> Path:
    """The real Documents folder (it is not always ``~/Documents``)."""
    from tek_core.platform import default_platform

    return default_platform().documents_dir()


def storage_dir() -> Path:
    path = documents_dir() / LIBRARY_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #

def inspect_file(path: str | Path, *, use_qemu_img: bool | None = None) -> Qcow2Info:
    """Validate a QCOW2 file and describe it.

    ``use_qemu_img=None`` auto-detects qemu-img; False forces the header-only
    path (useful on Controllers without QEMU, and in tests).
    """
    path = Path(path)
    if not path.is_file():
        raise Qcow2Error("NOT_FOUND", f"File not found: {path}")
    file_size = path.stat().st_size
    with path.open("rb") as handle:
        header = handle.read(HEADER_V3_BYTES)
    if len(header) < HEADER_MIN_BYTES:
        raise Qcow2Error(
            "TRUNCATED",
            f"{path.name} is too small to be a QCOW2 disk (partial or corrupt file).",
        )
    magic, version = struct.unpack_from(">II", header, 0)
    if magic != MAGIC:
        raise Qcow2Error("NOT_QCOW2", f"{path.name} is not a QCOW2 image (bad magic).")
    if version not in SUPPORTED_VERSIONS:
        raise Qcow2Error(
            "UNSUPPORTED_VERSION",
            f"QCOW2 version {version} is not supported; expected 2 or 3.",
        )
    backing_offset, backing_size = struct.unpack_from(">QI", header, 8)
    (cluster_bits,) = struct.unpack_from(">I", header, 20)
    (virtual_size,) = struct.unpack_from(">Q", header, 24)
    if virtual_size == 0:
        raise Qcow2Error("INVALID_SIZE", f"{path.name} declares a zero-sized disk.")

    backing_file = None
    if backing_offset and backing_size:
        if backing_offset + backing_size > file_size:
            raise Qcow2Error(
                "TRUNCATED", f"{path.name} has a backing-file name beyond the end of the file.",
            )
        with path.open("rb") as handle:
            handle.seek(backing_offset)
            backing_file = handle.read(backing_size).decode("utf-8", "replace")

    warnings: list[str] = []
    if backing_file:
        warnings.append(
            f"Depends on backing file '{backing_file}'; it is not self-contained."
        )
    info = Qcow2Info(
        path=path,
        file_size_bytes=file_size,
        virtual_size_bytes=virtual_size,
        version=version,
        cluster_bits=cluster_bits,
        backing_file=backing_file,
        method="header",
        warnings=tuple(warnings),
    )
    if use_qemu_img is None:
        use_qemu_img = shutil.which("qemu-img") is not None
    if use_qemu_img:
        return _inspect_with_qemu_img(path, info)
    return info


def _inspect_with_qemu_img(path: Path, info: Qcow2Info) -> Qcow2Info:
    """Add qemu-img's own verdict when the tool exists."""
    try:
        check = subprocess.run(
            ["qemu-img", "check", "-q", str(path)],
            capture_output=True, text=True, timeout=120,
        )
        if check.returncode != 0:
            raise Qcow2Error(
                "CHECK_FAILED",
                f"qemu-img check found errors in {path.name}: "
                f"{(check.stderr or check.stdout)[:300]}",
            )
        raw = subprocess.run(
            ["qemu-img", "info", "--output=json", str(path)],
            capture_output=True, text=True, timeout=60, check=True,
        ).stdout
    except FileNotFoundError:
        return info
    except subprocess.TimeoutExpired:
        raise Qcow2Error("CHECK_FAILED", "qemu-img timed out while checking the disk.") from None
    except subprocess.CalledProcessError as exc:
        raise Qcow2Error("CHECK_FAILED", f"qemu-img info failed: {exc}") from None

    data = json.loads(raw)
    virtual = int(data.get("virtual-size", info.virtual_size_bytes))
    backing = data.get("backing-filename") or info.backing_file
    actual = data.get("actual-size")
    return Qcow2Info(
        path=path,
        file_size_bytes=int(actual) if actual else info.file_size_bytes,
        virtual_size_bytes=virtual,
        version=info.version,
        cluster_bits=info.cluster_bits,
        backing_file=backing,
        method="qemu-img",
        warnings=info.warnings,
    )


def list_library(storage: Path | None = None) -> list[Qcow2Info]:
    """Valid QCOW2 files in the library; invalid entries are skipped, never trusted."""
    library = storage or storage_dir()
    infos: list[Qcow2Info] = []
    for path in sorted(library.glob("*.qcow2")):
        try:
            infos.append(inspect_file(path))
        except Qcow2Error:
            continue
    return infos


# --------------------------------------------------------------------------- #
# Import
# --------------------------------------------------------------------------- #

def safe_name(name: str) -> str:
    stem = Path(name).stem
    stem = re.sub(r"[^A-Za-z0-9._ -]+", "_", stem).strip(" .") or "disk"
    return f"{stem}.qcow2"


def available_path(library: Path, name: str) -> Path:
    candidate = library / name
    if not candidate.exists():
        return candidate
    stem = Path(name).stem
    for index in range(1, 1000):
        candidate = library / f"{stem}-{index}.qcow2"
        if not candidate.exists():
            return candidate
    raise Qcow2Error("NAME_CONFLICT", "Could not find a free destination name.")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def register_import(info: Qcow2Info, sha256: str, source_name: str) -> None:
    library = info.path.parent
    index_file = library / "index.json"
    try:
        index = json.loads(index_file.read_text(encoding="utf-8"))
        if not isinstance(index, dict):
            index = {}
    except (OSError, ValueError):
        index = {}
    index[info.path.name] = {
        "sha256": sha256,
        "imported_at": datetime.now(UTC).isoformat(),
        "source_name": source_name,
        "virtual_size_bytes": info.virtual_size_bytes,
        "version": info.version,
        "backing_file": info.backing_file,
        "warnings": list(info.warnings),
    }
    temp = library / ".index.tmp"
    temp.write_text(json.dumps(index, indent=2), encoding="utf-8")
    os.replace(temp, index_file)


def import_file(
    source: str | Path,
    *,
    overwrite: bool = False,
    storage: Path | None = None,
    use_qemu_img: bool | None = None,
) -> Qcow2Info:
    """Import an external QCOW2 into the library, never silently overwriting."""
    source = Path(source)
    inspect_file(source, use_qemu_img=use_qemu_img)  # validate before creating anything
    library = storage or storage_dir()
    name = safe_name(source.name)
    destination = library / name
    if destination.exists() and not overwrite:
        destination = available_path(library, name)

    sha256 = _sha256(source)
    handle, temp_name = tempfile.mkstemp(dir=library, prefix=".import-", suffix=".tmp")
    temp = Path(temp_name)
    try:
        with os.fdopen(handle, "wb") as target, source.open("rb") as src:
            shutil.copyfileobj(src, target, 1024 * 1024)
        if _sha256(temp) != sha256:
            raise Qcow2Error("COPY_MISMATCH", "The imported copy failed its SHA-256 check.")
        if overwrite:
            os.replace(temp, destination)
        else:
            # Atomic, fails if another import claimed the name meanwhile.
            os.link(temp, destination)
            os.remove(temp)
    except FileExistsError:
        raise Qcow2Error(
            "ALREADY_EXISTS", f"{destination.name} already exists; choose another name.",
        ) from None
    except BaseException:
        try:
            os.remove(temp)
        except OSError:
            pass
        raise

    imported = inspect_file(destination, use_qemu_img=use_qemu_img)
    register_import(imported, sha256, source.name)
    return imported
