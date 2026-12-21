"""Controller-driven guest provisioning (``main(await_guest=True)``).

Security model
--------------
* The request is HMAC-SHA256 signed with a key derived from the session secret
  and bound to a timestamp, a random nonce, and the exact body bytes.
* Nonces are single-use (replay cache in the Auth Proxy), the timestamp window
  is +/-300 s, the body is capped, and the session cookie + Origin check still
  apply, so a leaked descriptor alone cannot provision anything.
* The payload is a strict whitelist. Raw QEMU arguments, host paths, PCI IDs
  and any other field are rejected — the Controller can never attach arbitrary
  host devices or disable process isolation.
* Provisioning is accepted exactly once, and only while the runtime waits for
  a guest configuration (``await_guest``).
"""
from __future__ import annotations

import hashlib
import hmac as _hmac
import re
import time
from urllib.parse import urlsplit

from .crypto import _hkdf_sha256, _SALT, _NONCE_RE
from .guest_config import GuestConfig
from .gpu import GPU_MODES
from .iso_manager import IsoSpec
from .tuning import PRESETS

MAX_BODY_BYTES = 16 * 1024
MAX_DISK_GB = 2048.0
MAX_RAM_MB = 262144
MAX_VCPU = 256

# The Controller may choose hardware policy, never host devices or raw args.
ALLOWED_FIELDS = frozenset({
    "iso_url", "alpine", "name", "sha256", "disk_gb", "ram_mb", "vcpu",
    "firmware", "machine", "boot_order", "gpu", "tuning", "network",
    "tpm", "secure_boot", "disk_id",
})

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class ProvisionError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


# ---------------------------------------------------------------------------
# Request signing (the Controller implements the same construction)
# ---------------------------------------------------------------------------

def _request_key(secret: bytes) -> bytes:
    return _hkdf_sha256(secret, _SALT, b"tek/v0/provision", 32)


def sign_request(secret: bytes, ts: int, nonce: str, body: bytes) -> str:
    """Hex HMAC-SHA256 over ``"<ts>.<nonce>." + body`` with a derived key."""
    msg = f"{int(ts)}.{nonce}.".encode() + body
    return _hmac.new(_request_key(secret), msg, hashlib.sha256).hexdigest()


def verify_request(
    secret: bytes,
    ts: int,
    nonce: str,
    body: bytes,
    signature: str,
    *,
    now: float | None = None,
    window_s: int = 300,
) -> bool:
    if not _NONCE_RE.match(nonce or ""):
        return False
    try:
        ts = int(ts)
    except (TypeError, ValueError):
        return False
    if abs((now if now is not None else time.time()) - ts) > window_s:
        return False
    if not isinstance(signature, str) or len(signature) != 64:
        return False
    expected = sign_request(secret, ts, nonce, body)
    return _hmac.compare_digest(signature.lower(), expected)


# ---------------------------------------------------------------------------
# Payload validation
# ---------------------------------------------------------------------------

def _fail(code: str, message: str) -> None:
    raise ProvisionError(code, message)


def _validate_url(url: str, sha256: str) -> None:
    if not url or len(url) > 2048:
        _fail("BAD_URL", "iso_url must be a non-empty URL of at most 2048 characters.")
    try:
        parts = urlsplit(url)
    except ValueError:
        _fail("BAD_URL", "iso_url is not a parseable URL.")
    if parts.scheme not in ("http", "https") or not parts.netloc:
        _fail("BAD_URL", "iso_url must be an http(s) URL to a bootable ISO.")
    if parts.username or parts.password:
        _fail("BAD_URL", "iso_url must not contain embedded credentials.")
    if parts.scheme == "http" and not sha256:
        _fail(
            "INSECURE_URL",
            "Plain HTTP is only accepted with a sha256 checksum; prefer HTTPS.",
        )


def _bounded_int(value, field: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        _fail("BAD_VALUE", f"{field} must be a number.")
    number = int(value)
    if number != value or number < low or number > high:
        _fail("BAD_VALUE", f"{field} must be an integer between {low} and {high}.")
    return number


def guest_config_from_payload(payload: dict) -> GuestConfig:
    """Build a GuestConfig from a Controller payload, or raise ProvisionError."""
    if not isinstance(payload, dict):
        _fail("BAD_PAYLOAD", "The provisioning payload must be a JSON object.")

    unknown = sorted(set(payload) - ALLOWED_FIELDS)
    if unknown:
        _fail(
            "UNKNOWN_FIELD",
            f"Unsupported field(s): {', '.join(unknown)}. Raw QEMU arguments, host "
            "paths and host device IDs are never accepted from the Controller.",
        )

    sha256 = payload.get("sha256", "")
    if sha256 and not _SHA256_RE.match(str(sha256)):
        _fail("BAD_VALUE", "sha256 must be 64 lowercase hexadecimal characters.")

    alpine = payload.get("alpine", False)
    if not isinstance(alpine, bool):
        _fail("BAD_VALUE", "alpine must be a boolean.")
    url = payload.get("iso_url", "")
    if alpine and url:
        _fail("BAD_PAYLOAD", "Choose either alpine or iso_url, not both.")

    # An uploaded QCOW2 is an alternative boot source, referenced by the
    # server-issued disk id only; a Windows path is never accepted here.
    disk_id = payload.get("disk_id")
    if disk_id is not None and (not isinstance(disk_id, str) or not 1 <= len(disk_id) <= 64):
        _fail("BAD_VALUE", "disk_id must be a short server-issued identifier.")
    if disk_id and (alpine or url):
        _fail("BAD_PAYLOAD", "Choose either an ISO or an uploaded disk, not both.")
    if disk_id:
        iso = None
    elif alpine:
        iso = IsoSpec.alpine()
    else:
        if not url:
            _fail(
                "ISO_REQUIRED",
                "Provide iso_url, an uploaded disk_id, or alpine=true for the test image.",
            )
        _validate_url(str(url), str(sha256))
        iso = IsoSpec.from_url(str(url), sha256=str(sha256), name=str(payload.get("name", "")))

    name = payload.get("name", "")
    if not isinstance(name, str) or len(name) > 80:
        _fail("BAD_VALUE", "name must be a string of at most 80 characters.")
    if any(ord(ch) < 32 for ch in name):
        _fail("BAD_VALUE", "name must not contain control characters.")

    disk_gb = payload.get("disk_gb", 0)
    if isinstance(disk_gb, bool) or not isinstance(disk_gb, (int, float)):
        _fail("BAD_VALUE", "disk_gb must be a number.")
    if not 0 <= float(disk_gb) <= MAX_DISK_GB:
        _fail("BAD_VALUE", f"disk_gb must be between 0 and {MAX_DISK_GB}.")

    ram_mb = payload.get("ram_mb")
    if ram_mb is not None:
        ram_mb = _bounded_int(ram_mb, "ram_mb", 256, MAX_RAM_MB)
    vcpu = payload.get("vcpu")
    if vcpu is not None:
        vcpu = _bounded_int(vcpu, "vcpu", 1, MAX_VCPU)

    firmware = payload.get("firmware", "bios")
    machine = payload.get("machine", "pc")
    boot_order = payload.get("boot_order", "d")
    gpu = payload.get("gpu", "auto")
    tuning = payload.get("tuning", "balanced")
    network = payload.get("network", "sentry")
    if firmware not in ("bios", "uefi"):
        _fail("BAD_VALUE", "firmware must be 'bios' or 'uefi'.")
    if machine not in ("pc", "q35"):
        _fail("BAD_VALUE", "machine must be 'pc' or 'q35'.")
    if boot_order not in ("c", "d", "dc", "cd"):
        _fail("BAD_VALUE", "boot_order must be one of c, d, dc, cd.")
    if gpu not in GPU_MODES:
        _fail("BAD_VALUE", f"gpu must be one of {GPU_MODES}.")
    if tuning not in PRESETS:
        _fail("BAD_VALUE", f"tuning must be one of {PRESETS}.")
    # Guest internet is a local, deliberate choice made in the notebook. The
    # remote channel only offers the isolated and the no-NIC modes.
    if network not in ("sentry", "restricted", "none"):
        _fail("BAD_VALUE", "network must be 'sentry', 'restricted' (isolated), or 'none'.")

    tpm = payload.get("tpm", False)
    secure_boot = payload.get("secure_boot", False)
    if not isinstance(tpm, bool) or not isinstance(secure_boot, bool):
        _fail("BAD_VALUE", "tpm and secure_boot must be booleans.")
    if secure_boot and firmware != "uefi":
        _fail("BAD_VALUE", "secure_boot requires firmware='uefi'.")

    try:
        return GuestConfig(
            iso=iso,
            display_name=name or (iso.display_name if iso else "QCOW2 disk"),
            vcpu=vcpu,
            ram_mb=ram_mb,
            disk_size_gb=float(disk_gb),
            firmware=firmware,
            machine=machine,
            boot_order=boot_order,
            gpu=gpu,
            tuning=tuning,
            network=network,
            tpm=tpm,
            secure_boot=secure_boot,
        )
    except ValueError as exc:
        _fail("BAD_VALUE", str(exc))
