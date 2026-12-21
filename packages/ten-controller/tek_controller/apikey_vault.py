"""Controller-side API key vault: one key per runtime, across restarts.

Keys are stored per ``runtime_id`` (never shared between runtimes), together
with their metadata and the host they were last seen on, so a Controller restart
or a reconnect reuses the same key instead of generating a new one.

The vault lives in the Controller's private settings directory and is written
atomically. On Windows each key is encrypted with current-user DPAPI; on POSIX
it uses the existing chmod 600 file-permission model. Plaintext legacy vaults
are migrated on load, and temporary files never contain plaintext keys on
Windows. Nothing here is logged.
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path

VAULT_NAME = "apikeys.json"
ROTATE_BEFORE_S = 48 * 3600


class ApiKeyVault:
    def __init__(self, path: str | Path, *, protector=None):
        from .secret_protection import default_secret_protector

        self.path = Path(path)
        self.protector = protector or default_secret_protector()
        self._data = {"runtimes": {}, "hosts": {}}
        self._load()
        self._migrate_legacy_secrets()

    @classmethod
    def default(cls, settings_path: str | Path) -> "ApiKeyVault":
        return cls(Path(settings_path).parent / VAULT_NAME)

    # -- persistence -----------------------------------------------------
    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if isinstance(raw, dict):
            self._data["runtimes"] = dict(raw.get("runtimes") or {})
            self._data["hosts"] = dict(raw.get("hosts") or {})

    def _migrate_legacy_secrets(self) -> None:
        """Protect plaintext entries from older vaults without exposing them."""
        changed = False
        for entry in self._data["runtimes"].values():
            plaintext = entry.get("secret")
            if plaintext and entry.get("secret_protection") != self.protector.name:
                entry["secret"] = self.protector.protect(plaintext)
                entry["secret_protection"] = self.protector.name
                changed = True
            elif plaintext and "secret_protection" not in entry:
                entry["secret_protection"] = self.protector.name
                changed = True
        if changed:
            self._save()

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), prefix=".ten-vault-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(self._data, handle, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            if os.name == "posix":
                os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        if os.name == "posix":
            os.chmod(self.path, 0o600)

    def permissions(self) -> int | None:
        try:
            return self.path.stat().st_mode & 0o777
        except OSError:
            return None

    # -- queries ---------------------------------------------------------
    def get(self, runtime_id: str) -> dict | None:
        entry = self._data["runtimes"].get(runtime_id)
        return dict(entry) if entry else None

    def secret_for_host(self, host: str) -> tuple[str, bytes] | None:
        """(runtime_id, secret) bound to a tunnel host, if we hold one."""
        runtime_id = self._data["hosts"].get(host)
        if not runtime_id:
            return None
        entry = self.get(runtime_id)
        if not entry or not entry.get("secret"):
            return None
        from .crypto import secret_from_str

        protection = entry.get("secret_protection", "file-permissions")
        if protection != self.protector.name:
            from .secret_protection import SecretProtectionError

            raise SecretProtectionError(
                f"This API key is stored with {protection}, not the active "
                f"{self.protector.name} protection. Restore it on the original "
                "Windows user/machine or paste the key again."
            )
        plaintext = self.protector.unprotect(entry["secret"])
        return runtime_id, secret_from_str(plaintext)

    def needs_rotation(self, runtime_id: str, *, now: float | None = None) -> bool:
        entry = self.get(runtime_id)
        if not entry:
            return False
        now = time.time() if now is None else now
        expires = float(entry.get("expires_at", 0))
        return now >= expires - ROTATE_BEFORE_S

    # -- updates ---------------------------------------------------------
    def bind_host(self, host: str, runtime_id: str) -> None:
        if host and runtime_id:
            self._data["hosts"][host] = runtime_id
            self._save()

    def put(
        self,
        runtime_id: str,
        *,
        secret_b64: str | None = None,
        host: str | None = None,
        **metadata,
    ) -> dict:
        """Insert/update one runtime's entry. Other runtimes are untouched."""
        entry = dict(self._data["runtimes"].get(runtime_id) or {})
        entry["runtime_id"] = runtime_id
        if secret_b64:
            entry["secret"] = self.protector.protect(secret_b64)
            entry["secret_protection"] = self.protector.name
        for field in ("created_at", "expires_at", "key_version", "status", "verifier"):
            if field in metadata and metadata[field] is not None:
                entry[field] = metadata[field]
        entry["updated_at"] = time.time()
        self._data["runtimes"][runtime_id] = entry
        if host:
            self._data["hosts"][host] = runtime_id
        self._save()
        return dict(entry)

    def record_rotation(self, metadata: dict, *, host: str | None = None) -> dict:
        """Store the result of a successful rotate/sync response."""
        return self.put(
            metadata["runtime_id"],
            secret_b64=metadata.get("secret"),
            host=host,
            created_at=metadata.get("created_at"),
            expires_at=metadata.get("expires_at"),
            key_version=metadata.get("key_version"),
            status=metadata.get("status"),
            verifier=metadata.get("verifier"),
        )

    def runtimes(self) -> list[str]:
        return sorted(self._data["runtimes"])
