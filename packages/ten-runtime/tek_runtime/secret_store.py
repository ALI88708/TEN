"""Provider-agnostic secret storage for the TEN API key.

TEN Core never imports a provider SDK. Persistence is discovered through small
adapter objects and the local environment:

* a provider adapter that offers a real secret manager (``secret_store`` with
  ``get``/``set``/``delete``) is used first;
* otherwise a writable state directory yields a ``.env`` file, written
  atomically and chmod 600 on POSIX;
* otherwise the process environment is the last resort, which is explicitly
  reported as **not persistent** so callers can offer recovery instead of
  silently minting a new key on every start.

The stored payload is opaque text; :mod:`tek_runtime.apikey` owns the format.
"""
from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

STATE_DIR_ENV = "TEN_STATE_DIR"
BLOB_ENV = "TEN_API_KEY_BLOB"
ENV_FILE_NAME = ".env"

# Marker line for DPAPI-protected file contents on Windows (see FileSecretStore).
_DPAPI_MARKER = "# TEN-KEY-DPAPI:1\n"


class SecretProtectionError(RuntimeError):
    """A stored key could not be protected or unprotected (never contains it)."""


class _WindowsDpapiProtector:
    """Current-user Windows DPAPI for the runtime key file, ctypes only.

    Same pattern as the Controller's ``tek_controller.secret_protection``:
    the same Windows user on the same machine can decrypt after a restart;
    other users and offline copies cannot. Not a defence against malware
    already running as that user. POSIX keeps the chmod-600 model instead.
    """

    _UI_FORBIDDEN = 0x1

    def __init__(self):
        if os.name != "nt":
            raise SecretProtectionError("Windows DPAPI is only available on Windows.")
        import ctypes

        self._ctypes = ctypes
        try:
            self._crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
            self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        except OSError as exc:
            raise SecretProtectionError("Windows DPAPI is unavailable.") from exc

        class DataBlob(ctypes.Structure):
            _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.c_void_p)]

        self._blob_type = DataBlob
        blob_p = ctypes.POINTER(DataBlob)
        self._crypt32.CryptProtectData.argtypes = [
            blob_p, ctypes.c_wchar_p, blob_p, ctypes.c_void_p,
            ctypes.c_void_p, ctypes.c_uint32, blob_p,
        ]
        self._crypt32.CryptProtectData.restype = ctypes.c_int
        self._crypt32.CryptUnprotectData.argtypes = [
            blob_p, ctypes.c_void_p, blob_p, ctypes.c_void_p,
            ctypes.c_void_p, ctypes.c_uint32, blob_p,
        ]
        self._crypt32.CryptUnprotectData.restype = ctypes.c_int
        self._kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        self._kernel32.LocalFree.restype = ctypes.c_void_p

    def _crypt(self, data: bytes, *, protect: bool) -> bytes:
        ctypes = self._ctypes
        source = ctypes.create_string_buffer(data, len(data))
        source_blob = self._blob_type(len(data), ctypes.cast(source, ctypes.c_void_p))
        output = self._blob_type()
        function = self._crypt32.CryptProtectData if protect else self._crypt32.CryptUnprotectData
        try:
            ok = function(
                ctypes.byref(source_blob), "TEN runtime key" if protect else None,
                None, None, None, self._UI_FORBIDDEN, ctypes.byref(output),
            )
            if not ok:
                code = ctypes.get_last_error()
                action = "protect" if protect else "decrypt"
                raise SecretProtectionError(
                    f"Windows DPAPI could not {action} the stored runtime key "
                    f"(error {code}). It may belong to another Windows user or machine."
                )
            try:
                return ctypes.string_at(output.pbData, output.cbData)
            finally:
                if output.pbData:
                    self._kernel32.LocalFree(output.pbData)
        finally:
            ctypes.memset(source, 0, len(data))

    def protect(self, plaintext: str) -> str:
        import base64

        try:
            raw = plaintext.encode("ascii")
        except UnicodeEncodeError as exc:
            raise SecretProtectionError("The runtime key state must be ASCII before protection.") from exc
        return base64.b64encode(self._crypt(raw, protect=True)).decode("ascii")

    def unprotect(self, stored: str) -> str:
        import base64

        try:
            encrypted = base64.b64decode(stored, validate=True)
            return self._crypt(encrypted, protect=False).decode("ascii")
        except SecretProtectionError:
            raise
        except (ValueError, UnicodeError) as exc:
            raise SecretProtectionError("The stored runtime key is not a valid protected blob.") from exc

_SECRET_ENV_NAMES = frozenset({
    "TEN_SESSION_SECRET", "TEK_SESSION_SECRET", BLOB_ENV,
})


def sanitized_child_env(env=None) -> dict[str, str]:
    """Environment for QEMU/websockify/tunnel children, without TEN secrets.

    Provider configuration is retained. Only credential material is removed;
    no command line, protocol, or VM setting changes.
    """
    source = os.environ if env is None else env
    return {name: value for name, value in source.items() if name not in _SECRET_ENV_NAMES}


@dataclass(frozen=True, slots=True)
class StoreCapabilities:
    kind: str                     # provider | file | environment
    persistent: bool              # survives a process/notebook restart
    durable_across_sessions: bool  # survives the provider session ending
    secret_store: bool            # a real provider secret manager
    chmod_600: bool               # file permissions are enforced

    def as_dict(self) -> dict:
        return {
            "kind": self.kind,
            "persistent": self.persistent,
            "durable_across_sessions": self.durable_across_sessions,
            "secret_store": self.secret_store,
            "chmod_600": self.chmod_600,
        }


class SecretStore:
    """Minimal text store. ``load`` returns None when nothing is stored."""

    capabilities: StoreCapabilities

    def load(self) -> str | None:  # pragma: no cover - interface
        raise NotImplementedError

    def save(self, text: str) -> None:  # pragma: no cover - interface
        raise NotImplementedError

    def describe(self) -> str:
        return self.capabilities.kind


class EnvironmentSecretStore(SecretStore):
    """Last resort: process memory only. Not persistent by definition.

    The blob is deliberately **not** written to ``os.environ``: environment
    variables are inherited by every child process (QEMU, swtpm, apt, …), which
    would broadcast the key. A process-local mapping keeps it in this process.
    """

    # Identity-keyed slots: the mapping itself is the key (strong references
    # are retained), so a recycled id() of a garbage-collected dict can never
    # alias another mapping's secret slot.
    _default_secret: str | None = None
    _env_slots: list[tuple[object, str]] = []

    def __init__(self, env=None):
        # One process-wide slot for the default store, so re-discovery within
        # this process finds the same key; explicit mappings stay isolated.
        self._env = env
        self.capabilities = StoreCapabilities(
            kind="environment", persistent=False, durable_across_sessions=False,
            secret_store=False, chmod_600=False,
        )

    def load(self) -> str | None:
        if self._env is None:
            return EnvironmentSecretStore._default_secret
        for mapping, secret in EnvironmentSecretStore._env_slots:
            if mapping is self._env:
                return secret
        return None

    def save(self, text: str) -> None:
        if self._env is None:
            EnvironmentSecretStore._default_secret = text
            return
        slots = EnvironmentSecretStore._env_slots
        for index, (mapping, _secret) in enumerate(slots):
            if mapping is self._env:
                slots[index] = (self._env, text)
                return
        slots.append((self._env, text))


class FileSecretStore(SecretStore):
    """``.env`` in a state directory: atomic replace, owner-only permissions.

    On Windows the contents are additionally encrypted at rest with the
    current-user DPAPI (marker-prefixed blob); a legacy plaintext file is read
    as-is and re-encrypted on the next save. On POSIX the chmod-600 model is
    kept and no encryption is claimed.
    """

    def __init__(self, path: str | Path, *, durable: bool = False):
        self.path = Path(path)
        self.capabilities = StoreCapabilities(
            kind="file", persistent=True, durable_across_sessions=durable,
            secret_store=False, chmod_600=os.name == "posix",
        )
        self._dpapi = _WindowsDpapiProtector() if os.name == "nt" else None

    def load(self) -> str | None:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        if self._dpapi is not None and raw.startswith(_DPAPI_MARKER):
            return self._dpapi.unprotect(raw[len(_DPAPI_MARKER):].strip())
        return raw  # POSIX text, or a legacy plaintext file on Windows

    def save(self, text: str) -> None:
        payload = text
        if self._dpapi is not None:
            payload = _DPAPI_MARKER + self._dpapi.protect(text) + "\n"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), prefix=".ten-key-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            if os.name == "posix":
                os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        self._enforce_permissions()

    def _enforce_permissions(self) -> None:
        if os.name == "posix":
            os.chmod(self.path, 0o600)

    def permissions(self) -> int | None:
        """The file's permission bits, for verification and diagnostics."""
        try:
            return self.path.stat().st_mode & 0o777
        except OSError:
            return None

    def describe(self) -> str:
        return f"file:{self.path}"


class ProviderSecretStore(SecretStore):
    """Adapter-backed provider secret manager (never a provider SDK import)."""

    def __init__(self, adapter):
        self._store = adapter.secret_store
        self.capabilities = StoreCapabilities(
            kind="provider", persistent=True, durable_across_sessions=True,
            secret_store=True, chmod_600=False,
        )

    def load(self) -> str | None:
        return self._store.get(BLOB_ENV) or None

    def save(self, text: str) -> None:
        self._store.set(BLOB_ENV, text)

    def describe(self) -> str:
        return f"provider:{type(self._store).__name__}"


def default_state_dir(env=None) -> Path:
    env = env if env is not None else os.environ
    configured = env.get(STATE_DIR_ENV, "").strip()
    if configured:
        return Path(configured)
    return Path.home() / ".ten"


def discover_store(*, provider=None, env=None, state_dir: str | Path | None = None) -> SecretStore:
    """Capability discovery: provider secret manager → .env file → environment."""
    env = env if env is not None else os.environ
    if provider is not None and getattr(provider, "secret_store", None) is not None:
        return ProviderSecretStore(provider)
    directory = Path(state_dir) if state_dir else default_state_dir(env)
    try:
        directory.mkdir(parents=True, exist_ok=True)
        probe = directory / ".ten-write-probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError:
        return EnvironmentSecretStore(env)
    durable = bool(getattr(provider, "durable_state_dir", False)) if provider else False
    return FileSecretStore(directory / ENV_FILE_NAME, durable=durable)


# ---------------------------------------------------------------------------
# Unified external session-secret resolution
# ---------------------------------------------------------------------------
# One system for the *external* (legacy) session secret, mirroring the
# managed-API-key discovery above:
#   1. environment variables (explicit user action; documented as not a vault);
#   2. registered provider secret stores (adapter-provided, none by default);
#   3. absent -> the caller falls back to the TEN managed API key.
# TEN Core/Runtime never imports a provider SDK: adapters register a store
# object with a ``get(name)`` method instead.

EXTERNAL_SECRET_NAMES = ("TEN_SESSION_SECRET", "TEK_SESSION_SECRET")

_external_secret_providers: list = []


def register_secret_provider(store) -> None:
    """Register a provider adapter's secret store for external secrets.

    ``store`` needs ``get(name) -> str | None`` (raising is treated as a
    miss). Registration is per-process and additive; adapters call this
    before ``tek_runtime.main()``. The managed API key path is unaffected.
    """
    if store is None or not callable(getattr(store, "get", None)):
        raise ValueError("secret provider must expose get(name)")
    if store not in _external_secret_providers:
        _external_secret_providers.append(store)


def unregister_secret_provider(store) -> None:
    """Remove a previously registered store (used by tests and teardown)."""
    if store in _external_secret_providers:
        _external_secret_providers.remove(store)


def load_external_secret(
    names: tuple[str, ...] = EXTERNAL_SECRET_NAMES,
    env=None,
) -> str | None:
    """Resolve an external session secret without ever logging its value.

    Resolution order (capability-driven, provider-name-free):

    1. environment variables in ``names``;
    2. registered provider secret stores, first hit wins — a store that
       errors is skipped, never fatal, so a missing/incompatible secret
       manager cannot take the runtime down;
    3. ``None`` -> callers use the TEN managed API key instead.
    """
    environ = os.environ if env is None else env
    for name in names:
        value = environ.get(name)
        if value:
            return value
    for store in list(_external_secret_providers):
        for name in names:
            try:
                value = store.get(name)
            except Exception:
                value = None
            if value:
                return str(value)
    return None
