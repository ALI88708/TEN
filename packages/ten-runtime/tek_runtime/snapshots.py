"""Disk snapshots for a VM's QCOW2 disk, using overlays on one base image.

Model (deliberately simple and dependency-safe):
  * ``disk.qcow2`` is the base. Every snapshot is an overlay whose backing file
    is the base, never another snapshot, so overlays never depend on each other.
  * ``restore(name)`` only switches which file the NEXT boot uses; the base and
    the other overlays are untouched, so the previous state is never destroyed
    before a restore succeeds.
  * ``delete`` refuses the active overlay; ``commit`` (merge into the base) is
    refused while other overlays exist, because merging changes their backing
    content out from under them.
  * These are DISK snapshots. No RAM or device state is saved, and the entry
    says ``kind = "disk"`` so the UI cannot dress them up as full VM snapshots.

All mutating operations require a stopped VM: writing overlays or committing
under a running QEMU would corrupt the image. Metadata lives in
``<disk>.snapshots/index.json`` and is written atomically.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
from datetime import UTC, datetime
from pathlib import Path

_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,48}$")


class SnapshotError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _run_qemu_img(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["qemu-img", *args], capture_output=True, text=True, timeout=300,
    )


class SnapshotManager:
    def __init__(self, disk_path: str | Path, *, is_running=None, runner=None) -> None:
        self.base = Path(disk_path)
        self.directory = self.base.with_suffix(".snapshots")
        self._index_file = self.directory / "index.json"
        self._is_running = is_running or (lambda: False)
        self._run = runner or _run_qemu_img
        self._lock = threading.Lock()
        self._state = self._load()

    # ------------------------------------------------------------------ #
    def _load(self) -> dict:
        try:
            data = json.loads(self._index_file.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("snapshots"), dict):
                data.setdefault("active", "base")
                return data
        except (OSError, ValueError):
            pass
        return {"active": "base", "snapshots": {}}

    def _save(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        temp = self.directory / ".index.tmp"
        temp.write_text(json.dumps(self._state, indent=2), encoding="utf-8")
        os.replace(temp, self._index_file)

    def _require_stopped(self) -> None:
        if self._is_running():
            raise SnapshotError(
                "SNAPSHOT_VM_RUNNING",
                "Disk snapshots require a stopped VM; shut it down first.",
            )

    def _entry(self, name: str) -> dict:
        entry = self._state["snapshots"].get(name)
        if entry is None:
            raise SnapshotError("SNAPSHOT_NOT_FOUND", f"No snapshot named '{name}'.")
        return entry

    # ------------------------------------------------------------------ #
    def list(self) -> dict:
        entries = []
        for name in sorted(self._state["snapshots"]):
            entry = dict(self._state["snapshots"][name])
            entry["overlay_exists"] = Path(entry["overlay"]).exists()
            entries.append(entry)
        return {"active": self._state["active"], "snapshots": entries}

    def active_disk_path(self) -> str:
        active = self._state["active"]
        if active == "base":
            return str(self.base)
        return self._entry(active)["overlay"]

    # ------------------------------------------------------------------ #
    def create(self, name: str, description: str = "") -> dict:
        if not _NAME_RE.fullmatch(name or ""):
            raise SnapshotError(
                "SNAPSHOT_BAD_NAME",
                "Snapshot names use 1-48 letters, digits, '_' or '-'.",
            )
        with self._lock:
            self._require_stopped()
            if name in self._state["snapshots"]:
                raise SnapshotError("SNAPSHOT_EXISTS", f"Snapshot '{name}' already exists.")
            if not self.base.is_file():
                raise SnapshotError("SNAPSHOT_NO_DISK", "The VM has no disk to snapshot.")
            self.directory.mkdir(parents=True, exist_ok=True)
            overlay = self.directory / f"{name}.qcow2"
            result = self._run([
                "create", "-f", "qcow2", "-F", "qcow2", "-b", str(self.base), str(overlay),
            ])
            if result.returncode != 0 or not overlay.exists():
                raise SnapshotError(
                    "SNAPSHOT_FAILED",
                    f"qemu-img could not create the snapshot: {result.stderr[:300]}",
                )
            entry = {
                "name": name,
                "description": description,
                "kind": "disk",
                "overlay": str(overlay),
                "backing": str(self.base),
                "created_at": datetime.now(UTC).isoformat(),
                "file_size_bytes": overlay.stat().st_size,
            }
            self._state["snapshots"][name] = entry
            self._save()
            return dict(entry)

    # ------------------------------------------------------------------ #
    def restore(self, name: str) -> dict:
        with self._lock:
            self._require_stopped()
            if name == "base":
                self._state["active"] = "base"
                self._save()
                return {"name": "base", "kind": "disk"}
            entry = self._entry(name)
            # Never delete anything: restoring only selects the next boot disk.
            if not Path(entry["overlay"]).is_file():
                raise SnapshotError(
                    "SNAPSHOT_CORRUPT", f"The overlay for '{name}' is missing."
                )
            self.verify(name)
            self._state["active"] = name
            self._save()
            return dict(entry)

    # ------------------------------------------------------------------ #
    def delete(self, name: str) -> None:
        with self._lock:
            self._require_stopped()
            entry = self._entry(name)
            if self._state["active"] == name:
                raise SnapshotError(
                    "SNAPSHOT_ACTIVE",
                    "Restore 'base' (or another snapshot) before deleting the active one.",
                )
            try:
                os.remove(entry["overlay"])
            except FileNotFoundError:
                pass
            del self._state["snapshots"][name]
            self._save()

    # ------------------------------------------------------------------ #
    def commit(self, name: str) -> None:
        with self._lock:
            self._require_stopped()
            entry = self._entry(name)
            if len(self._state["snapshots"]) > 1:
                raise SnapshotError(
                    "SNAPSHOT_DEPENDENTS",
                    "Committing changes the base every other overlay depends on; "
                    "delete the other snapshots first.",
                )
            result = self._run(["commit", entry["overlay"]])
            if result.returncode != 0:
                raise SnapshotError(
                    "SNAPSHOT_FAILED", f"qemu-img commit failed: {result.stderr[:300]}",
                )
            try:
                os.remove(entry["overlay"])
            except FileNotFoundError:
                pass
            del self._state["snapshots"][name]
            self._state["active"] = "base"
            self._save()

    # ------------------------------------------------------------------ #
    def verify(self, name: str) -> dict:
        entry = self._entry(name)
        if not Path(entry["backing"]).is_file():
            raise SnapshotError(
                "SNAPSHOT_CORRUPT", f"The backing file for '{name}' is missing."
            )
        result = self._run(["check", "-q", entry["overlay"]])
        if result.returncode != 0:
            raise SnapshotError(
                "SNAPSHOT_CORRUPT",
                f"qemu-img check failed for '{name}': {result.stderr[:300]}",
            )
        return dict(entry)
