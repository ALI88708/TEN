"""Generic ISO Engine — no assumptions about which OS is inside the ISO.

Supports:
  1. Local file path   → validate it exists and is a regular file
  2. HTTP/HTTPS URL    → download to cache dir with progress
  3. "alpine" shorthand → delegates to fetch_iso.get_alpine() for convenience

SHA-256 verification is optional but strongly recommended for downloaded ISOs.
The engine never inspects the ISO contents — it treats it as an opaque bootable image.

Design rule: NO Alpine-specific logic lives here.
  Alpine support is implemented in fetch_iso.py and referenced only via the
  "alpine" shorthand path, which the caller opts in to explicitly.
"""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
import urllib.request
from dataclasses import dataclass, field
from urllib.parse import urlsplit, urlunsplit


def safe_url_for_log(url: str) -> str:
    """Strip userinfo, query, and fragment from a URL before displaying it."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        if parts.port:
            host += f":{parts.port}"
        return urlunsplit((parts.scheme, host, parts.path, "", ""))
    except ValueError:
        return "<invalid URL>"


@dataclass
class IsoSpec:
    """Specification for a guest OS ISO.

    Exactly one of `path` or `url` must be provided (or use the
    factory methods).  `sha256` is optional but recommended for URLs.
    """
    path:         str   = ""    # local path, e.g. "/data/my-iso/ubuntu.iso"
    url:          str   = ""    # HTTP/HTTPS URL to download
    sha256:       str   = ""    # expected hex digest (lowercase); "" = skip check
    display_name: str   = ""    # human label, e.g. "Ubuntu 24.04"
    architecture: str   = "x86_64"  # QEMU engine is qemu-system-x86_64

    def __post_init__(self) -> None:
        if bool(self.path) == bool(self.url):
            raise ValueError("IsoSpec requires exactly one of `path` or `url`.")
        if self.architecture != "x86_64":
            raise ValueError(
                f"Only x86_64 ISO images are supported by qemu-system-x86_64; "
                f"got {self.architecture!r}."
            )
        if not self.path and not self.url:
            raise ValueError(
                "IsoSpec requires either `path` (local file) or `url` (HTTP/HTTPS)."
            )
        if self.url and self.url != "alpine" and not (
            self.url.startswith("http://") or self.url.startswith("https://")
        ):
            raise ValueError(
                f"IsoSpec.url must start with http:// or https:// "
                f"(or 'alpine' for the test image); got: {safe_url_for_log(self.url)}"
            )
        if self.sha256 and not re.fullmatch(r"[0-9a-fA-F]{64}", self.sha256.strip()):
            raise ValueError("SHA-256 must be exactly 64 hexadecimal characters.")
        if self.url.startswith("http://"):
            host = (urlsplit(self.url).hostname or "").lower()
            if host not in ("127.0.0.1", "localhost", "::1") and not self.sha256:
                raise ValueError(
                    "Remote HTTP ISO downloads require a SHA-256 digest; use HTTPS "
                    "or provide the expected checksum."
                )
        if not self.display_name:
            if self.path:
                self.display_name = os.path.basename(self.path)
            else:
                # Only the URL path is suitable for logs/UI. The previous raw
                # split leaked signed queries (and could include userinfo).
                self.display_name = os.path.basename(urlsplit(self.url).path) or "ISO"

    # -- factories --------------------------------------------------------

    @classmethod
    def from_path(
        cls, path: str, *, sha256: str = "", name: str = "", architecture: str = "x86_64",
    ) -> "IsoSpec":
        """Create from a local file path."""
        return cls(path=path, sha256=sha256, display_name=name, architecture=architecture)

    @classmethod
    def from_url(
        cls, url: str, *, sha256: str = "", name: str = "", architecture: str = "x86_64",
    ) -> "IsoSpec":
        """Create from an HTTP/HTTPS URL."""
        return cls(url=url, sha256=sha256, display_name=name, architecture=architecture)

    @classmethod
    def alpine(cls) -> "IsoSpec":
        """Convenience spec for the Alpine Linux test image."""
        return cls(url="alpine", display_name="Alpine Linux (default test image)")


class IsoError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code    = code
        self.message = message


def _cache_filename(url: str) -> str:
    """Bind a cache entry to the complete URL, not just its shared basename."""
    filename = os.path.basename(urlsplit(url).path) or "image.iso"
    stem, extension = os.path.splitext(filename)
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:12]
    return f"{stem}-{digest}{extension}"


def prepare(spec: IsoSpec, cache_dir: str | None = None) -> str:
    """Resolve an IsoSpec to a local file path, downloading if needed.

    Returns the absolute path to the ISO file.
    Raises IsoError on any failure.
    """
    # Determine cache directory (provider-neutral: tek_runtime.paths)
    if cache_dir is None:
        from .paths import scratch_dir

        cache_dir = scratch_dir()

    # ------------------------------------------------------------------ #
    # Case 1: "alpine" shorthand                                           #
    # ------------------------------------------------------------------ #
    if spec.url == "alpine":
        try:
            from .fetch_iso import get_alpine
            return get_alpine(cache_dir=cache_dir)
        except Exception as exc:
            raise IsoError("ALPINE_DOWNLOAD_FAILED", str(exc)) from exc

    # ------------------------------------------------------------------ #
    # Case 2: local path                                                   #
    # ------------------------------------------------------------------ #
    if spec.path:
        path = os.path.abspath(spec.path)
        if not os.path.isfile(path):
            raise IsoError(
                "ISO_NOT_FOUND",
                f"ISO file not found: {path}",
            )
        if os.path.getsize(path) < 1024 * 1024:
            raise IsoError(
                "ISO_TOO_SMALL",
                f"File at {path} is too small to be a valid ISO "
                f"({os.path.getsize(path) // 1024} KB).",
            )
        if spec.sha256:
            _verify_sha256(path, spec.sha256)
        return path

    # ------------------------------------------------------------------ #
    # Case 3: HTTP/HTTPS URL                                               #
    # ------------------------------------------------------------------ #
    dest = os.path.join(cache_dir, _cache_filename(spec.url))

    if os.path.exists(dest) and os.path.getsize(dest) > 1024 * 1024:
        # Already downloaded — verify hash if provided, then reuse
        print(f"  ISO cached: {dest}  ({os.path.getsize(dest) // (1024**2)} MB)")
        if spec.sha256:
            _verify_sha256_or_discard(dest, spec.sha256)
        return dest

    print(f"  Downloading ISO: {spec.display_name}")
    print(f"  URL: {safe_url_for_log(spec.url)}")
    _download(spec.url, dest)

    if spec.sha256:
        _verify_sha256_or_discard(dest, spec.sha256)
    else:
        print("  SHA-256 not provided — skipping integrity check.")

    print(f"  ISO ready: {dest}  ({os.path.getsize(dest) // (1024**2)} MB)")
    return dest


# ---------------------------------------------------------------------- #
# Helpers                                                                  #
# ---------------------------------------------------------------------- #

def _download(url: str, dest: str) -> None:
    """Download to a partial file and atomically publish a complete ISO."""
    partial = dest + ".part"
    try:
        os.remove(partial)
    except OSError:
        pass
    r = subprocess.run(
        ["curl", "-fL", "--retry", "3", "--retry-delay", "2",
         "--connect-timeout", "20", "--max-time", "3600",
         "--proto", "=http,https", "--proto-redir", "=https",
         "--progress-bar", "-o", partial, url],
        check=False,
    )
    if r.returncode != 0 or not os.path.exists(partial):
        try:
            if os.path.exists(partial):
                os.remove(partial)
        except OSError:
            pass
        raise IsoError(
            "ISO_DOWNLOAD_FAILED",
            f"Failed to download ISO from {safe_url_for_log(url)}. "
            "Check the URL and your network connection.",
        )
    if os.path.getsize(partial) < 1024 * 1024:
        os.remove(partial)
        raise IsoError(
            "ISO_TOO_SMALL",
            f"Downloaded file from {safe_url_for_log(url)} is too small to be a valid ISO.",
        )
    os.replace(partial, dest)


def _verify_sha256_or_discard(path: str, expected: str) -> None:
    """Verify a file TEN downloaded itself; delete it on mismatch so a retry re-downloads.

    Never used for user-supplied local paths (those are never deleted).
    """
    try:
        _verify_sha256(path, expected)
    except IsoError:
        try:
            os.remove(path)
        except OSError:
            pass
        raise


def _verify_sha256(path: str, expected: str) -> None:
    """Compute SHA-256 and raise IsoError if it does not match expected."""
    expected = expected.lower().strip()
    print(f"  Verifying SHA-256 … ", end="", flush=True)
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    actual = h.hexdigest()
    if actual != expected:
        raise IsoError(
            "SHA256_MISMATCH",
            f"SHA-256 mismatch for {os.path.basename(path)}.\n"
            f"  Expected: {expected}\n"
            f"  Actual:   {actual}\n"
            "The ISO may be corrupted or tampered with.",
        )
    print("OK")
