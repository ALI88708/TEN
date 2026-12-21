"""Locally saved guest-OS catalog for Controller-driven provisioning.

Only x86_64 bootable ISO images are supported; macOS is intentionally not
offered. Entries are stored in the user's TEN settings directory and contain
no secrets — an optional SHA-256 pins the image, HTTPS is required otherwise.
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import urlsplit

from .gpu_modes import GPU_MODES, TUNING_PRESETS

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class GuestEntryError(ValueError):
    """A catalog entry is invalid; the message is safe to show in the UI."""


@dataclass(frozen=True, slots=True)
class GuestEntry:
    name: str
    iso_url: str = ""
    alpine: bool = False
    sha256: str = ""
    disk_gb: float = 0.0
    ram_mb: int | None = None
    vcpu: int | None = None
    firmware: str = "bios"
    machine: str = "pc"
    boot_order: str = "d"
    gpu: str = "auto"
    tuning: str = "balanced"
    tpm: bool = False
    secure_boot: bool = False

    def validate(self) -> None:
        if not self.name.strip() or len(self.name) > 80:
            raise GuestEntryError("Guest name is required (max 80 characters).")
        if self.alpine and self.iso_url:
            raise GuestEntryError("Choose either the Alpine test image or an ISO URL.")
        if not self.alpine:
            parts = urlsplit(self.iso_url)
            if parts.scheme not in ("http", "https") or not parts.netloc:
                raise GuestEntryError("A direct http(s) ISO URL is required.")
            if parts.username or parts.password:
                raise GuestEntryError("The ISO URL must not contain credentials.")
            if parts.scheme == "http" and not self.sha256:
                raise GuestEntryError("HTTP needs a SHA-256 checksum; HTTPS is preferred.")
        if self.sha256 and not _SHA256_RE.match(self.sha256):
            raise GuestEntryError("SHA-256 must be 64 lowercase hex characters.")
        if not 0 <= float(self.disk_gb) <= 2048:
            raise GuestEntryError("Disk size must be between 0 and 2048 GB.")
        if self.ram_mb is not None and not 256 <= self.ram_mb <= 262144:
            raise GuestEntryError("RAM must be between 256 and 262144 MB.")
        if self.vcpu is not None and not 1 <= self.vcpu <= 256:
            raise GuestEntryError("vCPU must be between 1 and 256.")
        if self.firmware not in ("bios", "uefi"):
            raise GuestEntryError("Firmware must be bios or uefi.")
        if self.machine not in ("pc", "q35"):
            raise GuestEntryError("Machine must be pc or q35.")
        if self.boot_order not in ("c", "d", "dc", "cd"):
            raise GuestEntryError("Boot order must be c, d, dc or cd.")
        if self.gpu not in GPU_MODES:
            raise GuestEntryError(f"GPU mode must be one of {GPU_MODES}.")
        if self.tuning not in TUNING_PRESETS:
            raise GuestEntryError(f"Tuning must be one of {TUNING_PRESETS}.")
        if self.secure_boot and self.firmware != "uefi":
            raise GuestEntryError("Secure Boot requires UEFI firmware.")

    def to_payload(self) -> dict:
        """Wire format for /tek/provision (whitelist enforced server-side too)."""
        self.validate()
        payload: dict = {
            "name": self.name,
            "disk_gb": float(self.disk_gb),
            "firmware": self.firmware,
            "machine": self.machine,
            "boot_order": self.boot_order,
            "gpu": self.gpu,
            "tuning": self.tuning,
            "tpm": self.tpm,
            "secure_boot": self.secure_boot,
            "network": "sentry",
        }
        if self.alpine:
            payload["alpine"] = True
        else:
            payload["iso_url"] = self.iso_url
        if self.sha256:
            payload["sha256"] = self.sha256
        if self.ram_mb is not None:
            payload["ram_mb"] = self.ram_mb
        if self.vcpu is not None:
            payload["vcpu"] = self.vcpu
        return payload

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict) -> "GuestEntry":
        if not isinstance(raw, dict):
            raise GuestEntryError("Catalog entries must be objects.")
        allowed = set(cls.__dataclass_fields__)
        unknown = set(raw) - allowed
        if unknown:
            raise GuestEntryError(f"Unknown catalog field(s): {', '.join(sorted(unknown))}")
        entry = cls(**raw)
        entry.validate()
        return entry


def alpine_entry() -> GuestEntry:
    return GuestEntry(name="Alpine Linux (test image)", alpine=True)


def default_catalog_path() -> Path:
    from tek_core.platform import default_platform

    return default_platform().config_dir() / "guests.json"


def load_custom(path: Path | None = None) -> list[GuestEntry]:
    """Tolerant load: a corrupt or partial file yields no custom entries."""
    path = path or default_catalog_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    items = raw.get("guests") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        return []
    entries: list[GuestEntry] = []
    for item in items:
        try:
            entries.append(GuestEntry.from_dict(item))
        except GuestEntryError:
            continue   # skip bad entries rather than blocking the UI
    return entries


def save_custom(entries: list[GuestEntry], path: Path | None = None) -> Path:
    path = path or default_catalog_path()
    for entry in entries:
        entry.validate()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"schema": "ten.guests.v1",
                          "guests": [e.to_dict() for e in entries]}, indent=2)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".guests-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(payload)
        os.replace(tmp, path)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    return path


def load_catalog(path: Path | None = None) -> list[GuestEntry]:
    """Alpine first (built-in), then the user's saved guests."""
    return [alpine_entry(), *load_custom(path)]


def upsert_custom(entry: GuestEntry, path: Path | None = None) -> list[GuestEntry]:
    """Add or replace a saved guest by name; returns the new custom list."""
    entry.validate()
    entries = [e for e in load_custom(path) if e.name != entry.name]
    entries.append(entry)
    save_custom(entries, path)
    return entries


def delete_custom(name: str, path: Path | None = None) -> list[GuestEntry]:
    entries = [e for e in load_custom(path) if e.name != name]
    save_custom(entries, path)
    return entries
