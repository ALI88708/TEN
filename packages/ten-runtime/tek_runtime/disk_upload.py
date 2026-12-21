"""Runtime disk store for Controller-uploaded QCOW2 images.

The Controller is a Windows machine; QEMU runs here. A local Windows path can
never be handed to QEMU, so disks arrive through this store instead:

    begin(name, size, sha256)  -> upload_id + server offset (resumable)
    write_chunk(id, offset, b) -> new offset (OFFSET_MISMATCH carries the truth)
    complete(id)               -> disk_id, only after size + SHA-256 + qemu-img
    path_for(disk_id)          -> server-side path, only for completed disks

Nothing is bootable before completion: a partial download stays a ``.part``
file, a hash mismatch or an invalid QCOW2 is rejected and removed, and a disk
id is an opaque server-issued identifier, never a client-supplied path.
"""
from __future__ import annotations

import hashlib
import os
import re
import secrets
import shutil
import threading
from pathlib import Path

from .disk import validate

MAX_DISK_BYTES = 512 * 1024**3
_ID_RE = re.compile(r"^d_[A-Za-z0-9_-]{6,32}$")
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")


class DiskError(RuntimeError):
    def __init__(self, code: str, message: str, details: dict | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class DiskStore:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.uploads_dir = self.root / "uploads"
        self.disks_dir = self.root / "disks"
        self.uploads_dir.mkdir(parents=True, exist_ok=True)
        self.disks_dir.mkdir(parents=True, exist_ok=True)
        self._uploads: dict[str, dict] = {}
        self._by_hash: dict[str, str] = {}
        self.completed: dict[str, dict] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ #
    def begin(self, name: str, size_bytes: int, sha256: str) -> dict:
        if not isinstance(name, str) or not name or len(name) > 128:
            raise DiskError("BAD_NAME", "Disk name must be 1-128 characters.")
        if name != os.path.basename(name) or name in (".", "..") or "\x00" in name:
            raise DiskError("BAD_NAME", "Disk name must be a plain file name, not a path.")
        if isinstance(size_bytes, bool) or not isinstance(size_bytes, int):
            raise DiskError("BAD_SIZE", "size_bytes must be an integer.")
        if size_bytes <= 0 or size_bytes > MAX_DISK_BYTES:
            raise DiskError("BAD_SIZE", "size_bytes must be positive and within the size limit.")
        if not isinstance(sha256, str) or not _HASH_RE.fullmatch(sha256):
            raise DiskError("BAD_HASH", "sha256 must be 64 lowercase hexadecimal characters.")

        with self._lock:
            existing = self._by_hash.get(sha256)
            if existing is not None:
                return {"status": "complete", "disk_id": existing}
            if shutil.disk_usage(self.root).free < size_bytes:
                raise DiskError(
                    "NO_SPACE",
                    "Not enough free space on the runtime for this disk.",
                )
            for upload_id, meta in self._uploads.items():
                if meta["name"] == name and meta["sha256"] == sha256:
                    return {"upload_id": upload_id, "offset": self._offset(meta)}
            upload_id = "u_" + secrets.token_urlsafe(12)
            meta = {
                "name": name,
                "size": size_bytes,
                "sha256": sha256,
                "temp": self.uploads_dir / f"{upload_id}.part",
            }
            self._uploads[upload_id] = meta
            return {"upload_id": upload_id, "offset": 0}

    # ------------------------------------------------------------------ #
    def write_chunk(self, upload_id: str, offset: int, data: bytes) -> dict:
        with self._lock:
            meta = self._uploads.get(upload_id)
            if meta is None:
                raise DiskError("UNKNOWN_UPLOAD", "Unknown or finished upload id.")
            current = self._offset(meta)
            if offset != current:
                raise DiskError(
                    "OFFSET_MISMATCH",
                    "The runtime has a different offset; resume from the reported one.",
                    {"offset": current},
                )
            if current + len(data) > meta["size"]:
                raise DiskError(
                    "SIZE_EXCEEDED", "Chunk would exceed the declared disk size.",
                )
            with open(meta["temp"], "ab") as handle:
                handle.write(data)
            return {"offset": current + len(data)}

    # ------------------------------------------------------------------ #
    def complete(self, upload_id: str) -> dict:
        with self._lock:
            meta = self._uploads.get(upload_id)
            if meta is None:
                raise DiskError("UNKNOWN_UPLOAD", "Unknown or finished upload id.")
            temp = meta["temp"]
            if self._offset(meta) != meta["size"]:
                raise DiskError(
                    "INCOMPLETE", "The upload is not finished; missing bytes remain.",
                )
            if _sha256(temp) != meta["sha256"]:
                self._discard(upload_id)
                raise DiskError(
                    "HASH_MISMATCH", "The received disk does not match its SHA-256.",
                )
            try:
                info = validate(str(temp))
            except BaseException:
                self._discard(upload_id)
                raise
            disk_id = "d_" + secrets.token_urlsafe(9)
            destination = self.disks_dir / f"{disk_id}.qcow2"
            os.replace(temp, destination)
            record = {
                "path": destination,
                "sha256": meta["sha256"],
                "name": meta["name"],
                "info": info,
            }
            self.completed[disk_id] = record
            self._by_hash[meta["sha256"]] = disk_id
            del self._uploads[upload_id]
            return {"disk_id": disk_id, "name": meta["name"], "info": info}

    # ------------------------------------------------------------------ #
    def path_for(self, disk_id: str) -> Path:
        if not isinstance(disk_id, str) or not _ID_RE.fullmatch(disk_id):
            raise DiskError("UNKNOWN_DISK", "Unknown disk id.")
        record = self.completed.get(disk_id)
        if record is None:
            raise DiskError("UNKNOWN_DISK", "Unknown disk id.")
        path = Path(record["path"])
        if path.parent != self.disks_dir:
            raise DiskError("UNKNOWN_DISK", "Unknown disk id.")
        return path

    def abort(self, upload_id: str) -> None:
        with self._lock:
            self._discard(upload_id)

    # ------------------------------------------------------------------ #
    @staticmethod
    def _offset(meta: dict) -> int:
        temp = meta["temp"]
        return temp.stat().st_size if temp.exists() else 0

    def _discard(self, upload_id: str) -> None:
        meta = self._uploads.pop(upload_id, None)
        if meta is not None:
            try:
                os.remove(meta["temp"])
            except OSError:
                pass
