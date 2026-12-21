"""Download exported QCOW2 disks to the Controller.

``Export Disk`` writes ``ten-export-<id>.qcow2`` into the runtime's export
directory. The Controller cannot read that directory, so this store exposes
those files in bounded ranges over the signed channel:

    list()                     -> export ids, sizes and SHA-256
    read(id, offset, length)   -> bytes + next offset + "more" flag
    delete(id)                 -> remove an export from the runtime

An export id is a validated file name inside the export directory, never a
client path: traversal, absolute paths and foreign names are all unknown ids.
The SHA-256 is computed once and cached in a sidecar next to the file, tied to
the file's size and mtime, so listing a multi-GB export stays cheap while a
changed file is re-hashed.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from pathlib import Path

from .disk_upload import DiskError

# A range read is one HTTP response; 8 MiB keeps memory bounded like uploads.
MAX_READ_BYTES = 8 * 1024**2
_EXPORT_RE = re.compile(r"^ten-export-[A-Za-z0-9_-]{1,64}\.qcow2$")


def default_export_dir() -> str:
    """The single place exports are written to and read from.

    Resolution lives in :mod:`tek_runtime.paths`: TEN_EXPORT_DIR (legacy
    TEK_EXPORT_DIR), then the user-visible working directory, then scratch.
    """
    from .paths import export_dir

    return export_dir()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class ExportStore:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ #
    def list_exports(self) -> list[dict]:
        with self._lock:
            exports = []
            for path in sorted(self.root.glob("ten-export-*.qcow2")):
                if not _EXPORT_RE.fullmatch(path.name):
                    continue
                try:
                    exports.append(self._describe(path))
                except OSError:
                    continue
            return exports

    # ------------------------------------------------------------------ #
    def read(self, export_id: str, offset: int, length: int) -> dict:
        if isinstance(offset, bool) or not isinstance(offset, int):
            raise DiskError("BAD_RANGE", "offset must be an integer.")
        if isinstance(length, bool) or not isinstance(length, int):
            raise DiskError("BAD_RANGE", "length must be an integer.")
        if length <= 0 or length > MAX_READ_BYTES:
            raise DiskError(
                "BAD_RANGE", f"length must be between 1 and {MAX_READ_BYTES} bytes.",
            )
        path = self._resolve(export_id)
        size = path.stat().st_size
        if offset < 0 or offset > size:
            raise DiskError(
                "BAD_RANGE", f"offset must be between 0 and {size}.", {"size_bytes": size},
            )
        with self._lock, path.open("rb") as handle:
            handle.seek(offset)
            data = handle.read(min(length, size - offset))
        next_offset = offset + len(data)
        return {
            "data": data,
            "offset": offset,
            "next_offset": next_offset,
            "size_bytes": size,
            "more": next_offset < size,
        }

    # ------------------------------------------------------------------ #
    def delete(self, export_id: str) -> None:
        path = self._resolve(export_id)
        with self._lock:
            path.unlink()
            try:
                self._sidecar(path).unlink()
            except OSError:
                pass

    # ------------------------------------------------------------------ #
    def _resolve(self, export_id: str) -> Path:
        if not isinstance(export_id, str) or not _EXPORT_RE.fullmatch(export_id):
            raise DiskError("UNKNOWN_EXPORT", "Unknown export id.")
        path = self.root / export_id
        if path.parent != self.root or not path.is_file():
            raise DiskError("EXPORT_NOT_FOUND", "That export no longer exists.")
        return path

    def _describe(self, path: Path) -> dict:
        stat = path.stat()
        return {
            "export_id": path.name,
            "size_bytes": stat.st_size,
            "sha256": self._cached_sha256(path, stat.st_size, stat.st_mtime_ns),
        }

    def _cached_sha256(self, path: Path, size: int, mtime_ns: int) -> str:
        sidecar = self._sidecar(path)
        try:
            record = json.loads(sidecar.read_text(encoding="utf-8"))
            if (
                isinstance(record, dict)
                and record.get("size") == size
                and record.get("mtime_ns") == mtime_ns
                and isinstance(record.get("sha256"), str)
            ):
                return record["sha256"]
        except (OSError, ValueError):
            pass
        digest = _sha256(path)
        temp = sidecar.with_suffix(".tmp")
        try:
            temp.write_text(
                json.dumps({"size": size, "mtime_ns": mtime_ns, "sha256": digest}),
                encoding="utf-8",
            )
            os.replace(temp, sidecar)
        except OSError:
            pass
        return digest

    @staticmethod
    def _sidecar(path: Path) -> Path:
        return path.parent / f".{path.name}.sha256"
