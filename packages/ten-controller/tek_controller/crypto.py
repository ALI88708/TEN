"""HKDF derivations for the controller side — mirrors runtime/crypto.py.

The controller is the only side that holds the raw secret. It derives tokens
locally; nothing is fetched from the runtime that could expose the secret.
"""
from __future__ import annotations

import hashlib
import hmac as _hmac
import math
import secrets
import time
from base64 import urlsafe_b64decode, urlsafe_b64encode

_SALT = b"tek/v0"


def _hkdf_sha256(ikm: bytes, salt: bytes, info: bytes, length: int) -> bytes:
    prk = _hmac.new(salt, ikm, hashlib.sha256).digest()
    t, out = b"", b""
    for i in range(1, math.ceil(length / 32) + 1):
        t = _hmac.new(prk, t + info + bytes([i]), hashlib.sha256).digest()
        out += t
    return out[:length]


def _b64url(data: bytes) -> str:
    return urlsafe_b64encode(data).rstrip(b"=").decode()


def _b64url_decode(text: str) -> bytes:
    pad = 4 - len(text) % 4
    return urlsafe_b64decode(text + "=" * (pad % 4))


def generate_secret() -> bytes:
    """32-byte CSPRNG secret for a new session."""
    return secrets.token_bytes(32)


def secret_to_str(secret: bytes) -> str:
    """Encode for display / copy in the UI (shown exactly once)."""
    return _b64url(secret)


def secret_from_str(text: str) -> bytes:
    data = _b64url_decode(text.strip())
    if len(data) != 32:
        raise ValueError(f"Secret must be 32 bytes; got {len(data)}.")
    return data


def parse_secret_text(text: str) -> bytes:
    """Parse a secret a user pasted from anywhere: the notebook's printed
    ``api_key = ...`` line, a raw base64url key, or the Controller's own
    display format. All three are the same 32 bytes (the API key *is* the
    session secret — see docs/api-keys.md).

    Tolerates surrounding whitespace/newlines and a ``name = value`` wrapper;
    rejects anything that is not a 32-byte base64url secret.
    """
    cleaned = "".join(str(text).split())
    if not cleaned:
        raise ValueError("Clipboard is empty.")
    candidates = [cleaned]
    if "=" in cleaned:
        candidates.append(cleaned.rsplit("=", 1)[-1])
    last_error = None
    for candidate in candidates:
        if not candidate:
            continue
        try:
            return secret_from_str(candidate)
        except ValueError as exc:
            last_error = exc
    raise ValueError(
        "Not a TEN secret. Paste the API key printed by the notebook "
        "(the value after 'api_key ='), or a 32-byte session secret."
    ) from last_error


def auth_token(secret: bytes, w: int | None = None) -> str:
    if w is None:
        w = int(time.time()) // 300
    return _b64url(_hkdf_sha256(secret, _SALT, b"tek/v0/auth/" + str(w).encode(), 32))


def descriptor_token(secret: bytes) -> str:
    return _b64url(_hkdf_sha256(secret, _SALT, b"tek/v0/descriptor", 32))


def kickoff_token(secret: bytes) -> str:
    return _b64url(_hkdf_sha256(secret, _SALT, b"tek/v0/kickoff", 32))


def fingerprint(secret: bytes) -> str:
    return hashlib.sha256(secret).digest()[:4].hex()


def pairing_nonce(secret: bytes) -> str:
    return _b64url(_hkdf_sha256(secret, _SALT, b"tek/v0/pair", 4))[:6]


def relay_token(secret: bytes) -> str:
    """frp authentication token derived from session secret."""
    return _b64url(_hkdf_sha256(secret, _SALT, b"tek/v0/relay", 32))


# ---------- cookie -------------------------------------------------------

_COOKIE_SIG_LEN = 16  # hex characters of HMAC-SHA256, mirrors runtime/crypto.py


def make_cookie_value(secret: bytes, session_id: str, expiry_unix: int) -> str:
    """Mint the ``tek_session`` cookie value the runtime will accept.

    The cookie is stateless: ``<expiry>.<session_id>.<hmac>``. The runtime
    only ever issues it to a browser, so the controller derives its own copy
    instead of scraping one out of a redirect.
    """
    msg = f"{expiry_unix}:{session_id}".encode()
    sig = _hmac.new(secret, msg, hashlib.sha256).hexdigest()[:_COOKIE_SIG_LEN]
    return f"{expiry_unix}.{session_id}.{sig}"


def sign_request(secret: bytes, ts: int, nonce: str, body: bytes) -> str:
    """Hex HMAC-SHA256 for /tek/provision — mirrors runtime/provision.py.

    Bound to the timestamp, the single-use nonce and the exact body bytes.
    """
    key = _hkdf_sha256(secret, _SALT, b"tek/v0/provision", 32)
    msg = f"{int(ts)}.{nonce}.".encode() + body
    return _hmac.new(key, msg, hashlib.sha256).hexdigest()


def kickoff_token_v2(secret: bytes, ts: int, nonce: str) -> str:
    """Per-URL kickoff token bound to a timestamp and a random nonce (mirrors the runtime)."""
    info = f"tek/v0/kickoff/{int(ts)}/{nonce}".encode()
    return _b64url(_hkdf_sha256(secret, _SALT, info, 32))
