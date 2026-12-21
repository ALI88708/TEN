"""Pluggable at-rest protection for Controller API keys.

On Windows 10/11 the current-user DPAPI (Crypt32) encrypts each key. The same
Windows user on the same machine can decrypt it after a Controller restart;
other users and offline copies cannot. DPAPI is **not** a defence against
malware already running as that user, and it is not a password vault.

On other platforms the existing owner-only file permission model is kept and
named honestly; no encryption is claimed. No third-party package is required.
"""
from __future__ import annotations

import base64
import sys


class SecretProtectionError(RuntimeError):
    """A stored key could not be protected or unprotected (never contains it)."""


class PlaintextSecretProtector:
    """Compatibility mode: secrecy comes from owner-only file permissions."""

    name = "file-permissions"
    encrypted = False

    def protect(self, plaintext: str) -> str:
        return plaintext

    def unprotect(self, stored: str) -> str:
        return stored


class WindowsDpapiProtector:
    """Current-user Windows DPAPI, using ctypes only (Windows 10 and 11)."""

    name = "dpapi-currentuser"
    encrypted = True
    _UI_FORBIDDEN = 0x1

    def __init__(self):
        if sys.platform != "win32":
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
                ctypes.byref(source_blob), "TEN API key" if protect else None,
                None, None, None, self._UI_FORBIDDEN, ctypes.byref(output),
            )
            if not ok:
                code = ctypes.get_last_error()
                action = "protect" if protect else "decrypt"
                raise SecretProtectionError(
                    f"Windows DPAPI could not {action} the stored API key "
                    f"(error {code}). It may belong to another Windows user or machine."
                )
            try:
                return ctypes.string_at(output.pbData, output.cbData)
            finally:
                if output.pbData:
                    self._kernel32.LocalFree(output.pbData)
        finally:
            # Do not leave the plaintext buffer alive longer than necessary.
            ctypes.memset(source, 0, len(data))

    def protect(self, plaintext: str) -> str:
        try:
            raw = plaintext.encode("ascii")
        except UnicodeEncodeError as exc:
            raise SecretProtectionError("An API key must be ASCII before protection.") from exc
        return base64.b64encode(self._crypt(raw, protect=True)).decode("ascii")

    def unprotect(self, stored: str) -> str:
        try:
            encrypted = base64.b64decode(stored, validate=True)
            return self._crypt(encrypted, protect=False).decode("ascii")
        except SecretProtectionError:
            raise
        except (ValueError, UnicodeError) as exc:
            raise SecretProtectionError("The stored API key is not a valid protected blob.") from exc


def default_secret_protector():
    """DPAPI on Windows; explicit file-permission mode everywhere else."""
    if sys.platform == "win32":
        return WindowsDpapiProtector()
    return PlaintextSecretProtector()
