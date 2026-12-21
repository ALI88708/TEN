"""TEN API key lifecycle: one key per runtime, 7-day TTL, safe rotation.

The API key **is** the session secret. ``tek_runtime.crypto`` keeps deriving
cookies, the VNC password, the pairing nonce, kickoff tokens and HMAC request
signatures from exactly the same 32 bytes as before — this module only owns the
key's identity, metadata, persistence and rotation. No parallel auth scheme.

Storage format (``.env`` text, also usable in a provider secret manager)::

    TEN_RUNTIME_ID=rt_1a2b3c4d5e6f7a8b
    TEN_API_KEY=<base64url, 32 bytes>
    TEN_API_KEY_PREVIOUS=<base64url>          # only while grace is open
    TEN_API_KEY_META={"created_at":...,"expires_at":...,"key_version":2,...}

The raw key is never logged. A verifier (HMAC-SHA256 keyed by the runtime id)
can be published for equality checks without revealing the key.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import threading
import time
from dataclasses import dataclass

from .secret_store import SecretStore, discover_store

KEY_BYTES = 32                       # 256 bits of CSPRNG entropy
DEFAULT_TTL_S = 7 * 24 * 3600        # 7 days
DEFAULT_ROTATE_BEFORE_S = 48 * 3600  # renew 48 h before expiry, never at expiry
DEFAULT_GRACE_S = 300                # live rotation: 5 minutes for the old key
DEFAULT_STARTUP_GRACE_S = 3600       # boot-time renewal: 1 h to reconnect
MAX_GRACE_S = 24 * 3600              # no grace window may exceed a day

RUNTIME_ID_PREFIX = "rt_"


def generate_api_key() -> bytes:
    """256 bits from the operating system CSPRNG. Never UUID/random."""
    return secrets.token_bytes(KEY_BYTES)


def new_runtime_id() -> str:
    return RUNTIME_ID_PREFIX + secrets.token_hex(8)


def encode_key(key: bytes) -> str:
    return base64.urlsafe_b64encode(key).decode("ascii").rstrip("=")


def decode_key(text: str) -> bytes:
    cleaned = "".join(str(text).split())
    if not cleaned or not cleaned.isascii():
        raise ValueError("The API key must be non-empty ASCII.")
    padding = "=" * (-len(cleaned) % 4)
    try:
        key = base64.urlsafe_b64decode(cleaned + padding)
    except (ValueError, TypeError) as exc:
        raise ValueError("The API key is not valid base64url.") from exc
    if len(key) != KEY_BYTES:
        raise ValueError(f"The API key must decode to {KEY_BYTES} bytes.")
    return key


def verifier_for(runtime_id: str, key: bytes) -> str:
    """Keyed verifier bound to one runtime; safe to store instead of the key."""
    return hmac.new(
        runtime_id.encode("utf-8"), b"ten/apikey/verifier/" + key, hashlib.sha256,
    ).hexdigest()


def verifier_matches(runtime_id: str, key: bytes, expected: str) -> bool:
    """Constant-time verifier comparison, bound to exactly one runtime."""
    if not isinstance(expected, str) or len(expected) != 64:
        return False
    return hmac.compare_digest(verifier_for(runtime_id, key), expected)


class ApiKeyError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(slots=True)
class ApiKeyRecord:
    runtime_id: str
    key: bytes
    created_at: float
    expires_at: float
    key_version: int = 1
    status: str = "active"            # active | revoked
    previous_key: bytes | None = None
    grace_until: float = 0.0

    # -- metadata (never contains key material) ---------------------------
    def metadata(self, *, now: float | None = None) -> dict:
        now = time.time() if now is None else now
        return {
            "runtime_id": self.runtime_id,
            "key_version": self.key_version,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "status": self.status,
            "expired": now >= self.expires_at,
            "grace_open": self.previous_key is not None and now < self.grace_until,
            "verifier": verifier_for(self.runtime_id, self.key),
        }

    # -- serialisation ---------------------------------------------------
    def to_env(self) -> str:
        meta = {
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "key_version": self.key_version,
            "status": self.status,
            "grace_until": self.grace_until,
        }
        lines = [
            "# TEN API key state. Keep this file private (chmod 600).",
            "# Never commit it, never paste it into logs or notebook output.",
            f"TEN_RUNTIME_ID={self.runtime_id}",
            f"TEN_API_KEY={encode_key(self.key)}",
        ]
        if self.previous_key is not None:
            lines.append(f"TEN_API_KEY_PREVIOUS={encode_key(self.previous_key)}")
        lines.append("TEN_API_KEY_META=" + json.dumps(meta, separators=(",", ":")))
        return "\n".join(lines) + "\n"

    @classmethod
    def from_env(cls, text: str) -> "ApiKeyRecord":
        values: dict[str, str] = {}
        for raw in text.splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            name, _, value = line.partition("=")
            values[name.strip()] = value.strip()
        try:
            runtime_id = values["TEN_RUNTIME_ID"]
            key = decode_key(values["TEN_API_KEY"])
            meta = json.loads(values["TEN_API_KEY_META"])
            previous = values.get("TEN_API_KEY_PREVIOUS")
            # Both keys share one error path: a corrupt previous line must be
            # CORRUPT_KEY_STATE like a corrupt current line, not a bare ValueError.
            previous_key = decode_key(previous) if previous else None
        except (KeyError, ValueError) as exc:
            raise ApiKeyError(
                "CORRUPT_KEY_STATE", "The stored TEN API key state is unreadable.",
            ) from exc
        if not runtime_id.startswith(RUNTIME_ID_PREFIX):
            raise ApiKeyError("CORRUPT_KEY_STATE", "The stored runtime id is invalid.")
        return cls(
            runtime_id=runtime_id,
            key=key,
            created_at=float(meta["created_at"]),
            expires_at=float(meta["expires_at"]),
            key_version=int(meta.get("key_version", 1)),
            status=str(meta.get("status", "active")),
            previous_key=previous_key,
            grace_until=float(meta.get("grace_until", 0.0)),
        )


class KeyManager:
    """Load/create/rotate the runtime's key with atomic, single-flight writes."""

    def __init__(
        self,
        store: SecretStore | None = None,
        *,
        now=time.time,
        ttl_s: float = DEFAULT_TTL_S,
        rotate_before_s: float = DEFAULT_ROTATE_BEFORE_S,
        grace_s: float = DEFAULT_GRACE_S,
        startup_grace_s: float = DEFAULT_STARTUP_GRACE_S,
    ) -> None:
        self.store = store or discover_store()
        self._now = now
        self._ttl_s = ttl_s
        self._rotate_before_s = rotate_before_s
        self._grace_s = min(grace_s, MAX_GRACE_S)
        self._startup_grace_s = min(startup_grace_s, MAX_GRACE_S)
        # RLock: ensure() may rotate while holding the lifecycle lock.
        self._lock = threading.RLock()
        self._rotation_condition = threading.Condition(self._lock)
        self._rotating = False
        # Incremented under the condition lock whenever a rotation completes;
        # lets a caller that arrived during an in-flight rotation coalesce with
        # it even if it only acquires the lock after the flight has cleared.
        self._rotation_generation = 0
        self._record: ApiKeyRecord | None = None

    # -- basic access ----------------------------------------------------
    @property
    def capabilities(self) -> dict:
        return self.store.capabilities.as_dict()

    @property
    def record(self) -> ApiKeyRecord:
        if self._record is None:
            raise ApiKeyError("KEY_NOT_LOADED", "Call ensure() before using the key.")
        return self._record

    def metadata(self) -> dict:
        data = self.record.metadata(now=self._now())
        data["storage"] = self.capabilities
        data["needs_rotation"] = self.needs_rotation()
        return data

    # -- lifecycle -------------------------------------------------------
    def ensure(self) -> tuple[ApiKeyRecord, bool]:
        """Return (record, created). Reuses a stored key; never silently rekeys."""
        with self._lock:
            text = self.store.load()
            if text:
                record = ApiKeyRecord.from_env(text)
                self._record = record
                # Drop a previous key whose grace window already closed, so a
                # long-running process never keeps a dead secret in memory.
                self.sweep()
                if record.status != "revoked" and self.needs_rotation():
                    # Renewal on boot: the old key stays valid for a bounded
                    # startup grace so a Controller holding it can reconnect
                    # and synchronise. After that it is dead.
                    self.rotate(grace_s=self._startup_grace_s)
                self._save()
                return self._record, False
            record = ApiKeyRecord(
                runtime_id=new_runtime_id(),
                key=generate_api_key(),
                created_at=self._now(),
                expires_at=self._now() + self._ttl_s,
            )
            self._record = record
            self._save()
            return record, True

    def adopt(self, runtime_id: str, key: bytes) -> ApiKeyRecord:
        """Use an externally supplied key (legacy TEN_SESSION_SECRET path)."""
        with self._lock:
            self._record = ApiKeyRecord(
                runtime_id=runtime_id, key=key,
                created_at=self._now(), expires_at=self._now() + self._ttl_s,
            )
            self._save()
            return self._record

    def needs_rotation(self) -> bool:
        record = self.record
        if record.status == "revoked":
            return False
        return self._now() >= record.expires_at - self._rotate_before_s

    def rotate(self, *, new_key: bytes | None = None, grace_s: float | None = None) -> ApiKeyRecord:
        """Atomically install a new key, keeping the old one for a short grace.

        Concurrent callers are coalesced: they receive the one completed record
        instead of advancing the version twice and racing responses in the
        Controller vault. A later, intentional rotation still advances it.
        """
        observed_generation = self._rotation_generation
        with self._rotation_condition:
            while self._rotating:
                self._rotation_condition.wait()
            if self._rotation_generation != observed_generation:
                # A rotation completed while this caller was waiting for the
                # lock: coalesce instead of starting a second one.
                return self.record
            self._rotating = True
        try:
            with self._lock:
                record = self.record
                candidate = new_key or generate_api_key()
                if len(candidate) != KEY_BYTES:
                    raise ApiKeyError("BAD_KEY", f"A new API key must be {KEY_BYTES} bytes.")
                if hmac.compare_digest(candidate, record.key):
                    raise ApiKeyError("KEY_REUSED", "A rotated key must differ from the old one.")
                grace = self._grace_s if grace_s is None else min(grace_s, MAX_GRACE_S)
                rotated = ApiKeyRecord(
                    runtime_id=record.runtime_id,
                    key=candidate,
                    created_at=self._now(),
                    expires_at=self._now() + self._ttl_s,
                    key_version=record.key_version + 1,
                    previous_key=record.key,
                    grace_until=self._now() + grace,
                )
                # Persist first: if the write fails the old key is still active
                # and nothing is lost. Only then does the new record become current.
                self._write(rotated)
                self._record = rotated
                return rotated
        finally:
            with self._rotation_condition:
                self._rotating = False
                self._rotation_generation += 1
                self._rotation_condition.notify_all()

    def revoke(self) -> None:
        with self._lock:
            record = self.record
            record.status = "revoked"
            record.previous_key = None
            record.grace_until = 0.0
            self._save()

    # -- verification ----------------------------------------------------
    def accepts(self, key: bytes) -> str | None:
        """'current', 'previous' (inside grace) or None. Constant-time compares."""
        record = self.record
        if record.status != "active":
            return None
        now = self._now()
        if now < record.expires_at and hmac.compare_digest(key, record.key):
            return "current"
        if (
            record.previous_key is not None
            and now < record.grace_until
            and hmac.compare_digest(key, record.previous_key)
        ):
            return "previous"
        return None

    def sweep(self) -> None:
        """Drop the previous key once its grace window has closed."""
        with self._lock:
            record = self.record
            if record.previous_key is not None and self._now() >= record.grace_until:
                record.previous_key = None
                record.grace_until = 0.0
                self._save()

    # -- persistence -----------------------------------------------------
    def _save(self) -> None:
        self._write(self.record)

    def _write(self, record: ApiKeyRecord) -> None:
        self.store.save(record.to_env())


def manager_for_runtime(
    *,
    provider=None,
    store: SecretStore | None = None,
    env=None,
    state_dir=None,
    **kwargs,
) -> KeyManager:
    """Build a manager using provider capability discovery (no provider SDK)."""
    return KeyManager(
        store or discover_store(provider=provider, env=env, state_dir=state_dir), **kwargs,
    )
